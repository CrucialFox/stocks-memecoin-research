import math
import unittest

from app import indicators as ind

# Hand-computed reference: the 14 changes of these closes sum to gains 3.34 and losses 1.40, so the first
# Wilder RSI is 100 - 100 / (1 + (3.34/14) / (1.40/14)) = 70.4641.
RSI_CLOSES = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28]


class TestMovingAverages(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(ind.sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])

    def test_sma_rejects_bad_window(self):
        with self.assertRaises(ValueError):
            ind.sma([1, 2], 0)

    def test_ema_seed_and_recursion(self):
        e = ind.ema([1, 2, 3, 4, 5, 6], 3)
        self.assertIsNone(e[1])
        self.assertAlmostEqual(e[2], 2.0)            # SMA seed
        self.assertAlmostEqual(e[3], 4 * 0.5 + 2.0 * 0.5)  # k = 2/(3+1) = 0.5
        self.assertAlmostEqual(e[5], 5.0)

    def test_no_lookahead(self):
        """Value at i must not change when future data is appended."""
        base = [10, 11, 12, 11, 13, 14, 13, 15, 16, 15, 17, 18, 17, 19, 20, 19, 21]
        ext = base + [100, 0.5, 300]
        for fn in (lambda v: ind.sma(v, 5), lambda v: ind.ema(v, 5), lambda v: ind.rsi(v, 5), lambda v: ind.macd(v, 3, 6, 3)[2]):
            a, b = fn(base), fn(ext)
            self.assertEqual(a, b[:len(a)])


class TestRSI(unittest.TestCase):
    def test_reference_value(self):
        r = ind.rsi(RSI_CLOSES, 14)
        self.assertIsNone(r[13])
        self.assertAlmostEqual(r[14], 100 - 100 / (1 + 3.34 / 1.40), places=6)

    def test_extremes(self):
        self.assertEqual(ind.rsi(list(range(1, 30)), 14)[-1], 100.0)
        self.assertEqual(ind.rsi([5.0] * 30, 14)[-1], 50.0)
        down = list(range(30, 1, -1))
        self.assertAlmostEqual(ind.rsi(down, 14)[-1], 0.0)

    def test_alternating_is_near_50(self):
        v = [10 + (i % 2) for i in range(200)]
        self.assertAlmostEqual(ind.rsi(v, 14)[-1], 50.0, delta=4)


class TestMACD(unittest.TestCase):
    def test_constant_series_is_zero(self):
        line, sig, hist = ind.macd([7.0] * 60)
        self.assertAlmostEqual(line[-1], 0.0)
        self.assertAlmostEqual(sig[-1], 0.0)
        self.assertAlmostEqual(hist[-1], 0.0)

    def test_definition(self):
        v = [100 + math.sin(i / 5) * 5 + i * 0.1 for i in range(120)]
        line, sig, hist = ind.macd(v)
        e12, e26 = ind.ema(v, 12), ind.ema(v, 26)
        self.assertIsNone(line[24])
        self.assertAlmostEqual(line[-1], e12[-1] - e26[-1])
        self.assertAlmostEqual(hist[-1], line[-1] - sig[-1])
        self.assertIsNone(sig[25 + 7])          # signal needs 9 MACD values
        self.assertIsNotNone(sig[25 + 8])

    def test_uptrend_positive(self):
        line, _, _ = ind.macd([float(i) for i in range(1, 100)])
        self.assertGreater(line[-1], 0)


class TestRiskMeasures(unittest.TestCase):
    def test_atr_constant_range(self):
        hi, lo, cl = [11.0] * 30, [9.0] * 30, [10.0] * 30
        self.assertAlmostEqual(ind.atr(hi, lo, cl, 14)[-1], 2.0)

    def test_true_range_gap(self):
        tr = ind.true_range([10, 15], [9, 14], [9.5, 14.5])
        self.assertEqual(tr[1], 15 - 9.5)

    def test_realized_vol(self):
        flat = [100 * (1.01 ** i) for i in range(30)]   # constant log return -> zero stdev
        self.assertAlmostEqual(ind.realized_vol(flat, 20), 0.0, places=9)
        alt = [100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101]
        v = ind.realized_vol(alt, 20)
        r = math.log(101 / 100)
        self.assertAlmostEqual(v, math.sqrt(sum((x) ** 2 for x in [r, -r] * 10) / 19) * math.sqrt(252), places=6)
        self.assertIsNone(ind.realized_vol([1, 2, 3], 20))

    def test_max_drawdown(self):
        self.assertAlmostEqual(ind.max_drawdown([100, 120, 60, 90, 130, 65]), -0.5)
        self.assertEqual(ind.max_drawdown([1, 2, 3]), 0.0)

    def test_returns(self):
        self.assertAlmostEqual(ind.pct_change([100, 110, 121], 2), 0.21)
        self.assertIsNone(ind.pct_change([1, 2], 5))
        self.assertAlmostEqual(ind.relative_return(0.10, 0.10), 0.0)
        v = [100.0] * 232 + [200.0] * 21   # 253 values; the jump falls inside the skipped last month
        self.assertAlmostEqual(ind.momentum_12_1(v), 0.0)
        v2 = [100.0] + [150.0] * 252
        self.assertAlmostEqual(ind.momentum_12_1(v2), 0.5)


if __name__ == "__main__":
    unittest.main()
