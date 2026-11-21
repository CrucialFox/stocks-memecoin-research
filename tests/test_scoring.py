import unittest

from app.memecoins import analysis as an
from app.stocks import scenarios as sc
from app.stocks.fundamentals import Fundamentals, split_factor_since
from app.stocks.scoring import WEIGHTS, factor_table, lin, score_horizon


def _q(start, end, val, filed, concept_form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": concept_form, "accn": f"A-{end}-{filed}"}


def facts_fixture():
    rev = [
        _q("2023-01-01", "2023-03-31", 100, "2023-05-01"), _q("2023-04-01", "2023-06-30", 110, "2023-08-01"),
        _q("2023-07-01", "2023-09-30", 120, "2023-11-01"), _q("2023-01-01", "2023-12-31", 460, "2024-02-15", "10-K"),
        _q("2024-01-01", "2024-03-31", 125, "2024-05-01"), _q("2024-04-01", "2024-06-30", 135, "2024-08-01"),
        _q("2024-07-01", "2024-09-30", 150, "2024-11-01"), _q("2024-01-01", "2024-12-31", 570, "2025-02-15", "10-K"),
        # restatement of Q3 2024 filed later: only visible after 2025-03-01
        _q("2024-07-01", "2024-09-30", 140, "2025-03-01"),
    ]
    return {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": rev}}},
                                "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                                    {"end": "2025-01-31", "val": 600, "filed": "2025-02-15", "accn": "K1"},
                                    {"end": "2025-01-31", "val": 400, "filed": "2025-02-15", "accn": "K1"}]}}}}}


class TestLin(unittest.TestCase):
    def test_lin(self):
        self.assertEqual(lin(5, 0, 10), 50)
        self.assertEqual(lin(-5, 0, 10), 0)
        self.assertEqual(lin(50, 0, 10), 100)
        self.assertEqual(lin(5, 10, 0), 50)      # decreasing map
        self.assertEqual(lin(12, 10, 0), 0)


class TestFundamentalsPointInTime(unittest.TestCase):
    def test_q4_derived_and_ttm(self):
        f = Fundamentals(facts_fixture())
        q = f.quarterly(["Revenues"])
        q4_2023 = [x for x in q if x["end"] == "2023-12-31"][0]
        self.assertTrue(q4_2023["derived"])
        self.assertEqual(q4_2023["val"], 460 - 330)
        ttm = f.ttm(["Revenues"])
        # latest view includes the restated Q3 (140): 125+135+140 + (570-400)
        self.assertEqual(ttm["val"], 570)
        self.assertEqual(ttm["end"], "2024-12-31")

    def test_as_of_excludes_later_filings(self):
        f = Fundamentals(facts_fixture(), as_of="2024-11-15")
        ttm = f.ttm(["Revenues"])
        self.assertEqual(ttm["end"], "2024-09-30")           # 10-K for FY2024 not yet filed
        self.assertEqual(ttm["val"], 130 + 125 + 135 + 150)  # original (unrestated) Q3 2024
        self.assertTrue(all(x["filed"] < "2024-11-15" for x in f.quarterly(["Revenues"])))

    def test_filed_on_decision_date_is_excluded(self):
        f = Fundamentals(facts_fixture(), as_of="2024-11-01")  # Q3 filed exactly on this date
        self.assertEqual(f.ttm(["Revenues"])["end"], "2024-06-30")

    def test_restatement_visible_only_after_filing(self):
        before = Fundamentals(facts_fixture(), as_of="2025-02-20").quarterly(["Revenues"])
        after = Fundamentals(facts_fixture(), as_of="2025-03-02").quarterly(["Revenues"])
        q3 = lambda qs: [x for x in qs if x["end"] == "2024-09-30"][0]["val"]
        self.assertEqual(q3(before), 150)
        self.assertEqual(q3(after), 140)

    def test_yoy_growth(self):
        s = Fundamentals(facts_fixture(), as_of="2025-02-20").summary()
        self.assertAlmostEqual(s["revenue_growth_yoy"]["val"], 570 / 460 - 1)

    def test_multiclass_shares_summed(self):
        sh = Fundamentals(facts_fixture()).shares_outstanding()
        self.assertEqual(sh["val"], 1000)
        self.assertEqual(sh["classes_summed"], 2)

    def test_split_factor(self):
        self.assertEqual(split_factor_since({"2024-06-10": 10.0, "2020-01-01": 4.0}, "2023-01-01"), 10.0)
        self.assertEqual(split_factor_since({"2024-06-10": 10.0}, "2024-06-10"), 1.0)


