"""DEX-Registry: verwaltet alle aktiven Adapter und bündelt ihre Abfragen.

Aufgaben:
* Adapter anhand von ACTIVE_DEXES erzeugen
* Pools pro Paar finden (parallel, einmalig, danach gecacht)
* Quotes vieler Pools aller DEXes in wenigen Multicall-Requests holen
* Pool-Liquidität in USD bestimmen (gecacht, Bestände ändern sich langsam)
* USD-Preise aller Tokens (Median über liquide Pools – robust gegen Ausreißer-Pools)

Fehlertoleranz: Fällt ein Adapter oder ein Pool aus, wird er geloggt und übersprungen.
"""
from __future__ import annotations

import json
import logging
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Sequence, Tuple

from web3 import Web3

import multicall
from config import TOKENS, USD_PRICE_REF, BotSettings, Token
from dex_adapters import ADAPTERS, DexAdapter, PoolInfo
from dex_adapters.base_adapter import liquidity_usd
from multicall import RpcError

log = logging.getLogger(__name__)

# Eine Quote-Anfrage: (Pool, Input-Token, Menge in kleinsten Einheiten)
QuoteRequest = Tuple[PoolInfo, Token, int]


class DexRegistry:
    LIQUIDITY_TTL = 120.0  # Sekunden, wie lange Liquiditätswerte gültig sind
    USD_TTL = 60.0  # Sekunden, wie lange USD-Preise gültig sind
    POOL_CACHE_MAX_AGE = 24 * 3600.0  # Pool-Liste auf der Festplatte nach 24 h neu suchen

    def __init__(self, w3: Web3, settings: BotSettings):
        self.w3 = w3
        self.settings = settings
        self.adapters: Dict[str, DexAdapter] = {}
        for name in settings.active_dexes:
            cls = ADAPTERS.get(name)
            if cls is None:
                log.warning("Unbekannter DEX '%s' in ACTIVE_DEXES – ignoriert (bekannt: %s)",
                            name, ", ".join(ADAPTERS))
                continue
            try:
                self.adapters[name] = cls(w3)
            except Exception as exc:
                log.warning("Adapter %s konnte nicht starten: %s", name, exc)
        self._pools: Dict[Tuple[str, str], List[PoolInfo]] = {}
        self._liquidity: Dict[str, Tuple[float, float]] = {}  # pool → (usd, zeitpunkt)
        self._usd: Dict[str, Tuple[float, float]] = {}  # symbol → (preis, zeitpunkt)
        self._load_pool_cache()

    # ───────────── Pool-Cache (Festplatte) ─────────────
    # Die Pool-Suche kostet über einen öffentlichen RPC ~100 s. Pools verschwinden nicht,
    # neue kommen selten dazu → einmal am Tag neu suchen reicht.

    def _load_pool_cache(self) -> None:
        path = self.settings.pool_cache_path
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        if time.time() - data.get("saved_at", 0) > self.POOL_CACHE_MAX_AGE:
            log.info("Pool-Cache älter als 24 h – suche Pools neu")
            return
        active = set(self.adapters)
        for key, items in data.get("pairs", {}).items():
            a, b = key.split("/")
            pools = [PoolInfo(d["dex"], d["address"], d["token_a"], d["token_b"], d["label"], d["fee_pct"],
                              tuple(tuple(x) for x in d["params"])) for d in items]
            # DEXes, die im Cache fehlen (neu aktiviert), erzwingen eine neue Suche für dieses Paar
            if set(data.get("dexes", [])) >= active:
                self._pools[(a, b)] = [p for p in pools if p.dex in active]
        log.info("Pool-Cache geladen: %d Paare aus %s", len(self._pools), path.name)

    def save_pool_cache(self) -> None:
        path = self.settings.pool_cache_path
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "saved_at": time.time(),
            "dexes": sorted(self.adapters),
            "pairs": {f"{a}/{b}": [{"dex": p.dex, "address": p.address, "token_a": p.token_a,
                                     "token_b": p.token_b, "label": p.label, "fee_pct": p.fee_pct,
                                     "params": [list(x) for x in p.params]} for p in pools]
                      for (a, b), pools in self._pools.items()},
        }
        path.write_text(json.dumps(data, indent=1))

    def router_addresses(self) -> Dict[str, str]:
        """Alle bekannten Router-Adressen der aktiven DEXes → DEX-Name (für den Pending-Tx-Filter)."""
        out: Dict[str, str] = {}
        for name, adapter in self.adapters.items():
            for attr in ("ROUTER", "CL_ROUTER", "UNIVERSAL_ROUTER"):
                addr = getattr(adapter, attr, None)
                if addr:
                    out[addr] = name
        return out

    # ───────────── Pools ─────────────

    def pools(self, a: Token, b: Token) -> List[PoolInfo]:
        """Alle Pools aller aktiven DEXes für a/b (einmalig on-chain gesucht, dann gecacht)."""
        key = (a.symbol, b.symbol)
        if key not in self._pools:
            pools, complete = self._discover(a, b)
            if not complete:
                return pools  # nicht cachen → beim nächsten Scan neuer Versuch für fehlende DEXes
            self._pools[key] = pools
        return self._pools[key]

    def _discover(self, a: Token, b: Token) -> Tuple[List[PoolInfo], bool]:
        """Returns (pools, vollständig?). Unvollständig = mindestens ein Adapter hatte RPC-Fehler."""
        def run(adapter: DexAdapter) -> Optional[List[PoolInfo]]:
            try:
                return adapter.find_pools(a, b)
            except Exception as exc:
                log.warning("%s: Pool-Suche %s/%s fehlgeschlagen: %s", adapter.name, a.symbol, b.symbol, exc)
                return None

        # Begrenzt parallel: öffentliche RPCs antworten auf zu viele gleichzeitige Requests mit 429
        with ThreadPoolExecutor(max_workers=self.settings.rpc_workers) as pool:
            results = list(pool.map(run, self.adapters.values()))
        pools = [p for sub in results if sub for p in sub]
        return pools, all(r is not None for r in results)

    def warm_up(self, pairs: Sequence[Tuple[Token, Token]]) -> Dict[str, int]:
        """Sucht beim Start alle Pools; gibt Anzahl gefundener Pools pro DEX zurück."""
        counts: Dict[str, int] = {name: 0 for name in self.adapters}
        for a, b in pairs:
            for p in self.pools(a, b):
                counts[p.dex] += 1
        self.save_pool_cache()
        return counts

    # ───────────── Quotes ─────────────

    def quote_many(self, requests: Sequence[QuoteRequest]) -> List[Optional[int]]:
        """Echte Quotes vieler Pools (beliebiger DEXes) in wenigen RPC-Requests.

        Returns:
            amount_out pro Anfrage (None = Pool lieferte nichts / Fehler).
        """
        calls, index = [], []
        for k, (pool, token_in, amount) in enumerate(requests):
            try:
                calls.append(self.adapters[pool.dex].quote_call(pool, token_in, amount))
                index.append(k)
            except Exception as exc:
                log.debug("Quote-Aufbau %s fehlgeschlagen: %s", pool.name, exc)
        out: List[Optional[int]] = [None] * len(requests)
        try:
            results = multicall.execute(self.w3, calls)
        except RpcError as exc:
            log.warning("Quotes nicht abrufbar (%d Anfragen): %s", len(calls), exc)
            return out
        for k, res in zip(index, results):
            out[k] = int(res) if res else None
        return out

    def quote(self, pool: PoolInfo, token_in: Token, amount: int) -> Optional[int]:
        return self.quote_many([(pool, token_in, amount)])[0]

    def quote_all(self, token_in: Token, token_out: Token, amount: int) -> List[Tuple[PoolInfo, int]]:
        """Quote von jedem Pool jedes DEX für token_in → token_out, bester zuerst."""
        pools = self.pools(token_in, token_out) or self.pools(token_out, token_in)
        outs = self.quote_many([(p, token_in, amount) for p in pools])
        return sorted([(p, o) for p, o in zip(pools, outs) if o], key=lambda x: x[1], reverse=True)

    # ───────────── Liquidität ─────────────

    def liquidity(self, pools: Sequence[PoolInfo]) -> Dict[str, float]:
        """USD-Liquidität je Pool-Adresse (gecacht für LIQUIDITY_TTL Sekunden)."""
        now = time.time()
        stale = [p for p in pools if now - self._liquidity.get(p.address, (0, 0))[1] > self.LIQUIDITY_TTL]
        if stale:
            any_adapter = next(iter(self.adapters.values()))
            calls = []
            for p in stale:
                calls += [any_adapter.balance_call(TOKENS[p.token_a], p.address),
                          any_adapter.balance_call(TOKENS[p.token_b], p.address)]
            try:
                res = multicall.execute(self.w3, calls)
            except RpcError as exc:
                log.warning("Liquidität nicht abrufbar: %s", exc)
                res = None
            for k, p in enumerate(stale):
                if res is None:
                    self._liquidity.setdefault(p.address, (0.0, 0.0))  # unbekannt, nicht als frisch markieren
                    continue
                usd = liquidity_usd(TOKENS[p.token_a], TOKENS[p.token_b], res[2 * k], res[2 * k + 1],
                                    self.usd_price_or_none)
                self._liquidity[p.address] = (usd, now)
        return {p.address: self._liquidity[p.address][0] for p in pools}

    def liquid_pools(self, a: Token, b: Token) -> List[PoolInfo]:
        """Pools mit mindestens MIN_POOL_LIQUIDITY_USD."""
        pools = self.pools(a, b)
        liq = self.liquidity(pools)
        return [p for p in pools if liq.get(p.address, 0) >= self.settings.min_pool_liquidity_usd]

    # ───────────── USD-Preise ─────────────

    def usd_price(self, symbol: str) -> float:
        """USD-Preis: Stablecoins = 1, sonst Median der Quotes gegen das Referenz-Token.

        Gecacht für USD_TTL Sekunden – für Liquiditäts- und Größenberechnungen genau genug.
        """
        cached = self._usd.get(symbol)
        if cached and time.time() - cached[1] < self.USD_TTL:
            return cached[0]
        tok = TOKENS[symbol]
        if tok.is_stable:
            price = 1.0
        else:
            ref = TOKENS[USD_PRICE_REF[symbol]]
            ref_usd = self.usd_price(ref.symbol)
            probe = int(tok.quote_amount * 10**tok.decimals)
            # Nur Pools mit Substanz zählen: Die volle Liquidität bräuchte den Preis, den wir
            # gerade suchen. Daher filtern wir über den Bestand des Referenz-Tokens im Pool
            # (dessen USD-Preis ist bekannt → kein Zirkelschluss).
            pools = self.pools(tok, ref) or self.pools(ref, tok)
            any_adapter = next(iter(self.adapters.values()))
            ref_bal = multicall.execute(self.w3, [any_adapter.balance_call(ref, p.address) for p in pools])
            min_side = self.settings.min_pool_liquidity_usd / 2
            good = [p for p, bal in zip(pools, ref_bal) if bal and bal / 10**ref.decimals * ref_usd >= min_side]
            outs = self.quote_many([(p, tok, probe) for p in good])
            prices = [(o / 10**ref.decimals) / tok.quote_amount * ref_usd for o in outs if o]
            if not prices:
                raise RuntimeError(f"Kein USD-Preis für {symbol} bestimmbar")
            price = statistics.median(prices)
        self._usd[symbol] = (price, time.time())
        return price

    def set_usd_price(self, symbol: str, price: float) -> None:
        """Preis aus anderer Quelle (z. B. Aave-Oracle) übernehmen – spart die Pool-Quotes."""
        self._usd[symbol] = (price, time.time())

    def usd_price_or_none(self, symbol: str) -> Optional[float]:
        try:
            return self.usd_price(symbol)
        except Exception:
            return None
