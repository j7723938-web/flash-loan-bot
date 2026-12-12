"""Aave V3: Health Factors überwachen und mögliche Liquidationen berechnen.

Alle Parameter (Bonus, Protokollgebühr, E-Modes, Contract-Adressen) werden on-chain gelesen, denn
die Governance ändert sie. Wichtig für die Gewinnrechnung:
* Im E-Mode gilt ein viel kleinerer Bonus (z. B. 1 % statt 6 % bei wstETH/WETH).
* Aave behält 10 % des Bonus als Protokollgebühr.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from web3 import Web3

import abis
import multicall
from config import BotSettings, Token
from liquidation.models import (SIZE_FRACTIONS, TOKEN_BY_ADDRESS, Candidate, Position, aave_leaves_dust,
                                aave_max_debt_fraction, aave_seize, classify, now, pick_batch)
from multicall import Call, make_call

log = logging.getLogger(__name__)

NO_DEBT_HF = 2**255  # Aave meldet ohne Schulden type(uint256).max
HF_MARGIN = 1.002  # Sicherheitsabstand, ab dem on-chain nachgeprüft wird
CHECK_CHUNK = 60  # getUserAccountData kostet je nach Anzahl Reserves ~100k–400k Gas


@dataclass(frozen=True)
class Reserve:
    address: str
    token: Optional[Token]  # None = Bot kennt das Token nicht (nicht handelbar)
    index: int  # Position in getReservesList() = Bit in den E-Mode-Bitmaps
    decimals: int
    bonus_bps: int
    protocol_fee_bps: int


def resolve_addresses(w3: Web3, settings: BotSettings) -> Tuple[str, str, str]:
    """→ (Pool, DataProvider, Oracle) vom AddressesProvider. Abweichende .env-Werte werden gemeldet.

    Der DataProvider wird bei Aave-Upgrades ausgetauscht; fest eingetragene Adressen veralten.
    """
    prov = w3.eth.contract(address=settings.net.aave_addresses_provider, abi=abis.AAVE_ADDRESSES_PROVIDER)
    pool = prov.functions.getPool().call()
    live = {"AAVE_V3_DATA_PROVIDER": (settings.aave_data_provider, prov.functions.getPoolDataProvider().call()),
            "AAVE_V3_ORACLE": (settings.aave_oracle, prov.functions.getPriceOracle().call())}
    for name, (configured, actual) in live.items():
        if configured and configured != actual:
            log.warning("%s=%s ist veraltet – Aave nennt on-chain %s, nutze diese", name, configured, actual)
    return pool, live["AAVE_V3_DATA_PROVIDER"][1], live["AAVE_V3_ORACLE"][1]


class AaveV3Monitor:
    protocol = "aave_v3"

    def __init__(self, w3: Web3, settings: BotSettings, pool: str, data_provider: str):
        self.w3, self.settings = w3, settings
        self.pool = w3.eth.contract(address=pool, abi=abis.AAVE_POOL_LENDING)
        self.data = w3.eth.contract(address=data_provider, abi=abis.AAVE_DATA_PROVIDER)
        self.positions: Dict[str, Position] = {}  # Borrower → Position
        self.reserves: List[Reserve] = []
        self._emodes: Dict[int, Tuple[int, int]] = {}  # Kategorie → (Bonus, Collateral-Bitmap)
        self.load_reserves()

    def load_reserves(self) -> None:
        addrs = self.pool.functions.getReservesList().call()
        calls = []
        for a in addrs:
            calls += [make_call(self.w3, self.data, "getReserveConfigurationData", [a],
                                ["uint256"] * 5 + ["bool"] * 5, None),
                      make_call(self.w3, self.data, "getLiquidationProtocolFee", [a], ["uint256"])]
        res = multicall.execute(self.w3, calls)
        reserves = []
        for i, a in enumerate(addrs):
            cfg, fee = res[2 * i], res[2 * i + 1]
            if cfg is None:
                raise RuntimeError(f"Aave-Konfiguration für {a} nicht lesbar")
            reserves.append(Reserve(a, TOKEN_BY_ADDRESS.get(a.lower()), i, cfg[0], cfg[3], fee or 0))
        self.reserves = reserves
        self._emodes.clear()

    # ───────────── Borrower-Liste ─────────────

    def add(self, borrowers: Iterable[str], changed: bool = True) -> None:
        """Neue Borrower aufnehmen. changed=True (neues Event): bekannte werden bald neu geprüft."""
        for b in borrowers:
            pos = self.positions.get(b)
            if pos is None:
                pos = self.positions[b] = Position(self.protocol, b)
            pos.dirty = pos.dirty or changed

    def rolling_batch(self, size: int) -> List[str]:
        return [p.borrower for p in pick_batch(list(self.positions.values()), size)]

    def watch_list(self) -> List[Position]:
        return [p for p in list(self.positions.values()) if p.priority == "high"]

    # ───────────── Health Factor ─────────────

    def check(self, borrowers: Sequence[str], prices: Dict[str, int]) -> List[Position]:
        """getUserAccountData für alle `borrowers` (gebündelt). `prices` = Schnappschuss VOR dem Aufruf."""
        calls = [make_call(self.w3, self.pool, "getUserAccountData", [b], ["uint256"] * 6, None) for b in borrowers]
        out = []
        for b, res in zip(borrowers, multicall.execute(self.w3, calls, chunk_size=CHECK_CHUNK)):
            pos = self.positions.setdefault(b, Position(self.protocol, b))
            pos.checked_at = now()
            if res is None:
                continue
            pos.dirty = False
            pos.collateral_usd, pos.debt_usd = res[0] / 1e8, res[1] / 1e8
            pos.hf = None if res[5] > NO_DEBT_HF or res[1] == 0 else res[5] / 1e18
            pos.prices = prices
            pos.priority = classify(pos.hf, pos.debt_usd, self.settings.health_watch_threshold,
                                    self.settings.min_borrower_debt_usd)
            out.append(pos)
        return out

    def endangered(self, prices: Dict[str, int]) -> List[str]:
        """Welche Watch-List-Positionen KÖNNTEN durch die Preisbewegung seit ihrer Prüfung unter 1 liegen?

        Schlimmster Fall: Collateral fällt um m, Schuld steigt um m → HF · (1−m)/(1+m). Nur wer
        damit unter die Schwelle kommt, kostet einen RPC-Aufruf. (Zinsen sind über Minuten
        vernachlässigbar; die rollierende Prüfung fängt sie ab.)
        """
        factor: Dict[int, float] = {}
        out = []
        for p in self.watch_list():
            if p.hf is None or p.prices is None:
                out.append(p)  # nach Neustart: noch kein Schnappschuss
                continue
            if p.prices is prices and p.hf >= 1:
                continue  # zu genau diesen Preisen schon geprüft
            f = factor.get(id(p.prices))
            if f is None:
                moves = [abs(prices[a] / old - 1) if a in prices else 1.0 for a, old in p.prices.items()]
                m = min(0.99, max(moves, default=0.0))
                f = factor[id(p.prices)] = (1 - m) / (1 + m)
            if p.hf * f < HF_MARGIN:
                out.append(p)
        out.sort(key=lambda p: p.hf or 0)
        return [p.borrower for p in out]

    # ───────────── Mögliche Liquidationen ─────────────

    def _emode(self, category: int) -> Tuple[int, int]:
        if category not in self._emodes:
            cfg = self.pool.functions.getEModeCategoryCollateralConfig(category).call()
            bitmap = self.pool.functions.getEModeCategoryCollateralBitmap(category).call()
            self._emodes[category] = (cfg[2], bitmap)
        return self._emodes[category]

    def candidates(self, pos: Position, prices: Dict[str, int]) -> List[Candidate]:
        """Alle Kombinationen Collateral × Schuld × Größe, die Aave akzeptieren würde."""
        if pos.hf is None or pos.hf >= 1:
            return []
        calls: List[Call] = [make_call(self.w3, self.pool, "getUserEMode", [pos.borrower], ["uint256"])]
        calls += [make_call(self.w3, self.data, "getUserReserveData", [r.address, pos.borrower],
                            ["uint256"] * 7 + ["uint40", "bool"], None) for r in self.reserves]
        emode, *user = multicall.execute(self.w3, calls)
        emode_bonus, emode_bitmap = self._emode(emode) if emode else (0, 0)

        colls, debts = [], []
        for r, u in zip(self.reserves, user):
            price = prices.get(r.address.lower())
            if u is None or not price or r.token is None:
                continue
            if u[0] > 0 and u[8]:
                bonus = emode_bonus if emode_bonus and emode_bitmap >> r.index & 1 else r.bonus_bps
                if bonus > 10_000:
                    colls.append((r, u[0], price, bonus))
            if u[1] + u[2] > 0:
                debts.append((r, u[1] + u[2], price))

        out: List[Candidate] = []
        for cr, cbal, cprice, bonus in colls:
            for dr, dbal, dprice in debts:
                out += self._sizes(pos, cr, cbal, cprice, bonus, dr, dbal, dprice)
        return out

    def _sizes(self, pos: Position, cr: Reserve, cbal: int, cprice: int, bonus: int,
               dr: Reserve, dbal: int, dprice: int) -> List[Candidate]:
        debt_usd = dbal / 10**dr.decimals * dprice / 1e8
        coll_usd = cbal / 10**cr.decimals * cprice / 1e8
        frac = aave_max_debt_fraction(debt_usd, coll_usd, pos.debt_usd, pos.hf or 0)
        max_repay = dbal if frac >= 1 else int(dbal * frac)
        out, seen = [], set()
        for size in SIZE_FRACTIONS:
            # size == 1 exakt lassen: int(x * 1.0) verliert bei 18 Dezimalstellen ein paar Wei, und
            # dieser Mini-Rest lässt Aave mit MustNotLeaveDust revertieren
            want = max_repay if size >= 1 else int(max_repay * size)
            repay, seized, received = aave_seize(want, cbal, dprice, cprice, dr.decimals, cr.decimals, bonus,
                                                 cr.protocol_fee_bps)
            if repay <= 0 or received <= 0 or repay in seen:
                continue
            seen.add(repay)
            if aave_leaves_dust(debt_usd * (1 - repay / dbal), coll_usd * (1 - seized / cbal)):
                continue
            # Wird eine Seite komplett geschlossen, muss der Betrag auch die bis zur Ausführung
            # auflaufenden Zinsen decken – Aave nimmt nie mehr als nötig.
            full = repay >= dbal or seized >= cbal
            flash = repay + repay // 2_000 + 1 if full else repay
            out.append(Candidate(self.protocol, pos.borrower, pos.hf or 0, cr.token, dr.token, repay, flash,
                                 received, dprice / 1e8))
        return out
