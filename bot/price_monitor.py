"""On-Chain-Preisabfrage auf Uniswap V3 und Aerodrome.

Wir fragen die Pool-Contracts direkt per RPC ab (keine externe Preis-API). Das ist
genau der Preis, zu dem unser Contract später handeln würde.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from web3 import Web3

import abis
from config import PAIRS, TOKENS, USD_PRICE_ROUTES, BotSettings, PairConfig, Token

log = logging.getLogger(__name__)

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
Q96 = 2**96


@dataclass
class DexQuote:
    dex: str  # "uniswap" oder "aerodrome"
    pool: str
    fee_pct: float  # Swap-Gebühr in Prozent (0.05 = 0,05 %)
    price: float  # Mittelkurs: wie viel token_b bekommt man für 1 token_a (ohne Gebühr)
    detail: str  # z. B. "fee 500" oder "volatile"
    uniswap_fee: Optional[int] = None  # Fee-Tier (nur Uniswap)


@dataclass
class Opportunity:
    pair: PairConfig
    uniswap: DexQuote
    aerodrome: DexQuote
    spread_pct: float  # (hoher Preis / niedriger Preis − 1) × 100
    uniswap_first: bool  # True: token_a zuerst auf Uniswap verkaufen (dort ist es mehr wert)

    @property
    def description(self) -> str:
        first, second = ("Uniswap", "Aerodrome") if self.uniswap_first else ("Aerodrome", "Uniswap")
        return (
            f"{self.pair.name} [Uni {self.uniswap.detail} | Aero {self.aerodrome.detail}] "
            f"Spread {self.spread_pct:.4f}% → {self.pair.token_a} auf {first} verkaufen, auf {second} zurückkaufen"
        )


class PriceMonitor:
    def __init__(self, w3: Web3, settings: BotSettings):
        self.w3 = w3
        self.settings = settings
        net = settings.net
        if not net.aerodrome_factory:
            raise RuntimeError(
                f"Auf {net.name} gibt es kein Aerodrome – Preis-Monitoring geht nur auf Base Mainnet "
                f"(NETWORK=mainnet). Mainnet nur LESEN ist kostenlos und ungefährlich."
            )
        self.uni_factory = w3.eth.contract(address=net.uniswap_v3_factory, abi=abis.UNISWAP_V3_FACTORY)
        self.aero_factory = w3.eth.contract(address=net.aerodrome_factory, abi=abis.AERODROME_FACTORY)
        # Pool-Adressen ändern sich nie → einmal abfragen, dann zwischenspeichern (spart RPC-Aufrufe)
        self._pool_cache: Dict[tuple, Optional[str]] = {}
        self._aero_fee_cache: Dict[str, float] = {}
        # Statistik: bester gesehener Spread (auch unter dem Schwellenwert)
        self.best_spread_seen: Tuple[float, str] = (0.0, "-")

    # ───────────── Uniswap V3 ─────────────

    def _uni_pool(self, a: Token, b: Token, fee: int) -> Optional[str]:
        key = ("uni", a.address, b.address, fee)
        if key not in self._pool_cache:
            addr = self.uni_factory.functions.getPool(a.address, b.address, fee).call()
            self._pool_cache[key] = None if addr == ZERO_ADDRESS else addr
        return self._pool_cache[key]

    def uniswap_price(self, a: Token, b: Token, fee: int) -> Optional[DexQuote]:
        """Preis aus slot0().sqrtPriceX96.

        Uniswap speichert sqrt(Preis) als Festkommazahl mit 96 Nachkommabits:
            sqrtPriceX96 = sqrt(token1 / token0) × 2^96   (in kleinsten Einheiten)
        → Preis(token1 pro token0) = (sqrtPriceX96 / 2^96)²
        → danach Dezimalstellen korrigieren: × 10^(dec0 − dec1)
        token0 ist immer die kleinere Adresse.
        """
        pool_addr = self._uni_pool(a, b, fee)
        if not pool_addr:
            return None
        pool = self.w3.eth.contract(address=pool_addr, abi=abis.UNISWAP_V3_POOL)
        sqrt_price_x96 = pool.functions.slot0().call()[0]
        if sqrt_price_x96 == 0:
            return None  # Pool nicht initialisiert

        a_is_token0 = int(a.address, 16) < int(b.address, 16)
        dec0, dec1 = (a.decimals, b.decimals) if a_is_token0 else (b.decimals, a.decimals)
        price_1_per_0 = (sqrt_price_x96 / Q96) ** 2 * 10 ** (dec0 - dec1)
        price = price_1_per_0 if a_is_token0 else 1 / price_1_per_0

        return DexQuote("uniswap", pool_addr, fee / 10_000, price, f"fee {fee}", uniswap_fee=fee)

    # ───────────── Aerodrome ─────────────

    def _aero_pool(self, a: Token, b: Token, stable: bool) -> Optional[str]:
        key = ("aero", a.address, b.address, stable)
        if key not in self._pool_cache:
            addr = self.aero_factory.functions.getPool(a.address, b.address, stable).call()
            self._pool_cache[key] = None if addr == ZERO_ADDRESS else addr
        return self._pool_cache[key]

    def aerodrome_price(self, a: Token, b: Token, stable: bool) -> Optional[DexQuote]:
        """Preis über getAmountOut() mit einer kleinen Testmenge.

        Warum nicht einfach reserve_b / reserve_a? Stable-Pools nutzen eine andere Kurve
        (x³y + xy³ = k), da stimmt das Reserven-Verhältnis nicht mit dem Preis überein.
        getAmountOut() rechnet für beide Pool-Typen korrekt. Die Gebühr rechnen wir
        wieder heraus, damit der Preis mit dem Uniswap-Mittelkurs vergleichbar ist.
        """
        pool_addr = self._aero_pool(a, b, stable)
        if not pool_addr:
            return None
        if pool_addr not in self._aero_fee_cache:
            fee_bps = self.aero_factory.functions.getFee(pool_addr, stable).call()
            self._aero_fee_cache[pool_addr] = fee_bps / 10_000  # 30 → 0,003
        fee = self._aero_fee_cache[pool_addr]

        pool = self.w3.eth.contract(address=pool_addr, abi=abis.AERODROME_POOL)
        amount_in = int(a.quote_amount * 10**a.decimals)
        amount_out = pool.functions.getAmountOut(amount_in, a.address).call()
        if amount_out == 0:
            return None
        price = (amount_out / 10**b.decimals) / (amount_in / 10**a.decimals) / (1 - fee)
        return DexQuote("aerodrome", pool_addr, fee * 100, price, "stable" if stable else "volatile")

    # ───────────── Öffentliche API ─────────────

    def get_prices(self, token_a: str, token_b: str) -> Dict[str, List[DexQuote]]:
        """Preise eines Paares auf beiden DEXes (Kurs = token_b pro 1 token_a)."""
        pair = next(
            (p for p in PAIRS if (p.token_a, p.token_b) == (token_a, token_b)),
            PairConfig(token_a, token_b, (100, 500, 3000), aerodrome_stable=TOKENS[token_a].is_stable),
        )
        return self._prices_for(pair)

    def _prices_for(self, pair: PairConfig) -> Dict[str, List[DexQuote]]:
        a, b = TOKENS[pair.token_a], TOKENS[pair.token_b]
        uni = [q for fee in pair.uniswap_fees if (q := self.uniswap_price(a, b, fee))]
        aero = self.aerodrome_price(a, b, pair.aerodrome_stable)
        return {"uniswap": uni, "aerodrome": [aero] if aero else []}

    def find_opportunities(self) -> List[Opportunity]:
        """Scannt alle Paare; gibt jene mit Spread > MIN_SPREAD_PCT zurück (größter zuerst)."""
        found: List[Opportunity] = []
        for pair in PAIRS:
            try:
                prices = self._prices_for(pair)
            except Exception as exc:  # ein kaputter Pool/RPC-Fehler soll nicht alles stoppen
                log.warning("Preisabfrage %s fehlgeschlagen: %s", pair.name, exc)
                continue
            if not prices["aerodrome"]:
                log.debug("%s: kein Aerodrome-Pool", pair.name)
                continue
            aero = prices["aerodrome"][0]
            for uni in prices["uniswap"]:
                hi, lo = max(uni.price, aero.price), min(uni.price, aero.price)
                spread = (hi / lo - 1) * 100
                log.debug("%s Uni(%s)=%.6f Aero(%s)=%.6f Spread=%.4f%%",
                          pair.name, uni.detail, uni.price, aero.detail, aero.price, spread)
                opp = Opportunity(pair, uni, aero, spread, uniswap_first=uni.price > aero.price)
                if spread > self.best_spread_seen[0]:
                    self.best_spread_seen = (spread, opp.description)
                if spread > self.settings.min_spread_pct:
                    found.append(opp)
        return sorted(found, key=lambda o: o.spread_pct, reverse=True)

    def usd_price(self, symbol: str) -> float:
        """USD-Preis eines Tokens (Stablecoins = 1 $, andere über Uniswap-Pools)."""
        token = TOKENS[symbol]
        if token.is_stable:
            return 1.0
        quote_symbol, fee = USD_PRICE_ROUTES[symbol]
        q = self.uniswap_price(token, TOKENS[quote_symbol], fee)
        if q is None:
            raise RuntimeError(f"Kein USD-Preis für {symbol}")
        return q.price * self.usd_price(quote_symbol)
