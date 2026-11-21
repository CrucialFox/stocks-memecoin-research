"""Pure technical-indicator functions. Inputs are oldest-first lists; outputs align index-for-index
with the input and contain None where the indicator is not yet defined. No look-ahead: the value at
index i only uses inputs[0..i]."""
from __future__ import annotations

import math
from typing import Sequence

Num = float | None


def sma(values: Sequence[float], n: int) -> list[Num]:
    out: list[Num] = [None] * len(values)
    if n <= 0:
        raise ValueError("n must be positive")
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(values: Sequence[float], n: int) -> list[Num]:
    """Exponential moving average seeded with the SMA of the first n values (common convention)."""
    out: list[Num] = [None] * len(values)
    if len(values) < n:
        return out
    k = 2.0 / (n + 1)
    prev = sum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi(values: Sequence[float], n: int = 14) -> list[Num]:
    """Wilder's RSI. First value appears at index n (needs n price changes)."""
    out: list[Num] = [None] * len(values)
    if len(values) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        ch = values[i] - values[i - 1]
        gains += max(ch, 0.0)
        losses += max(-ch, 0.0)
    avg_g, avg_l = gains / n, losses / n

    def _val(g: float, l: float) -> float:
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[n] = _val(avg_g, avg_l)
    for i in range(n + 1, len(values)):
        ch = values[i] - values[i - 1]
        avg_g = (avg_g * (n - 1) + max(ch, 0.0)) / n
        avg_l = (avg_l * (n - 1) + max(-ch, 0.0)) / n
        out[i] = _val(avg_g, avg_l)
    return out


def macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    """Returns (macd_line, signal_line, histogram), each aligned to `values`."""
    ef, es = ema(values, fast), ema(values, slow)
    line: list[Num] = [None if (a is None or b is None) else a - b for a, b in zip(ef, es)]
    start = next((i for i, v in enumerate(line) if v is not None), None)
    sig: list[Num] = [None] * len(values)
    if start is not None:
        sub = [v for v in line[start:]]  # all defined from start
        se = ema(sub, signal)  # type: ignore[arg-type]
        for j, v in enumerate(se):
            sig[start + j] = v
    hist: list[Num] = [None if (a is None or b is None) else a - b for a, b in zip(line, sig)]
    return line, sig, hist


def true_range(high: Sequence[float], low: Sequence[float], close: Sequence[float]) -> list[float]:
    tr = []
    for i in range(len(close)):
        if i == 0:
            tr.append(high[i] - low[i])
        else:
            tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return tr


def atr(high: Sequence[float], low: Sequence[float], close: Sequence[float], n: int = 14) -> list[Num]:
    """Wilder's Average True Range."""
    tr = true_range(high, low, close)
    out: list[Num] = [None] * len(tr)
    if len(tr) < n:
        return out
    prev = sum(tr[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(tr)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def log_returns(values: Sequence[float]) -> list[float]:
    return [math.log(values[i] / values[i - 1]) for i in range(1, len(values)) if values[i - 1] > 0 and values[i] > 0]


def realized_vol(values: Sequence[float], n: int = 20, periods_per_year: int = 252) -> float | None:
    """Annualised standard deviation of the last n log returns (sample stdev)."""
    if len(values) < n + 1:
        return None
    r = log_returns(values[-(n + 1):])
    if len(r) < 2:
        return None
    m = sum(r) / len(r)
    var = sum((x - m) ** 2 for x in r) / (len(r) - 1)
    return math.sqrt(var) * math.sqrt(periods_per_year)


def pct_change(values: Sequence[float], n: int, end: int | None = None) -> float | None:
    """Simple return over n bars ending at index `end` (default last)."""
    end = len(values) - 1 if end is None else end
    if end - n < 0 or end >= len(values):
        return None
    a = values[end - n]
    return None if not a else values[end] / a - 1.0


def momentum_12_1(values: Sequence[float]) -> float | None:
    """12-month return skipping the most recent month (~252 and ~21 trading days)."""
    if len(values) < 253:
        return None
    a, b = values[-253], values[-22]
    return None if not a else b / a - 1.0


def relative_return(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return (1 + a) / (1 + b) - 1


def max_drawdown(values: Sequence[float]) -> float | None:
    """Most negative peak-to-trough decline, as a negative fraction (e.g. -0.35)."""
    if not values:
        return None
    peak = values[0]
    mdd = 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    return mdd


def last(values: Sequence[Num]) -> Num:
    for v in reversed(values):
        if v is not None:
            return v
    return None