def good_tech():
    return {"last_close": 110, "sma50": 105, "sma200": 95, "sma50_slope_20d": 0.02, "rsi14": 60, "macd_hist": 0.5, "macd_hist_prev": 0.3,
            "rs_1m": 0.05, "rs_3m": 0.10, "rs_6m": 0.15, "rs_12_1": 0.2, "volume_ratio_20_120": 1.5, "ret_20d": 0.05,
            "vol60": 0.25, "max_drawdown_1y": -0.15, "sector_rs_3m": 0.02, "sector_rs_6m": 0.03}


class TestStockScoring(unittest.TestCase):
    def test_weights_sum_to_one(self):
        for h, w in WEIGHTS.items():
            self.assertAlmostEqual(sum(w.values()), 1.0, msg=h)

    def test_score_is_weighted_mean_and_bounded(self):
        t = factor_table(good_tech(), {}, {})
        s = score_horizon(t, "short")
        manual = sum(WEIGHTS["short"][k] * t[k].subscore for k in WEIGHTS["short"] if t[k].status == "ok")
        den = sum(WEIGHTS["short"][k] for k in WEIGHTS["short"] if t[k].status == "ok")
        self.assertAlmostEqual(s["score"], round(manual / den, 1))
        self.assertTrue(0 <= s["score"] <= 100)

    def test_post_earnings_not_applicable_does_not_reduce_coverage(self):
        s = score_horizon(factor_table(good_tech(), {}, {}), "short")
        self.assertEqual(s["coverage"], 1.0)
        self.assertIn("Post-earnings reaction", s["not_applicable"])
        self.assertEqual(s["confidence"], "High")

    def test_missing_data_lowers_confidence(self):
        s = score_horizon(factor_table(good_tech(), {}, {}), "long")   # no fundamentals
        self.assertLess(s["coverage"], 0.6)
        self.assertEqual(s["confidence"], "Low")
        self.assertIn("Revenue growth (TTM YoY)", s["missing"])

    def test_no_data_gives_no_score(self):
        s = score_horizon(factor_table({}, {}, {}), "short")
        self.assertIsNone(s["score"])
        self.assertEqual(s["confidence"], "None")

    def test_stale_and_sample_labels(self):
        t = factor_table(good_tech(), {}, {})
        self.assertEqual(score_horizon(t, "short", stale=True)["confidence"], "Medium")
        self.assertEqual(score_horizon(t, "short", data_mode="sample")["confidence"], "Sample data")

    def test_monotonic_in_relative_strength(self):
        lo, hi = good_tech(), good_tech()
        lo["rs_3m"], hi["rs_3m"] = -0.2, 0.2
        self.assertLess(score_horizon(factor_table(lo, {}, {}), "short")["score"], score_horizon(factor_table(hi, {}, {}), "short")["score"])

    def test_reasons_reference_real_factors(self):
        s = score_horizon(factor_table(good_tech(), {}, {}), "short")
        labels = {f.label for f in factor_table(good_tech(), {}, {}).values()}
        for r in s["reasons_for"] + s["reasons_against"]:
            self.assertIn(r["factor"], labels)

    def test_negative_equity_flagged(self):
        t = factor_table({}, {"equity": -5, "debt": 10, "cash": 1}, {})
        self.assertEqual(t["balance_sheet"].subscore, 10.0)


class TestScenarios(unittest.TestCase):
    def test_vol_band_ordered_and_rounded(self):
        b = sc.volatility_band(123.456, 0.4, 1.0)
        self.assertLess(b["bear"], b["base"])
        self.assertLess(b["base"], b["bull"])
        self.assertEqual(b["base"], 120)        # two significant figures
        self.assertIsNone(sc.volatility_band(100, None, 1))

    def test_fundamental_scenarios_need_inputs(self):
        self.assertIsNone(sc.fundamental_scenarios(100, {"revenue_ttm": None}, 1))
        r = sc.fundamental_scenarios(100, {"revenue_ttm": 1e9, "ps": 5, "revenue_growth": 0.2}, 1)
        self.assertLess(r["bear"], r["base"])
        self.assertLess(r["base"], r["bull"])
        self.assertAlmostEqual(r["base"], 120)


