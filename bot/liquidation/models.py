"""Gemeinsame Datentypen und die reine Liquidations-Mathematik (ohne RPC, daher gut testbar)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

from config import TOKENS, Token

WAD = 10**18
ORACLE_SCALE = 10**36  # Morpho-Oracle

# Aave LiquidationLogic (seit v3.3): Konstanten in USD
CLOSE_FACTOR_HF = 0.95  # darunter ist volle Liquidation erlaubt
SMALL_POSITION_USD = 2_000.0  # Collateral oder Schuld darunter → volle Liquidation erlaubt
MIN_LEFTOVER_USD = 1_000.0  # bei Teil-Liquidation muss auf beiden Seiten mindestens so viel übrig bleiben

# Morpho Blue
MORPHO_CURSOR = 3 * 10**17  # 0,3
MORPHO_MAX_LIF = 115 * 10**16  # 1,15
VIRTUAL_SHARES = 10**6
VIRTUAL_ASSETS = 1

TOKEN_BY_ADDRESS = {t.address.lower(): t for t in TOKENS.values()}

# Testgrößen als Anteil der maximal erlaubten Liquidation: bei großen Positionen kann weniger
# mehr sein, weil der Collateral-Swap sonst den Bonus auffrisst.
SIZE_FRACTIONS = (1.0, 0.5, 0.25, 0.1)


@dataclass
class Position:
    """Letzter bekannter Stand einer Schuldposition."""

    protocol: str
    borrower: str
    market_id: str = ""
    hf: Optional[float] = None  # None = noch nie geprüft
    collateral_usd: float = 0.0
    debt_usd: float = 0.0
    priority: str = "new"  # new / high (Watch-List) / normal / idle (keine oder Mini-Schulden)
    checked_at: float = 0.0  # time.time()
    dirty: bool = False  # Event gesehen → bald neu prüfen; bleibt solange auf der Watch-List
    # Aave: Preis-Schnappschuss der letzten Prüfung. Morpho: rohe Werte für die lokale HF-Rechnung.
    prices: Optional[dict] = field(default=None, repr=False)
    borrow_shares: int = 0
    collateral_raw: int = 0

    @property
    def key(self) -> Tuple[str, str, str]:
        return self.protocol, self.borrower, self.market_id


@dataclass
class Candidate:
    """Eine konkrete mögliche Liquidation (ein Collateral, eine Schuld, eine Größe)."""

    protocol: str
    borrower: str
    hf: float
    collateral: Token
    debt: Token
    repay_raw: int  # erwartete Rückzahlung an das Protokoll
    flash_raw: int  # Flash-Loan-Betrag (≥ repay_raw, Puffer für aufgelaufene Zinsen)
    seize_raw: int  # erwartetes Collateral für uns (Bonus drin, Aave-Protokollgebühr schon abgezogen)
    debt_price_usd: float
    market_id: str = ""
    market_params: Optional[tuple] = None  # nur Morpho
    seized_assets: int = 0  # nur Morpho: genau einer von beiden > 0
    repaid_shares: int = 0


@dataclass
class Plan:
    """Bewertete Liquidation inkl. Swap-Route – bereit für die Simulation."""

    cand: Candidate
    hops: List  # price_monitor.Hop, leer bei Collateral = Schuld-Token
    swap_out_raw: int
    flash_source: int  # 0 Aave, 1 Balancer, 2 Morpho
    flash_fee_raw: int
    gas_units: int
    gas_usd: float
    profit_usd: float  # netto

    @property
    def route(self) -> str:
        return " → ".join(f"{h.pool.name}[{h.token_in}→{h.token_out}]" for h in self.hops) or "kein Swap"


def classify(hf: Optional[float], debt_usd: float, watch_threshold: float, min_debt_usd: float) -> str:
    if hf is None or debt_usd < min_debt_usd:
        return "idle"
    return "high" if hf < watch_threshold else "normal"


# ───────────── Aave ─────────────

def aave_max_debt_fraction(reserve_debt_usd: float, reserve_collateral_usd: float, total_debt_usd: float,
                           hf: float) -> float:
    """Welcher Anteil der Schuld in DIESEM Reserve darf auf einmal getilgt werden?

    Regel seit Aave v3.3: alles, wenn HF ≤ 0,95 oder Collateral bzw. Schuld unter 2000 $.
    Sonst höchstens 50 % der GESAMTschuld des Borrowers (nicht 50 % pro Reserve).
    """
    if reserve_debt_usd <= 0:
        return 0.0
    if hf <= CLOSE_FACTOR_HF or reserve_debt_usd < SMALL_POSITION_USD or reserve_collateral_usd < SMALL_POSITION_USD:
        return 1.0
    return min(1.0, 0.5 * total_debt_usd / reserve_debt_usd)


def aave_seize(repay_raw: int, collateral_balance: int, debt_price: int, coll_price: int, debt_dec: int,
               coll_dec: int, bonus_bps: int, protocol_fee_bps: int) -> Tuple[int, int, int]:
    """→ (tatsächliche Rückzahlung, dem Borrower entzogenes Collateral, davon für uns).

    bonus_bps: 10500 = 5 % Bonus. Von diesem Bonus (nicht vom Ganzen) behält Aave protocol_fee_bps.
    """
    base = repay_raw * debt_price * 10**coll_dec // (coll_price * 10**debt_dec)
    total = base * bonus_bps // 10_000
    if total > collateral_balance:  # Collateral reicht nicht → alles nehmen, entsprechend weniger zahlen
        total = collateral_balance
        repay_raw = total * coll_price * 10**debt_dec * 10_000 // (debt_price * 10**coll_dec * bonus_bps)
    bonus_part = total - total * 10_000 // bonus_bps
    return repay_raw, total, total - bonus_part * protocol_fee_bps // 10_000


def aave_leaves_dust(debt_left_usd: float, collateral_left_usd: float) -> bool:
    """Aave revertet (MustNotLeaveDust), wenn auf beiden Seiten etwas, aber irgendwo < 1000 $ übrig bleibt."""
    return debt_left_usd > 0 and collateral_left_usd > 0 and min(debt_left_usd, collateral_left_usd) < MIN_LEFTOVER_USD


# ───────────── Morpho ─────────────

def _div_up(a: int, b: int) -> int:
    return -(-a // b)


def morpho_lif(lltv: int) -> int:
    """Liquidation Incentive Factor: min(1,15; 1 / (1 − 0,3·(1 − LLTV))). Bei LLTV 86 % ≈ 1,0438."""
    return min(MORPHO_MAX_LIF, WAD * WAD // (WAD - MORPHO_CURSOR * (WAD - lltv) // WAD))


def morpho_accrue(total_borrow: int, rate_per_sec: int, elapsed: int) -> int:
    """Gesamtschuld inkl. noch nicht verbuchter Zinsen (Taylor-Reihe wie in Morphos MathLib)."""
    first = rate_per_sec * elapsed
    second = first * first // (2 * WAD)
    third = second * first // (3 * WAD)
    return total_borrow + total_borrow * (first + second + third) // WAD


def morpho_assets_up(shares: int, total_assets: int, total_shares: int) -> int:
    return _div_up(shares * (total_assets + VIRTUAL_ASSETS), total_shares + VIRTUAL_SHARES)


def morpho_health(borrow_shares: int, collateral: int, price: int, lltv: int, total_assets: int,
                  total_shares: int) -> Optional[float]:
    debt = morpho_assets_up(borrow_shares, total_assets, total_shares)
    if debt == 0:
        return None
    return collateral * price // ORACLE_SCALE * lltv // WAD / debt


def morpho_liquidation(borrow_shares: int, collateral: int, price: int, lltv: int, total_assets: int,
                       total_shares: int, fraction: float) -> Optional[Tuple[int, int, int, int]]:
    """→ (seizedAssets-Parameter, repaidShares-Parameter, Rückzahlung, erhaltenes Collateral).

    Deckt das Collateral die ganze Schuld inkl. Bonus, wird über repaidShares liquidiert, sonst
    (Bad Debt) über seizedAssets – sonst würde Morpho revertieren.
    """
    if price == 0 or collateral == 0 or borrow_shares == 0:
        return None
    lif = morpho_lif(lltv)
    shares = borrow_shares if fraction >= 1 else int(borrow_shares * fraction)
    assets_down = shares * (total_assets + VIRTUAL_ASSETS) // (total_shares + VIRTUAL_SHARES)
    seized = assets_down * lif // WAD * ORACLE_SCALE // price
    if shares > 0 and 0 < seized <= collateral:
        return 0, shares, morpho_assets_up(shares, total_assets, total_shares), seized
    if fraction < 1:
        return None  # Teilgrößen bringen bei Bad Debt nichts Zusätzliches
    quoted = _div_up(collateral * price, ORACLE_SCALE)
    repaid_assets = _div_up(quoted * WAD, lif)
    rep_shares = _div_up(repaid_assets * (total_shares + VIRTUAL_SHARES), total_assets + VIRTUAL_ASSETS)
    return collateral, 0, morpho_assets_up(rep_shares, total_assets, total_shares), collateral


def pick_batch(positions: Iterable[Position], size: int) -> List[Position]:
    """Welche Positionen prüft der Scanner als Nächstes?

    Zuerst gerade veränderte; der Rest je zur Hälfte an nie geprüfte und an die am längsten nicht
    geprüften. So verhungern bekannte Positionen nicht, während die Historie tausende neue liefert.
    """
    todo = [p for p in positions if p.priority != "idle" or p.dirty]
    dirty = [p for p in todo if p.dirty][:size]
    fresh = [p for p in todo if p.priority == "new" and not p.dirty]
    old = sorted((p for p in todo if p.priority != "new" and not p.dirty), key=lambda p: p.checked_at)
    rest = size - len(dirty)
    n_old = min(len(old), max(rest // 2, rest - len(fresh)))
    return dirty + old[:n_old] + fresh[:rest - n_old]


def now() -> float:
    return time.time()
