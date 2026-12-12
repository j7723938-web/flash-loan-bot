"""Unit-Tests ohne Netzwerk:  .venv/bin/python -m unittest discover tests"""
import sys
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

warnings.filterwarnings("ignore")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))

from web3 import Web3  # noqa: E402

import route_encoder as enc  # noqa: E402
from config import TOKENS, BotSettings  # noqa: E402
from database import Database  # noqa: E402
from dex_adapters import PoolInfo  # noqa: E402
from liquidation import models as m  # noqa: E402
from liquidation.aave_v3 import AaveV3Monitor, Reserve  # noqa: E402
from liquidation.discovery import EVENTS, BorrowerDiscovery, parse_log  # noqa: E402
from liquidation.executor import LiquidationExecutor, SimResult  # noqa: E402
from liquidation.price_feed import FLASH_AAVE, FLASH_BALANCER, FLASH_MORPHO, PriceFeed  # noqa: E402
from price_monitor import Hop  # noqa: E402
from ws_monitor import WsMonitor  # noqa: E402

WETH, USDC = TOKENS["WETH"], TOKENS["USDC"]
ALICE = Web3.to_checksum_address("0x" + "a1" * 20)
BOB = Web3.to_checksum_address("0x" + "b0" * 20)


class AaveMath(unittest.TestCase):
    def test_close_factor(self):
        f = m.aave_max_debt_fraction
        self.assertEqual(f(10_000, 12_000, 10_000, 0.97), 0.5)
        self.assertEqual(f(10_000, 12_000, 10_000, 0.95), 1.0)  # HF ≤ 0,95
        self.assertEqual(f(1_999, 12_000, 50_000, 0.97), 1.0)  # kleine Schuld
        self.assertEqual(f(10_000, 1_999, 10_000, 0.97), 1.0)  # kleines Collateral
        # 50 % der GESAMTschuld: ein Reserve mit 40 % Anteil darf ganz getilgt werden
        self.assertEqual(f(4_000, 12_000, 10_000, 0.97), 1.0)
        self.assertAlmostEqual(f(8_000, 12_000, 10_000, 0.97), 0.625)

    def test_seize_with_bonus_and_protocol_fee(self):
        # 1000 USDC, WETH 2000 $, 5 % Bonus, Aave behält 10 % vom Bonus
        repay, total, ours = m.aave_seize(1000 * 10**6, 10**18, 10**8, 2000 * 10**8, 6, 18, 10_500, 1_000)
        self.assertEqual(repay, 1000 * 10**6)
        self.assertEqual(total, 525 * 10**15)
        self.assertAlmostEqual(ours / 1e18, 0.5225, places=12)  # 0,5 + 0,025 · 90 %

    def test_seize_capped_by_collateral(self):
        repay, total, _ = m.aave_seize(1000 * 10**6, 21 * 10**16, 10**8, 2000 * 10**8, 6, 18, 10_500, 0)
        self.assertEqual(total, 21 * 10**16)
        self.assertEqual(repay, 400 * 10**6)  # 0,21 WETH = 420 $ / 1,05

    def test_dust_rule(self):
        self.assertTrue(m.aave_leaves_dust(999, 5_000))
        self.assertTrue(m.aave_leaves_dust(5_000, 999))
        self.assertFalse(m.aave_leaves_dust(0, 12))
        self.assertFalse(m.aave_leaves_dust(1_000, 1_000))


