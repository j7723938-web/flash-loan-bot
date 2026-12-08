"""Preis-Monitor: vergleicht alle liquiden Pools aller DEXes pro Token-Paar.

Neu gegenüber v1: Statt "Uniswap-Mittelkurs vs. Aerodrome-Mittelkurs" holen wir für JEDEN
Pool eine echte Quote in beide Richtungen – mit einer kleinen Testmenge (PROBE_SIZE_USD).
Daraus ergibt sich für jede Pool-Kombination (X, Y) der Round-Trip:

    token_a ──(Pool X)──▶ token_b ──(Pool Y)──▶ token_a
    spread_pct = (rate_ab[X] × rate_ba[Y] − 1) × 100

Dieser Spread ist bereits NACH den Swap-Gebühren beider Pools. Ist er bei Testgröße
nicht positiv, kann der Trade bei größerer Menge (mehr Slippage) erst recht nichts werden.
Alle Quotes eines Scans laufen gebündelt über Multicall (wenige RPC-Requests).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Tuple

from config import PAIRS, TOKENS, BotSettings, PairConfig, Token
from dex_adapters import PoolInfo
from dex_registry import DexRegistry, QuoteRequest

log = logging.getLogger(__name__)


@dataclass
class PoolRates:
    pool: PoolInfo
    liquidity_usd: float
    rate_ab: float  # token_b pro 1 token_a (inkl. Gebühr, Testgröße)
    rate_ba: float  # token_a pro 1 token_b


@dataclass
class Opportunity:
    """Direkte Arbitrage: token_a in sell_pool verkaufen, in buy_pool zurückkaufen."""

    pair: PairConfig
    sell: PoolRates  # Hin-Swap a → b
    buy: PoolRates  # Rück-Swap b → a
    spread_pct: float
    route_type: str = "direct"

    @property
    def pools(self) -> List[PoolInfo]:
        return [self.sell.pool, self.buy.pool]

    @property
    def min_liquidity_usd(self) -> float:
        return min(self.sell.liquidity_usd, self.buy.liquidity_usd)

    @property
    def route(self) -> str:
        return f"{self.sell.pool.name} → {self.buy.pool.name}"

    @property
    def description(self) -> str:
        return (f"{self.pair.name} {self.route} | Round-Trip {self.spread_pct:+.4f}% "
                f"| min. Liquidität {self.min_liquidity_usd:,.0f}$")


class PriceMonitor:
    def __init__(self, registry: DexRegistry, settings: BotSettings):
        self.registry = registry
        self.settings = settings
        self.best_spread_seen: Tuple[float, str] = (float("-inf"), "-")
        self.last_pool_count = 0

    def _probe_amount(self, tok: Token) -> int:
        """Testmenge ≈ PROBE_SIZE_USD (klein genug für vernachlässigbare Slippage)."""
        return max(1, int(self.settings.probe_size_usd / self.registry.usd_price(tok.symbol) * 10**tok.decimals))

    def pool_rates(self, pairs: List[PairConfig]) -> Dict[str, List[PoolRates]]:
        """Kurse aller liquiden Pools für mehrere Paare – in einem Multicall-Durchgang."""
        requests: List[QuoteRequest] = []
        meta: List[Tuple[str, PoolInfo, float, int, int]] = []

        # 1) Pools aller Paare sammeln und Liquidität in EINEM Multicall holen
        pair_pools: List[Tuple[PairConfig, List[PoolInfo]]] = []
        for pair in pairs:
            try:
                pair_pools.append((pair, self.registry.pools(TOKENS[pair.token_a], TOKENS[pair.token_b])))
            except Exception as exc:
                log.warning("%s übersprungen: %s", pair.name, exc)
        liq = self.registry.liquidity([p for _pair, pools in pair_pools for p in pools])

        # 2) Für jeden liquiden Pool eine Test-Quote in beide Richtungen vorbereiten
        for pair, pools in pair_pools:
            a, b = TOKENS[pair.token_a], TOKENS[pair.token_b]
            try:
                pa, pb = self._probe_amount(a), self._probe_amount(b)
            except Exception as exc:
                log.warning("%s übersprungen (kein USD-Preis): %s", pair.name, exc)
                continue
            for p in pools:
                if liq.get(p.address, 0) < self.settings.min_pool_liquidity_usd:
                    continue
                requests += [(p, a, pa), (p, b, pb)]
                meta.append((pair.name, p, liq[p.address], pa, pb))

        quotes = self.registry.quote_many(requests)
        result: Dict[str, List[PoolRates]] = {}
        for k, (pair_name, pool, liq, pa, pb) in enumerate(meta):
            out_b, out_a = quotes[2 * k], quotes[2 * k + 1]
            if not out_b or not out_a:
                continue
            a, b = TOKENS[pool.token_a], TOKENS[pool.token_b]
            rate_ab = (out_b / 10**b.decimals) / (pa / 10**a.decimals)
            rate_ba = (out_a / 10**a.decimals) / (pb / 10**b.decimals)
            result.setdefault(pair_name, []).append(PoolRates(pool, liq, rate_ab, rate_ba))
        self.last_pool_count = sum(len(v) for v in result.values())
        return result

    def get_prices(self, token_a: str, token_b: str) -> Dict[str, List[Tuple[str, float]]]:
        """Preise eines Paares auf allen DEXes: {dex: [(pool_label, token_b pro token_a), …]}."""
        rates = self.pool_rates([PairConfig(token_a, token_b)]).get(f"{token_a}/{token_b}", [])
        out: Dict[str, List[Tuple[str, float]]] = {}
        for r in rates:
            out.setdefault(r.pool.dex, []).append((r.pool.label, r.rate_ab))
        return out

    def find_opportunities(self) -> List[Opportunity]:
        """Alle direkten Routen mit Round-Trip-Spread > MIN_SPREAD_PCT, beste zuerst."""
        found: List[Opportunity] = []
        all_rates = self.pool_rates(PAIRS)
        pair_by_name = {p.name: p for p in PAIRS}
        for pair_name, rates in all_rates.items():
            pair = pair_by_name[pair_name]
            for x in rates:
                for y in rates:
                    if x.pool.address == y.pool.address:
                        continue  # Hin und zurück im selben Pool = immer Verlust
                    spread = (x.rate_ab * y.rate_ba - 1) * 100
                    opp = Opportunity(pair, x, y, spread)
                    if spread > self.best_spread_seen[0]:
                        self.best_spread_seen = (spread, opp.description)
                    if spread > self.settings.min_spread_pct:
                        found.append(opp)
        return sorted(found, key=lambda o: o.spread_pct, reverse=True)

    def usd_price(self, symbol: str) -> float:
        return self.registry.usd_price(symbol)
