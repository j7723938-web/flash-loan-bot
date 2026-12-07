"""SQLite-Speicherung und Logging-Einrichtung.

SQLite = eine komplette Datenbank in einer einzigen Datei (data/bot.sqlite),
ohne Server. Ideal für einen lokalen Bot. Die Datei ist per .gitignore ausgeschlossen.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunities (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp        TEXT    NOT NULL,          -- ISO-8601, UTC
    token_pair       TEXT    NOT NULL,          -- z. B. "WETH/USDC"
    route            TEXT,                      -- z. B. "Uni→Aero [Uni fee 500 | Aero volatile]"
    dex_a_price      REAL    NOT NULL,          -- Uniswap-Kurs (token_b pro token_a)
    dex_b_price      REAL    NOT NULL,          -- Aerodrome-Kurs
    spread_pct       REAL    NOT NULL,
    estimated_profit REAL,                      -- Netto (Modell) in USD
    quoted_profit    REAL,                      -- Netto (Quote) in USD
    is_profitable    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_opp_time ON opportunities(timestamp);

CREATE TABLE IF NOT EXISTS trades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp    TEXT    NOT NULL,
    token_pair   TEXT    NOT NULL,
    tx_hash      TEXT    UNIQUE,
    gas_used     INTEGER,
    gas_cost     REAL,                          -- in ETH
    gross_profit REAL,                          -- in USD
    net_profit   REAL,                          -- in USD
    success      INTEGER NOT NULL               -- 1 = ok, 0 = revertet
);

CREATE TABLE IF NOT EXISTS daily_summary (
    date              TEXT PRIMARY KEY,         -- YYYY-MM-DD (UTC)
    total_trades      INTEGER NOT NULL DEFAULT 0,
    successful_trades INTEGER NOT NULL DEFAULT 0,
    total_gas_spent   REAL    NOT NULL DEFAULT 0,  -- in ETH
    total_profit      REAL    NOT NULL DEFAULT 0   -- in USD
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row  # Zeilen wie Dicts ansprechbar: row["spread_pct"]
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ───────────── Schreiben ─────────────

    def log_opportunity(self, token_pair: str, route: str, dex_a_price: float, dex_b_price: float,
                        spread_pct: float, estimated_profit: Optional[float],
                        quoted_profit: Optional[float], is_profitable: bool) -> None:
        # "?"-Platzhalter statt f-Strings → schützt vor SQL-Injection und Formatfehlern
        with self.conn:  # Transaktion: committet automatisch, rollt bei Fehler zurück
            self.conn.execute(
                "INSERT INTO opportunities (timestamp, token_pair, route, dex_a_price, dex_b_price, "
                "spread_pct, estimated_profit, quoted_profit, is_profitable) VALUES (?,?,?,?,?,?,?,?,?)",
                (_now().isoformat(), token_pair, route, dex_a_price, dex_b_price, spread_pct,
                 estimated_profit, quoted_profit, int(is_profitable)),
            )

    def log_trade(self, token_pair: str, tx_hash: str, gas_used: int, gas_cost_eth: float,
                  gross_profit: float, net_profit: float, success: bool) -> None:
        """Speichert einen Trade und aktualisiert die Tagesstatistik (wird ab Live-Trading genutzt)."""
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO trades (timestamp, token_pair, tx_hash, gas_used, gas_cost, gross_profit, "
                "net_profit, success) VALUES (?,?,?,?,?,?,?,?)",
                (now.isoformat(), token_pair, tx_hash, gas_used, gas_cost_eth, gross_profit, net_profit,
                 int(success)),
            )
            # UPSERT: Zeile für heute anlegen oder hochzählen
            self.conn.execute(
                """INSERT INTO daily_summary (date, total_trades, successful_trades, total_gas_spent, total_profit)
                   VALUES (?, 1, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET
                     total_trades      = total_trades + 1,
                     successful_trades = successful_trades + excluded.successful_trades,
                     total_gas_spent   = total_gas_spent + excluded.total_gas_spent,
                     total_profit      = total_profit + excluded.total_profit""",
                (now.date().isoformat(), int(success), gas_cost_eth, net_profit if success else 0.0),
            )

    # ───────────── Lesen ─────────────

    def gas_spent_today(self) -> float:
        row = self.conn.execute(
            "SELECT total_gas_spent FROM daily_summary WHERE date = ?", (_now().date().isoformat(),)
        ).fetchone()
        return row["total_gas_spent"] if row else 0.0

    def daily_summary(self, date: Optional[str] = None) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM daily_summary WHERE date = ?", (date or _now().date().isoformat(),)
        ).fetchone()
        return dict(row) if row else None


def setup_logging(log_file: Path, level: int = logging.INFO) -> None:
    """Logs gleichzeitig in die Konsole und in eine Datei (rotierend: max. 5 × 5 MB)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    file_handler = RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers[:] = [file_handler, console]
    # web3/urllib3 sind sonst sehr gesprächig
    for noisy in ("web3", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
