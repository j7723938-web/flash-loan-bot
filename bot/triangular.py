"""Dreiecks-Arbitrage: A → B → C → A über drei verschiedene Pools (beliebige DEXes).

Beispiel: WETH →(Uniswap)→ USDC →(Curve)→ USDbC →(Aerodrome)→ WETH

Idee: Jeder Pool hat einen Wechselkurs. Multipliziert man die Kurse entlang eines Kreises
und kommt über 1 heraus, bekommt man mehr Start-Token zurück, als man hineingesteckt hat.

Vorgehen:
1. Aus den konfigurierten Paaren einen Graphen bauen (Token = Knoten, Paar = Kante).
2. Alle Dreiecke finden (drei Token, die paarweise verbunden sind) – beide Richtungen.
3. Pro Kante den besten Pool nehmen (höchster Kurs bei Testgröße, schon nach Gebühr).
4. Round-Trip = Produkt der drei Kurse. Bewertet wird mit den echten Testquotes, die der
   PriceMonitor sowieso für alle Pools holt – also ohne zusätzliche RPC-Aufrufe.
Die Bewertung bei voller Größe (mit Slippage) macht danach der ProfitCalculator per Quote.
"""
from __future__ import annotations

import itertools
import logging
from typing import Dict, List, Optional, Set, Tuple

from config import AAVE_FLASH_LOANABLE, PAIRS, PairConfig
from price_monitor import Hop, Opportunity, PoolRates

log = logging.getLogger(__name__)

# Bevorzugte Start-Tokens (Flash-Loan-Asset): tiefste Aave-Liquidität zuerst
START_PREFERENCE = ("WETH", "USDC", "USDbC", "cbETH")
TOP_POOLS_PER_EDGE = 3  # so viele beste Pools je Kante werden kombiniert


def find_triangles(pairs: List[PairConfig]) -> List[Tuple[str, str, str]]:
    """Alle Token-Dreiecke, deren drei Kanten als Paar konfiguriert sind.

    Returns:
        Gerichtete Kreise (start, x, y) für start → x → y → start, beide Umlaufrichtungen.
        start ist immer ein bei Aave leihbares Token (sonst kein Flash Loan möglich).
    """
    edges: Set[frozenset] = {frozenset((p.token_a, p.token_b)) for p in pairs}
    tokens = sorted({t for e in edges for t in e})
    cycles: List[Tuple[str, str, str]] = []
    for trio in itertools.combinations(tokens, 3):
        if not all(frozenset(pair) in edges for pair in itertools.combinations(trio, 2)):
            continue
        start = next((t for t in START_PREFERENCE if t in trio), None)
        if start is None:
            continue  # kein leihbares Token im Dreieck
        x, y = [t for t in trio if t != start]
        cycles += [(start, x, y), (start, y, x)]  # beide Umlaufrichtungen
    return cycles


def _directed_edges(rates: Dict[str, List[PoolRates]]) -> Dict[Tuple[str, str], List[Hop]]:
    """(token_in, token_out) → alle Pools mit Kurs in dieser Richtung."""
    edges: Dict[Tuple[str, str], List[Hop]] = {}
    for pool_rates in rates.values():
        for r in pool_rates:
            a, b = r.pool.token_a, r.pool.token_b
            edges.setdefault((a, b), []).append(Hop(r.pool, a, b, r.rate_ab, r.liquidity_usd))
            edges.setdefault((b, a), []).append(Hop(r.pool, b, a, r.rate_ba, r.liquidity_usd))
    return edges


class TriangularScanner:
    """Bewertet alle Dreiecke mit den Testkursen des letzten Scans."""

    def __init__(self, pairs: Optional[List[PairConfig]] = None, max_hops: int = 3):
        self.max_hops = max_hops
        self.cycles = find_triangles(pairs or PAIRS) if max_hops >= 3 else []
        unique = sorted({frozenset(c) for c in self.cycles}, key=sorted)
        log.info("Dreiecks-Arbitrage: %d Dreiecke (%d gerichtete Routen): %s", len(unique), len(self.cycles),
                 ", ".join("/".join(sorted(t)) for t in unique) or "-")

    def find_opportunities(self, rates: Dict[str, List[PoolRates]]) -> List[Opportunity]:
        """Pro gerichtetem Dreieck die beste Pool-Kombination (alle Routen, auch negative)."""
        edges = _directed_edges(rates)
        found: List[Opportunity] = []
        for start, x, y in self.cycles:
            legs = [(start, x), (x, y), (y, start)]
            if not all(edges.get(leg) for leg in legs):
                continue  # mindestens eine Kante ohne liquiden Pool
            # Beste Kombination aus den Top-Pools je Kante, aber mit DREI VERSCHIEDENEN Pools:
            # Ein Dreieck innerhalb eines einzigen Pools (z. B. Curve-4pool) ist in sich
            # konsistent bepreist und kann nie Gewinn bringen.
            tops = [sorted(edges[leg], key=lambda h: h.rate, reverse=True)[:TOP_POOLS_PER_EDGE] for leg in legs]
            best: Optional[Tuple[float, List[Hop]]] = None
            for combo in itertools.product(*tops):
                if len({h.pool.address for h in combo}) < 3:
                    continue
                product = combo[0].rate * combo[1].rate * combo[2].rate
                if best is None or product > best[0]:
                    best = (product, list(combo))
            if best is not None:
                found.append(Opportunity(hops=best[1], spread_pct=(best[0] - 1) * 100, route_type="triangular"))
        return sorted(found, key=lambda o: o.spread_pct, reverse=True)
