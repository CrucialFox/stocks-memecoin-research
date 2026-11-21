import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.backtest import engine as E
from app.backtest import workflows as W
from app.providers.prices import PriceSeries


def bdays(n, start=date(2020, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def series(sym, closes, dates=None, opens=None, volume=1e6):
    dates = dates or bdays(len(closes))
    opens = opens or list(closes)
    return PriceSeries(sym, dates, opens, [max(a, b) for a, b in zip(opens, closes)], [min(a, b) for a, b in zip(opens, closes)],
                       list(closes), list(closes), [volume] * len(closes))


NO_COST = E.Costs(commission_bps=0, spread_bps=0, slippage_bps=0, max_adv_frac=1.0)


def first_n(n):
    def strat(view, elig):
        return [(s, 0.0) for s in sorted(elig)][:n]
    return strat


class TestPointInTime(unittest.TestCase):
    def test_view_slices_and_blocks_future(self):
        ps = series("A", [float(i) for i in range(1, 101)])
        v = E.PointInTimeView({"A": ps}, ps.dates[49])
        self.assertEqual(v.series("A").dates[-1], ps.dates[49])
        self.assertEqual(len(v.series("A")), 50)
        with self.assertRaises(E.LookAheadError):
            v.price_on("A", ps.dates[50])

    def test_strategy_never_sees_future_bars(self):
        ps = series("A", [float(i) for i in range(1, 400)])
        seen = []

        def spy(view, elig):
            seen.append((view.as_of, view.series("A").dates[-1]))
            return [("A", 1.0)]
        E.run({"A": ps}, spy, E.Config(start=ps.dates[50], end=ps.dates[-1], hold_days=10, top_n=1, min_history=20, costs=NO_COST), ps.dates)
        self.assertTrue(seen)
        for as_of, last in seen:
            self.assertLessEqual(last, as_of)

    def test_signal_jump_not_captured_at_signal_close(self):
        """A price jump that happens overnight after the signal must not be bought at the pre-jump close."""
        closes = [100.0] * 60 + [200.0] * 60
        opens = [100.0] * 60 + [200.0] * 60      # gap up at bar 60's open
        ps = series("A", closes, opens=opens)
        res = E.run({"A": ps}, first_n(1), E.Config(start=ps.dates[59], end=ps.dates[-1], hold_days=5, top_n=1, min_history=20, costs=NO_COST), ps.dates)
        t = res["trades"][0]
        self.assertEqual(t["signal_date"], ps.dates[59])
        self.assertEqual(t["entry_date"], ps.dates[60])   # next bar
        self.assertEqual(t["entry_price"], 200.0)         # the gap is not captured
        self.assertAlmostEqual(t["net_return"], 0.0)


class TestCostsAndLiquidity(unittest.TestCase):
    def test_round_trip_costs(self):
        ps = series("A", [50.0] * 200)
        c = E.Costs(commission_bps=10, spread_bps=20, slippage_bps=10, max_adv_frac=1.0)   # 30 bps per side
        res = E.run({"A": ps}, first_n(1), E.Config(start=ps.dates[30], end=ps.dates[-1], hold_days=10, top_n=1, min_history=20, costs=c), ps.dates)
        expected = (1 - 0.003) / (1 + 0.003) - 1
        for t in res["trades"]:
            self.assertAlmostEqual(t["net_return"], expected)
        self.assertLess(res["metrics"]["total_return"], 0)

    def test_liquidity_cap_skips_illiquid(self):
        liquid = series("A", [10.0] * 200, volume=1e7)
        thin = series("B", [10.0] * 200, volume=10)
        c = E.Costs(commission_bps=0, spread_bps=0, slippage_bps=0, max_adv_frac=0.01)
        res = E.run({"A": liquid, "B": thin}, lambda v, e: [("B", 2.0), ("A", 1.0)],
                    E.Config(start=liquid.dates[30], end=liquid.dates[-1], hold_days=10, top_n=1, min_history=20, costs=c), liquid.dates)
        self.assertTrue(all(t["symbol"] == "A" for t in res["trades"]))
        self.assertGreater(res["diagnostics"]["skipped_for_liquidity"], 0)


class TestSurvivorship(unittest.TestCase):
    def test_delisted_asset_eligible_then_penalised(self):
        cal = bdays(300)
        alive = series("ALIVE", [10.0] * 300, dates=cal)
        dead = series("DEAD", [10.0] * 120, dates=cal[:120])     # data ends at bar 119
        assets = {"ALIVE": alive, "DEAD": dead}
        self.assertIn("DEAD", E.eligible(assets, cal[100], 20))
        self.assertNotIn("DEAD", E.eligible(assets, cal[150], 20))
        cfg = E.Config(start=cal[110], end=cal[-1], hold_days=20, top_n=2, min_history=20, costs=NO_COST)
        res = E.run(assets, first_n(2), cfg, cal)
        dead_trades = [t for t in res["trades"] if t["symbol"] == "DEAD"]
        self.assertEqual(len(dead_trades), 1)
        self.assertTrue(dead_trades[0]["exit_reason"].startswith("data ended"))
        self.assertAlmostEqual(dead_trades[0]["net_return"], -cfg.costs.delist_haircut)
        cfg.unexitable_is_total_loss = True
        res2 = E.run(assets, first_n(2), cfg, cal)
        self.assertAlmostEqual([t for t in res2["trades"] if t["symbol"] == "DEAD"][0]["net_return"], -1.0)

    def test_survivorship_report_flags_watchlists(self):
        a = {"A": series("A", [1.0] * 50)}
        self.assertTrue(W._survivorship_report(a, "watchlist", a["A"].dates[-1])["survivorship_biased"])


class TestPeriodBoundaries(unittest.TestCase):
    def test_trades_never_use_prices_after_period_end(self):
        ps = series("A", [float(100 + i) for i in range(300)])
        end = ps.dates[150]
        res = E.run({"A": ps}, first_n(1), E.Config(start=ps.dates[30], end=end, hold_days=21, top_n=1, min_history=20, costs=NO_COST), ps.dates)
        self.assertTrue(res["trades"])
        for t in res["trades"]:
            self.assertLessEqual(t["exit_date"], end)
            self.assertLessEqual(t["entry_date"], end)


class TestExperimentGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cal = bdays(500)
        self.splits = E.chronological_split(cal)
        self.guard = E.ExperimentGuard(self.splits, Path(self.tmp.name) / "log.jsonl", "exp1")
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fn(self, params, s, e):
        self.calls.append((params, s, e))
        return {"metrics": {"sharpe_rf0": params["x"], "total_return": params["x"] / 10}}

    def test_splits_are_chronological_and_disjoint(self):
        tr, va, te = self.splits["train"], self.splits["validation"], self.splits["test"]
        self.assertLess(tr[1], va[0])
        self.assertLess(va[1], te[0])

    def test_tuning_never_touches_test(self):
        out = self.guard.tune([{"x": 1}, {"x": 3}, {"x": 2}], self.fn)
        self.assertEqual(out["chosen"], {"x": 3})
        for _, s, e in self.calls:
            self.assertLess(e, self.splits["test"][0])

    def test_test_period_locked(self):
        with self.assertRaises(E.TestPeriodLocked):
            self.guard.run_period("test", lambda s, e: {})

    def test_final_test_logs_and_warns_on_reuse(self):
        r1 = self.guard.final_test({"x": 1}, self.fn, {})
        self.assertIsNone(r1["test_run"]["warning"])
        r2 = self.guard.final_test({"x": 2}, self.fn, {})
        self.assertEqual(r2["test_run"]["prior_runs"], 1)
        self.assertEqual(r2["test_run"]["distinct_configs"], 2)
        self.assertIn("optimistic", r2["test_run"]["warning"])
        lines = (Path(self.tmp.name) / "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["params"], {"x": 1})


class TestBaselinesAndCaseStudies(unittest.TestCase):
    def test_buy_and_hold(self):
        ps = series("SPY", [100.0 + i for i in range(100)])
        r = E.buy_and_hold(ps, ps.dates[0], ps.dates[-1], NO_COST)
        self.assertEqual(r["entry"], ps.dates[1])   # enters at the next open, not the start-date close
        self.assertAlmostEqual(r["total_return"], 199.0 / 101.0 - 1)

    def test_case_studies_report_target_not_met(self):
        up = series("UP", [10.0] * 10 + [16.0] * 10)
        flat = series("FLAT", [10.0] * 20)
        r = W.find_case_studies({"UP": up, "FLAT": flat}, 0.5, 252, 500)
        self.assertEqual(r["found"], 1)
        self.assertFalse(r["met"])
        self.assertIn("NOT met", r["statement"])

    def test_token_exit_requires_volume(self):
        cal = bdays(40)
        ps = series("T", [1.0] * 40, dates=cal, volume=100.0)    # tiny volume throughout
        model = W.token_exit_model(E.Costs(), data_end=cal[-1])
        d, px, reason = model(ps, 5, 10, 10_000.0, 39)
        self.assertLess(px, 1.0)                                  # marked with heavy impact, not at quoted price
        dead = series("D", [1.0] * 13, dates=cal[:13], volume=100.0)   # stops trading inside the exit window
        d, px, reason = model(dead, 5, 10, 10_000.0, 12)
        self.assertEqual(px, 0.0)
        self.assertIn("total loss", reason)


if __name__ == "__main__":
    unittest.main()
