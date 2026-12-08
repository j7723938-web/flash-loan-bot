"""Profitabilitätsrechnung für eine Arbitrage-Route.

Zwei Rechnungen, weil die einfache allein zu optimistisch ist:

1) Modell:  Brutto = Round-Trip-Spread (bei Testgröße, schon NACH Swap-Gebühren) × Volumen
            Netto  = Brutto − Flash-Loan-Gebühr − Gas
   Annahme: Der Preis bleibt beim Handeln gleich (keine Slippage).

2) Quote (maßgeblich): Wir fragen die beteiligten Pools, was sie für GENAU dieses Volumen
   herausgeben würden (On-Chain-Simulation per eth_call, für jeden DEX über seinen Adapter).
   Darin steckt der Preiseinfluss (Slippage) des eigenen Trades.

Ein Trade gilt nur dann als profitabel, wenn BEIDE Rechnungen ≥ MIN_PROFIT_USD ergeben.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import asdict, dataclass
from typing import Callable, Dict, Optional, Tuple

from eth_account import Account
from web3 import Web3

import abis
from config import AAVE_FLASH_LOANABLE, GAS_PRICE_ORACLE, TOKENS, BotSettings, private_key
from dex_registry import DexRegistry
from price_monitor import Opportunity

log = logging.getLogger(__name__)


@dataclass
class DetailedProfit:
    pair: str
    route: str
    route_type: str  # "direct" / "triangular"
    num_hops: int
    trade_size_usd: float
    trade_size_token: float  # Menge token_a (Flash-Loan-Betrag)
    spread_pct: float  # Round-Trip bei Testgröße, nach Swap-Gebühren
    min_pool_liquidity_usd: float
    # Modell-Rechnung
    gross_profit_usd: float
    swap_fees_usd: float  # nur Info – im Spread bereits enthalten
    flash_loan_fee_usd: float
    gas_units: int
    gas_estimate_source: str  # "eth_estimateGas" oder "default"
    gas_price_gwei: float
    l1_fee_eth: float
    gas_cost_eth: float  # L2-Ausführung + L1-Datengebühr
    gas_cost_usd: float
    net_profit_usd: float
    # Quote-Rechnung (None, wenn eine Quote fehlschlug)
    quoted_net_profit_usd: Optional[float]
    is_profitable: bool
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        quoted = f"{self.quoted_net_profit_usd:+.2f}$" if self.quoted_net_profit_usd is not None else "n/a"
        return (
            f"{self.pair} {self.route} | Volumen {self.trade_size_usd:,.0f}$ | "
            f"Brutto {self.gross_profit_usd:+.2f}$ (Swap-Gebühren {self.swap_fees_usd:.2f}$ enthalten) "
            f"− FlashFee {self.flash_loan_fee_usd:.2f}$ − Gas {self.gas_cost_usd:.4f}$ "
            f"= Netto(Modell) {self.net_profit_usd:+.2f}$ | Netto(Quote) {quoted}"
        )


class ProfitCalculator:
    def __init__(self, w3: Web3, registry: DexRegistry, settings: BotSettings):
        self.w3 = w3
        self.registry = registry
        self.settings = settings
        net = settings.net

        # Aave-Gebühr einmal on-chain lesen (Basispunkte; Base aktuell 5 = 0,05 %)
        aave = w3.eth.contract(address=net.aave_pool, abi=abis.AAVE_POOL)
        self.flash_premium_bps = aave.functions.FLASHLOAN_PREMIUM_TOTAL().call()
        self.gas_oracle = w3.eth.contract(address=GAS_PRICE_ORACLE, abi=abis.GAS_PRICE_ORACLE)

        # Für eth_estimateGas brauchen wir den deployten Contract UND die Owner-Adresse
        self.arb = None
        self.sender = None
        key = private_key()
        if settings.arb_contract and key:
            self.arb = w3.eth.contract(address=Web3.to_checksum_address(settings.arb_contract),
                                       abi=abis.FLASH_LOAN_ARBITRAGE)
            self.sender = Account.from_key(key).address  # nur die Adresse, der Key bleibt in config

        self._scan_cache: Dict[str, object] = {}

    def begin_scan(self) -> None:
        """Zu Beginn jedes Scans: Gaspreis und L1-Gebühr neu abfragen."""
        self._scan_cache.clear()

    def _cached(self, key: str, fn: Callable[[], object]) -> object:
        if key not in self._scan_cache:
            self._scan_cache[key] = fn()
        return self._scan_cache[key]

    # ───────────── Gas ─────────────

    def estimate_gas_units(self, opp: Opportunity, amount_raw: int) -> Tuple[int, str]:
        """eth_estimateGas auf requestFlashLoan – nur möglich, wenn der deployte Contract
        die Route kann (v1-Contract: Uniswap V3 ↔ Aerodrome V2). Sonst Standardwert.

        Achtung: estimateGas simuliert die Transaktion. Ist der Trade unprofitabel,
        revertet die Simulation (InsufficientProfit) → dann ebenfalls Standardwert.
        """
        sell, buy = opp.sell.pool, opp.buy.pool
        supported = {sell.dex, buy.dex} == {"uniswap_v3", "aerodrome"} and \
            all(p.dex != "aerodrome" or dict(p.params).get("kind") == "v2" for p in (sell, buy))
        if self.arb is None or not supported:
            return self.settings.default_gas_units, "default"
        uni, aero = (sell, buy) if sell.dex == "uniswap_v3" else (buy, sell)
        a, b = TOKENS[opp.pair.token_a], TOKENS[opp.pair.token_b]
        params = (b.address, uni.param("fee"), aero.param("stable"), sell.dex == "uniswap_v3",
                  0, 0, int(time.time()) + 60)
        try:
            units = self.arb.functions.requestFlashLoan(a.address, amount_raw, params).estimate_gas(
                {"from": self.sender})
            return int(units * 1.2), "eth_estimateGas"  # +20 % Sicherheitspuffer
        except Exception as exc:
            log.debug("estimate_gas revertet (%s) → Standardwert", exc)
            return self.settings.default_gas_units, "default"

    def l1_fee_wei(self) -> int:
        """Base postet jede Transaktion komprimiert auf Ethereum (L1) → zusätzliche Gebühr.

        Der GasPriceOracle-Systemcontract berechnet sie. 400 Zufallsbytes stehen für eine
        signierte Transaktion (zufällig = schlecht komprimierbar = konservative Schätzung).
        """
        try:
            return self.gas_oracle.functions.getL1Fee(os.urandom(400)).call()
        except Exception as exc:
            log.debug("getL1Fee fehlgeschlagen: %s", exc)
            return 0

    def gas_cost(self, gas_units: int) -> Tuple[float, float, float, float]:
        """→ (gas_price_gwei, l1_fee_eth, gas_cost_eth, gas_cost_usd)"""
        gas_price = int(self._cached("gas_price", lambda: self.w3.eth.gas_price))  # Wei pro Gas (L2)
        l1_fee = int(self._cached("l1_fee", self.l1_fee_wei))
        cost_eth = (gas_units * gas_price + l1_fee) / 1e18
        return gas_price / 1e9, l1_fee / 1e18, cost_eth, cost_eth * self.registry.usd_price("WETH")

    # ───────────── Quotes ─────────────

    def quoted_round_trip(self, opp: Opportunity, amount_raw: int) -> Optional[int]:
        """Wie viel token_a kommt nach beiden Swaps zurück? (kleinste Einheiten)"""
        a, b = TOKENS[opp.pair.token_a], TOKENS[opp.pair.token_b]
        mid = self.registry.quote(opp.sell.pool, a, amount_raw)
        if not mid:
            return None
        return self.registry.quote(opp.buy.pool, b, mid)

    # ───────────── Hauptrechnung ─────────────

    def calculate(self, opp: Opportunity, volume_usd: Optional[float] = None) -> DetailedProfit:
        s = self.settings
        a = TOKENS[opp.pair.token_a]
        usd_a = self.registry.usd_price(a.symbol)

        volume_usd = volume_usd if volume_usd is not None else s.trade_size_usd
        amount_token = volume_usd / usd_a
        amount_raw = int(amount_token * 10**a.decimals)

        # 1) Modell
        gross = volume_usd * opp.spread_pct / 100
        swap_fees = volume_usd * sum(p.fee_pct or 0 for p in opp.pools) / 100
        flash_fee = volume_usd * self.flash_premium_bps / 10_000
        gas_units, gas_source = self.estimate_gas_units(opp, amount_raw)
        gas_gwei, l1_eth, gas_eth, gas_usd = self.gas_cost(gas_units)
        net = gross - flash_fee - gas_usd

        # 2) Quote
        quoted_net = None
        back_raw = self.quoted_round_trip(opp, amount_raw)
        if back_raw is not None:
            quoted_net = (back_raw - amount_raw) / 10**a.decimals * usd_a - flash_fee - gas_usd

        # Entscheidung
        if a.symbol not in AAVE_FLASH_LOANABLE:
            ok, reason = False, f"{a.symbol} ist bei Aave nicht per Flash Loan leihbar"
        elif gas_units > s.max_gas_per_trade:
            ok, reason = False, f"Gas {gas_units} > MAX_GAS_PER_TRADE {s.max_gas_per_trade}"
        elif net < s.min_profit_usd:
            ok, reason = False, f"Modell-Netto {net:+.2f}$ < MIN_PROFIT_USD {s.min_profit_usd}$"
        elif quoted_net is None:
            ok, reason = False, "keine Quote verfügbar (zur Sicherheit unprofitabel)"
        elif quoted_net < s.min_profit_usd:
            ok, reason = False, f"Quote-Netto {quoted_net:+.2f}$ < MIN_PROFIT_USD (Slippage frisst den Spread)"
        else:
            ok, reason = True, "beide Rechnungen über MIN_PROFIT_USD"

        return DetailedProfit(
            pair=opp.pair.name, route=opp.route, route_type=opp.route_type, num_hops=len(opp.pools),
            trade_size_usd=volume_usd, trade_size_token=amount_token, spread_pct=opp.spread_pct,
            min_pool_liquidity_usd=opp.min_liquidity_usd,
            gross_profit_usd=gross, swap_fees_usd=swap_fees, flash_loan_fee_usd=flash_fee,
            gas_units=gas_units, gas_estimate_source=gas_source, gas_price_gwei=gas_gwei,
            l1_fee_eth=l1_eth, gas_cost_eth=gas_eth, gas_cost_usd=gas_usd, net_profit_usd=net,
            quoted_net_profit_usd=quoted_net, is_profitable=ok, reason=reason,
        )
