"""Maverick Protocol V2 – Concentrated Liquidity mit "beweglichen" Liquiditäts-Bins.

Pro Paar kann es viele Pools geben (verschiedene Gebühren/Tick-Breiten); wir nehmen die
MAX_POOLS größten (gemessen am Bestand von token_a). Jeder Pool hat tokenA/tokenB in
fester Reihenfolge; der Quoter braucht die Richtung als bool tokenAIn.
Adressen on-chain geprüft (router.factory() == FACTORY, Quote für WETH→USDC getestet).
"""
from __future__ import annotations

from typing import List

from web3 import Web3

import abis
import multicall
from config import Token
from dex_adapters.base_adapter import DexAdapter, PoolInfo
from multicall import Call

cs = Web3.to_checksum_address

INT32_MAX = 2**31 - 1
INT32_MIN = -(2**31)


class MaverickAdapter(DexAdapter):
    name = "maverick"
    FACTORY = cs("0x0A7e848Aca42d879EF06507Fca0E7b33A0a63c1e")
    QUOTER = cs("0xb40AfdB85a07f37aE217E7D6462e609900dD8D7A")
    ROUTER = cs("0x5eDEd0d7E76C563FF081Ca01D9d12D6B404Df527")
    MAX_POOLS = 3

    def __init__(self, w3: Web3):
        super().__init__(w3)
        self.factory = self._contract(self.FACTORY, abis.MAVERICK_FACTORY)
        self.quoter = self._contract(self.QUOTER, abis.MAVERICK_QUOTER)

    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        found = multicall.execute_one(
            self.w3, self._call(self.factory, "lookup", [a.address, b.address, 0, 50], ["address[]"]))
        if not found:
            return []
        addrs = [cs(x) for x in found]
        calls = []
        for addr in addrs:
            pool = self._contract(addr, abis.MAVERICK_POOL)
            calls += [self._call(pool, "tokenA", [], ["address"]), self.balance_call(a, addr)]
        res = multicall.execute(self.w3, calls)
        rows = [(addr, res[2 * k], res[2 * k + 1] or 0) for k, addr in enumerate(addrs) if res[2 * k]]
        rows.sort(key=lambda r: r[2], reverse=True)  # größte zuerst
        return [
            PoolInfo(self.name, addr, a.symbol, b.symbol, f"pool {addr[:8]}",
                     params=(("a_is_tokenA", cs(token_a) == a.address),))
            for addr, token_a, _bal in rows[: self.MAX_POOLS]
        ]

    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        in_is_a = token_in.symbol == pool.token_a
        token_a_in = in_is_a == pool.param("a_is_tokenA")  # Richtung im Maverick-Sinn
        # Tick-Limit: tokenA rein → Preis steigt → obere Grenze; sonst untere Grenze
        tick_limit = INT32_MAX if token_a_in else INT32_MIN
        # calculateSwap → (amountIn, amountOut, gasEstimate); amount ist uint128
        return self._call(self.quoter, "calculateSwap",
                          [pool.address, min(amount_in, 2**128 - 1), token_a_in, False, tick_limit],
                          ["uint256", "uint256", "uint256"], pick=1)
