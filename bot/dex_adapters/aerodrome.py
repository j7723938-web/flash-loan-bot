"""Aerodrome – der größte DEX auf Base. Zwei völlig verschiedene Pool-Systeme:

* V2-Pools (klassisch): "volatile" (x·y=k) oder "stable" (x³y+xy³=k, für gleichwertige
  Tokens). Quote direkt am Pool: getAmountOut(amountIn, tokenIn).
* Slipstream (Concentrated Liquidity, "Aerodrome V3"): wie Uniswap V3, aber Pools sind
  nach tickSpacing statt Fee sortiert. Quote über den Slipstream-QuoterV2.

Alle Adressen on-chain geprüft (router.defaultFactory(), quoter.factory(), …).
"""
from __future__ import annotations

from typing import List

from web3 import Web3

import abis
import multicall
from config import TOKENS, Token
from dex_adapters.base_adapter import ZERO_ADDRESS, DexAdapter, PoolInfo
from multicall import Call

cs = Web3.to_checksum_address


class AerodromeAdapter(DexAdapter):
    name = "aerodrome"

    # V2
    ROUTER = cs("0xcF77a3Ba9A5CA399B7c97c74d54e5b1Beb874E43")
    FACTORY = cs("0x420DD381b31aEf6683db6B902084cB0FFECe40Da")
    # Slipstream (CL)
    CL_FACTORY = cs("0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A")
    CL_QUOTER = cs("0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0")
    CL_ROUTER = cs("0xBE6D8f0d05cC4be24d5167a3eF062215bE6D18a5")
    TICK_SPACINGS = (1, 10, 50, 100, 200, 2000)  # = CLFactory.tickSpacings()

    def __init__(self, w3: Web3):
        super().__init__(w3)
        self.factory = self._contract(self.FACTORY, abis.AERODROME_FACTORY)
        self.cl_factory = self._contract(self.CL_FACTORY, abis.SLIPSTREAM_FACTORY)
        self.cl_quoter = self._contract(self.CL_QUOTER, abis.SLIPSTREAM_QUOTER)

    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        v2 = [self._call(self.factory, "getPool", [a.address, b.address, s], ["address"]) for s in (False, True)]
        cl = [self._call(self.cl_factory, "getPool", [a.address, b.address, ts], ["address"])
              for ts in self.TICK_SPACINGS]
        results = multicall.execute(self.w3, v2 + cl)
        pools: List[PoolInfo] = []

        v2_found = [(s, cs(addr)) for s, addr in zip((False, True), results[:2]) if addr and addr != ZERO_ADDRESS]
        if v2_found:  # Gebühren der V2-Pools (Basispunkte) in einem Rutsch holen
            fees = multicall.execute(self.w3, [self._call(self.factory, "getFee", [addr, s], ["uint256"])
                                               for s, addr in v2_found])
            for (stable, addr), fee_bps in zip(v2_found, fees):
                pools.append(PoolInfo(self.name, cs(addr), a.symbol, b.symbol,
                                      "stable" if stable else "volatile",
                                      fee_pct=(fee_bps / 100) if fee_bps is not None else None,
                                      params=(("kind", "v2"), ("stable", stable))))

        for ts, addr in zip(self.TICK_SPACINGS, results[2:]):
            if addr and addr != ZERO_ADDRESS:
                pools.append(PoolInfo(self.name, cs(addr), a.symbol, b.symbol, f"CL ts {ts}",
                                      params=(("kind", "cl"), ("tick_spacing", ts))))
        return pools

    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        if pool.param("kind") == "v2":
            c = self._contract(pool.address, abis.AERODROME_POOL)
            return self._call(c, "getAmountOut", [amount_in, token_in.address], ["uint256"])
        token_out = TOKENS[pool.token_b if token_in.symbol == pool.token_a else pool.token_a]
        params = (token_in.address, token_out.address, amount_in, pool.param("tick_spacing"), 0)
        return self._call(self.cl_quoter, "quoteExactInputSingle", [params],
                          ["uint256", "uint160", "uint32", "uint256"], pick=0)
