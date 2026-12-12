"""Borrower-Discovery: findet alle Adressen mit Schulden über Events.

Ein getLogs-Request deckt beide Protokolle ab. Gesucht wird in zwei Richtungen:
* vorwärts  – neue Blöcke seit dem letzten Lauf (liefert auch das Signal "diese Position hat sich
  gerade geändert, sofort neu prüfen")
* rückwärts – die Historie, neueste zuerst; pro Durchgang nur ein paar Stücke, damit der Bot
  sofort nutzbar ist. Fortschritt steht in scan_state → ein Neustart macht dort weiter.

Grenze öffentlicher RPCs (2026-12-12): Logs älter als ~31 Tage (Block ~56 Mio.) gibt es nur mit
Archiv-Zugang. Borrower, die seitdem weder geliehen noch getilgt haben, fehlen dann.
"""
from __future__ import annotations

import logging
from typing import List, Optional, Set, Tuple

from web3 import Web3

from config import BotSettings
from database import Database

log = logging.getLogger(__name__)

Key = Tuple[str, str, str]  # (protocol, borrower, market_id)

AAVE_DEPLOY_BLOCK = 2_357_000  # Aave V3 auf Base (August 2023)
MORPHO_DEPLOY_BLOCK = 13_977_000  # Morpho Blue auf Base (Mai 2024)


def _topic(signature: str) -> str:
    return Web3.to_hex(Web3.keccak(text=signature))


# topic0 → (Protokoll, Index des Borrower-Topics)
EVENTS = {
    _topic("Borrow(address,address,address,uint256,uint8,uint256,uint16)"): ("aave_v3", 2),  # onBehalfOf
    _topic("Repay(address,address,address,uint256,bool)"): ("aave_v3", 2),
    _topic("Borrow(bytes32,address,address,address,uint256,uint256)"): ("morpho_blue", 2),  # onBehalf
    _topic("Repay(bytes32,address,address,uint256,uint256)"): ("morpho_blue", 3),
}


def parse_log(entry) -> Optional[Key]:
    topics = [Web3.to_hex(t) for t in entry["topics"]]
    protocol, idx = EVENTS.get(topics[0], (None, 0))
    if protocol is None or len(topics) <= idx:
        return None
    borrower = Web3.to_checksum_address("0x" + topics[idx][-40:])
    return protocol, borrower, topics[1] if protocol == "morpho_blue" else ""


class BorrowerDiscovery:
    MIN_CHUNK, START_CHUNK, MAX_CHUNK = 500, 10_000, 50_000
    BACKFILL_MAX_FAILS = 3

    def __init__(self, w3: Web3, settings: BotSettings, db: Database):
        """w3 sollte ein EIGENER Provider sein: abgelehnte Log-Abfragen lassen sonst auch die
        zeitkritischen Health-Checks auf einen schlechteren RPC ausweichen."""
        self.w3, self.settings, self.db = w3, settings, db
        self.addresses = []
        if "aave_v3" in settings.liquidation_protocols:
            self.addresses.append(settings.net.aave_pool)
        if "morpho_blue" in settings.liquidation_protocols:
            self.addresses.append(settings.morpho_address)
        self.chunk = self.START_CHUNK
        self.forward = db.get_state("scan_forward")
        self.backward = db.get_state("scan_backward")
        self._backfill_fails = 0
        self.backfill_done = False

    def _fetch(self, lo: int, hi: int) -> Set[Key]:
        logs = self.w3.eth.get_logs({"address": self.addresses, "topics": [list(EVENTS)],
                                     "fromBlock": lo, "toBlock": hi})
        return {k for k in map(parse_log, logs) if k}

    def _save(self, keys: Set[Key], name: str, value: int) -> None:
        self.db.add_borrowers(keys)  # erst die Daten, dann der Fortschritt
        self.db.set_state(name, value)

    def scan_forward(self, head: int) -> Set[Key]:
        """Neue Blöcke bis `head`. Wirft bei RPC-Fehlern; bereits gelesene Stücke sind gespeichert."""
        if self.forward is None:
            self.forward = self.backward = head
            self.db.set_state("scan_forward", head)
            self.db.set_state("scan_backward", head)
            return set()
        found: Set[Key] = set()
        while self.forward < head:
            hi = min(self.forward + self.chunk, head)
            try:
                keys = self._fetch(self.forward + 1, hi)
            except Exception:
                if self.chunk <= self.MIN_CHUNK:
                    raise
                self.chunk = max(self.MIN_CHUNK, self.chunk // 4)  # evtl. Bereich zu groß für diesen RPC
                continue
            self._save(keys, "scan_forward", hi)
            self.forward = hi
            found |= keys
        return found

    @property
    def backfill_floor(self) -> int:
        lookback = self.settings.borrower_lookback_blocks
        deployed = min(AAVE_DEPLOY_BLOCK if "aave_v3" in self.settings.liquidation_protocols else 10**12,
                       MORPHO_DEPLOY_BLOCK if "morpho_blue" in self.settings.liquidation_protocols else 10**12)
        return deployed if lookback <= 0 else max(deployed, (self.forward or 0) - lookback)

    def scan_backward(self, max_chunks: int) -> Set[Key]:
        found: Set[Key] = set()
        for _ in range(max_chunks):
            if self.backfill_done or self.backward is None:
                break
            floor = self.backfill_floor
            if self.backward <= floor:
                self.backfill_done = True
                log.info("Borrower-Historie vollständig bis Block %d", self.backward)
                break
            lo = max(floor, self.backward - self.chunk)
            try:
                keys = self._fetch(lo, self.backward)
            except Exception as exc:
                self.chunk = max(self.MIN_CHUNK, self.chunk // 4)
                self._backfill_fails += 1
                if self._backfill_fails >= self.BACKFILL_MAX_FAILS:
                    self.backfill_done = True
                    log.warning("Borrower-Historie endet bei Block %d (%s). Ältere, seitdem inaktive Borrower "
                                "fehlen – dafür wäre ein Archiv-RPC nötig. Neuer Versuch beim nächsten Start.",
                                self.backward, type(exc).__name__)
                break
            self._backfill_fails = 0
            self._save(keys, "scan_backward", lo)
            self.backward = lo
            self.chunk = min(self.MAX_CHUNK, self.chunk * 2)
            found |= keys
        return found


def keys_for(keys: Set[Key], protocol: str) -> List[Key]:
    return [k for k in keys if k[0] == protocol]
