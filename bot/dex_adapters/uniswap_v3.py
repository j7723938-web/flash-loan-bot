"""Uniswap V3 – und die gemeinsame Basis für alle V3-Forks (PancakeSwap, SushiSwap).

V3 = "Concentrated Liquidity": Liquidität liegt in Preisbereichen. Pro Token-Paar gibt
es einen Pool je Fee-Stufe. Quotes kommen vom QuoterV2, der den Swap simuliert.
"""
from __future__ import annotations

from typing import List, Tuple

from web3 import Web3

import abis
import multicall
from config import TOKENS, Token
from dex_adapters.base_adapter import ZERO_ADDRESS, DexAdapter, PoolInfo
from multicall import Call

cs = Web3.to_checksum_address


class UniswapV3StyleAdapter(DexAdapter):
    """Für jeden DEX mit Uniswap-V3-Factory (getPool(a,b,fee)) und QuoterV2."""

    FACTORY: str = ""
    QUOTER: str = ""
    ROUTER: str = ""
    FEE_TIERS: Tuple[int, ...] = ()  # in Hundertstel-Basispunkten: 500 = 0,05 %

    def __init__(self, w3: Web3):
        super().__init__(w3)
        self.factory = self._contract(self.FACTORY, abis.UNISWAP_V3_FACTORY)
        self.quoter = self._contract(self.QUOTER, abis.UNISWAP_V3_QUOTER_V2)

    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        calls = [self._call(self.factory, "getPool", [a.address, b.address, f], ["address"]) for f in self.FEE_TIERS]
        pools = []
        for fee, addr in zip(self.FEE_TIERS, multicall.execute(self.w3, calls)):
            if addr and addr != ZERO_ADDRESS:
                pools.append(PoolInfo(self.name, cs(addr), a.symbol, b.symbol, f"fee {fee}",
                                      fee_pct=fee / 10_000, params=(("fee", fee),)))
        return pools

    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        token_out = pool.token_b if token_in.symbol == pool.token_a else pool.token_a
        params = (token_in.address, TOKENS[token_out].address, amount_in, pool.param("fee"), 0)
        # quoteExactInputSingle → (amountOut, sqrtPriceX96After, ticksCrossed, gasEstimate); wir brauchen [0]
        return self._call(self.quoter, "quoteExactInputSingle", [params],
                          ["uint256", "uint160", "uint32", "uint256"], pick=0)


class UniswapV3Adapter(UniswapV3StyleAdapter):
    name = "uniswap_v3"
    FACTORY = cs("0x33128a8fC17869897dcE68Ed026d694621f6FDfD")
    QUOTER = cs("0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a")  # QuoterV2
    ROUTER = cs("0x2626664c2603336E57B271c5C0b26F421741e481")  # SwapRouter02
    UNIVERSAL_ROUTER = cs("0x6fF5693b99212Da76ad316178A184AB56D299b43")  # von der Uniswap-App genutzt
    FEE_TIERS = (100, 500, 3000, 10000)
