"""Bot-Hauptschleife: Preise abfragen → Opportunities finden → Profit rechnen → loggen.

Start (aus dem Projekt-Root, venv aktiviert):
    python bot/main.py              # Endlosschleife, Ctrl+C beendet sauber
    python bot/main.py --once       # genau ein Scan (gut zum Testen)
    python bot/main.py --debug      # zusätzlich alle Preise im Log

⚠️ Dieser Bot handelt NICHT. Er liest nur Mainnet-Daten (kostenlos, ohne Risiko)
   und protokolliert, was profitabel WÄRE.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
import warnings
from pathlib import Path

# Das macOS-System-Python ist mit LibreSSL gebaut → urllib3 warnt bei jedem Start.
# Funktioniert trotzdem; wir blenden die Warnung aus, damit die Ausgabe lesbar bleibt.
warnings.filterwarnings("ignore", message=".*urllib3 v2 only supports OpenSSL.*")

# Damit "python bot/main.py" und "python -m bot.main" beide funktionieren
sys.path.insert(0, str(Path(__file__).resolve().parent))

from web3 import Web3  # noqa: E402

from config import PAIRS, BotSettings  # noqa: E402
from database import Database, setup_logging  # noqa: E402
from price_monitor import PriceMonitor  # noqa: E402
from profit_calculator import ProfitCalculator  # noqa: E402

log = logging.getLogger("bot")


class Stats:
    def __init__(self) -> None:
        self.started = time.time()
        self.scans = 0
        self.opportunities = 0
        self.profitable = 0
        self.errors = 0
        self.best_spread = 0.0
        self.best_spread_desc = "-"

    def report(self, best_seen: tuple) -> str:
        runtime = time.time() - self.started
        best_val, best_desc = (self.best_spread, self.best_spread_desc) if self.opportunities else best_seen
        return (
            "\n══════════════ Statistik ══════════════\n"
            f"Laufzeit: {runtime:.0f}s, {self.scans} Scans, {self.errors} Fehler\n"
            f"{self.opportunities} Opportunities gefunden, {self.profitable} davon profitabel, "
            f"bester Spread: {best_val:.4f}%\n"
            f"  ↳ {best_desc}\n"
            "═══════════════════════════════════════"
        )


def connect(settings: BotSettings) -> Web3:
    net = settings.net
    w3 = Web3(Web3.HTTPProvider(net.rpc_url, request_kwargs={"timeout": 15}))
    # Nur Host zeigen – in der URL steckt bei Alchemy der API-Key!
    host = net.rpc_url.split("/")[2] if "//" in net.rpc_url else "?"
    if not w3.is_connected():
        raise ConnectionError(f"Keine Verbindung zu {net.name} über {host}. RPC-URL in .env prüfen.")
    chain_id = w3.eth.chain_id
    if chain_id != net.chain_id:
        raise ConnectionError(f"Falsche Chain: erwartet {net.chain_id}, RPC liefert {chain_id}")
    log.info("Verbunden mit %s (Chain %d) über %s – Block %d", net.name, chain_id, host, w3.eth.block_number)
    if net.using_public_rpc:
        log.warning("Nutze öffentlichen RPC (rate-limitiert). Für Dauerbetrieb BASE_RPC_URL in .env setzen.")
    return w3


def scan_once(monitor: PriceMonitor, calc: ProfitCalculator, db: Database,
              settings: BotSettings, stats: Stats, stop: threading.Event) -> None:
    stats.scans += 1
    calc.begin_scan()

    # Tägliches Gas-Budget – relevant, sobald echte Trades dazukommen
    spent = db.gas_spent_today()
    budget_ok = spent < settings.daily_gas_limit_eth
    if not budget_ok:
        log.warning("Tages-Gasbudget erschöpft (%.5f / %.5f ETH) – Trades wären gesperrt.",
                    spent, settings.daily_gas_limit_eth)

    opportunities = monitor.find_opportunities()
    if not opportunities:
        best, desc = monitor.best_spread_seen
        log.info("Scan #%d: keine Opportunity > %.3f%% (bisher bester Spread %.4f%%)",
                 stats.scans, settings.min_spread_pct, best)
        return

    for opp in opportunities:
        if stop.is_set():  # Ctrl+C während des Scans → nicht erst alle durchrechnen
            break
        stats.opportunities += 1
        if opp.spread_pct > stats.best_spread:
            stats.best_spread, stats.best_spread_desc = opp.spread_pct, opp.description
        try:
            profit = calc.calculate(opp)
        except Exception as exc:
            stats.errors += 1
            log.warning("Profit-Rechnung für %s fehlgeschlagen: %s", opp.pair.name, exc)
            continue

        db.log_opportunity(
            token_pair=opp.pair.name,
            route=profit.route,
            dex_a_price=opp.uniswap.price,
            dex_b_price=opp.aerodrome.price,
            spread_pct=opp.spread_pct,
            estimated_profit=profit.net_profit_usd,
            quoted_profit=profit.quoted_net_profit_usd,
            is_profitable=profit.is_profitable,
        )

        if profit.is_profitable:
            stats.profitable += 1
            log.info("💰 PROFITABEL (nur geloggt, KEIN Trade): %s", profit.summary())
            if not budget_ok:
                log.info("   (wäre wegen Gas-Budget ohnehin übersprungen worden)")
        else:
            log.info("Opportunity: %s → %s", profit.summary(), profit.reason)


def main() -> int:
    parser = argparse.ArgumentParser(description="Flash-Loan-Arbitrage-Monitor für Base")
    parser.add_argument("--once", action="store_true", help="nur einen Scan ausführen")
    parser.add_argument("--debug", action="store_true", help="alle Preise loggen")
    args = parser.parse_args()

    settings = BotSettings()
    setup_logging(settings.log_file, logging.DEBUG if args.debug else logging.INFO)
    log.info("Starte Bot | Netz=%s | Paare=%s | MIN_SPREAD=%.3f%% | MIN_PROFIT=%.2f$ | Volumen=%.0f$ | Intervall=%ss",
             settings.network, ", ".join(p.name for p in PAIRS), settings.min_spread_pct,
             settings.min_profit_usd, settings.trade_size_usd, settings.polling_interval)

    # ── Graceful Shutdown ──
    # Ctrl+C sendet SIGINT. Statt den Bot mitten in einer DB-Schreiboperation abzuwürgen,
    # setzen wir nur ein Flag; die Schleife beendet sich nach dem aktuellen Schritt.
    stop = threading.Event()

    def handle_signal(signum, _frame):
        if stop.is_set():  # zweites Ctrl+C → sofort hart beenden
            raise KeyboardInterrupt
        log.info("Signal %s empfangen – beende nach aktuellem Scan …", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    stats = Stats()
    db = Database(settings.db_path)
    monitor = None
    try:
        w3 = connect(settings)
        monitor = PriceMonitor(w3, settings)
        calc = ProfitCalculator(w3, monitor, settings)
        log.info("Aave-Flash-Loan-Gebühr: %d bps | WETH ≈ %.2f $ | Gas-Schätzung: %s",
                 calc.flash_premium_bps, monitor.usd_price("WETH"),
                 "eth_estimateGas" if calc.arb else f"Standardwert {settings.default_gas_units} (kein ARB_CONTRACT_ADDRESS)")

        while not stop.is_set():
            try:
                scan_once(monitor, calc, db, settings, stats, stop)
            except Exception as exc:  # z. B. RPC-Timeout – Bot soll weiterlaufen
                stats.errors += 1
                log.error("Scan fehlgeschlagen: %s", exc)
            if args.once:
                break
            stop.wait(settings.polling_interval)  # schläft, wacht aber bei Ctrl+C sofort auf
    except Exception as exc:
        log.error("Start fehlgeschlagen: %s", exc)
        return 1
    finally:
        db.close()
        print(stats.report(monitor.best_spread_seen if monitor else (0.0, "-")))
        log.info("Bot beendet. Log: %s | DB: %s", settings.log_file, settings.db_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