class TestMemecoinScoring(unittest.TestCase):
    def test_cpmm_impact(self):
        self.assertAlmostEqual(an.cpmm_sell_impact(1000, 2_000_000), 1000 / 1_001_000)
        self.assertIsNone(an.cpmm_sell_impact(1000, 0))

    def test_freeze_authority_is_critical_and_caps_score(self):
        mk = {"liquidity_usd": 2_000_000, "sell_impact_1k": 0.001, "liq_to_mcap": 0.2, "vol_to_liq_24h": 1.0,
              "price_change": {"h24": 40}, "socials": [{"type": "twitter"}, {"type": "telegram"}], "websites": [1]}
        contract = an.contract_summary(None, {"mint_authority": None, "freeze_authority": "X"})
        er = an.exit_risk(mk, contract)
        self.assertEqual(er["level"], "critical")
        s = an.meme_score(an.meme_factors(mk, contract, {"top10_pct_ex_pools": 20}, None), er["level"])
        self.assertLessEqual(s["score"], 20)
        self.assertTrue(s["capped_for_exit_risk"])

    def test_thin_liquidity_levels(self):
        self.assertEqual(an.exit_risk({"liquidity_usd": 3000, "sell_impact_1k": an.cpmm_sell_impact(1000, 3000)}, {"flags": []})["level"], "critical")
        self.assertEqual(an.exit_risk({"liquidity_usd": 30000, "sell_impact_1k": an.cpmm_sell_impact(1000, 30000)}, {"flags": []})["level"], "high")

    def test_holder_concentration_excludes_pools(self):
        rug = {"topHolders": [{"owner": "POOL", "pct": 40}, {"owner": "a", "pct": 10}, {"owner": "b", "pct": 5}],
               "knownAccounts": {"POOL": {"type": "AMM", "name": "Raydium"}}}
        hs = an.holder_summary(rug)
        self.assertEqual(hs["top10_pct_ex_pools"], 15)
        self.assertEqual(hs["top1_pct"], 10)


class TestSocialSignals(unittest.TestCase):
    CSV = ("post_url,text,publisher,publisher_followers,publisher_created_at,published_at,likes,reposts,replies,views,measured_at,snapshot_source\n"
           "u1,BUY $X 100x gem,a,50,2026-01-01T00:00:00Z,2026-01-10T00:00:00Z,900,100,10,,2026-01-12T00:00:00Z,manual\n"
           "u2,BUY $X 100x gem,b,5000,2020-01-01T00:00:00Z,2026-01-10T00:05:00Z,10,1,0,,2026-01-10T00:30:00Z,manual\n"
           "u3,BUY $X 100x gem,c,5000,2020-01-01T00:00:00Z,2026-01-10T00:06:00Z,10,1,0,,,\n")

    def test_metric_timing_labels(self):
        posts = an.annotate_posts(an.parse_social_csv(self.CSV))
        self.assertIn("NOT the value at publication", posts[0]["metrics_basis"])
        self.assertIn("approximately at publication", posts[1]["metrics_basis"])
        self.assertIn("unknown", posts[2]["metrics_basis"])

    def test_bot_flags(self):
        posts = an.annotate_posts(an.parse_social_csv(self.CSV))
        f0 = " ".join(posts[0]["bot_or_spam_flags"])
        self.assertIn("disproportionate", f0)
        self.assertIn("days old", f0)
        self.assertIn("identical text", f0)
        self.assertIn("promotional", f0)

    def test_lead_lag_is_labeled_correlation(self):
        bars = [[1_767_225_600 + i * 3600, 1, 1, 1, 1 + i * 0.01, 100] for i in range(24 * 20)]
        posts = [{"published_at": "2026-01-08T00:00:00Z", "post_url": "u"}]
        r = an.lead_lag(posts, bars)
        self.assertEqual(r["status"], "ok")
        self.assertIn("Correlation only", r["interpretation"])
        self.assertGreater(r["avg_after_24h"], 0)


if __name__ == "__main__":
    unittest.main()
