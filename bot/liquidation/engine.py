"""Verbindet Discovery, Monitore, Preise und Executor. Zwei Threads neben dem Arbitrage-Scanner:

* Scanner (langsam): neue und alte Borrower suchen, rollierend alle Health Factors auffrischen,
  Swap-Pools aktualisieren.
* Watcher (schnell, alle HEALTH_CHECK_INTERVAL Blöcke): EIN Multicall mit allen Oracle-Preisen; nur
  Positionen, die dadurch unter HF 1 gefallen sein können, werden geprüft, bewertet und simuliert.

Jeder Thread hat eine eigene SQLite-Verbindung.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from web3 import Web3

import multicall
from config import RPC_FALLBACKS, TOKENS, BotSettings
from database import Database
from dex_registry import DexRegistry
from liquidation.aave_v3 import AaveV3Monitor, resolve_addresses
from liquidation.discovery import BorrowerDiscovery
from liquidation.executor import LiquidationExecutor
from liquidation.models import TOKEN_BY_ADDRESS, Position
from liquidation.morpho_blue import MorphoBlueMonitor
from liquidation.price_feed import HUBS, PriceFeed
from profit_calculator import ProfitCalculator
from rpc import FailoverHTTPProvider
from ws_monitor import WsMonitor

log = logging.getLogger(__name__)


class LiquidationEngine:
    BACKFILL_CHUNKS = 20  # Historie pro Scanner-Durchgang
    POOL_REFRESH = 600.0  # Sekunden
    MARKET_REFRESH = 60.0  # Morpho-Summen/Zinsen
    COOLDOWN = 60.0  # dieselbe Position nicht öfter bewerten (außer der HF ändert sich deutlich)
    COOLDOWN_HF_MOVE = 0.003
    MORPHO_BATCH_FACTOR = 5  # position() ist ~10× billiger als Aaves getUserAccountData()
    MAX_PER_TICK = 25  # Positionen, die pro Tick im Detail bewertet werden
    POLL_SECONDS = 1.0  # ohne WebSocket

    def __init__(self, w3: Web3, settings: BotSettings, ws: Optional[WsMonitor], stop: threading.Event):
        if settings.network != "mainnet":
            raise RuntimeError("Liquidationen nur auf Base Mainnet")
        unknown = set(settings.liquidation_protocols) - {"aave_v3", "morpho_blue"}
        if unknown or not settings.liquidation_protocols:
            raise ValueError(f"LIQUIDATION_PROTOCOLS ungültig: {settings.liquidation_protocols}")
        self.w3, self.settings, self.ws, self.stop = w3, settings, ws, stop
        self.aave: Optional[AaveV3Monitor] = None
        self.morpho: Optional[MorphoBlueMonitor] = None
        self.threads: List[threading.Thread] = []
        self.ready = threading.Event()
        self._changed: "queue.Queue[Position]" = queue.Queue()  # Scanner → Watcher: frisch gefundene HF < 1
        self._cooldown: Dict[Tuple[str, str, str], Tuple[float, float]] = {}
        self._last_market_refresh = 0.0
        self.stats = {"ticks": 0, "liquidatable": 0, "no_route": 0, "simulated": 0, "simulated_profitable": 0,
                      "sim_reverted": 0, "success": 0, "reverted": 0, "pending": 0, "errors": 0}

    # ───────────── Aufbau ─────────────

    def setup(self) -> None:
        s = self.settings
        pool, data_provider, oracle = resolve_addresses(self.w3, s)
        # Eigener Pool-Cache, damit die beiden Registries sich nicht gegenseitig überschreiben
        self.registry = DexRegistry(self.w3, replace(
            s, pool_cache_path=s.pool_cache_path.with_name("pools_liquidation.json")))
        calc = ProfitCalculator(self.w3, self.registry, s)
        aave = AaveV3Monitor(self.w3, s, pool, data_provider)  # liefert auch die Reserve-Liste fürs Oracle
        self.feed = PriceFeed(self.w3, oracle, [r.address for r in aave.reserves], self.registry, calc, s)
        self.feed.refresh_prices()
        if "aave_v3" in s.liquidation_protocols:
            self.aave = aave
        if "morpho_blue" in s.liquidation_protocols:
            self.morpho = MorphoBlueMonitor(self.w3, s, self.feed)
        skipped = [r.address for r in aave.reserves if r.token is None]
        if skipped:
            log.info("Aave-Reserves ohne Swap-Route im Bot (werden ignoriert): %s", ", ".join(skipped))
        self.db = Database(s.db_path)  # Verbindung des aufrufenden (Watcher-)Threads
        self.executor = LiquidationExecutor(self.w3, s, self.db, calc)
        log.info("Liquidationen: %s | %s | %s", ", ".join(s.liquidation_protocols), self.executor.mode,
                 "LIVE" if self.executor.live else "DRY-RUN (sendet nichts)")
        self._load_known()

    def _load_known(self) -> None:
        for monitor in filter(None, (self.aave, self.morpho)):
            rows = self.db.load_borrowers(monitor.protocol)
            if monitor is self.morpho:
                monitor.load_markets({r["market_id"] for r in rows})
            for r in rows:
                if monitor is self.morpho and r["market_id"] not in monitor.markets:
                    continue
                # Die Watch-List vom letzten Lauf gilt sofort wieder (der erste Tick prüft sie komplett);
                # "idle" bleibt idle, bis ein Event kommt
                prio = "new" if r["last_checked"] is None else r["watch_priority"]
                pos = Position(monitor.protocol, r["address"], r["market_id"], priority=prio)
                key = r["address"] if monitor is self.aave else (r["market_id"], r["address"])
                monitor.positions[key] = pos
        log.info("Bekannte Borrower aus der Datenbank: %s", self.describe())

    def describe(self) -> str:
        parts = []
        for m in filter(None, (self.aave, self.morpho)):
            extra = f", {len(m.markets)} Markets (+{len(m.unsupported)} nicht unterstützt)" if m is self.morpho else ""
            parts.append(f"{m.protocol}: {len(m.positions)} Positionen, Watch-List {len(m.watch_list())}{extra}")
        return " | ".join(parts)

    # ───────────── Scanner ─────────────

    def _discovery(self, db: Database) -> BorrowerDiscovery:
        net = self.settings.net
        urls = [net.rpc_url] + [u for u in RPC_FALLBACKS if u != net.rpc_url]
        return BorrowerDiscovery(Web3(FailoverHTTPProvider(urls, timeout=40)), self.settings, db)

    def _symbols(self) -> List[str]:
        symbols = {TOKEN_BY_ADDRESS[a].symbol for a in self.feed.prices if a in TOKEN_BY_ADDRESS}
        if self.morpho:
            for m in list(self.morpho.markets.values()):
                symbols |= {m.loan.symbol, m.collateral.symbol}
        return sorted(symbols | set(HUBS))

    def scan_step(self, discovery: BorrowerDiscovery, db: Database, head: int, backfill: int) -> None:
        """Ein Durchgang: neue Events, ein Stück Historie, ein Stück rollierende Prüfung."""
        for keys, changed in ((discovery.scan_forward(head), True), (discovery.scan_backward(backfill), False)):
            if self.aave:
                self.aave.add((b for p, b, _ in keys if p == "aave_v3"), changed)
            if self.morpho:
                self.morpho.add(((mid, b) for p, b, mid in keys if p == "morpho_blue"), changed)
        checked: List[Position] = []
        size = self.settings.health_scan_batch
        if self.aave:
            batch = self.aave.rolling_batch(size)
            # Preis-Schnappschuss unmittelbar vor der Prüfung
            checked += self.aave.check(batch, self.feed.prices)
        if self.morpho:
            keys = self.morpho.rolling_batch(size * self.MORPHO_BATCH_FACTOR)
            # Der Watcher hält nur Markets mit Watch-List-Positionen aktuell → hier selbst nachladen
            self.morpho.refresh_markets([self.morpho.markets[i] for i in {m for m, _ in keys}])
            checked += self.morpho.check(keys)
        db.update_borrowers((p.hf, p.collateral_usd, p.debt_usd, p.priority, *p.key) for p in checked)
        for p in checked:
            if p.priority == "high" and p.hf is not None and p.hf < 1:
                self._changed.put(p)

    def _scanner(self) -> None:
        db = Database(self.settings.db_path)
        try:
            discovery = self._discovery(db)
            pools_at, head, rounds = 0.0, 0, 0
            while not self.stop.is_set():
                try:
                    if time.time() - pools_at > self.POOL_REFRESH:
                        n = self.feed.refresh_pools(self._symbols())
                        log.info("Collateral-Swaps: %d liquide Pools für %d Paare", n, len(self.feed.edges))
                        pools_at = time.time()
                        self.ready.set()
                    head = self._next_block(head, self.settings.borrower_scan_interval) or head
                    if self.stop.is_set() or not head:
                        continue
                    self.scan_step(discovery, db, head, self.BACKFILL_CHUNKS)
                    rounds += 1
                    if rounds % 30 == 1:
                        log.info("Borrower-Scan: %s | Historie ab Block %s%s", self.describe(), discovery.backward,
                                 "" if discovery.backfill_done else " (läuft)")
                except Exception as exc:
                    self.stats["errors"] += 1
                    log.warning("Borrower-Scan fehlgeschlagen: %s: %s", type(exc).__name__, str(exc)[:200])
                    self.stop.wait(5)
        finally:
            db.close()

    # ───────────── Watcher ─────────────

    def _next_block(self, last: int, interval: int) -> Optional[int]:
        """Wartet, bis mindestens `interval` Blöcke seit `last` vergangen sind."""
        target = last + interval - 1 if last else 0
        if self.ws is not None and self.ws.connected:
            return self.ws.wait_for_block_after(target, self.settings.polling_interval)
        block = self.w3.eth.block_number
        while block <= target and not self.stop.is_set():
            self.stop.wait(self.POLL_SECONDS)
            block = self.w3.eth.block_number
        return block

    def tick(self) -> int:
        """Preise lesen, gefährdete Positionen prüfen, Liquidierbares bewerten. → Anzahl liquidierbar."""
        self.stats["ticks"] += 1
        markets = self.morpho.watched_markets() if self.morpho else []
        if markets and time.time() - self._last_market_refresh > self.MARKET_REFRESH:
            self.morpho.refresh_markets(markets)
            self._last_market_refresh = time.time()
        calls = self.feed.price_calls() + (self.morpho.price_calls(markets) if self.morpho else [])
        values = multicall.execute(self.w3, calls, chunk_size=200)
        n = len(self.feed.price_calls())
        prices = self.feed.set_prices(values[:n])
        hits: Dict[Tuple[str, str, str], Position] = {}
        if self.morpho:
            self.morpho.set_prices(markets, values[n:])
            endangered = self.morpho.endangered()
            if endangered:
                # Zinsen und Position exakt nachladen, bevor gerechnet wird
                self.morpho.refresh_markets([self.morpho.markets[i] for i in {m for m, _ in endangered}])
                for p in self.morpho.check(endangered):
                    hits[p.key] = p
        if self.aave:
            endangered = self.aave.endangered(prices)
            if endangered:
                for p in self.aave.check(endangered, prices):
                    hits[p.key] = p
        while True:  # vom Scanner neu entdeckte
            try:
                p = self._changed.get_nowait()
            except queue.Empty:
                break
            hits.setdefault(p.key, p)

        below = [p for p in hits.values() if p.hf is not None and p.hf < 1 and p.priority == "high"]
        due = [p for p in below if self._due(p)]
        due.sort(key=lambda p: p.debt_usd, reverse=True)  # größte zuerst
        for p in due[: self.MAX_PER_TICK]:
            if self.stop.is_set():
                break
            try:
                self._process(p, prices)
            except Exception as exc:
                self.stats["errors"] += 1
                log.warning("Bewertung von %s %s fehlgeschlagen: %s: %s", p.protocol, p.borrower,
                            type(exc).__name__, str(exc)[:200])
        return len(below)

    def _due(self, p: Position) -> bool:
        last = self._cooldown.get(p.key)
        return last is None or time.time() - last[0] > self.COOLDOWN or abs(last[1] - p.hf) > self.COOLDOWN_HF_MOVE

    def _process(self, p: Position, prices: Dict[str, int]) -> None:
        self._cooldown[p.key] = (time.time(), p.hf)
        self.stats["liquidatable"] += 1
        cands = self.aave.candidates(p, prices) if p.protocol == "aave_v3" else self.morpho.candidates(p)
        plan = self.feed.best_plan(cands) if cands else None
        self.db.log_monitored(p.protocol, p.borrower, p.market_id, p.hf, plan.profit_usd if plan else None, True)
        if plan is None:
            self.stats["no_route"] += 1
            log.info("Liquidierbar ohne handelbare Route: %s %s HF %.4f, Schuld %.2f$", p.protocol, p.borrower,
                     p.hf, p.debt_usd)
            return
        # Klar unprofitable sparen wir uns; knapp daneben wird simuliert (das Modell ist nur eine Näherung)
        if plan.profit_usd < min(0.0, self.settings.min_liquidation_profit_usd):
            log.debug("Lohnt nicht: %s %s %+.2f$ über %s", p.protocol, p.borrower, plan.profit_usd, plan.route)
            return
        status = self.executor.handle(plan)
        self.stats[status] += 1
        if status == "success":
            after = (self.aave.check([p.borrower], prices) if p.protocol == "aave_v3"
                     else self.morpho.check([(p.market_id, p.borrower)]))
            if after and self.executor.last_row_id:
                self.db.update_liquidation(self.executor.last_row_id, health_factor_after=after[0].hf)

    def _watcher(self) -> None:
        try:
            while not self.stop.is_set():  # Aufbau wiederholen, falls der RPC gerade drosselt
                try:
                    self.setup()
                    break
                except Exception as exc:
                    self.stats["errors"] += 1
                    log.error("Liquidations-Modul startet nicht: %s: %s – neuer Versuch in 30 s",
                              type(exc).__name__, str(exc)[:200])
                    self.stop.wait(30)
            if self.stop.is_set():
                return
            scanner = threading.Thread(target=self._scanner, name="liq-scanner", daemon=True)
            self.threads.append(scanner)
            scanner.start()
            while not self.ready.wait(1) and not self.stop.is_set():
                pass  # ohne Swap-Pools ist keine Bewertung möglich
            block = 0
            while not self.stop.is_set():
                try:
                    block = self._next_block(block, self.settings.health_check_interval) or block
                    self.tick()
                except Exception as exc:
                    self.stats["errors"] += 1
                    log.warning("Health-Check fehlgeschlagen: %s: %s", type(exc).__name__, str(exc)[:200])
                    self.stop.wait(2)
        finally:
            if getattr(self, "db", None):
                self.db.close()

    # ───────────── Schnittstelle für main.py ─────────────

    def start(self) -> None:
        t = threading.Thread(target=self._watcher, name="liq-watcher", daemon=True)
        self.threads.append(t)
        t.start()

    def join(self, timeout: float = 15) -> None:
        for t in list(self.threads):
            t.join(timeout)

    def run_once(self) -> None:
        """Ein vollständiger Durchlauf im aufrufenden Thread (für --once): alle bekannten Borrower prüfen."""
        self.setup()
        try:
            n = self.feed.refresh_pools(self._symbols())
            log.info("Collateral-Swaps: %d liquide Pools für %d Paare", n, len(self.feed.edges))
            discovery = self._discovery(self.db)
            self.scan_step(discovery, self.db, self.w3.eth.block_number, self.BACKFILL_CHUNKS)
            while not self.stop.is_set() and any(
                    p.priority == "new" or p.dirty for m in filter(None, (self.aave, self.morpho))
                    for p in m.positions.values()):
                self.scan_step(discovery, self.db, self.w3.eth.block_number, 0)
            log.info("Geprüft: %s", self.describe())
            log.info("Liquidierbar (HF < 1): %d", self.tick())
        finally:
            self.db.close()

    def report(self) -> str:
        s = self.stats
        return (f"Liquidationen: {self.describe()}\n"
                f"  {s['ticks']} Preis-Checks, {s['liquidatable']} × liquidierbar bewertet ({s['no_route']} ohne Route), "
                f"Simulation: {s['simulated_profitable']} profitabel / {s['simulated']} nicht / "
                f"{s['sim_reverted']} revertet\n"
                f"  Gesendet: {s['success']} erfolgreich, {s['reverted']} revertet, {s['pending']} offen | "
                f"{s['errors']} Fehler")
