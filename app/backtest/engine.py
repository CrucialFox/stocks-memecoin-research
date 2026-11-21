"""Backtest engine with explicit safeguards against the usual ways backtests lie.

Safeguards (each covered by tests in tests/test_backtest.py):
1. Look-ahead: strategies only receive a PointInTimeView whose series end at the decision date; any
   request for later data raises LookAheadError. Fundamentals must be built with as_of=decision date.
2. Executable entries: signals use the close of day t; entries fill at the NEXT bar's open (t+1),
   exits at an open after the holding period. Costs (commission, half-spread, slippage) apply per side.
3. Liquidity: a position may not exceed `max_adv_frac` of the asset's 20-day average dollar volume at t.
4. Survivorship: the universe is a list of assets with their own first/last data dates. Assets whose
   data ends (delisted / dead) remain eligible until then; open positions in them are closed at the last
   available price minus a haircut (stocks) or treated as unexitable (tokens, configurable).
5. Chronological split: train / validation / test by date. Parameter search is only allowed on train
   and validation; the test period can only be run through ExperimentGuard.final_test, which logs every
   run so repeated test-period peeking is visible (multiple-testing warning).
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from ..providers.prices import PriceSeries


class LookAheadError(Exception):
    pass


class TestPeriodLocked(Exception):
    pass


class PointInTimeView:
    """Read-only access to price history up to and including `as_of`."""

    def __init__(self, assets: dict[str, PriceSeries], as_of: str):
        self._assets = assets
        self.as_of = as_of
        self._cache: dict[str, PriceSeries] = {}

    def series(self, symbol: str) -> PriceSeries:
        if symbol not in self._cache:
            self._cache[symbol] = self._assets[symbol].slice_until(self.as_of)
        return self._cache[symbol]

    def price_on(self, symbol: str, d: str) -> float | None:
        if d > self.as_of:
            raise LookAheadError(f"requested {symbol} price on {d} but decision date is {self.as_of}")
        s = self.series(symbol)
        i = s.index_on_or_before(d)
        return s.close[i] if i is not None else None

    def symbols(self) -> list[str]:
        return list(self._assets)


@dataclass
class Costs:
    commission_bps: float = 1.0
    spread_bps: float = 10.0       # full quoted spread; half is paid on each side
    slippage_bps: float = 5.0
    max_adv_frac: float = 0.01     # max position as a fraction of 20d average dollar volume
    delist_haircut: float = 0.30   # loss applied to last price when an asset's data ends mid-trade (stocks)

    @property
    def per_side(self) -> float:
        return (self.commission_bps + self.spread_bps / 2 + self.slippage_bps) / 1e4


@dataclass
class Config:
    start: str
    end: str
    hold_days: int = 21             # also the rebalance interval (non-overlapping holding periods)
    top_n: int | None = 10          # None = equal-weight every eligible asset (baseline)
    capital: float = 100_000.0
    min_history: int = 252
    costs: Costs = field(default_factory=Costs)
    periods_per_year: float = 252.0
    unexitable_is_total_loss: bool = False   # tokens: True


@dataclass
class Trade:
    symbol: str
    signal_date: str
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    gross_return: float
    net_return: float
    exit_reason: str
    score: float | None = None


StrategyFn = Callable[[PointInTimeView, list[str]], list[tuple[str, float]]]


def eligible(assets: dict[str, PriceSeries], t: str, min_history: int) -> list[str]:
    out = []
    for s, ps in assets.items():
        i = ps.index_on_or_before(t)
        if i is None or i + 1 < min_history:
            continue
        # must have traded recently (data not ended before t)
        if (date.fromisoformat(t) - date.fromisoformat(ps.dates[i])).days > 5:
            continue
        out.append(s)
    return out


def adv_usd(ps: PriceSeries, upto_idx: int, n: int = 20) -> float:
    lo = max(0, upto_idx - n + 1)
    k = upto_idx - lo + 1
    return sum(ps.close_split[i] * ps.volume[i] for i in range(lo, upto_idx + 1)) / k if k > 0 else 0.0


def run(assets: dict[str, PriceSeries], strategy: StrategyFn, cfg: Config, calendar: list[str],
        exit_model: Callable | None = None) -> dict:
    """Run one backtest. `calendar` is the master trading calendar (e.g. benchmark dates)."""
    cal = [d for d in calendar if cfg.start <= d <= cfg.end]
    if len(cal) < cfg.hold_days + 2:
        return {"error": "period too short for the holding period", "trades": [], "equity": []}
    rebal = cal[0:len(cal) - 1:cfg.hold_days]
    equity = [(cal[0], 1.0)]
    nav = 1.0
    trades: list[Trade] = []
    period_returns, fills, skipped_liq, skipped_noentry, eligible_counts = [], [], 0, 0, []
    c = cfg.costs.per_side
    for t in rebal:
        elig = eligible(assets, t, cfg.min_history)
        eligible_counts.append(len(elig))
        if not elig:
            period_returns.append(0.0)
            equity.append((t, nav))
            continue
        view = PointInTimeView(assets, t)
        ranked = strategy(view, elig)
        slots = cfg.top_n or len(ranked)
        position_usd = cfg.capital * nav / max(1, slots)
        chosen: list[Trade] = []
        for sym, score in ranked:
            if len(chosen) >= slots:
                break
            ps = assets[sym]
            i_t = ps.index_on_or_before(t)
            if i_t is None:
                continue
            if adv_usd(ps, i_t) * cfg.costs.max_adv_frac < position_usd:
                skipped_liq += 1
                continue
            e = i_t + 1                       # next bar strictly after the signal date
            i_end = ps.index_on_or_before(cfg.end)  # never use prices after the period end
            if e >= len(ps.dates) or i_end is None or e > i_end:
                skipped_noentry += 1
                continue
            entry_px = ps.open[e]
            x = e + cfg.hold_days
            if exit_model is not None:
                exit_date, exit_px, reason = exit_model(ps, e, x, position_usd, i_end)
            elif x <= i_end:
                exit_date, exit_px, reason = ps.dates[x], ps.open[x], "holding period"
            else:
                last = i_end
                data_ended = last == len(ps.dates) - 1 and (date.fromisoformat(cfg.end) - date.fromisoformat(ps.dates[last])).days > 5
                if not data_ended:
                    exit_date, exit_px, reason = ps.dates[last], ps.close[last], "period end (closed at last close in period)"
                elif cfg.unexitable_is_total_loss:
                    exit_date, exit_px, reason = ps.dates[last], 0.0, "data ended (dead/delisted): treated as unexitable"
                else:
                    exit_date, exit_px = ps.dates[last], ps.close[last] * (1 - cfg.costs.delist_haircut)
                    reason = f"data ended (delisted?): last close minus {cfg.costs.delist_haircut:.0%} haircut"
            gross = exit_px / entry_px - 1 if entry_px else -1.0
            net = (exit_px * (1 - c)) / (entry_px * (1 + c)) - 1 if entry_px else -1.0
            chosen.append(Trade(sym, t, ps.dates[e], entry_px, exit_date, exit_px, gross, net, reason, score))
        r = sum(tr.net_return for tr in chosen) / max(1, slots) if chosen else 0.0
        nav *= 1 + r
        period_returns.append(r)
        fills.append(len(chosen) / max(1, slots))
        trades.extend(chosen)
        equity.append((t, nav))
    res = {"trades": [asdict(t) for t in trades], "equity": equity,
           "metrics": metrics(period_returns, equity, trades, cfg),
           "diagnostics": {"rebalances": len(rebal), "avg_eligible": (sum(eligible_counts) / len(eligible_counts)) if eligible_counts else 0,
                           "avg_fill_ratio": (sum(fills) / len(fills)) if fills else 0, "skipped_for_liquidity": skipped_liq,
                           "skipped_no_entry_bar": skipped_noentry,
                           "data_ended_trades": sum(1 for t in trades if t.exit_reason.startswith("data ended"))}}
    return res


def metrics(period_returns: list[float], equity: list[tuple], trades: list[Trade], cfg: Config) -> dict:
    if not equity:
        return {}
    total = equity[-1][1] - 1
    d0, d1 = date.fromisoformat(equity[0][0]), date.fromisoformat(equity[-1][0])
    yrs = max((d1 - d0).days / 365.25, 1e-9)
    cagr = (1 + total) ** (1 / yrs) - 1 if total > -1 else -1.0
    peak, mdd = 1.0, 0.0
    for _, v in equity:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    ppy = cfg.periods_per_year / cfg.hold_days
    vol = statistics.stdev(period_returns) * math.sqrt(ppy) if len(period_returns) > 2 else None
    mean = statistics.mean(period_returns) if period_returns else 0
    sharpe = (mean * ppy) / vol if vol else None
    nets = [t.net_return for t in trades]
    return {"total_return": total, "cagr": cagr, "max_drawdown": mdd, "volatility_ann": vol, "sharpe_rf0": sharpe,
            "trades": len(trades), "hit_rate": (sum(1 for x in nets if x > 0) / len(nets)) if nets else None,
            "avg_trade": statistics.mean(nets) if nets else None, "median_trade": statistics.median(nets) if nets else None,
            "worst_trade": min(nets) if nets else None, "best_trade": max(nets) if nets else None,
            "periods": len(period_returns), "years": yrs}


def buy_and_hold(ps: PriceSeries, start: str, end: str, costs: Costs) -> dict:
    i0 = ps.index_on_or_before(start)
    i0 = 0 if i0 is None else i0 + 1
    i1 = ps.index_on_or_before(end)
    if i1 is None or i0 >= len(ps.dates) or i1 <= i0:
        return {"error": f"no data for {ps.symbol} in period"}
    c = costs.per_side
    eq, peak, mdd = [], 1.0, 0.0
    for i in range(i0, i1 + 1):
        v = ps.close[i] / ps.open[i0]
        eq.append((ps.dates[i], v))
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    total = (ps.close[i1] * (1 - c)) / (ps.open[i0] * (1 + c)) - 1
    yrs = max((date.fromisoformat(ps.dates[i1]) - date.fromisoformat(ps.dates[i0])).days / 365.25, 1e-9)
    return {"symbol": ps.symbol, "total_return": total, "cagr": (1 + total) ** (1 / yrs) - 1, "max_drawdown": mdd,
            "entry": ps.dates[i0], "exit": ps.dates[i1], "equity": eq[::5]}


# ---------------------------------------------------------------------------------------------
def chronological_split(calendar: list[str], fractions=(0.6, 0.2, 0.2)) -> dict:
    n = len(calendar)
    a = int(n * fractions[0])
    b = int(n * (fractions[0] + fractions[1]))
    return {"train": (calendar[0], calendar[a - 1]), "validation": (calendar[a], calendar[b - 1]), "test": (calendar[b], calendar[-1])}


class ExperimentGuard:
    """Enforces train -> validation -> test discipline and logs test-period runs."""

    def __init__(self, splits: dict, log_path: Path, experiment: str):
        self.splits = splits
        self.log_path = log_path
        self.experiment = experiment

    def _check_not_test(self, start: str, end: str):
        if end >= self.splits["test"][0]:
            raise TestPeriodLocked(f"period {start}..{end} overlaps the locked test period starting {self.splits['test'][0]}")

    def run_period(self, name: str, fn: Callable[[str, str], dict]) -> dict:
        if name == "test":
            raise TestPeriodLocked("use final_test() for the test period")
        s, e = self.splits[name]
        self._check_not_test(s, e)
        return fn(s, e)

    def tune(self, grid: list[dict], fn: Callable[[dict, str, str], dict], metric: str = "sharpe_rf0") -> dict:
        """Evaluate every parameter set on TRAIN, pick the best by `metric`, report it on VALIDATION."""
        s, e = self.splits["train"]
        self._check_not_test(s, e)
        rows = []
        for p in grid:
            r = fn(p, s, e)
            m = (r.get("metrics") or {}).get(metric)
            rows.append({"params": p, "train_metric": m, "train_total_return": (r.get("metrics") or {}).get("total_return")})
        valid = [r for r in rows if r["train_metric"] is not None]
        if not valid:
            return {"grid": rows, "chosen": None, "note": "no parameter set produced a metric on train"}
        best = max(valid, key=lambda r: r["train_metric"])
        vs, ve = self.splits["validation"]
        self._check_not_test(vs, ve)
        val = fn(best["params"], vs, ve)
        return {"grid": rows, "chosen": best["params"], "selection_metric": metric, "validation": val}

    def final_test(self, params: dict, fn: Callable[[dict, str, str], dict], context: dict) -> dict:
        s, e = self.splits["test"]
        h = hashlib.sha256(json.dumps({"exp": self.experiment, "params": params, "ctx": context}, sort_keys=True, default=str).encode()).hexdigest()[:16]
        prior = []
        if self.log_path.exists():
            for line in self.log_path.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("experiment") == self.experiment and rec.get("test_period") == [s, e]:
                    prior.append(rec)
        res = fn(params, s, e)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"experiment": self.experiment, "hash": h, "params": params, "test_period": [s, e],
                                "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                "total_return": (res.get("metrics") or {}).get("total_return")}) + "\n")
        distinct = {p["hash"] for p in prior} | {h}
        warn = None
        if prior:
            warn = (f"This test period has been evaluated {len(prior)} time(s) before for this experiment "
                    f"({len(distinct)} distinct configurations). Treat the result as optimistic: repeated looks at the test set leak information.")
        res["test_run"] = {"hash": h, "prior_runs": len(prior), "distinct_configs": len(distinct), "warning": warn}
        return res
