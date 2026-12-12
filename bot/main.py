"""Bot-Hauptschleife: Preise abfragen → Opportunities finden → Profit rechnen → loggen.
Parallel dazu (v3): Liquidationen auf Aave V3 und Morpho Blue, siehe liquidation/engine.py.

Start (aus dem Projekt-Root, venv aktiviert):
    python bot/main.py              # Endlosschleife, Ctrl+C beendet sauber
    python bot/main.py --once       # genau ein Scan (gut zum Testen)
    python bot/main.py --debug      # zusätzlich alle Preise im Log
    python bot/main.py --liquidation-only   # ohne Arbitrage-Scanner (schont den RPC)

⚠️ Standardmäßig handelt dieser Bot NICHT, er protokolliert nur, was profitabel WÄRE.
   Der Arbitrage-Teil sendet nie Transaktionen. Das Liquidations-Modul sendet nur, wenn
   LIQUIDATION_DRY_RUN=false UND LIQUIDATION_CONTRACT_ADDRESS UND der Key des Owners gesetzt sind.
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
from typing import Optional

# Das macOS-System-Python ist mit LibreSSL gebaut → urllib3 warnt bei jedem Start.
# Funktioniert trotzdem; wir blenden die Warnung aus, damit die Ausgabe lesbar bleibt.
warnings.filterwarnings("ignore", message=".*urllib3 v2 only supports OpenSSL.*")

# Damit "python bot/main.py" und "python -m bot.main" beide funktionieren
sys.path.insert(0, str(Path(__file__).resolve().parent))

from web3 import Web3  # noqa: E402

from config import PAIRS, RPC_FALLBACKS, TOKENS, BotSettings  # noqa: E402
from database import Database, setup_logging  # noqa: E402
from dex_registry import DexRegistry  # noqa: E402
from liquidation.engine import LiquidationEngine  # noqa: E402
from price_monitor import PriceMonitor  # noqa: E402
from profit_calculator import ProfitCalculator  # noqa: E402
from rpc import FailoverHTTPProvider  # noqa: E402
from triangular import TriangularScanner  # noqa: E402
from ws_monitor import WsMonitor, ws_host  # noqa: E402

log = logging.getLogger("bot")


class Stats:
    def __init__(self) -> None:
        self.started = time.time()
        self.scans = 0
        self.opportunities = 0
        self.triangular = 0
        self.profitable = 0
        self.errors = 0
        self.best_spread = 0.0
        self.best_spread_desc = "-"

    def report(self, best_seen: tuple, ws: Optional[WsMonitor] = None) -> str:
        runtime = time.time() - self.started
        ws_line = ""
        if ws is not None:
            pending = ("nicht verfügbar" if ws.pending_supported is False
                       else f"{ws.pending_seen} gesehen, DEX-Swaps: {ws.dex_pending or 0}")
            ws_line = (f"WebSocket: {ws.blocks_seen} Blöcke empfangen, {ws.reconnects} Neuverbindungen, "
                       f"Pending-Tx: {pending}\n")
        best_val, best_desc = (self.best_spread, self.best_spread_desc) if self.opportunities else best_seen
        return (
            "\n══════════════ Statistik ══════════════\n"
            f"Laufzeit: {runtime:.0f}s, {self.scans} Scans, {self.errors} Fehler\n"
            f"{ws_line}"
            f"{self.opportunities} Opportunities gefunden ({self.triangular} dreieckig), "
            f"{self.profitable} davon profitabel, "
            f"bester Spread: {best_val:.4f}%\n"
            f"  ↳ {best_desc}\n"
            "═══════════════════════════════════════"
        )


def connect(settings: BotSettings) -> Web3:
    net = settings.net
    urls = [net.rpc_url] + ([u for u in RPC_FALLBACKS if u != net.rpc_url] if settings.network == "mainnet" else [])
    provider = FailoverHTTPProvider(urls)
    w3 = Web3(provider)
    try:
        chain_id = w3.eth.chain_id
    except Exception as exc:
        raise ConnectionError(f"Keine Verbindung zu {net.name} (alle {len(urls)} RPCs gestört): {exc}") from exc
    if chain_id != net.chain_id:
        raise ConnectionError(f"Falsche Chain: erwartet {net.chain_id}, RPC liefert {chain_id}")
    log.info("Verbunden mit %s (Chain %d) über %s (+%d Ausweich-RPCs) – Block %d",
             net.name, chain_id, provider.current_host, len(urls) - 1, w3.eth.block_number)
    if net.using_public_rpc:
        log.warning("Nutze öffentlichen RPC (rate-limitiert). Für Dauerbetrieb BASE_RPC_URL in .env setzen.")
    return w3


def scan_once(monitor: PriceMonitor, tri: Optional[TriangularScanner], calc: ProfitCalculator,
              db: Database, settings: BotSettings, stats: Stats, stop: threading.Event) -> None:
    stats.scans += 1
    calc.begin_scan()
    t0 = time.time()

    # Tägliches Gas-Budget – relevant, sobald echte Trades dazukommen
    spent = db.gas_spent_today()
    budget_ok = spent < settings.daily_gas_limit_eth
    if not budget_ok:
        log.warning("Tages-Gasbudget erschöpft (%.5f / %.5f ETH) – Trades wären gesperrt.",
                    spent, settings.daily_gas_limit_eth)

    # 1) Direkte Routen (holt dabei die Testkurse aller Pools)
    opportunities = monitor.find_opportunities()
    n_direct = len(opportunities)
    # 2) Dreiecke – nutzt dieselben Testkurse, kostet keine zusätzlichen RPC-Aufrufe
    if tri is not None:
        for opp in tri.find_opportunities(monitor.last_rates):
            monitor.consider(opp, opportunities)
    log.info("Scan #%d: %d liquide Pools in %.1fs | Routen mit Round-Trip > %.3f%%: %d direkt, %d dreieckig",
             stats.scans, monitor.last_pool_count, time.time() - t0, settings.min_spread_pct,
             n_direct, len(opportunities) - n_direct)
    if not opportunities:
        best, desc = monitor.best_spread_seen
        log.info("   bisher beste Route: %.4f%% – %s", best, desc)
        return

    # 3) Reihenfolge: Routen, die laut Historie schon profitabel waren, zuerst ("Lernen"),
    #    dann nach Spread. Nur die besten N genau durchrechnen (jede Rechnung kostet RPC).
    promising = db.promising_routes()
    opportunities.sort(key=lambda o: (promising.get(o.route_hash, float("-inf")), o.spread_pct), reverse=True)
    for opp in opportunities[: settings.max_opps_per_scan]:
        if stop.is_set():  # Ctrl+C während des Scans → nicht erst alle durchrechnen
            break
        stats.opportunities += 1
        stats.triangular += opp.route_type == "triangular"
        if opp.spread_pct > stats.best_spread:
            stats.best_spread, stats.best_spread_desc = opp.spread_pct, opp.description
        try:
            profit = calc.calculate(opp)
        except Exception as exc:
            stats.errors += 1
            log.warning("Profit-Rechnung für %s fehlgeschlagen: %s", opp.description, exc)
            continue

        db.log_opportunity(
            token_pair=opp.pair_name,
            route=profit.route,
            dex_a_price=opp.hops[0].rate,  # Kurs erster Hop (Testgröße)
            dex_b_price=opp.hops[-1].rate,  # Kurs letzter Hop
            spread_pct=opp.spread_pct,
            estimated_profit=profit.net_profit_usd,
            quoted_profit=profit.quoted_net_profit_usd,
            is_profitable=profit.is_profitable,
            route_type=opp.route_type,
            num_hops=len(opp.hops),
            dexes_used=opp.dexes,
            pool_liquidity=opp.min_liquidity_usd,
            gas_cost_usd=profit.gas_cost_usd,
            trade_size_usd=profit.trade_size_usd,
            route_hash=opp.route_hash,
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
    parser.add_argument("--liquidation-only", action="store_true", help="nur Liquidationen, keine Arbitrage")
    args = parser.parse_args()

    settings = BotSettings()
    setup_logging(settings.log_file, logging.DEBUG if args.debug else logging.INFO)
    log.info("Starte Bot | Netz=%s | %d Paare | MIN_SPREAD=%.3f%% | Mindestprofit=max(%.2f$, %.2f%%) | "
             "Größe %.0f–%.0f$ (max. %.1f%% Pool) | min. Pool-Liquidität=%.0f$ | Dreiecke=%s | Intervall=%ss",
             settings.network, len(PAIRS), settings.min_spread_pct, settings.min_profit_usd,
             settings.min_profit_pct, settings.min_trade_usd, settings.max_trade_usd,
             settings.max_pool_impact_pct, settings.min_pool_liquidity_usd,
             "an" if settings.enable_triangular else "aus", settings.polling_interval)

    # ── Graceful Shutdown ──
    # Ctrl+C sendet SIGINT. Statt den Bot mitten in einer DB-Schreiboperation abzuwürgen,
    # setzen wir nur ein Flag; die Schleife beendet sich nach dem aktuellen Schritt.
    stop = threading.Event()

    ws: Optional[WsMonitor] = None
    engine: Optional[LiquidationEngine] = None
    want_liquidation = settings.enable_liquidation or args.liquidation_only

    def handle_signal(signum, _frame):
        if stop.is_set():  # zweites Ctrl+C → sofort hart beenden
            raise KeyboardInterrupt
        log.info("Signal %s empfangen – beende nach aktuellem Scan …", signal.Signals(signum).name)
        stop.set()
        if ws is not None:
            ws.stop()  # weckt eine Hauptschleife, die auf den nächsten Block wartet

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    stats = Stats()
    db = Database(settings.db_path)
    monitor = None
    try:
        w3 = connect(settings)
        if not settings.net.aerodrome_factory:
            raise RuntimeError(f"Preis-Monitoring nur auf Base Mainnet (NETWORK=mainnet) – {settings.net.name} "
                               "hat kaum DEX-Liquidität. Mainnet nur LESEN ist kostenlos und ungefährlich.")
        if args.liquidation_only:
            engine = LiquidationEngine(w3, settings, None, stop)
            if args.once:
                engine.run_once()
                return 0
            if settings.use_websocket:
                ws = engine.ws = WsMonitor(settings.ws_url, {}, watch_pending=False)
                ws.start()
            engine.start()
            while not stop.wait(1):
                pass
            return 0
        registry = DexRegistry(w3, settings)
        log.info("Aktive DEXes: %s – suche Pools (beim ersten Start über öffentlichen RPC ~2 min) …",
                 ", ".join(registry.adapters))
        t0 = time.time()
        counts = registry.warm_up([(TOKENS[p.token_a], TOKENS[p.token_b]) for p in PAIRS])
        log.info("Pools gefunden in %.0fs: %s", time.time() - t0,
                 ", ".join(f"{dex}={n}" for dex, n in counts.items()))
        monitor = PriceMonitor(registry, settings)
        tri = TriangularScanner(PAIRS, settings.max_hops) if settings.enable_triangular else None
        calc = ProfitCalculator(w3, registry, settings)
        log.info("Flash-Loan-Gebühr: Aave %d bps, Balancer %s (FLASH_SOURCE=%s) | WETH ≈ %.2f $ | Gas-Schätzung: %s",
                 calc.flash_premium_bps,
                 f"{calc.balancer_fee_bps:g} bps" if calc.balancer_fee_bps is not None else "aus",
                 settings.flash_source, registry.usd_price("WETH"),
                 "eth_estimateGas" if calc.arb else "Gas-Modell pro DEX (kein ARB_CONTRACT_ADDRESS)")

        if settings.use_websocket and not args.once:
            ws = WsMonitor(settings.ws_url, registry.router_addresses(), settings.watch_pending)
            ws.start()
            log.info("Modus: WebSocket (%s) – Scan bei neuem Block, Fallback Polling alle %ss",
                     ws_host(settings.ws_url), settings.polling_interval)
        else:
            log.info("Modus: Polling alle %ss", settings.polling_interval)

        if want_liquidation and not args.once:
            engine = LiquidationEngine(w3, settings, ws, stop)
            engine.start()

        while not stop.is_set():
            scan_started = time.time()
            try:
                scan_once(monitor, tri, calc, db, settings, stats, stop)
            except Exception as exc:  # z. B. RPC-Timeout – Bot soll weiterlaufen
                stats.errors += 1
                log.error("Scan fehlgeschlagen: %s", exc)
            if args.once:
                break
            if ws is None:
                stop.wait(settings.polling_interval)  # schläft, wacht aber bei Ctrl+C sofort auf
                continue
            # Mindestabstand einhalten, dann auf den nächsten Block warten. Kamen während des
            # Scans schon Blöcke, geht es sofort weiter (nur der neueste zählt).
            stop.wait(max(0.0, settings.min_scan_interval - (time.time() - scan_started)))
            if not stop.is_set() and not ws.wait_for_block(settings.polling_interval):
                log.info("Kein Block per WebSocket seit %ss – Polling-Fallback (verbunden: %s)",
                         settings.polling_interval, ws.connected)
    except Exception as exc:
        log.error("Start fehlgeschlagen: %s", exc)
        return 1
    finally:
        db.close()
        stop.set()
        if ws is not None:
            ws.stop()
        if engine is not None:
            engine.join()
            print(engine.report())
        print(stats.report(monitor.best_spread_seen if monitor else (0.0, "-"), ws))
        log.info("Bot beendet. Log: %s | DB: %s", settings.log_file, settings.db_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
