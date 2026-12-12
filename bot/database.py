"""SQLite-Speicherung und Logging-Einrichtung.

SQLite = eine komplette Datenbank in einer einzigen Datei (data/bot.sqlite),
ohne Server. Ideal für einen lokalen Bot. Die Datei ist per .gitignore ausgeschlossen.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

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

CREATE TABLE IF NOT EXISTS route_performance (
    route_hash        TEXT PRIMARY KEY,         -- Kennung: gleiche Pools + Richtung
    route             TEXT    NOT NULL,         -- lesbar, z. B. "uniswap_v3:fee 500[WETH→USDC] → …"
    route_type        TEXT    NOT NULL,         -- "direct" / "triangular"
    observations      INTEGER NOT NULL DEFAULT 0,  -- wie oft genau durchgerechnet
    profitable_count  INTEGER NOT NULL DEFAULT 0,
    avg_spread        REAL    NOT NULL DEFAULT 0,  -- Mittelwert Round-Trip-Spread (%)
    avg_profit        REAL    NOT NULL DEFAULT 0,  -- Mittelwert Quote-Netto (USD)
    best_profit       REAL,
    success_rate      REAL    NOT NULL DEFAULT 0,  -- profitable_count / observations
    last_seen         TEXT,
    last_profitable   TEXT
);

CREATE TABLE IF NOT EXISTS daily_summary (
    date              TEXT PRIMARY KEY,         -- YYYY-MM-DD (UTC)
    total_trades      INTEGER NOT NULL DEFAULT 0,
    successful_trades INTEGER NOT NULL DEFAULT 0,
    total_gas_spent   REAL    NOT NULL DEFAULT 0,  -- in ETH
    total_profit      REAL    NOT NULL DEFAULT 0   -- in USD
);

-- ───────────── v3: Liquidationen ─────────────

-- Eine Zeile pro Schuldposition. Dieselbe Adresse kann bei Aave UND in mehreren Morpho-Markets
-- Schulden haben → zusammengesetzter Schlüssel (market_id = '' bei Aave).
CREATE TABLE IF NOT EXISTS borrowers (
    address              TEXT NOT NULL,
    protocol             TEXT NOT NULL,          -- 'aave_v3' / 'morpho_blue'
    market_id            TEXT NOT NULL DEFAULT '',
    health_factor        REAL,                   -- NULL = noch nie geprüft oder keine Schulden
    total_collateral_usd REAL,
    total_debt_usd       REAL,
    last_checked         TEXT,
    watch_priority       TEXT NOT NULL DEFAULT 'normal',  -- 'high' = Watch-List
    PRIMARY KEY (address, protocol, market_id)
);

CREATE TABLE IF NOT EXISTS liquidations (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp            TEXT NOT NULL,
    protocol             TEXT NOT NULL,
    borrower             TEXT NOT NULL,
    market_id            TEXT NOT NULL DEFAULT '',
    collateral_token     TEXT,
    debt_token           TEXT,
    debt_repaid          REAL,                   -- in ganzen Tokens
    collateral_received  REAL,
    profit_usd           REAL,                   -- netto, nach Flash-Gebühr und Gas
    gas_cost_usd         REAL,
    flash_source         TEXT,                   -- 'aave' / 'balancer' / 'morpho'
    tx_hash              TEXT,
    status               TEXT,                   -- 'simulated', 'sim_reverted', 'success', 'reverted', 'pending'
    health_factor_before REAL,
    health_factor_after  REAL,
    note                 TEXT                    -- z. B. Revert-Grund
);
CREATE INDEX IF NOT EXISTS idx_liq_time ON liquidations(timestamp);

CREATE TABLE IF NOT EXISTS monitored_positions (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    protocol             TEXT NOT NULL,
    borrower             TEXT NOT NULL,
    market_id            TEXT NOT NULL DEFAULT '',
    health_factor        REAL,
    potential_profit_usd REAL,                   -- NULL = keine handelbare Route
    checked_at           TEXT NOT NULL,
    liquidatable         INTEGER NOT NULL DEFAULT 0
);

-- Fortschritt der Event-Suche, damit ein Neustart dort weitermacht
CREATE TABLE IF NOT EXISTS scan_state (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""


# Spalten, die in v2 dazugekommen sind → bestehende Datenbanken werden per ALTER TABLE erweitert
_OPPORTUNITY_V2_COLUMNS = {
    "route_type": "TEXT DEFAULT 'direct'",
    "num_hops": "INTEGER DEFAULT 2",
    "dexes_used": "TEXT",  # JSON-Array, z. B. ["uniswap_v3", "curve", "aerodrome"]
    "pool_liquidity": "REAL",  # Liquidität des kleinsten Pools der Route (USD)
    "gas_cost_usd": "REAL",
    "trade_size_usd": "REAL",
    "route_hash": "TEXT",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # timeout: Arbitrage- und Liquidations-Thread schreiben über getrennte Verbindungen
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row  # Zeilen wie Dicts ansprechbar: row["spread_pct"]
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Fehlende v2-Spalten ergänzen (alte Zeilen bleiben erhalten, neue Felder = NULL/Default)."""
        existing = {row["name"] for row in self.conn.execute("PRAGMA table_info(opportunities)")}
        with self.conn:
            for col, decl in _OPPORTUNITY_V2_COLUMNS.items():
                if col not in existing:
                    self.conn.execute(f"ALTER TABLE opportunities ADD COLUMN {col} {decl}")

    def close(self) -> None:
        self.conn.close()

    # ───────────── Schreiben ─────────────

    def log_opportunity(self, token_pair: str, route: str, dex_a_price: float, dex_b_price: float,
                        spread_pct: float, estimated_profit: Optional[float],
                        quoted_profit: Optional[float], is_profitable: bool,
                        route_type: str = "direct", num_hops: int = 2, dexes_used: Sequence[str] = (),
                        pool_liquidity: Optional[float] = None, gas_cost_usd: Optional[float] = None,
                        trade_size_usd: Optional[float] = None, route_hash: Optional[str] = None) -> None:
        """Speichert eine bewertete Route und aktualisiert ihre Statistik in route_performance."""
        now = _now().isoformat()
        # "?"-Platzhalter statt f-Strings → schützt vor SQL-Injection und Formatfehlern
        with self.conn:  # Transaktion: committet automatisch, rollt bei Fehler zurück
            self.conn.execute(
                "INSERT INTO opportunities (timestamp, token_pair, route, dex_a_price, dex_b_price, "
                "spread_pct, estimated_profit, quoted_profit, is_profitable, route_type, num_hops, "
                "dexes_used, pool_liquidity, gas_cost_usd, trade_size_usd, route_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, token_pair, route, dex_a_price, dex_b_price, spread_pct, estimated_profit,
                 quoted_profit, int(is_profitable), route_type, num_hops, json.dumps(list(dexes_used)),
                 pool_liquidity, gas_cost_usd, trade_size_usd, route_hash),
            )
            if route_hash:
                self._update_route_performance(route_hash, route, route_type, spread_pct,
                                               quoted_profit, is_profitable, now)

    def _update_route_performance(self, route_hash: str, route: str, route_type: str, spread_pct: float,
                                  profit: Optional[float], profitable: bool, now: str) -> None:
        """Laufende Mittelwerte: neu = alt + (wert − alt) / n  (ohne alle Werte speichern zu müssen)."""
        row = self.conn.execute("SELECT * FROM route_performance WHERE route_hash = ?", (route_hash,)).fetchone()
        p = profit if profit is not None else 0.0
        if row is None:
            self.conn.execute(
                "INSERT INTO route_performance (route_hash, route, route_type, observations, profitable_count, "
                "avg_spread, avg_profit, best_profit, success_rate, last_seen, last_profitable) "
                "VALUES (?,?,?,1,?,?,?,?,?,?,?)",
                (route_hash, route, route_type, int(profitable), spread_pct, p, profit,
                 float(profitable), now, now if profitable else None),
            )
            return
        n = row["observations"] + 1
        wins = row["profitable_count"] + int(profitable)
        best = row["best_profit"] if profit is None else max(row["best_profit"] or profit, profit)
        self.conn.execute(
            "UPDATE route_performance SET observations=?, profitable_count=?, avg_spread=?, avg_profit=?, "
            "best_profit=?, success_rate=?, last_seen=?, last_profitable=COALESCE(?, last_profitable) "
            "WHERE route_hash=?",
            (n, wins, row["avg_spread"] + (spread_pct - row["avg_spread"]) / n,
             row["avg_profit"] + (p - row["avg_profit"]) / n, best, wins / n, now,
             now if profitable else None, route_hash),
        )

    def promising_routes(self, limit: int = 20) -> Dict[str, float]:
        """"Lernen" aus der Historie: Routen, die schon profitabel waren oder knapp dran sind.

        Returns:
            route_hash → Score (höher = vielversprechender). Der Bot rechnet diese Routen
            bevorzugt durch, auch wenn ihr Spread gerade nicht unter den besten ist.
        """
        rows = self.conn.execute(
            "SELECT route_hash, success_rate, best_profit FROM route_performance "
            "WHERE profitable_count > 0 OR best_profit > -1.0 "
            "ORDER BY success_rate DESC, best_profit DESC LIMIT ?", (limit,),
        ).fetchall()
        return {r["route_hash"]: r["success_rate"] * 100 + (r["best_profit"] or 0) for r in rows}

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

    # ───────────── v3: Liquidationen ─────────────

    def add_borrowers(self, keys: Iterable[Tuple[str, str, str]]) -> None:
        """keys = (protocol, address, market_id); bereits bekannte werden ignoriert."""
        with self.conn:
            self.conn.executemany("INSERT OR IGNORE INTO borrowers (protocol, address, market_id) VALUES (?,?,?)",
                                  list(keys))

    def update_borrowers(self, rows: Iterable[Tuple[Optional[float], float, float, str, str, str, str]]) -> None:
        """rows = (hf, collateral_usd, debt_usd, priority, protocol, address, market_id)"""
        now = _now().isoformat()
        with self.conn:
            self.conn.executemany(
                "UPDATE borrowers SET health_factor=?, total_collateral_usd=?, total_debt_usd=?, "
                "watch_priority=?, last_checked=? WHERE protocol=? AND address=? AND market_id=?",
                [(hf, coll, debt, prio, now, proto, addr, mid) for hf, coll, debt, prio, proto, addr, mid in rows])

    def load_borrowers(self, protocol: str) -> List[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM borrowers WHERE protocol = ?", (protocol,)).fetchall()

    def get_state(self, key: str) -> Optional[int]:
        row = self.conn.execute("SELECT value FROM scan_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_state(self, key: str, value: int) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO scan_state (key, value) VALUES (?,?) "
                              "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def log_monitored(self, protocol: str, borrower: str, market_id: str, health_factor: float,
                      potential_profit_usd: Optional[float], liquidatable: bool) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO monitored_positions (protocol, borrower, market_id, health_factor, "
                "potential_profit_usd, checked_at, liquidatable) VALUES (?,?,?,?,?,?,?)",
                (protocol, borrower, market_id, health_factor, potential_profit_usd, _now().isoformat(),
                 int(liquidatable)))

    _LIQ_COLUMNS = ("protocol", "borrower", "market_id", "collateral_token", "debt_token", "debt_repaid",
                    "collateral_received", "profit_usd", "gas_cost_usd", "flash_source", "tx_hash", "status",
                    "health_factor_before", "health_factor_after", "note")

    def log_liquidation(self, **values) -> int:
        """Neue Zeile in liquidations; gibt die id zurück (für spätere Updates)."""
        cols = [c for c in self._LIQ_COLUMNS if c in values]
        if len(cols) != len(values):
            raise ValueError(f"Unbekannte Spalten: {set(values) - set(cols)}")
        with self.conn:
            cur = self.conn.execute(
                f"INSERT INTO liquidations (timestamp, {', '.join(cols)}) VALUES (?{',?' * len(cols)})",
                (_now().isoformat(), *(values[c] for c in cols)))
        return int(cur.lastrowid)

    def update_liquidation(self, row_id: int, **values) -> None:
        if set(values) - set(self._LIQ_COLUMNS):
            raise ValueError(f"Unbekannte Spalten: {set(values) - set(self._LIQ_COLUMNS)}")
        with self.conn:
            self.conn.execute(f"UPDATE liquidations SET {', '.join(c + '=?' for c in values)} WHERE id=?",
                              (*values.values(), row_id))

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
