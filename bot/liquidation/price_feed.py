"""Preise und Profit-Rechnung für Liquidationen.

* Oracle-Preise (Aave) bestimmen, WANN eine Position liquidierbar ist und wie viel Collateral es gibt.
* DEX-Quotes (mit echter Größe, inkl. Gebühren und Slippage) bestimmen, OB es sich lohnt.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional, Sequence, Tuple

from web3 import Web3

import abis
import multicall
import route_encoder as enc
from config import BALANCER_VAULT, TOKENS, BotSettings, Token
from dex_registry import DexRegistry
from liquidation.models import TOKEN_BY_ADDRESS, Candidate, Plan
from price_monitor import Hop
from profit_calculator import ProfitCalculator

log = logging.getLogger(__name__)

HUBS = ("WETH", "USDC", "cbBTC")  # Zwischenstationen mit tiefer Liquidität
MAX_SWAP_HOPS = 3

# enum FlashSource in LiquidationExecutor.sol
FLASH_AAVE, FLASH_BALANCER, FLASH_MORPHO = 0, 1, 2
FLASH_NAMES = ("aave", "balancer", "morpho")

# Gas ohne Swaps, aus den Fork-Tests (Gesamt 440k–716k inkl. einem Uniswap-Swap), aufgerundet.
# Bei Aave kommt mehr dazu, wenn der Borrower viele Reserves nutzt.
LIQUIDATION_BASE_GAS = {"aave_v3": 650_000, "morpho_blue": 400_000}

Route = Tuple[int, List[Hop]]  # (Output, Hops)


class PriceFeed:
    def __init__(self, w3: Web3, aave_oracle: str, reserves: Sequence[str], registry: DexRegistry,
                 calc: ProfitCalculator, settings: BotSettings):
        self.w3, self.registry, self.calc, self.settings = w3, registry, calc, settings
        self.oracle = w3.eth.contract(address=aave_oracle, abi=abis.AAVE_ORACLE)
        self.reserves = [Web3.to_checksum_address(a) for a in reserves]
        self._price_calls = [multicall.make_call(w3, self.oracle, "getAssetPrice", [a], ["uint256"])
                             for a in self.reserves]
        self.prices: Dict[str, int] = {}  # Adresse (lower) → Preis mit 8 Dezimalstellen
        self.edges: Dict[Tuple[str, str], list] = {}  # (a, b) sortiert → liquide Pools

    # ───────────── Oracle ─────────────

    def set_prices(self, values: Sequence[Optional[int]]) -> Dict[str, int]:
        """Neuer Schnappschuss (immer ein neues Dict – ältere Schnappschüsse bleiben gültig)."""
        fresh = {a.lower(): v for a, v in zip(self.reserves, values) if v}
        if fresh and fresh != self.prices:
            self.prices = fresh
        for addr, v in self.prices.items():
            tok = TOKEN_BY_ADDRESS.get(addr)
            if tok:
                self.registry.set_usd_price(tok.symbol, v / 1e8)
        return self.prices

    def price_calls(self) -> List[multicall.Call]:
        return self._price_calls

    def refresh_prices(self) -> Dict[str, int]:
        return self.set_prices(multicall.execute(self.w3, self._price_calls))

    def oracle_price(self, token: Token) -> Optional[float]:
        """USD-Preis laut Aave-Oracle; None, wenn Aave das Token nicht führt."""
        raw = self.prices.get(token.address.lower())
        if raw:
            return raw / 1e8
        return 1.0 if token.is_stable else None

    # ───────────── Swaps ─────────────

    @staticmethod
    def _edge(a: str, b: str) -> Tuple[str, str]:
        return (a, b) if a < b else (b, a)

    def refresh_pools(self, symbols: Sequence[str]) -> int:
        """Pools aller Tokens gegen die Hubs suchen und nach Liquidität filtern (langsam, im Scanner)."""
        pairs = sorted({self._edge(s, h) for s in symbols for h in HUBS if s != h})
        self.registry.warm_up([(TOKENS[a], TOKENS[b]) for a, b in pairs])
        edges = {}
        for a, b in pairs:
            pools = [p for p in self.registry.liquid_pools(TOKENS[a], TOKENS[b]) if p.dex in enc.SUPPORTED_DEXES]
            if pools:
                edges[(a, b)] = pools
        if edges:
            self.edges = edges
        return sum(len(v) for v in edges.values())

    def best_swaps(self, token_in: Token, token_out: Token, amounts: Sequence[int]) -> List[Optional[Route]]:
        """Beste Route (bis 3 Hops über die Hubs) je Menge. Pro Hop-Tiefe nur ein Multicall.

        Dynamische Programmierung: pro Zwischentoken wird nur das bisher beste Ergebnis weiterverfolgt.
        """
        n = len(amounts)
        if token_in.symbol == token_out.symbol:
            return [(a, []) for a in amounts]
        best: List[Optional[Route]] = [None] * n
        frontier: List[Dict[str, Route]] = [{token_in.symbol: (a, [])} for a in amounts]
        edges = self.edges
        for depth in range(MAX_SWAP_HOPS):
            last = depth == MAX_SWAP_HOPS - 1
            reqs, meta = [], []
            for k in range(n):
                for sym, (amt, hops) in frontier[k].items():
                    seen = {token_in.symbol} | {h.token_out for h in hops}
                    for nxt in ({token_out.symbol} if last else {token_out.symbol, *HUBS}):
                        if nxt in seen or amt <= 0:
                            continue
                        for pool in edges.get(self._edge(sym, nxt), ()):
                            reqs.append((pool, TOKENS[sym], amt))
                            meta.append((k, sym, nxt, pool, amt, hops))
            if not reqs:
                break
            nxt_frontier: List[Dict[str, Route]] = [{} for _ in range(n)]
            for (k, sym, nxt, pool, amt, hops), out in zip(meta, self.registry.quote_many(reqs)):
                if not out:
                    continue
                route = (out, hops + [Hop(pool, sym, nxt, out / amt, 0.0)])
                if nxt == token_out.symbol:
                    if best[k] is None or out > best[k][0]:
                        best[k] = route
                elif nxt not in nxt_frontier[k] or out > nxt_frontier[k][nxt][0]:
                    nxt_frontier[k][nxt] = route
            frontier = nxt_frontier
        return best

    # ───────────── Flash Loan, Gas, Profit ─────────────

    def choose_flash(self, token: Token, amount: int) -> Optional[Tuple[int, int]]:
        """→ (Quelle, Gebühr) – erst die 0-%-Quellen Morpho und Balancer, dann Aave.

        FLASH_SOURCE aus der .env gilt auch hier ("auto" erlaubt alle).
        """
        mode = self.settings.flash_source

        def held(holder: str) -> int:
            return int(self.calc._cached(f"{holder}:{token.symbol}", lambda: self.w3.eth.contract(
                address=token.address, abi=abis.ERC20).functions.balanceOf(holder).call()))

        if mode in ("auto", "morpho") and held(self.settings.morpho_address) >= amount:
            return FLASH_MORPHO, 0
        if mode in ("auto", "balancer") and self.calc.balancer_fee_bps is not None \
                and held(BALANCER_VAULT) >= amount:
            return FLASH_BALANCER, int(amount * self.calc.balancer_fee_bps / 10_000)
        if mode in ("auto", "aave") and token.address.lower() in self.prices:
            return FLASH_AAVE, -(-amount * self.calc.flash_premium_bps // 10_000)
        return None

    def gas_units(self, protocol: str, hops: Sequence[Hop]) -> int:
        return LIQUIDATION_BASE_GAS[protocol] + sum(enc.HOP_GAS.get(enc._gas_key(h), 200_000) for h in hops)

    def best_plan(self, candidates: Sequence[Candidate]) -> Optional[Plan]:
        """Bewertet alle Kandidaten einer Position und gibt den mit dem höchsten Netto-Profit zurück."""
        self.calc.begin_scan()  # Gaspreis und Flash-Bestände frisch holen
        groups: Dict[Tuple[str, str], List[Candidate]] = {}
        for c in candidates:
            groups.setdefault((c.collateral.symbol, c.debt.symbol), []).append(c)
        best: Optional[Plan] = None
        for group in groups.values():
            routes = self.best_swaps(group[0].collateral, group[0].debt, [c.seize_raw for c in group])
            for c, route in zip(group, routes):
                if route is None:
                    continue
                flash = self.choose_flash(c.debt, c.flash_raw)
                if flash is None:
                    continue
                out, hops = route
                source, fee = flash
                gas = self.gas_units(c.protocol, hops)
                _, _, _, gas_usd = self.calc.gas_cost(gas)
                profit = (out - c.repay_raw - fee) / 10**c.debt.decimals * c.debt_price_usd - gas_usd
                if best is None or profit > best.profit_usd:
                    best = Plan(c, hops, out, source, fee, gas, gas_usd, profit)
        return best
