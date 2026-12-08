"""DEX-Adapter: einheitliche Schnittstelle zu allen unterstützten DEXes auf Base."""
from dex_adapters.aerodrome import AerodromeAdapter
from dex_adapters.base_adapter import DexAdapter, PoolInfo
from dex_adapters.baseswap import BaseSwapAdapter
from dex_adapters.curve import CurveAdapter
from dex_adapters.maverick import MaverickAdapter
from dex_adapters.pancakeswap import PancakeSwapAdapter
from dex_adapters.sushiswap import SushiSwapAdapter
from dex_adapters.uniswap_v3 import UniswapV3Adapter

# Name (wie in ACTIVE_DEXES) → Adapter-Klasse
ADAPTERS = {
    cls.name: cls
    for cls in (UniswapV3Adapter, AerodromeAdapter, PancakeSwapAdapter, SushiSwapAdapter,
                BaseSwapAdapter, CurveAdapter, MaverickAdapter)
}

__all__ = ["ADAPTERS", "DexAdapter", "PoolInfo"]
