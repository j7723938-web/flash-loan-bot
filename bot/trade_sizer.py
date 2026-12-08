"""Dynamische Trade-Größe statt festem TRADE_SIZE_USD.

Die Kernidee in einer Formel: Bei einem Pool mit Liquidität L (USD) kostet ein Trade der
Größe x ungefähr den Preiseinfluss  impact ≈ x / (L/2)  (L/2 ≈ Bestand einer Seite).
Gewinn bei Spread s (als Bruchteil):

    profit(x) ≈ x·s − x·impact = x·s − 2x²/L

Das Maximum liegt bei  x* = s·L/4  (Ableitung = 0). Größer handeln lohnt sich nicht:
Der zusätzliche Preiseinfluss frisst mehr, als der zusätzliche Spread bringt.

Zusätzlich gelten Sicherheitsgrenzen:
* höchstens MAX_POOL_IMPACT_PCT (Standard 2 %) der Pool-Liquidität
* Größenklassen: kleine Pools (< 50 000 $) max. 500 $, große (> 1 Mio. $) bis 20 000 $
* insgesamt zwischen MIN_TRADE_USD und MAX_TRADE_USD

Die Formel ist eine Näherung (exakt nur für x·y=k-Pools). Deshalb prüft der
ProfitCalculator die gewählte Größe – und Varianten davon – anschließend mit echten Quotes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class SizingLimits:
    min_trade_usd: float = 100.0
    max_trade_usd: float = 20_000.0
    max_pool_impact_pct: float = 2.0  # max. Anteil der Pool-Liquidität pro Trade
    small_pool_usd: float = 50_000.0
    large_pool_usd: float = 1_000_000.0
    small_pool_max_usd: float = 500.0
    large_pool_min_usd: float = 5_000.0


def size_cap(pool_liquidity: float, limits: SizingLimits = SizingLimits()) -> float:
    """Höchste erlaubte Trade-Größe für einen Pool (Impact-Grenze, Größenklasse, MAX_TRADE_USD)."""
    impact_cap = pool_liquidity * limits.max_pool_impact_pct / 100
    if pool_liquidity < limits.small_pool_usd:
        tier_cap = limits.small_pool_max_usd
    elif pool_liquidity > limits.large_pool_usd:
        tier_cap = limits.max_trade_usd
    else:
        # dazwischen linear von 500 $ (bei 50k) bis 5 000 $ (bei 1 Mio.)
        frac = (pool_liquidity - limits.small_pool_usd) / (limits.large_pool_usd - limits.small_pool_usd)
        tier_cap = limits.small_pool_max_usd + frac * (limits.large_pool_min_usd - limits.small_pool_max_usd)
    return min(impact_cap, tier_cap, limits.max_trade_usd)


def optimal_trade_size(pool_liquidity: float, spread_pct: float,
                       limits: SizingLimits = SizingLimits()) -> float:
    """Empfohlene Trade-Größe in USD.

    Args:
        pool_liquidity: Liquidität des KLEINSTEN Pools der Route in USD (der begrenzt).
        spread_pct: Round-Trip-Spread bei Testgröße in Prozent (nach Swap-Gebühren).

    Returns:
        Trade-Größe in USD; 0.0, wenn sich kein Trade lohnt (Spread ≤ 0 oder Pool zu klein).
    """
    if spread_pct <= 0 or pool_liquidity <= 0:
        return 0.0

    theoretical = (spread_pct / 100) * pool_liquidity / 4  # x* = s·L/4
    cap = size_cap(pool_liquidity, limits)
    size = min(theoretical, cap)
    if size < limits.min_trade_usd:
        # Unter der Mindestgröße fressen Gas und Flash-Fee jeden Gewinn – nur handeln,
        # wenn die Mindestgröße noch innerhalb der Sicherheitsgrenzen liegt.
        return limits.min_trade_usd if limits.min_trade_usd <= cap else 0.0
    return size


def candidate_sizes(base_size: float, pool_liquidity: float,
                    limits: SizingLimits = SizingLimits()) -> List[float]:
    """Varianten um die Formel-Größe, die per Quote verglichen werden (die Formel ist nur Näherung).

    Alle Varianten bleiben innerhalb von [MIN_TRADE_USD, size_cap].
    """
    if base_size <= 0:
        return []
    cap = size_cap(pool_liquidity, limits)
    raw = [base_size * f for f in (0.25, 0.5, 1.0, 2.0)]
    return sorted({round(min(max(s, limits.min_trade_usd), cap), 2) for s in raw if limits.min_trade_usd <= cap})
