"""WebSocket-Monitoring: reagiert auf neue Blöcke sofort statt alle POLLING_INTERVAL Sekunden.

Wie es funktioniert:
* Ein Hintergrund-Thread hält eine WebSocket-Verbindung zum RPC und abonniert
  `newHeads` (jeder neue Block) per eth_subscribe.
* Die Hauptschleife wartet mit wait_for_block() auf das nächste Block-Signal.
  Bricht die Verbindung ab, verbindet der Thread neu (mit wachsender Wartezeit) –
  in der Zwischenzeit läuft wait_for_block() einfach nach POLLING_INTERVAL ab:
  automatischer Fallback auf Polling.
* Optional `newPendingTransactions`: ausstehende Transaktionen, gefiltert nach
  DEX-Router-Adressen (Frontrunning-Erkennung).

Realität auf Base (gemessen am 2026-12-08):
* ~5 Blöcke pro Sekunde, ein Scan über öffentliche RPCs dauert ~20 s → der Bot scannt
  bei jedem Block, an dem er gerade frei ist; Blöcke während eines Scans werden
  zusammengefasst (nur der neueste zählt).
* Pending-Transaktionen liefern öffentliche Endpunkte NICHT (Base hat einen privaten
  Sequencer-Mempool; publicnode liefert 0, drpc lehnt das Abo ab). Die Funktion ist
  vorhanden, zeigt aber in aller Regel nichts – das wird beim Start geloggt.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import threading
import time
from typing import Dict, Optional

import websockets

log = logging.getLogger(__name__)


def ws_host(url: str) -> str:
    """Nur der Host fürs Log – WebSocket-URLs können API-Keys enthalten."""
    return url.split("/")[2] if "//" in url else "?"


class WsMonitor(threading.Thread):
    """Hintergrund-Thread mit eigener asyncio-Schleife."""

    MAX_LOOKUPS_PER_SEC = 5  # Pending-Tx-Details nachladen kostet je einen RPC-Aufruf

    def __init__(self, url: str, routers: Dict[str, str], watch_pending: bool = True):
        """
        Args:
            url: WebSocket-URL (wss://…)
            routers: Router-Adresse (beliebige Schreibweise) → DEX-Name, für den Pending-Filter
            watch_pending: newPendingTransactions abonnieren
        """
        super().__init__(name="ws-monitor", daemon=True)
        self.url = url
        self.routers = {a.lower(): name for a, name in routers.items()}
        self.watch_pending = watch_pending
        self._new_block = threading.Event()
        self._block_cond = threading.Condition()  # für weitere Zuhörer (Liquidations-Thread)
        self._stop = threading.Event()
        self.latest_block: Optional[int] = None
        self.connected = False
        self.pending_supported: Optional[bool] = None
        # Statistik
        self.blocks_seen = 0
        self.pending_seen = 0
        self.dex_pending: Dict[str, int] = {}
        self.reconnects = 0

    # ───────────── Schnittstelle für die Hauptschleife ─────────────

    def wait_for_block(self, timeout: float) -> bool:
        """Wartet auf einen neuen Block. True = Block kam, False = Timeout (Polling-Fallback)."""
        got = self._new_block.wait(timeout)
        self._new_block.clear()
        return got

    def wait_for_block_after(self, block: int, timeout: float) -> Optional[int]:
        """Wartet, bis ein Block > `block` bekannt ist, und gibt dessen Nummer zurück (None = Timeout).

        Anders als wait_for_block() verbraucht das kein gemeinsames Signal – beliebig viele Threads
        können gleichzeitig warten, ohne sich gegenseitig Blöcke wegzunehmen.
        """
        with self._block_cond:
            ok = self._block_cond.wait_for(
                lambda: self._stop.is_set() or (self.latest_block or 0) > block, timeout)
            return self.latest_block if ok and not self._stop.is_set() else None

    def stop(self) -> None:
        self._stop.set()
        self._new_block.set()  # wartende Hauptschleife aufwecken
        with self._block_cond:
            self._block_cond.notify_all()

    # ───────────── Thread / asyncio ─────────────

    def run(self) -> None:
        asyncio.run(self._run_forever())

    async def _run_forever(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                await self._session()
                backoff = 1.0
            except Exception as exc:
                self.connected = False
                if self._stop.is_set():
                    break
                self.reconnects += 1
                log.warning("WebSocket %s getrennt (%s) – Polling-Fallback, neuer Versuch in %.0fs",
                            ws_host(self.url), str(exc)[:100], backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)  # 1, 2, 4 … max. 60 s

    async def _session(self) -> None:
        ids = itertools.count(1)
        async with websockets.connect(self.url, open_timeout=15, ping_interval=20, max_size=2**22) as ws:
            heads_req = next(ids)
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": heads_req, "method": "eth_subscribe",
                                      "params": ["newHeads"]}))
            pending_req = None
            if self.watch_pending:
                pending_req = next(ids)
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": pending_req, "method": "eth_subscribe",
                                          "params": ["newPendingTransactions"]}))
            subs: Dict[str, str] = {}  # subscription-id → "heads"/"pending"
            lookups: Dict[int, str] = {}  # request-id → tx-hash
            window_start, window_count = time.time(), 0
            self.connected = True
            log.info("WebSocket verbunden: %s (newHeads%s)", ws_host(self.url),
                     " + newPendingTransactions" if self.watch_pending else "")

            while not self._stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                except asyncio.TimeoutError:
                    raise ConnectionError("30 s keine Nachricht – Verbindung vermutlich tot")
                msg = json.loads(raw)

                # Antworten auf unsere Requests (Abo-Bestätigung oder Tx-Details)
                if "id" in msg:
                    rid = msg["id"]
                    if rid == heads_req:
                        if "error" in msg:
                            raise ConnectionError(f"newHeads abgelehnt: {msg['error']}")
                        subs[msg["result"]] = "heads"
                    elif rid == pending_req:
                        self.pending_supported = "error" not in msg
                        if self.pending_supported:
                            subs[msg["result"]] = "pending"
                        else:
                            log.info("Pending-Tx nicht verfügbar bei %s (%s) – auf Base üblich, da der "
                                     "Sequencer-Mempool privat ist.", ws_host(self.url),
                                     msg["error"].get("message", msg["error"]))
                    elif rid in lookups:
                        self._check_pending_tx(msg.get("result"))
                        lookups.pop(rid, None)
                    continue

                params = msg.get("params", {})
                kind = subs.get(params.get("subscription"))
                result = params.get("result")
                if kind == "heads" and isinstance(result, dict):
                    self.latest_block = int(result["number"], 16)
                    self.blocks_seen += 1
                    self._new_block.set()
                    with self._block_cond:
                        self._block_cond.notify_all()
                elif kind == "pending":
                    self.pending_seen += 1
                    # Rate-Limit für Nachladen der Tx-Details
                    now = time.time()
                    if now - window_start >= 1:
                        window_start, window_count = now, 0
                    tx_hash = result if isinstance(result, str) else (result or {}).get("hash")
                    if isinstance(result, dict):  # manche Provider liefern gleich die ganze Tx
                        self._check_pending_tx(result)
                    elif tx_hash and window_count < self.MAX_LOOKUPS_PER_SEC:
                        window_count += 1
                        rid = next(ids)
                        lookups[rid] = tx_hash
                        await ws.send(json.dumps({"jsonrpc": "2.0", "id": rid,
                                                  "method": "eth_getTransactionByHash", "params": [tx_hash]}))

    def _check_pending_tx(self, tx: Optional[dict]) -> None:
        """Geht eine ausstehende Tx an einen bekannten DEX-Router? → mögliche Konkurrenz/Frontrunning."""
        if not tx or not tx.get("to"):
            return
        dex = self.routers.get(tx["to"].lower())
        if dex:
            self.dex_pending[dex] = self.dex_pending.get(dex, 0) + 1
            log.info("Pending-Swap auf %s erkannt: %s (von %s)", dex, tx.get("hash", "?")[:18],
                     str(tx.get("from", "?"))[:10])
