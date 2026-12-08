"""Gemeinsame Basis aller DEX-Adapter.

Ein Adapter übersetzt "Wie viel X bekomme ich für Y?" in die Sprache eines konkreten
DEX (Uniswap-Quoter, Curve get_dy, Maverick calculateSwap, …). Nach außen sehen alle
gleich aus – so kann der Rest des Bots DEXes beliebig kombinieren.

Mengen sind immer in kleinsten Einheiten (int, z. B. Wei bzw. 1e-6 USDC), Preise
in "ganzen" Tokens (float).
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from web3 import Web3

import abis
import multicall
from config import Token
from multicall import Call, make_call

log = logging.getLogger(__name__)

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


@dataclass(frozen=True)
class PoolInfo:
    """Ein konkreter Pool eines DEX für ein Token-Paar."""

    dex: str  # Adapter-Name, z. B. "uniswap_v3"
    address: str
    token_a: str  # Symbol
    token_b: str  # Symbol
    label: str  # menschenlesbar, z. B. "fee 500", "volatile", "ts 100"
    fee_pct: Optional[float] = None  # Swap-Gebühr in % (nur Info – Quotes enthalten sie)
    params: Tuple[Tuple[str, Any], ...] = field(default_factory=tuple)  # DEX-spezifisch (fee, stable, …)

    def param(self, key: str) -> Any:
        return dict(self.params)[key]

    @property
    def name(self) -> str:
        return f"{self.dex}:{self.label}"


class DexAdapter(ABC):
    """Abstrakte Basisklasse. Unterklassen implementieren find_pools() und quote_call()."""

    name: str = "base"

    def __init__(self, w3: Web3):
        self.w3 = w3
        self._erc20: Dict[str, Any] = {}

    # ───────────── Von Unterklassen zu implementieren ─────────────

    @abstractmethod
    def find_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        """Alle Pools dieses DEX für das Paar a/b (on-chain Abfrage; Ergebnis wird gecacht)."""

    @abstractmethod
    def quote_call(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Call:
        """Vorbereiteter Aufruf, der amount_out (int) liefert – inkl. Gebühren und Slippage."""

    # ───────────── Gemeinsame Logik ─────────────

    def _contract(self, address: str, abi: list) -> Any:
        return self.w3.eth.contract(address=Web3.to_checksum_address(address), abi=abi)

    def _call(self, contract: Any, fn: str, args: list, out_types: List[str], pick: Optional[int] = 0) -> Call:
        return make_call(self.w3, contract, fn, args, out_types, pick)

    def balance_call(self, token: Token, holder: str) -> Call:
        if token.address not in self._erc20:
            self._erc20[token.address] = self._contract(token.address, abis.ERC20)
        return self._call(self._erc20[token.address], "balanceOf", [holder], ["uint256"])

    def quote_pool(self, pool: PoolInfo, token_in: Token, amount_in: int) -> Optional[int]:
        """Echte Quote eines einzelnen Pools (eth_call = Simulation, kostet nichts)."""
        return multicall.execute_one(self.w3, self.quote_call(pool, token_in, amount_in))

    def get_quote(self, token_in: Token, token_out: Token, amount_in: int) -> int:
        """Bester tatsächlicher Output über alle Pools dieses DEX (nach Gebühren + Slippage).

        Returns:
            amount_out in kleinsten Einheiten von token_out (0, wenn kein Pool liefert).
        """
        pools = self.find_pools(token_in, token_out)
        if not pools:
            return 0
        outs = multicall.execute(self.w3, [self.quote_call(p, token_in, amount_in) for p in pools])
        return max((o for o in outs if o), default=0)

    def get_price(self, token_in: Token, token_out: Token, amount_in: int) -> Tuple[float, int]:
        """Preis aus einer kleinen Test-Quote und linear hochgerechneter Output.

        Returns:
            (price, estimated_output): price = token_out pro 1 token_in (inkl. Gebühr, ohne
            Slippage); estimated_output = amount_in × price in kleinsten Einheiten von token_out.
            Für den Vergleich mit get_quote(): Die Differenz ist genau die Slippage.
        """
        probe = int(token_in.quote_amount * 10**token_in.decimals)
        out = self.get_quote(token_in, token_out, probe)
        if out == 0:
            return 0.0, 0
        price = (out / 10**token_out.decimals) / (probe / 10**token_in.decimals)
        estimated = int(amount_in / 10**token_in.decimals * price * 10**token_out.decimals)
        return price, estimated

    def get_pool_liquidity(self, token_a: Token, token_b: Token,
                           usd_price: Callable[[str], Optional[float]]) -> float:
        """Liquidität des größten Pools in USD (Token-Bestände des Pools × USD-Preis)."""
        pools = self.find_pools(token_a, token_b)
        best = 0.0
        for pool in pools:
            calls = [self.balance_call(token_a, pool.address), self.balance_call(token_b, pool.address)]
            bal_a, bal_b = multicall.execute(self.w3, calls)
            best = max(best, liquidity_usd(token_a, token_b, bal_a, bal_b, usd_price))
        return best


def liquidity_usd(a: Token, b: Token, bal_a: Optional[int], bal_b: Optional[int],
                  usd_price: Callable[[str], Optional[float]]) -> float:
    """USD-Wert der beiden Token-Bestände eines Pools (fehlende Preise zählen als 0)."""
    total = 0.0
    for tok, bal in ((a, bal_a), (b, bal_b)):
        price = usd_price(tok.symbol)
        if bal and price:
            total += bal / 10**tok.decimals * price
    return total




