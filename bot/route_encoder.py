"""Übersetzt eine Bot-Route (Opportunity) in die Parameter des FlashLoanArbitrage-v2-Contracts.

Der Contract bekommt pro Hop ein `Hop`-Struct:
    (dex, target, tokenIn, tokenOut, fee, tickSpacing, stable, factory, i, j, minAmountOut)
`dex` wählt die Swap-Schnittstelle (siehe DexType unten, gleiche Reihenfolge wie im enum in Solidity).

Nicht jeder DEX, den der Bot beobachtet, kann auch vom Contract gehandelt werden:
Maverick V2 hat eine eigene Router-Logik, die der Contract (noch) nicht kennt → Route = nicht ausführbar.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from config import TOKENS
from dex_adapters import ADAPTERS
from price_monitor import Hop, Opportunity

# Muss exakt zur Reihenfolge von `enum DexType` in FlashLoanArbitrage.sol passen!
UNISWAP_V3_ROUTER02 = 0  # Uniswap V3 (SwapRouter02, ohne deadline)
UNISWAP_V3_ROUTER = 1  # PancakeSwap V3 / SushiSwap V3 (mit deadline)
AERODROME_V2 = 2
AERODROME_CL = 3
UNISWAP_V2 = 4  # BaseSwap
CURVE_INT128 = 5
CURVE_UINT256 = 6
CURVE_UNDERLYING = 7

FLASH_AAVE = 0  # enum FlashSource
FLASH_BALANCER = 1

# Gas-Modell, grob abgeleitet aus den Fork-Tests (forge test --match-contract Fork, 2026-12-08):
#   Uniswap→Aerodrome V2: ~531k | Slipstream→BaseSwap: ~529k | Curve(cbETH)→Uniswap: ~663k
#   Pancake→Curve 4pool→Sushi: ~2,15M (der Curve-4pool-Swap ist sehr teuer)
# Auf Base kostet selbst 2 Mio. Gas meist nur Cent-Beträge – wichtiger ist, dass es nicht unterschätzt wird.
BASE_GAS = 200_000  # Flash Loan, Checks, Rückzahlung, Profit-Überweisung
BALANCER_DISCOUNT = 23_000  # Balancer-Flash-Loan ist etwas günstiger als Aave (gemessen)
HOP_GAS: Dict[str, int] = {
    "uniswap_v3": 165_000,
    "pancakeswap": 165_000,
    "sushiswap": 165_000,
    "aerodrome:v2": 165_000,
    "aerodrome:cl": 180_000,
    "baseswap": 150_000,
    "curve:uint256": 300_000,
    "curve:int128": 1_600_000,  # 4pool (gemessen); andere Stableswap-Pools sind meist billiger
    "maverick": 200_000,  # nur Schätzung – vom Contract nicht ausführbar
}

# Welche Adapter der Contract handeln kann
SUPPORTED_DEXES = ("uniswap_v3", "pancakeswap", "sushiswap", "aerodrome", "baseswap", "curve")


def _gas_key(hop: Hop) -> str:
    pool = hop.pool
    if pool.dex == "aerodrome":
        return f"aerodrome:{dict(pool.params).get('kind', 'v2')}"
    if pool.dex == "curve":
        return f"curve:{dict(pool.params).get('index_type', 'int128')}"
    return pool.dex


def estimate_route_gas(opp: Opportunity, flash_source: int = FLASH_AAVE) -> int:
    """Gas-Schätzung aus dem Modell (Basis + Summe der Hops)."""
    gas = BASE_GAS + sum(HOP_GAS.get(_gas_key(h), 200_000) for h in opp.hops)
    if flash_source == FLASH_BALANCER:
        gas -= BALANCER_DISCOUNT
    return gas


def is_executable(opp: Opportunity) -> bool:
    """Kann der Contract jeden Hop dieser Route ausführen?"""
    return all(h.pool.dex in SUPPORTED_DEXES for h in opp.hops) and 2 <= len(opp.hops) <= 4


def encode_hop(hop: Hop, min_amount_out: int = 0) -> Optional[tuple]:
    """Hop → Solidity-Struct als Tuple (None, wenn der DEX nicht unterstützt wird)."""
    pool = hop.pool
    params = dict(pool.params)
    adapter = ADAPTERS.get(pool.dex)
    tin, tout = TOKENS[hop.token_in].address, TOKENS[hop.token_out].address
    zero = "0x0000000000000000000000000000000000000000"
    fee, tick, stable, factory, i, j = 0, 0, False, zero, 0, 0

    if pool.dex == "uniswap_v3":
        dex, target, fee = UNISWAP_V3_ROUTER02, adapter.ROUTER, params["fee"]
    elif pool.dex in ("pancakeswap", "sushiswap"):
        dex, target, fee = UNISWAP_V3_ROUTER, adapter.ROUTER, params["fee"]
    elif pool.dex == "aerodrome" and params.get("kind") == "cl":
        dex, target, tick = AERODROME_CL, adapter.CL_ROUTER, params["tick_spacing"]
    elif pool.dex == "aerodrome":
        dex, target, stable, factory = AERODROME_V2, adapter.ROUTER, bool(params["stable"]), adapter.FACTORY
    elif pool.dex == "baseswap":
        dex, target = UNISWAP_V2, adapter.ROUTER
    elif pool.dex == "curve":
        dex = CURVE_UINT256 if params.get("index_type") == "uint256" else CURVE_INT128
        target = pool.address  # bei Curve ist der Pool selbst das Swap-Ziel
        # Indizes je nach Richtung: token_a ↔ idx_a, token_b ↔ idx_b
        if hop.token_in == pool.token_a:
            i, j = params["idx_a"], params["idx_b"]
        else:
            i, j = params["idx_b"], params["idx_a"]
    else:
        return None  # z. B. Maverick
    return (dex, target, tin, tout, int(fee), int(tick), stable, factory, int(i), int(j), int(min_amount_out))


def encode_route(opp: Opportunity, min_profit_raw: int, deadline: int) -> Optional[tuple]:
    """Opportunity → ArbParams-Tuple (hops[], minProfit, deadline) oder None, falls nicht ausführbar."""
    if not is_executable(opp):
        return None
    hops: List[tuple] = []
    for h in opp.hops:
        enc = encode_hop(h)
        if enc is None:
            return None
        hops.append(enc)
    return (hops, int(min_profit_raw), int(deadline))


def contract_targets() -> List[Tuple[str, str]]:
    """Alle Router-Adressen, die im Contract freigeschaltet sein müssen (Curve-Pools kommen pro Pool dazu)."""
    out = []
    for name in SUPPORTED_DEXES:
        adapter = ADAPTERS[name]
        for attr in ("ROUTER", "CL_ROUTER"):
            addr = getattr(adapter, attr, None)
            if addr:
                out.append((name, addr))
    return out
