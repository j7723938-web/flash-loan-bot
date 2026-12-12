"""End-to-End-Probe gegen Base Mainnet (nur Lesen, sendet nichts):

    .venv/bin/python tests/live_simulation.py [pfad/zur/bot.sqlite] [anzahl]

Nimmt echte Positionen aus der Watch-List und tut so, als wäre der Oracle-Preis ihres Collaterals so weit
gefallen, dass sie liquidierbar sind (State-Override nur innerhalb von eth_call). Dann läuft der normale Weg:
Kandidaten → Swap-Route → Simulation des echten Contract-Codes. Verglichen wird die Vorhersage des Bots
mit dem, was Aave/Morpho tatsächlich einziehen und auszahlen.

Die Profite hier sind KÜNSTLICH (Oracle fällt, DEX-Preis nicht) und sagen nichts über echte Gewinne.
"""
import logging
import sys
import tempfile
import threading
import warnings
from dataclasses import replace
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bot"))

from web3 import Web3  # noqa: E402

import sqlite3  # noqa: E402
from config import BotSettings  # noqa: E402
from liquidation.engine import LiquidationEngine  # noqa: E402
from main import connect  # noqa: E402

TARGET_HF = 0.97


def const_code(value: int) -> str:
    """Mini-Contract, der auf jeden Aufruf `value` zurückgibt: PUSH32 v, MSTORE(0), RETURN(0, 32)."""
    return "0x7f" + value.to_bytes(32, "big").hex() + "60005260206000f3"


def top_borrowers(path: Path, protocol: str, n: int) -> list:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return con.execute("SELECT address, market_id FROM borrowers WHERE protocol=? AND watch_priority='high' "
                       "AND health_factor > 1 AND total_debt_usd BETWEEN 100 AND 200000 "
                       "ORDER BY health_factor LIMIT ?", (protocol, n)).fetchall()


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "bot.sqlite"
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    settings = BotSettings()
    settings = replace(settings, liquidation_dry_run=True, liquidation_contract=None,
                       db_path=Path(tempfile.mkdtemp()) / "probe.sqlite")
    w3 = connect(settings)
    eng = LiquidationEngine(w3, settings, None, threading.Event())
    eng.setup()
    eng.feed.refresh_pools(eng._symbols())
    base_override = eng.executor._override
    oracle_source = w3.eth.contract(address=eng.feed.oracle.address, abi=[{
        "type": "function", "name": "getSourceOfAsset", "stateMutability": "view",
        "inputs": [{"name": "a", "type": "address"}], "outputs": [{"name": "", "type": "address"}]}])
    ok = bad = skipped = 0

    def run(label, cands, override):
        nonlocal ok, bad, skipped
        plan = eng.feed.best_plan(cands) if cands else None
        if plan is None:
            skipped += 1
            print(f"  –    {label}: kein Plan ({len(cands)} Kandidaten)")
            return
        eng.executor._override = {**base_override, **override}
        sim = eng.executor.simulate(plan)
        c = plan.cand
        want_repay, want_seize = c.repay_raw / 10**c.debt.decimals, c.seize_raw / 10**c.collateral.decimals
        if not sim.ok:
            bad += 1
            print(f"  FEHLER {label}: {sim.error} | {c.collateral.symbol}→{c.debt.symbol} {plan.route}")
            return
        err = max(abs(sim.repaid / want_repay - 1), abs(sim.received / want_seize - 1))
        good = err < 0.002
        ok, bad = ok + good, bad + (not good)
        print(f"  {'ok  ' if good else 'ABWEICHUNG'} {label}: tilgt {sim.repaid:.4f} {c.debt.symbol} (erwartet "
              f"{want_repay:.4f}), erhält {sim.received:.6f} {c.collateral.symbol} (erwartet {want_seize:.6f}) | "
              f"Profit Simulation {sim.profit_usd:+.2f}$ / Modell {plan.profit_usd:+.2f}$ | "
              f"Gas {sim.gas_units} (Modell {plan.gas_units}) | {len(plan.hops)} Hops")

    if eng.morpho:
        print("Morpho Blue:")
        rows = top_borrowers(source, "morpho_blue", count)
        eng.morpho.add((m, a) for a, m in rows)
        for a, mid in rows:
            if mid not in eng.morpho.markets:
                continue
            market = eng.morpho.markets[mid]
            eng.morpho.refresh_markets([market])
            pos = eng.morpho.check([(mid, a)])[0]
            if not pos.hf:
                continue
            market.price = int(market.price * TARGET_HF / pos.hf)
            eng.morpho._evaluate(pos)
            run(f"{a[:10]} {market.name} HF {pos.hf:.3f}", eng.morpho.candidates(pos),
                {market.params[2]: {"code": const_code(market.price)}})
    if eng.aave:
        print("Aave V3:")
        for a, _ in top_borrowers(source, "aave_v3", count):
            prices = eng.feed.refresh_prices()
            pos = eng.aave.check([a], prices)[0]
            if not pos.hf:
                continue
            # Nur das größte Collateral senken, bis der Health Factor (laut echtem Pool) unter 1 liegt
            data = [(r, eng.aave.data.functions.getUserReserveData(r.address, a).call()) for r in eng.aave.reserves]
            coll = max((x for x in data if x[1][8]),
                       key=lambda x: x[1][0] / 10**x[0].decimals * prices.get(x[0].address.lower(), 0))[0]
            src = oracle_source.functions.getSourceOfAsset(coll.address).call()
            key = coll.address.lower()
            price = prices[key]
            for _ in range(12):
                price = int(price * min(0.99, TARGET_HF / pos.hf))
                override = {src: {"code": const_code(price)}}
                try:
                    res = eng.aave.pool.functions.getUserAccountData(a).call(state_override=override)
                except Exception:
                    break  # Preis unrealistisch niedrig → Aave rechnet nicht mehr
                pos.hf, pos.debt_usd, pos.collateral_usd = res[5] / 1e18, res[1] / 1e8, res[0] / 1e8
                if pos.hf < 0.99:
                    break
            if pos.hf >= 1:
                skipped += 1
                print(f"  –    {a[:10]}: über ein einzelnes Collateral nicht unter HF 1 zu bringen")
                continue
            lower = {**prices, key: price}
            run(f"{a[:10]} HF {pos.hf:.3f} Schuld {pos.debt_usd:,.0f}$", eng.aave.candidates(pos, lower), override)
    print(f"\n{ok} ok, {bad} fehlerhaft, {skipped} ohne Plan")
    return 1 if bad or not ok else 0


if __name__ == "__main__":
    sys.exit(main())
