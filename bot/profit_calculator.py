"""Profitabilitätsrechnung für eine Arbitrage-Route (direkt oder dreieckig).

Ablauf:
1) Trade-Größe: trade_sizer.optimal_trade_size() aus Spread und Liquidität des kleinsten
   Pools, plus Varianten (¼×, ½×, 1×, 2×) – die Formel ist nur eine Näherung.
2) Quote (maßgeblich): Jede Größe wird Hop für Hop von den echten Pools simuliert
   (eth_call über die DEX-Adapter). Alle Größen eines Hops laufen in EINEM Multicall.
   Darin stecken Swap-Gebühren UND Preiseinfluss (Slippage) des eigenen Trades.
3) Netto = Quote-Ergebnis − Flash-Loan-Gebühr − Gas (L2 + L1-Datengebühr, in USD)
   Flash-Quelle: Balancer (0 %), wenn der Vault genug vom Start-Token hat, sonst Aave (0,05 %).
4) Profitabel, wenn Netto ≥ dynamischer Mindestprofit = max(MIN_PROFIT_USD, MIN_PROFIT_PCT × Volumen).

Das "Modell" (Spread × Volumen, ohne Slippage) wird nur zum Vergleich mitgeloggt –
es zeigt, wie stark Spot-Preis-Schätzungen danebenliegen.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import asdict, dataclass
from typing import Callable, Dict, List, Optional, Tuple

from eth_account import Account
from web3 import Web3

import abis
import route_encoder as enc
from config import AAVE_FLASH_LOANABLE, BALANCER_VAULT, GAS_PRICE_ORACLE, TOKENS, BotSettings, private_key
from dex_registry import DexRegistry
from price_monitor import Opportunity
from trade_sizer import SizingLimits, candidate_sizes, optimal_trade_size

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
    flash_source: str  # "aave" / "balancer"
    executable: bool  # kann der Contract die Route ausführen? (Maverick: nein)
    gas_units: int
    gas_estimate_source: str  # "eth_estimateGas" oder "modell"
    gas_price_gwei: float
    l1_fee_eth: float
    gas_cost_eth: float  # L2-Ausführung + L1-Datengebühr
    gas_cost_usd: float
    net_profit_usd: float
    # Quote-Rechnung (None, wenn eine Quote fehlschlug)
    quoted_net_profit_usd: Optional[float]
    min_profit_required_usd: float
    sizes_tested: str  # z. B. "250/500/1000/2000$"
    dexes: Tuple[str, ...]
    route_hash: str
    is_profitable: bool
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        quoted = f"{self.quoted_net_profit_usd:+.2f}$" if self.quoted_net_profit_usd is not None else "n/a"
        return (
            f"{self.pair} [{self.route_type}, {' → '.join(self.dexes)}] | Spread {self.spread_pct:+.4f}% | "
            f"Größe {self.trade_size_usd:,.0f}$ (getestet {self.sizes_tested}) | "
            f"Netto(Quote) {quoted} vs. Modell {self.net_profit_usd:+.2f}$ | "
            f"FlashFee {self.flash_loan_fee_usd:.2f}$ ({self.flash_source}), Gas {self.gas_cost_usd:.4f}$ "
            f"({self.gas_units / 1000:.0f}k) | "
            f"min. Pool {self.min_pool_liquidity_usd:,.0f}$"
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

        # Balancer: Gebühr (1e18 = 100 %) einmal lesen; nur auf Mainnet vorhanden
        self.balancer_fee_bps: Optional[float] = None
        if settings.network == "mainnet" and settings.flash_source != "aave":
            try:
                vault = w3.eth.contract(address=Web3.to_checksum_address(BALANCER_VAULT), abi=abis.BALANCER_VAULT)
                collector = w3.eth.contract(address=vault.functions.getProtocolFeesCollector().call(),
                                            abi=abis.BALANCER_FEES_COLLECTOR)
                self.balancer_fee_bps = collector.functions.getFlashLoanFeePercentage().call() / 1e14
            except Exception as exc:
                log.warning("Balancer-Gebühr nicht lesbar (%s) – nur Aave", exc)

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

    def choose_flash_source(self, symbol: str, amount_raw: int) -> Tuple[int, float]:
        """→ (Quelle für den Contract, Gebühr in Basispunkten).

        Balancer (0 %) nur, wenn erlaubt und der Vault den Betrag vorrätig hat.
        """
        mode = self.settings.flash_source
        if self.balancer_fee_bps is not None and mode in ("auto", "balancer"):
            token = TOKENS[symbol]
            available = int(self._cached(f"bal:{symbol}", lambda: self.w3.eth.contract(
                address=token.address, abi=abis.ERC20).functions.balanceOf(BALANCER_VAULT).call()))
            if amount_raw <= available and (mode == "balancer" or self.balancer_fee_bps < self.flash_premium_bps):
                return enc.FLASH_BALANCER, self.balancer_fee_bps
        return enc.FLASH_AAVE, float(self.flash_premium_bps)

    def estimate_gas_units(self, opp: Opportunity, amount_raw: int, source: int) -> Tuple[int, str]:
        """eth_estimateGas auf executeArbitrage, wenn der Contract deployt ist; sonst Gas-Modell.

        Achtung: estimateGas simuliert die Transaktion. Ist der Trade unprofitabel,
        revertet die Simulation (InsufficientProfit) → dann ebenfalls Modellwert.
        """
        model = enc.estimate_route_gas(opp, source)
        if self.arb is None:
            return model, "modell"
        params = enc.encode_route(opp, 0, int(time.time()) + 60)
        if params is None:
            return model, "modell"
        try:
            units = self.arb.functions.executeArbitrage(
                source, TOKENS[opp.start].address, amount_raw, params).estimate_gas({"from": self.sender})
            return int(units * 1.2), "eth_estimateGas"  # +20 % Sicherheitspuffer
        except Exception as exc:
            log.debug("estimate_gas revertet (%s) → Modellwert", exc)
            return model, "modell"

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

    def quoted_round_trip(self, opp: Opportunity, amounts: List[int]) -> List[Optional[int]]:
        """Simuliert die Route Hop für Hop für mehrere Startmengen gleichzeitig.

        Returns:
            Pro Startmenge die Endmenge des Start-Tokens (None, wenn ein Hop fehlschlug).
        """
        current: List[Optional[int]] = list(amounts)
        for hop in opp.hops:
            tok_in = TOKENS[hop.token_in]
            idx = [k for k, amt in enumerate(current) if amt]
            outs = self.registry.quote_many([(hop.pool, tok_in, current[k]) for k in idx])
            nxt: List[Optional[int]] = [None] * len(current)
            for k, out in zip(idx, outs):
                nxt[k] = out
            current = nxt
        return current

    # ───────────── Hauptrechnung ─────────────

    def min_profit_for(self, volume_usd: float) -> float:
        """Dynamischer Mindestprofit: max(MIN_PROFIT_USD, MIN_PROFIT_PCT % des Volumens)."""
        return max(self.settings.min_profit_usd, volume_usd * self.settings.min_profit_pct / 100)

    def calculate(self, opp: Opportunity) -> DetailedProfit:
        s = self.settings
        start = TOKENS[opp.start]
        usd_start = self.registry.usd_price(start.symbol)

        # 1) Größen bestimmen
        limits = SizingLimits(min_trade_usd=s.min_trade_usd, max_trade_usd=s.max_trade_usd,
                              max_pool_impact_pct=s.max_pool_impact_pct)
        base = optimal_trade_size(opp.min_liquidity_usd, opp.spread_pct, limits)
        sizes = candidate_sizes(base, opp.min_liquidity_usd, limits) or [s.min_trade_usd]
        amounts = [int(v / usd_start * 10**start.decimals) for v in sizes]

        # 2) Flash-Quelle (für die größte Größe) und Gas – gleich für alle Größen
        source, flash_bps = self.choose_flash_source(start.symbol, amounts[-1])
        gas_units, gas_source = self.estimate_gas_units(opp, amounts[-1], source)
        gas_gwei, l1_eth, gas_eth, gas_usd = self.gas_cost(gas_units)

        # 3) Alle Größen per Quote durchspielen, beste nehmen
        backs = self.quoted_round_trip(opp, amounts)
        best_k, best_net = len(sizes) - 1, None
        for k, (vol, amt, back) in enumerate(zip(sizes, amounts, backs)):
            if back is None:
                continue
            net_k = (back - amt) / 10**start.decimals * usd_start \
                - vol * flash_bps / 10_000 - gas_usd
            if best_net is None or net_k > best_net:
                best_k, best_net = k, net_k

        volume_usd = sizes[best_k]
        flash_fee = volume_usd * flash_bps / 10_000
        gross_model = volume_usd * opp.spread_pct / 100
        net_model = gross_model - flash_fee - gas_usd
        swap_fees = volume_usd * sum(p.fee_pct or 0 for p in opp.pools) / 100
        required = self.min_profit_for(volume_usd)

        # 4) Entscheidung – nur auf Basis echter Quotes
        executable = enc.is_executable(opp)
        if source == enc.FLASH_AAVE and start.symbol not in AAVE_FLASH_LOANABLE:
            ok, reason = False, f"{start.symbol} ist weder bei Aave noch (genug) bei Balancer leihbar"
        elif not executable:
            ok, reason = False, "Route enthält einen DEX, den der Contract nicht handeln kann (Maverick)"
        elif gas_units > s.max_gas_per_trade:
            ok, reason = False, f"Gas {gas_units} > MAX_GAS_PER_TRADE {s.max_gas_per_trade}"
        elif best_net is None:
            ok, reason = False, "keine Quote verfügbar (zur Sicherheit unprofitabel)"
        elif best_net < required:
            ok, reason = False, f"Quote-Netto {best_net:+.2f}$ < Mindestprofit {required:.2f}$"
        else:
            ok, reason = True, f"Quote-Netto {best_net:+.2f}$ ≥ Mindestprofit {required:.2f}$"

        return DetailedProfit(
            pair=opp.pair_name, route=opp.route, route_type=opp.route_type, num_hops=len(opp.hops),
            trade_size_usd=volume_usd, trade_size_token=volume_usd / usd_start, spread_pct=opp.spread_pct,
            min_pool_liquidity_usd=opp.min_liquidity_usd,
            gross_profit_usd=gross_model, swap_fees_usd=swap_fees, flash_loan_fee_usd=flash_fee,
            flash_source="balancer" if source == enc.FLASH_BALANCER else "aave", executable=executable,
            gas_units=gas_units, gas_estimate_source=gas_source, gas_price_gwei=gas_gwei,
            l1_fee_eth=l1_eth, gas_cost_eth=gas_eth, gas_cost_usd=gas_usd, net_profit_usd=net_model,
            quoted_net_profit_usd=best_net, min_profit_required_usd=required,
            sizes_tested="/".join(f"{v:,.0f}" for v in sizes) + "$",
            dexes=tuple(opp.dexes), route_hash=opp.route_hash, is_profitable=ok, reason=reason,
        )
