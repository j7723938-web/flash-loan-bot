"""PancakeSwap V3 auf Base – technisch ein Uniswap-V3-Fork mit eigenen Fee-Stufen.

Adressen on-chain geprüft: router.factory() und quoter.factory() == FACTORY.
"""
from __future__ import annotations

from web3 import Web3

from dex_adapters.uniswap_v3 import UniswapV3StyleAdapter

cs = Web3.to_checksum_address


class PancakeSwapAdapter(UniswapV3StyleAdapter):
    name = "pancakeswap"
    FACTORY = cs("0x0BFbCF9fa4f9C56B0F40a671Ad40E0805A091865")
    QUOTER = cs("0xB048Bbc1Ee6b733FFfCFb9e9CeF7375518e25997")  # QuoterV2
    ROUTER = cs("0x1b81D678ffb9C0263b24A97847620C99d213eB14")  # V3 SwapRouter
    POOL_DEPLOYER = cs("0x41ff9AA7e16B8B1a8a8dc4f0eFacd93D02d071c9")  # = router.deployer()
    FEE_TIERS = (100, 500, 2500, 10000)  # Pancake nutzt 0,25 % statt 0,3 %
