"""Morpho Blue: Positionen pro Market überwachen.

Unterschiede zu Aave:
* Jeder Market ist ein isoliertes Collateral/Loan-Paar mit eigenem Oracle und eigener LLTV.
* Es gibt keine fertige Health-Factor-Abfrage. Die Formel ist aber einfach, deshalb rechnet der Bot
  sie lokal: Pro Block reicht EIN Oracle-Preis je Market für beliebig viele Borrower.
* Kein Close Factor – die ganze Position darf auf einmal liquidiert werden, ohne Protokollgebühr.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from web3 import Web3

import abis
import multicall
from config import BotSettings, Token
from liquidation.models import (SIZE_FRACTIONS, TOKEN_BY_ADDRESS, Candidate, Position, classify, morpho_accrue,
                                morpho_assets_up, morpho_health, morpho_liquidation, now, pick_batch)
from liquidation.price_feed import PriceFeed
from multicall import Call, make_call

log = logging.getLogger(__name__)

ZERO = "0x0000000000000000000000000000000000000000"
HF_MARGIN = 1.0005


@dataclass
class Market:
    id: str
    params: tuple  # (loan, collateral, oracle, irm, lltv)
    loan: Token
    collateral: Token
    price: int = 0
    borrow_assets: int = 0  # inkl. Zinsen bis zum letzten Refresh
    borrow_shares: int = 0

    @property
    def lltv(self) -> int:
        return self.params[4]

    @property
    def name(self) -> str:
        return f"{self.collateral.symbol}/{self.loan.symbol} {self.lltv / 1e16:g}%"


class MorphoBlueMonitor:
    protocol = "morpho_blue"

    def __init__(self, w3: Web3, settings: BotSettings, feed: PriceFeed):
        self.w3, self.settings, self.feed = w3, settings, feed
        self.morpho = w3.eth.contract(address=settings.morpho_address, abi=abis.MORPHO_BLUE)
        self.markets: Dict[str, Market] = {}
        self.unsupported: Set[str] = set()  # Markets mit Tokens, die der Bot nicht handeln/bewerten kann
        self.positions: Dict[Tuple[str, str], Position] = {}  # (Market, Borrower) → Position

    # ───────────── Markets ─────────────

    def load_markets(self, ids: Iterable[str]) -> None:
        new = sorted({i for i in ids} - set(self.markets) - self.unsupported)
        calls = [make_call(self.w3, self.morpho, "idToMarketParams", [Web3.to_bytes(hexstr=i)],
                           abis.MARKET_PARAMS_TYPES, None) for i in new]
        fresh = []
        for i, params in zip(new, multicall.execute(self.w3, calls)):
            if params is None:
                continue  # beim nächsten Mal erneut versuchen
            params = tuple(Web3.to_checksum_address(a) for a in params[:4]) + (params[4],)
            loan, coll = TOKEN_BY_ADDRESS.get(params[0].lower()), TOKEN_BY_ADDRESS.get(params[1].lower())
            if not loan or not coll or params[2] == ZERO or self.feed.oracle_price(loan) is None:
                self.unsupported.add(i)
                continue
            fresh.append(Market(i, params, loan, coll))
        self.refresh_markets(fresh)
        for m in fresh:
            self.markets[m.id] = m

    def refresh_markets(self, markets: Sequence[Market]) -> None:
        """Summen (inkl. aufgelaufener Zinsen) und Oracle-Preis neu lesen."""
        if not markets:
            return
        ids = [Web3.to_bytes(hexstr=m.id) for m in markets]
        states = multicall.execute(self.w3, [make_call(self.w3, self.morpho, "market", [i],
                                                       abis.MORPHO_MARKET_TYPES, None) for i in ids])
        rate_calls: List[Call] = []
        with_rate = []
        for m, st in zip(markets, states):
            if st is not None and m.params[3] != ZERO:
                irm = self.w3.eth.contract(address=m.params[3], abi=abis.MORPHO_IRM)
                rate_calls.append(make_call(self.w3, irm, "borrowRateView", [m.params, tuple(st)], ["uint256"]))
                with_rate.append(m.id)
        rates = dict(zip(with_rate, multicall.execute(self.w3, rate_calls)))
        ts = int(time.time())
        for m, st in zip(markets, states):
            if st is None:
                continue
            m.borrow_assets = morpho_accrue(st[2], rates.get(m.id) or 0, max(0, ts - st[4]))
            m.borrow_shares = st[3]
        self.set_prices(markets, multicall.execute(self.w3, self.price_calls(markets)))

    def price_calls(self, markets: Sequence[Market]) -> List[Call]:
        return [make_call(self.w3, self.w3.eth.contract(address=m.params[2], abi=abis.MORPHO_ORACLE), "price", [],
                          ["uint256"]) for m in markets]

    @staticmethod
    def set_prices(markets: Sequence[Market], prices: Sequence[Optional[int]]) -> None:
        for m, p in zip(markets, prices):
            m.price = p or 0  # 0 = Oracle revertet → Market wird übersprungen

    # ───────────── Borrower-Liste ─────────────

    def add(self, keys: Iterable[Tuple[str, str]], changed: bool = True) -> None:
        """keys = (Market, Borrower). changed=True (neues Event): bekannte werden bald neu geprüft."""
        keys = list(keys)
        self.load_markets(m for m, _ in keys)
        for k in keys:
            if k[0] not in self.markets:
                continue
            pos = self.positions.get(k)
            if pos is None:
                pos = self.positions[k] = Position(self.protocol, k[1], k[0])
            pos.dirty = pos.dirty or changed

    def rolling_batch(self, size: int) -> List[Tuple[str, str]]:
        return [(p.market_id, p.borrower) for p in pick_batch(list(self.positions.values()), size)]

    def watch_list(self) -> List[Position]:
        return [p for p in list(self.positions.values()) if p.priority == "high"]

    def watched_markets(self) -> List[Market]:
        ids = {p.market_id for p in self.watch_list()}
        return [m for m in list(self.markets.values()) if m.id in ids]

    # ───────────── Health ─────────────

    def check(self, keys: Sequence[Tuple[str, str]]) -> List[Position]:
        """Positionen frisch von der Chain lesen (Shares + Collateral)."""
        calls = [make_call(self.w3, self.morpho, "position", [Web3.to_bytes(hexstr=m), b],
                           ["uint256", "uint128", "uint128"], None) for m, b in keys]
        out = []
        for k, res in zip(keys, multicall.execute(self.w3, calls, chunk_size=250)):
            pos = self.positions[k]
            pos.checked_at = now()
            if res is None:
                continue
            pos.dirty = False
            pos.borrow_shares, pos.collateral_raw = res[1], res[2]
            self._evaluate(pos)
            out.append(pos)
        return out

    def _evaluate(self, pos: Position) -> None:
        m = self.markets[pos.market_id]
        if m.price == 0:
            pos.hf, pos.priority = None, "normal"  # Oracle gerade kaputt → später erneut
            return
        loan_usd = self.feed.oracle_price(m.loan) or 0.0
        unit = 10**m.loan.decimals
        pos.hf = morpho_health(pos.borrow_shares, pos.collateral_raw, m.price, m.lltv, m.borrow_assets,
                               m.borrow_shares)
        pos.debt_usd = morpho_assets_up(pos.borrow_shares, m.borrow_assets, m.borrow_shares) / unit * loan_usd
        pos.collateral_usd = pos.collateral_raw * m.price / 1e36 / unit * loan_usd
        # Bad Debt ohne Collateral ist nicht liquidierbar
        pos.priority = "idle" if pos.collateral_raw == 0 else classify(
            pos.hf, pos.debt_usd, self.settings.health_watch_threshold, self.settings.min_borrower_debt_usd)

    def endangered(self) -> List[Tuple[str, str]]:
        """Watch-List mit den aktuellen Preisen lokal durchrechnen (kein RPC)."""
        out = []
        for p in self.watch_list():
            m = self.markets[p.market_id]
            if m.price == 0:
                continue
            if p.borrow_shares == 0:  # aus der DB geladen, Rohwerte fehlen noch
                out.append((0.0, (p.market_id, p.borrower)))
                continue
            hf = morpho_health(p.borrow_shares, p.collateral_raw, m.price, m.lltv, m.borrow_assets, m.borrow_shares)
            if hf is not None and hf < HF_MARGIN:
                out.append((hf, (p.market_id, p.borrower)))
        return [k for _, k in sorted(out)]

    def candidates(self, pos: Position) -> List[Candidate]:
        if pos.hf is None or pos.hf >= 1:
            return []
        m = self.markets[pos.market_id]
        out = []
        for size in SIZE_FRACTIONS:
            r = morpho_liquidation(pos.borrow_shares, pos.collateral_raw, m.price, m.lltv, m.borrow_assets,
                                   m.borrow_shares, size)
            if r is None:
                continue
            seized_param, shares_param, repay, received = r
            out.append(Candidate(self.protocol, pos.borrower, pos.hf, m.collateral, m.loan, repay,
                                 repay + repay // 2_000 + 1, received, self.feed.oracle_price(m.loan) or 0.0,
                                 m.id, m.params, seized_param, shares_param))
        return out
