"""BaseSwap – Uniswap-V2-Fork (ein Pool pro Paar, x·y=k, 0,25 % Gebühr).

Quote über router.getAmountsOut(amountIn, [tokenIn, tokenOut]) – rechnet mit den
aktuellen Reserven inkl. Gebühr. Adressen on-chain geprüft (router.factory()).
"""
from __future__ import annotations

from typing import List

from web3 import Web3

import abis
from config import TOKENS, Token
from dex_adapters.base_adapter import ZERO_ADDRESS, DexAdapter, PoolInfo
from multicall import Call, execute_one

cs = Web3.to_checksum_address


class BaseSwapAdapter(DexAdapter):
    name = "baseswap"
    FACTORY = cs("0xFDa619b6d20975be80A10332cD39b9a4b0FAa8BB")
    ROUTER = cs("0x327Df1E6de05895d2ab08513aaDD9313Fe505d86")
    FEE_PCT = 0.25

    def __init__(self, w3: Web3):
        super().__init__(w3)
        self.factory = self._contract(self.FACTORY, abis.UNISWAP_V2_FACTORY)
        self.router = self._contract(self.ROUTER, abis.UNISWAP_V2_ROUTER)

    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        addr = execute_one(self.w3, self._call(self.factory, "getPair", [a.address, b.address], ["address"]))
        if not addr or addr == ZERO_ADDRESS:
            return []
        return [PoolInfo(self.name, cs(addr), a.symbol, b.symbol, "v2", fee_pct=self.FEE_PCT)]

    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        token_out = TOKENS[pool.token_b if token_in.symbol == pool.token_a else pool.token_a]
        # getAmountsOut liefert [amountIn, amountOut] → letzten Wert nehmen
        base = self._call(self.router, "getAmountsOut", [amount_in, [token_in.address, token_out.address]],
                          ["uint256[]"])
        return Call(base.target, base.data, lambda raw: self.w3.codec.decode(["uint256[]"], raw)[0][-1])