class MorphoMath(unittest.TestCase):
    LLTV = 86 * 10**16

    def test_lif_matches_docs(self):
        self.assertAlmostEqual(m.morpho_lif(86 * 10**16) / 1e18, 1.0438, places=4)
        self.assertAlmostEqual(m.morpho_lif(945 * 10**15) / 1e18, 1.0168, places=4)
        self.assertEqual(m.morpho_lif(385 * 10**15), 115 * 10**16)  # gedeckelt

    def test_accrue(self):
        # 10 % p. a. stetig über ein Jahr ≈ e^0,1
        year = 365 * 86400
        self.assertAlmostEqual(m.morpho_accrue(10**18, 10**17 // year, year) / 1e18, 1.10517, places=4)

    def _pos(self, debt_usdc, coll_weth, price_usd):
        assets = 10**12
        shares = assets * m.VIRTUAL_SHARES
        price = price_usd * 10**6 * 10**36 // 10**18
        return debt_usdc * 10**6 * m.VIRTUAL_SHARES, int(coll_weth * 10**18), price, self.LLTV, assets, shares

    def test_health(self):
        self.assertAlmostEqual(m.morpho_health(*self._pos(860, 1, 1000)), 1.0, places=5)
        self.assertAlmostEqual(m.morpho_health(*self._pos(1000, 1, 1000)), 0.86, places=5)

    def test_full_liquidation_by_shares(self):
        seized_p, shares_p, repay, seized = m.morpho_liquidation(*self._pos(870, 1, 1000), 1.0)
        self.assertEqual((seized_p, shares_p), (0, 870 * 10**6 * m.VIRTUAL_SHARES))
        self.assertAlmostEqual(repay / 1e6, 870, places=3)
        self.assertAlmostEqual(seized / 1e18, 0.87 * 1.04384, places=4)

    def test_bad_debt_by_collateral(self):
        pos = self._pos(1000, 1, 1000)
        seized_p, shares_p, repay, seized = m.morpho_liquidation(*pos, 1.0)
        self.assertEqual((seized_p, shares_p, seized), (10**18, 0, 10**18))
        self.assertAlmostEqual(repay / 1e6, 1000 / 1.04384, places=1)


def aave_monitor(reserves):
    mon = AaveV3Monitor.__new__(AaveV3Monitor)
    mon.positions, mon.reserves, mon._emodes = {}, reserves, {}
    mon.settings = BotSettings()
    return mon


class AaveMonitorLogic(unittest.TestCase):
    def setUp(self):
        self.weth = Reserve(WETH.address, WETH, 0, 18, 10_500, 1_000)
        self.usdc = Reserve(USDC.address, USDC, 4, 6, 10_500, 1_000)
        self.mon = aave_monitor([self.weth, self.usdc])

    def test_full_repay_is_exact(self):
        """Regression: int(x * 1.0) tilgte ein paar Wei zu wenig → MustNotLeaveDust."""
        pos = m.Position("aave_v3", ALICE, hf=0.96, debt_usd=1962)
        for dbal in range(1339881817936805146, 1339881817936805146 + 2000, 7):
            c = self.mon._sizes(pos, self.weth, 2 * 10**18, 1465 * 10**8, 10_100, self.weth, dbal, 1465 * 10**8)[0]
            self.assertEqual(c.repay_raw, dbal)
            self.assertGreater(c.flash_raw, dbal)

    def _watch(self, hf, prices):
        self.mon.positions[ALICE] = m.Position("aave_v3", ALICE, hf=hf, debt_usd=1e4, priority="high", prices=prices)

    def test_endangered_uses_price_moves(self):
        old = {"weth": 1000, "usdc": 100}
        self._watch(1.05, old)
        self.assertEqual(self.mon.endangered(dict(old)), [])  # keine Bewegung
        self.assertEqual(self.mon.endangered({"weth": 980, "usdc": 100}), [])  # 2 % reichen nicht: 1,05·0,98/1,02
        self.assertEqual(self.mon.endangered({"weth": 970, "usdc": 100}), [ALICE])
        self.assertEqual(self.mon.endangered({"weth": 1030, "usdc": 100}), [ALICE])  # WETH könnte die Schuld sein
        self.assertEqual(self.mon.endangered({"usdc": 100}), [ALICE])  # Preis fehlt → sicherheitshalber prüfen

    def test_endangered_rechecks_underwater(self):
        p = {"weth": 1000}
        self._watch(0.99, p)
        self.assertEqual(self.mon.endangered(p), [ALICE])

    def test_batch_is_fair(self):
        pos = [m.Position("p", f"new{i}") for i in range(100)]
        pos += [m.Position("p", f"old{i}", priority="normal", checked_at=i + 1) for i in range(100)]
        pos += [m.Position("p", "idle", priority="idle"), m.Position("p", "evt", priority="idle", dirty=True)]
        got = [p.borrower for p in m.pick_batch(pos, 11)]
        self.assertEqual(got, ["evt"] + [f"old{i}" for i in range(5)] + [f"new{i}" for i in range(5)])
        self.assertEqual(len(m.pick_batch(pos, 1000)), 201)  # alles außer "idle"
        self.assertEqual(len(m.pick_batch(pos[:100], 50)), 50)

    def test_known_positions_stay_watched(self):
        """Regression: Events und Historien-Scan warfen bekannte Positionen aus der Watch-List."""
        self._watch(1.05, {"weth": 1000})
        self.mon.add([ALICE], changed=False)
        self.assertFalse(self.mon.positions[ALICE].dirty)
        self.mon.add([ALICE], changed=True)
        self.assertEqual([p.borrower for p in self.mon.watch_list()], [ALICE])
        self.assertEqual(self.mon.rolling_batch(1), [ALICE])


class FakeRegistry:
    """Pools mit festem Kurs und linearer Slippage."""

    def __init__(self, rates):
        self.rates, self.calls = rates, 0

    def quote_many(self, reqs):
        self.calls += 1
        return [int(amt * self.rates[(pool.address, tok.symbol)]) for pool, tok, amt in reqs]


def make_feed(edges, rates):
    feed = PriceFeed.__new__(PriceFeed)
    feed.edges, feed.registry, feed.prices = edges, FakeRegistry(rates), {}
    return feed


def pool(name, a, b):
    return PoolInfo("uniswap_v3", name, a, b, "fee 500", params=(("fee", 500),))


class Routing(unittest.TestCase):
    def test_picks_best_of_direct_and_multi_hop(self):
        edges = {("USDC", "wstETH"): [pool("direct", "USDC", "wstETH")],
                 ("WETH", "wstETH"): [pool("w1", "WETH", "wstETH")],
                 ("USDC", "WETH"): [pool("w2", "USDC", "WETH"), pool("w3", "USDC", "WETH")]}
        rates = {("direct", "wstETH"): 1.0, ("w1", "wstETH"): 1.2, ("w2", "WETH"): 0.9, ("w3", "WETH"): 0.95}
        feed = make_feed(edges, rates)
        (out, hops), = feed.best_swaps(TOKENS["wstETH"], USDC, [10**18])
        self.assertAlmostEqual(out / 1e18, 1.14)
        self.assertEqual([h.pool.address for h in hops], ["w1", "w3"])
        self.assertLessEqual(feed.registry.calls, 3)

    def test_no_route_and_same_token(self):
        feed = make_feed({}, {})
        self.assertEqual(feed.best_swaps(TOKENS["wstETH"], USDC, [1]), [None])
        self.assertEqual(feed.best_swaps(USDC, USDC, [5]), [(5, [])])

    def test_flash_source_order(self):
        feed = make_feed({}, {})
        feed.prices = {USDC.address.lower(): 10**8}
        feed.settings = SimpleNamespace(flash_source="auto", morpho_address="morpho")
        held = {}
        feed.calc = SimpleNamespace(balancer_fee_bps=0, flash_premium_bps=5,
                                    _cached=lambda key, fn: held[key.split(":")[0]])
        from config import BALANCER_VAULT
        held.update({"morpho": 100, BALANCER_VAULT: 1_000})
        self.assertEqual(feed.choose_flash(USDC, 100), (FLASH_MORPHO, 0))
        self.assertEqual(feed.choose_flash(USDC, 500), (FLASH_BALANCER, 0))
        self.assertEqual(feed.choose_flash(USDC, 10_001), (FLASH_AAVE, 6))  # aufgerundet
        self.assertIsNone(feed.choose_flash(TOKENS["VVV"], 10_001))  # verleiht Aave nicht


class Discovery(unittest.TestCase):
    def setUp(self):
        self.db = Database(Path(tempfile.mkdtemp()) / "t.sqlite")
        self.addCleanup(self.db.close)

    def test_parse_all_events(self):
        pad = lambda a: "0x" + a[2:].lower().rjust(64, "0")  # noqa: E731
        mid = "0x" + "11" * 32
        for topic, (protocol, idx) in EVENTS.items():
            topics = [topic, mid, pad(BOB), pad(BOB)]
            topics[idx] = pad(ALICE)
            self.assertEqual(parse_log({"topics": [Web3.to_bytes(hexstr=t) for t in topics]}),
                             (protocol, ALICE, mid if protocol == "morpho_blue" else ""))
        self.assertIsNone(parse_log({"topics": [bytes(32)]}))

    def _disc(self, fetch, **over):
        settings = BotSettings()
        settings.liquidation_protocols = ("aave_v3", "morpho_blue")
        settings.borrower_lookback_blocks = 100_000
        d = BorrowerDiscovery(None, settings, self.db)
        d._fetch = fetch
        return d

    def test_ranges_have_no_gaps_and_resume(self):
        seen = []
        fetch = lambda lo, hi: seen.append((lo, hi)) or {("aave_v3", ALICE, "")}  # noqa: E731
        d = self._disc(fetch)
        d.scan_forward(60_000_000)  # erster Start: nur Startpunkt merken
        self.assertEqual(seen, [])
        d.scan_forward(60_025_000)
        covered = sorted(seen)
        self.assertEqual(covered[0][0], 60_000_001)
        self.assertEqual(covered[-1][1], 60_025_000)
        for (_, hi), (lo, _) in zip(covered, covered[1:]):
            self.assertEqual(lo, hi + 1)
        while not d.backfill_done:
            d.scan_backward(2)
        self.assertEqual(d.backward, 60_025_000 - 100_000)
        again = self._disc(fetch)  # Neustart
        self.assertEqual((again.forward, again.backward), (d.forward, d.backward))
        self.assertEqual(len(self.db.load_borrowers("aave_v3")), 1)

    def test_backfill_stops_at_pruned_history(self):
        def fetch(lo, hi):
            raise RuntimeError("pruned history unavailable")
        d = self._disc(fetch)
        d.scan_forward(60_000_000)
        for _ in range(3):
            self.assertFalse(d.backfill_done)
            with self.assertLogs(level="WARNING") if d._backfill_fails == 2 else mock.MagicMock():
                d.scan_backward(5)
        self.assertTrue(d.backfill_done)


class Safety(unittest.TestCase):
    """Es darf nichts gesendet werden, solange nicht ALLE Bedingungen erfüllt sind."""

    KEY = "0x" + "11" * 32

    def _executor(self, dry_run, contract, owner, key):
        from eth_account import Account
        db = Database(Path(tempfile.mkdtemp()) / "t.sqlite")
        self.addCleanup(db.close)
        s = BotSettings()
        s.liquidation_dry_run, s.liquidation_contract = dry_run, contract
        w3 = mock.MagicMock()
        w3.eth.contract.return_value.functions.owner.return_value.call.return_value = \
            Account.from_key(self.KEY).address if owner == "me" else BOB
        with mock.patch("liquidation.executor.private_key", return_value=key), \
                mock.patch.object(LiquidationExecutor, "_build_override", return_value={}):
            return LiquidationExecutor(w3, s, db, mock.MagicMock()), db

    def test_live_requires_everything(self):
        import logging
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        for dry, contract, owner, key, live in (
                (True, ALICE, "me", self.KEY, False),
                (False, None, "me", self.KEY, False),
                (False, ALICE, "me", None, False),
                (False, ALICE, "other", self.KEY, False),
                (False, ALICE, "me", self.KEY, True)):
            ex, _ = self._executor(dry, contract, owner, key)
            self.assertEqual(ex.live, live, (dry, contract, owner, bool(key)))

    def _plan(self, ex):
        c = m.Candidate("aave_v3", BOB, 0.97, WETH, USDC, 10**9, 10**9, 10**18, 1.0)
        return m.Plan(c, [Hop(pool(ALICE, "WETH", "USDC"), "WETH", "USDC", 1, 0.0)], 1, FLASH_MORPHO, 0, 1, 0.01, 5.0)

    def test_dry_run_never_sends(self):
        ex, db = self._executor(True, ALICE, "me", self.KEY)
        with mock.patch.object(ex, "simulate", return_value=SimResult(True, 100.0, 1, 1, 700_000, 0.01)), \
                mock.patch.object(ex, "_send") as send:
            self.assertEqual(ex.handle(self._plan(ex)), "simulated_profitable")
            send.assert_not_called()
        row = db.conn.execute("SELECT * FROM liquidations").fetchone()
        self.assertEqual((row["status"], row["note"], row["tx_hash"]), ("simulated", "Dry-Run", None))

    def test_live_gates(self):
        ex, db = self._executor(False, ALICE, "me", self.KEY)
        good = SimResult(True, 100.0, 1, 1, 700_000, 0.01)
        cases = [(good, {}, True), (SimResult(True, 0.1, 1, 1, 700_000, 0.01), {}, False),
                 (SimResult(False, error="x"), {}, False), (SimResult(True, 100.0, 1, 1, 9_000_000, 0.1), {}, False),
                 (good, {"_pending": True}, False)]
        for sim, attrs, sends in cases:
            ex._pending = False
            for k, v in attrs.items():
                setattr(ex, k, v)
            with mock.patch.object(ex, "simulate", return_value=sim), \
                    mock.patch.object(ex, "_send", return_value="success") as send:
                ex.handle(self._plan(ex))
                self.assertEqual(send.called, sends, (sim, attrs))
        db.log_trade("x", "0x1", 1, 1.0, 0, 0, False)  # Gasbudget gesprengt
        ex._pending = False
        self.assertIn("Gasbudget", ex._blocked(good))


class Integration(unittest.TestCase):
    def test_enum_order_matches_contract(self):
        src = (Path(__file__).resolve().parent.parent / "contracts/src/libraries/SwapLib.sol").read_text()
        body = src[src.index("enum DexType {") + 14:]
        names = [ln.split("//")[0].strip(" ,") for ln in body[:body.index("}")].splitlines() if ln.split("//")[0].strip()]
        self.assertEqual([getattr(enc, n) for n in names], list(range(len(names))))

    def test_ws_multiple_listeners(self):
        ws = WsMonitor("wss://x", {})
        got = []
        ts = [threading.Thread(target=lambda: got.append(ws.wait_for_block_after(5, 5))) for _ in range(3)]
        [t.start() for t in ts]
        with ws._block_cond:
            ws.latest_block = 6
            ws._block_cond.notify_all()
        [t.join(5) for t in ts]
        self.assertEqual(got, [6, 6, 6])
        self.assertIsNone(ws.wait_for_block_after(6, 0.05))


if __name__ == "__main__":
    unittest.main()
