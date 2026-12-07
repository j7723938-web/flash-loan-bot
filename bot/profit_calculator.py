"""Profitabilitätsrechnung für eine Arbitrage-Gelegenheit.

Zwei Rechnungen, weil die einfache allein zu optimistisch ist:

1) Modell  (wie vorgegeben):
       Brutto  = Spread × Volumen
       Netto   = Brutto − Flash-Loan-Gebühr − Swap-Gebühren − Gas
   Annahme: Der Preis bleibt beim Handeln gleich. Stimmt nur für sehr kleine Trades.

2) Quote  (realistisch):
   Wir fragen die DEXes, was sie für genau dieses Volumen WIRKLICH herausgeben würden
   (Uniswap QuoterV2 und Aerodrome getAmountOut, beide per eth_call = Simulation).
   Darin steckt der Preiseinfluss (Slippage) des eigenen Trades, plus die Swap-Gebühren.

Ein Trade gilt nur dann als profitabel, wenn BEIDE Rechnungen ≥ MIN_PROFIT_USD ergeben.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, asdict
from typing import Optional

from eth_account import Account
from web3 import Web3

import abis
from config import GAS_PRICE_ORACLE, TOKENS, BotSettings, private_key
from price_monitor import Opportunity, PriceMonitor

log = logging.getLogger(__name__)


@dataclass
class DetailedProfit:
    pair: str
    route: str
    trade_size_usd: float
    trade_size_token: float  # Menge token_a (Flash-Loan-Betrag)
    spread_pct: float
    # Modell-Rechnung
    gross_profit_usd: float
    flash_loan_fee_usd: float
    swap_fees_usd: float
    gas_units: int
    gas_estimate_source: str  # "eth_estimateGas" oder "default"
    gas_price_gwei: float
    l1_fee_eth: float
    gas_cost_eth: float  # L2-Ausführung + L1-Datengebühr
    gas_cost_usd: float
    net_profit_usd: float
    # Quote-Rechnung (None, wenn Quotes fehlschlugen)
    quoted_net_profit_usd: Optional[float]
    is_profitable: bool
    reason: str  # warum (nicht) profitabel

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        quoted = f"{self.quoted_net_profit_usd:+.2f}$" if self.quoted_net_profit_usd is not None else "n/a"
        return (
            f"{self.pair} {self.route} | Volumen {self.trade_size_usd:,.0f}$ | "
            f"Brutto {self.gross_profit_usd:+.2f}$ − FlashFee {self.flash_loan_fee_usd:.2f}$ "
            f"− SwapFees {self.swap_fees_usd:.2f}$ − Gas {self.gas_cost_usd:.4f}$ "
            f"= Netto(Modell) {self.net_profit_usd:+.2f}$ | Netto(Quote) {quoted}"
        )


class ProfitCalculator:
    def __init__(self, w3: Web3, monitor: PriceMonitor, settings: BotSettings):
        self.w3 = w3
        self.monitor = monitor
        self.settings = settings
        net = settings.net

        # Aave-Gebühr einmal on-chain lesen (Basispunkte; Base aktuell 5 = 0,05 %)
        aave = w3.eth.contract(address=net.aave_pool, abi=abis.AAVE_POOL)
        self.flash_premium_bps = aave.functions.FLASHLOAN_PREMIUM_TOTAL().call()

        self.quoter = (
            w3.eth.contract(address=net.uniswap_v3_quoter, abi=abis.UNISWAP_V3_QUOTER_V2)
            if net.uniswap_v3_quoter else None
        )
        self.gas_oracle = w3.eth.contract(address=GAS_PRICE_ORACLE, abi=abis.GAS_PRICE_ORACLE)

        # Für eth_estimateGas brauchen wir den deployten Contract UND die Owner-Adresse
        self.arb = None
        self.sender = None
        key = private_key()
        if settings.arb_contract and key:
            self.arb = w3.eth.contract(address=Web3.to_checksum_address(settings.arb_contract),
                                       abi=abis.FLASH_LOAN_ARBITRAGE)
            self.sender = Account.from_key(key).address  # nur die Adresse, der Key bleibt in config

        # Werte, die innerhalb eines Scans gleich bleiben → nur einmal abfragen
        self._scan_cache: dict = {}

    def begin_scan(self) -> None:
        """Zu Beginn jedes Scans aufrufen: verwirft zwischengespeicherte Preise/Gaskosten."""
        self._scan_cache.clear()

    def _cached(self, key: str, fn):
        if key not in self._scan_cache:
            self._scan_cache[key] = fn()
        return self._scan_cache[key]

    # ───────────── Gas ─────────────

    def estimate_gas_units(self, opp: Opportunity, amount_raw: int) -> tuple:
        """eth_estimateGas auf requestFlashLoan – falls Contract deployt ist.

        Achtung: estimateGas simuliert die Transaktion. Ist der Trade unprofitabel,
        revertet die Simulation (InsufficientProfit) → dann nehmen wir den Standardwert.
        """
        if self.arb is None:
            return self.settings.default_gas_units, "default"
        a, b = TOKENS[opp.pair.token_a], TOKENS[opp.pair.token_b]
        params = (b.address, opp.uniswap.uniswap_fee, opp.pair.aerodrome_stable, opp.uniswap_first,
                  0, 0, int(time.time()) + 60)
        try:
            units = self.arb.functions.requestFlashLoan(a.address, amount_raw, params).estimate_gas(
                {"from": self.sender}
            )
            return int(units * 1.2), "eth_estimateGas"  # +20 % Sicherheitspuffer
        except Exception as exc:
            log.debug("estimate_gas revertet (%s) → Standardwert", exc)
            return self.settings.default_gas_units, "default"

    def l1_fee_wei(self) -> int:
        """Base postet jede Transaktion komprimiert auf Ethereum (L1) → zusätzliche Gebühr.

        Der GasPriceOracle-Systemcontract berechnet sie. Wir übergeben 400 Zufallsbytes
        als Platzhalter für eine signierte Transaktion (zufällig = schlecht komprimierbar
        = konservative Schätzung).
        """
        try:
            return self.gas_oracle.functions.getL1Fee(os.urandom(400)).call()
        except Exception as exc:
            log.debug("getL1Fee fehlgeschlagen: %s", exc)
            return 0

    # ───────────── Quotes ─────────────

    def _uni_quote(self, token_in: str, token_out: str, fee: int, amount_in: int) -> int:
        params = (token_in, token_out, amount_in, fee, 0)
        return self.quoter.functions.quoteExactInputSingle(params).call()[0]

    def _aero_quote(self, pool: str, token_in: str, amount_in: int) -> int:
        c = self.w3.eth.contract(address=pool, abi=abis.AERODROME_POOL)
        return c.functions.getAmountOut(amount_in, token_in).call()

    def quoted_round_trip(self, opp: Opportunity, amount_raw: int) -> Optional[int]:
        """Wie viel token_a kommt nach beiden Swaps zurück? (kleinste Einheiten)"""
        if self.quoter is None:
            return None
        a, b = TOKENS[opp.pair.token_a], TOKENS[opp.pair.token_b]
        try:
            if opp.uniswap_first:
                mid = self._uni_quote(a.address, b.address, opp.uniswap.uniswap_fee, amount_raw)
                return self._aero_quote(opp.aerodrome.pool, b.address, mid)
            mid = self._aero_quote(opp.aerodrome.pool, a.address, amount_raw)
            return self._uni_quote(b.address, a.address, opp.uniswap.uniswap_fee, mid)
        except Exception as exc:
            log.debug("Quote fehlgeschlagen für %s: %s", opp.pair.name, exc)
            return None

    # ───────────── Hauptrechnung ─────────────

    def calculate(self, opp: Opportunity) -> DetailedProfit:
        s = self.settings
        a = TOKENS[opp.pair.token_a]
        usd_a = self._cached(f"usd:{a.symbol}", lambda: self.monitor.usd_price(a.symbol))
        eth_usd = self._cached("usd:WETH", lambda: self.monitor.usd_price("WETH"))

        volume_usd = s.trade_size_usd
        amount_token = volume_usd / usd_a
        amount_raw = int(amount_token * 10**a.decimals)

        # 1) Modell
        gross = volume_usd * opp.spread_pct / 100
        flash_fee = volume_usd * self.flash_premium_bps / 10_000
        swap_fees = volume_usd * (opp.uniswap.fee_pct + opp.aerodrome.fee_pct) / 100

        gas_units, gas_source = self.estimate_gas_units(opp, amount_raw)
        gas_price = self._cached("gas_price", lambda: self.w3.eth.gas_price)  # Wei pro Gas-Einheit (L2)
        l1_fee = self._cached("l1_fee", self.l1_fee_wei)
        gas_cost_eth = (gas_units * gas_price + l1_fee) / 1e18
        gas_usd = gas_cost_eth * eth_usd

        net = gross - flash_fee - swap_fees - gas_usd

        # 2) Quote (Gebühren der DEXes stecken schon im Ergebnis)
        quoted_net = None
        back_raw = self.quoted_round_trip(opp, amount_raw)
        if back_raw is not None:
            quoted_gross_usd = (back_raw - amount_raw) / 10**a.decimals * usd_a
            quoted_net = quoted_gross_usd - flash_fee - gas_usd

        # Entscheidung
        if gas_units > s.max_gas_per_trade:
            ok, reason = False, f"Gas {gas_units} > MAX_GAS_PER_TRADE {s.max_gas_per_trade}"
        elif net < s.min_profit_usd:
            ok, reason = False, f"Modell-Netto {net:+.2f}$ < MIN_PROFIT_USD {s.min_profit_usd}$"
        elif quoted_net is None:
            ok, reason = False, "keine Quote verfügbar (zur Sicherheit unprofitabel)"
        elif quoted_net < s.min_profit_usd:
            ok, reason = False, f"Quote-Netto {quoted_net:+.2f}$ < MIN_PROFIT_USD (Slippage frisst den Spread)"
        else:
            ok, reason = True, "beide Rechnungen über MIN_PROFIT_USD"

        route = "Uni→Aero" if opp.uniswap_first else "Aero→Uni"
        return DetailedProfit(
            pair=opp.pair.name,
            route=f"{route} [Uni {opp.uniswap.detail} | Aero {opp.aerodrome.detail}]",
            trade_size_usd=volume_usd,
            trade_size_token=amount_token,
            spread_pct=opp.spread_pct,
            gross_profit_usd=gross,
            flash_loan_fee_usd=flash_fee,
            swap_fees_usd=swap_fees,
            gas_units=gas_units,
            gas_estimate_source=gas_source,
            gas_price_gwei=gas_price / 1e9,
            l1_fee_eth=l1_fee / 1e18,
            gas_cost_eth=gas_cost_eth,
            gas_cost_usd=gas_usd,
            net_profit_usd=net,
            quoted_net_profit_usd=quoted_net,
            is_profitable=ok,
            reason=reason,
        )
