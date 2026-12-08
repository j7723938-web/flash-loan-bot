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

import hashlib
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
class Hop:
    """Ein einzelner Swap einer Route."""

    pool: PoolInfo
    token_in: str
    token_out: str
    rate: float  # token_out pro 1 token_in bei Testgröße (inkl. Gebühr)
    liquidity_usd: float


@dataclass
class Opportunity:
    """Eine Arbitrage-Route: Kette von Swaps, die beim Start-Token endet.

    direct:     A → B → A          (2 Hops, zwei verschiedene Pools desselben Paares)
    triangular: A → B → C → A      (3 Hops über drei Paare, beliebige DEXes)
    """

    hops: List[Hop]
    spread_pct: float  # Round-Trip bei Testgröße, nach Swap-Gebühren: (∏ rate − 1) × 100
    route_type: str = "direct"

    @property
    def start(self) -> str:
        return self.hops[0].token_in

    @property
    def pair_name(self) -> str:
        if self.route_type == "direct":
            return f"{self.hops[0].token_in}/{self.hops[0].token_out}"
        return "→".join([h.token_in for h in self.hops] + [self.start])

    @property
    def pools(self) -> List[PoolInfo]:
        return [h.pool for h in self.hops]

    @property
    def dexes(self) -> List[str]:
        return [h.pool.dex for h in self.hops]

    @property
    def min_liquidity_usd(self) -> float:
        return min(h.liquidity_usd for h in self.hops)

    @property
    def route(self) -> str:
        return " → ".join(f"{h.pool.name}[{h.token_in}→{h.token_out}]" for h in self.hops)

    @property
    def route_hash(self) -> str:
        """Stabile Kennung der Route (gleiche Pools + Richtung = gleicher Hash) für die Statistik."""
        key = "|".join(f"{h.pool.address}:{h.token_in}>{h.token_out}" for h in self.hops)
        return hashlib.sha1(key.encode()).hexdigest()[:16]

    @property
    def description(self) -> str:
        return (f"{self.pair_name} [{self.route_type}] {' → '.join(p.name for p in self.pools)} "
                f"| Round-Trip {self.spread_pct:+.4f}% | min. Liquidität {self.min_liquidity_usd:,.0f}$")


class PriceMonitor:
    def __init__(self, registry: DexRegistry, settings: BotSettings):
        self.registry = registry
        self.settings = settings
        self.best_spread_seen: Tuple[float, str] = (float("-inf"), "-")
        self.last_pool_count = 0
        self.last_rates: Dict[str, List[PoolRates]] = {}  # für die Dreiecks-Suche (keine Extra-Quotes)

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
        self.last_rates = self.pool_rates(PAIRS)
        for rates in self.last_rates.values():
            for x in rates:
                for y in rates:
                    if x.pool.address == y.pool.address:
                        continue  # Hin und zurück im selben Pool = immer Verlust
                    a, b = x.pool.token_a, x.pool.token_b
                    opp = Opportunity(
                        hops=[Hop(x.pool, a, b, x.rate_ab, x.liquidity_usd),
                              Hop(y.pool, b, a, y.rate_ba, y.liquidity_usd)],
                        spread_pct=(x.rate_ab * y.rate_ba - 1) * 100,
                    )
                    self.consider(opp, found)
        return sorted(found, key=lambda o: o.spread_pct, reverse=True)

    def consider(self, opp: Opportunity, found: List[Opportunity]) -> None:
        """Merkt sich die beste Route und sammelt alle über dem Schwellenwert."""
        if opp.spread_pct > self.best_spread_seen[0]:
            self.best_spread_seen = (opp.spread_pct, opp.description)
        if opp.spread_pct > self.settings.min_spread_pct:
            found.append(opp)

    def usd_price(self, symbol: str) -> float:
        return self.registry.usd_price(symbol)
