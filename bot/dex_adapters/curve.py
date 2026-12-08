"""Curve Finance auf Base – spezialisiert auf Pools gleichwertiger Tokens (Stablecoins, LSDs).

Wichtige Erkenntnis aus der On-Chain-Recherche (2026-12-08): Die Curve-MetaRegistry auf
Base listet fast nur leere Pools (< 2 $). Die beiden wirklich genutzten Pools stehen dort
NICHT drin – deshalb sind sie hier fest eingetragen (Coins und Bestände on-chain geprüft):

* 4pool  (USDC / USDbC / axlUSDC / crvUSD), ~140 000 $, Stableswap → get_dy(int128, …)
* WETH/cbETH, ~370 ETH, Cryptoswap → get_dy(uint256, …)

Curve-Pools tauschen über Coin-INDIZES statt Adressen: get_dy(i, j, dx) = Output für dx von Coin i nach j.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from web3 import Web3

import abis
from config import Token
from dex_adapters.base_adapter import DexAdapter, PoolInfo
from multicall import Call, execute_one

cs = Web3.to_checksum_address


@dataclass(frozen=True)
class CurvePoolDef:
    label: str
    address: str
    coins: Tuple[str, ...]  # Token-Symbole in Index-Reihenfolge (None-Symbol = nicht in TOKENS)
    index_type: str  # "int128" (Stableswap) oder "uint256" (Cryptoswap/NG)


KNOWN_POOLS: Tuple[CurvePoolDef, ...] = (
    CurvePoolDef("4pool", cs("0xf6C5F01C7F3148891ad0e19DF78743D31E390D1f"),
                 ("USDC", "USDbC", "axlUSDC", "crvUSD"), "int128"),
    CurvePoolDef("cbETH/WETH", cs("0x11C1fBd4b3De66bC0565779b35171a6CF3E71f59"),
                 ("WETH", "cbETH"), "uint256"),
)


class CurveAdapter(DexAdapter):
    name = "curve"
    ADDRESS_PROVIDER = cs("0x5ffe7FB82894076ECB99A30D6A32e969e6e35E98")  # gleiche Adresse auf allen Chains
    META_REGISTRY = cs("0x87DD13Dd25a1DBde0E1EdcF5B8Fa6cfff7eABCaD")  # = address_provider.get_address(7)
    FEE_DENOMINATOR = 10**10  # Curve-Gebühren sind in 1e-10 angegeben

    def __init__(self, w3: Web3):
        super().__init__(w3)
        self._fee_cache: Dict[str, Optional[float]] = {}

    def _fee_pct(self, pool: CurvePoolDef) -> Optional[float]:
        if pool.address not in self._fee_cache:
            c = self._contract(pool.address, abis.CURVE_POOL_INT128)
            fee = execute_one(self.w3, self._call(c, "fee", [], ["uint256"]))
            self._fee_cache[pool.address] = fee / self.FEE_DENOMINATOR * 100 if fee is not None else None
        return self._fee_cache[pool.address]

    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        pools = []
        for p in KNOWN_POOLS:
            if a.symbol in p.coins and b.symbol in p.coins:
                pools.append(PoolInfo(
                    self.name, p.address, a.symbol, b.symbol, p.label, fee_pct=self._fee_pct(p),
                    params=(("index_type", p.index_type),
                            ("idx_a", p.coins.index(a.symbol)), ("idx_b", p.coins.index(b.symbol))),
                ))
        return pools

    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        i, j = (pool.param("idx_a"), pool.param("idx_b")) if token_in.symbol == pool.token_a \
            else (pool.param("idx_b"), pool.param("idx_a"))
        abi = abis.CURVE_POOL_INT128 if pool.param("index_type") == "int128" else abis.CURVE_POOL_UINT256
        return self._call(self._contract(pool.address, abi), "get_dy", [i, j, amount_in], ["uint256"])
