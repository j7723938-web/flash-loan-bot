"""SushiSwap V3 auf Base – Uniswap-V3-Fork mit denselben Fee-Stufen.

Adressen on-chain geprüft: router.factory() und quoter.factory() == FACTORY.
"""
from __future__ import annotations

from web3 import Web3

from dex_adapters.uniswap_v3 import UniswapV3StyleAdapter

cs = Web3.to_checksum_address


class SushiSwapAdapter(UniswapV3StyleAdapter):
    name = "sushiswap"
    FACTORY = cs("0xc35DADB65012eC5796536bD9864eD8773aBc74C4")
    QUOTER = cs("0xb1E835Dc2785b52265711e17fCCb0fd018226a6e")  # QuoterV2
    ROUTER = cs("0xFB7eF66a7e61224DD6FcD0D7d9C3be5C8B049b9f")  # SwapRouter
    FEE_TIERS = (100, 500, 3000, 10000)
