"""End-to-end backtest workflows for stocks and Solana memecoins.

Both workflows: build the universe -> load data (recording coverage and failures) -> chronological
split -> tune on train -> check on validation -> single logged run on test -> passive baselines ->
case-study search for the research targets -> explicit limitations. Nothing is reported that was not
computed from the loaded data.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timezone
from pathlib import Path

from ..providers.prices import CsvPriceProvider, PriceSeries, ProviderError
from ..stocks.features import fundamental_features, technical_features
from ..stocks.fundamentals import Fundamentals
from ..stocks.scoring import factor_table, score_horizon
from . import engine as E

HOLD_BY_HORIZON = {"short": [10, 21], "medium": [63], "long": [252]}


# ---------------------------------------------------------------------------------------------
def find_case_studies(assets: dict[str, PriceSeries], threshold: float, window: int, target: int) -> dict:
    """Assets whose price rose by >= threshold within `window` bars at any point in the loaded history
    (trough-to-later-peak inside the window, using closes). Labeled case studies, NOT the test universe."""
    found = []
    for s, ps in assets.items():
        c = ps.close
        best = (0.0, None, None)
        for i in range(len(c)):
            j_hi = min(len(c), i + window + 1)
            if j_hi - i < 2 or c[i] <= 0:
                continue
            seg_max = max(range(i + 1, j_hi), key=lambda k: c[k])
            g = c[seg_max] / c[i] - 1
            if g > best[0]:
                best = (g, i, seg_max)
        if best[0] >= threshold:
            found.append({"symbol": s, "gain": best[0], "from": ps.dates[best[1]], "to": ps.dates[best[2]],
                          "data_ended": ps.meta.get("data_ended", False)})
    found.sort(key=lambda r: -r["gain"])
    return {"threshold": threshold, "window_bars": window, "target": target, "found": len(found), "met": len(found) >= target,
            "assets_scanned": len(assets), "cases": found[:200],
            "statement": (f"Found {len(found)} assets meeting the threshold among {len(assets)} with data; research target was {target}. "
                          + ("Target met." if len(found) >= target else "Target NOT met with the available data; do not treat the case list as complete."))}


def _survivorship_report(assets: dict[str, PriceSeries], universe_source: str, end: str) -> dict:
    ended = [s for s, ps in assets.items() if (date.fromisoformat(end) - date.fromisoformat(ps.dates[-1])).days > 5]
    for s in ended:
        assets[s].meta["data_ended"] = True
    biased = universe_source in ("watchlist", "discovery") or not ended
    return {"universe_source": universe_source, "assets_with_data": len(assets), "assets_whose_data_ended": len(ended),
            "ended_examples": ended[:20], "survivorship_biased": biased,
            "statement": ("Universe contains only assets that exist/are popular today, so failures are missing: results are biased upward and "
                          "cannot be used as evidence the strategy works." if biased else
                          f"Universe includes {len(ended)} asset(s) whose data ends before the test end (delisted/dead), which reduces survivorship bias.")}


# ---------------------------------------------------------------------------------------------
# Stocks
def stock_strategy(horizon: str, bench: PriceSeries | None, facts: dict | None, full_splits: dict, kind: str = "model"):
    bench_sym = bench.symbol if bench is not None else None

    def strat(view: E.PointInTimeView, elig: list[str]):
        b = view.series(bench_sym) if bench_sym and bench_sym in view.symbols() else None
        out = []
        for s in elig:
            if s == bench_sym:
                continue
            px = view.series(s)
            tech = technical_features(px, b, None)
            if kind == "momentum":
                v = tech.get("rs_12_1", tech.get("mom_12_1"))
                if v is not None:
                    out.append((s, v))
                continue
            fu = {}
            if facts and facts.get(s):
                fu = fundamental_features(Fundamentals(facts[s], as_of=view.as_of), px, splits_all=full_splits.get(s, {}))
                fu.pop("_summary", None)
            sc = score_horizon(factor_table(tech, fu, {}), horizon)
            if sc["score"] is not None:
                out.append((s, sc["score"]))
        out.sort(key=lambda x: -x[1])
        return out
    return strat


def all_strategy(bench_sym: str | None):
    def strat(view, elig):
        return [(s, 0.0) for s in elig if s != bench_sym]
    return strat


def run_stock_backtest(load_series, symbols: list[str], bench_symbol: str, runs_dir: Path, *, horizon: str = "short",
                       universe_source: str = "watchlist", sec=None, include_fundamentals: bool = False,
                       costs: E.Costs | None = None, progress=None, provider_name: str = "price provider") -> dict:
    costs = costs or E.Costs()
    assets, failures = {}, []
    for i, s in enumerate(symbols):
        try:
            assets[s] = load_series(s)
        except ProviderError as e:
            failures.append({"symbol": s, "error": str(e)})
        if progress:
            progress(i + 1, len(symbols) + 1, f"prices {s}")
    try:
        bench = load_series(bench_symbol)
    except ProviderError as e:
        return {"status": "error", "error": f"benchmark {bench_symbol} unavailable: {e}", "failures": failures}
    if len(assets) < 3:
        return {"status": "error", "error": "fewer than 3 assets with data; cannot backtest", "failures": failures}
    facts, fact_fail = {}, []
    if include_fundamentals and sec is not None:
        for s in assets:
            try:
                info = sec.lookup(s)
                if info:
                    facts[s], _ = sec.company_facts(info["cik"])
            except ProviderError as e:
                fact_fail.append({"symbol": s, "error": str(e)})
    calendar = bench.dates[252:]
    splits = E.chronological_split(calendar)
    end = calendar[-1]
    surv = _survivorship_report(assets, universe_source, end)
    full_splits = {s: ps.splits for s, ps in assets.items()}
    universe = dict(assets)
    universe[bench_symbol] = bench
    guard = E.ExperimentGuard(splits, runs_dir / "test_runs.jsonl", f"stocks:{horizon}:{','.join(sorted(assets))}:fund={include_fundamentals}")
    n_max = max(1, len(assets) // 3)
    grid = [{"top_n": n, "hold_days": h} for n in sorted({min(3, n_max), min(5, n_max), min(10, n_max)}) for h in HOLD_BY_HORIZON[horizon]]

    def runner(kind):
        def fn(params, s, e):
            cfg = E.Config(start=s, end=e, hold_days=params["hold_days"], top_n=params["top_n"], costs=costs)
            strat = stock_strategy(horizon, bench, facts if include_fundamentals else None, full_splits, kind)
            return E.run(universe, strat, cfg, bench.dates)
        return fn

    def ew(s, e, hold):
        return E.run(universe, all_strategy(bench_symbol), E.Config(start=s, end=e, hold_days=hold, top_n=None, costs=costs), bench.dates)

    if progress:
        progress(len(symbols), len(symbols) + 1, "tuning on train")
    tuned = guard.tune(grid, runner("model"))
    chosen = tuned["chosen"] or grid[0]
    test = guard.final_test(chosen, runner("model"), {"symbols": sorted(assets), "costs": costs.__dict__})
    out_periods = {}
    for name in ("train", "validation", "test"):
        s, e = splits[name]
        if name == "test":
            res = test
        elif name == "validation":
            res = tuned.get("validation") or runner("model")(chosen, s, e)
        else:
            res = runner("model")(chosen, s, e)
        out_periods[name] = {
            "range": [s, e], "strategy": _summ(res),
            "baseline_buy_hold_benchmark": _bh(E.buy_and_hold(bench, s, e, costs)),
            "baseline_equal_weight_universe": _summ(ew(s, e, chosen["hold_days"])),
            "baseline_momentum_12_1": _summ(runner("momentum")(chosen, s, e)),
        }
    case = find_case_studies(assets, 0.5, 252, 500)
    limitations = [
        surv["statement"],
        "Prices: " + provider_name + ". Adjusted for splits and dividends (total return).",
        "Fundamentals: " + ("SEC XBRL facts filtered by filing date (point-in-time)." if include_fundamentals else "not used in this run (technical factors only)."),
        "Sector relative-strength and post-earnings factors are not reconstructed historically; they are excluded and weights renormalised.",
        "News/sentiment and macro data are not point-in-time in the free sources used, so they are not part of any backtested signal.",
        f"Costs per side: {costs.per_side * 1e4:.1f} bps (commission {costs.commission_bps}, half-spread {costs.spread_bps / 2}, slippage {costs.slippage_bps}); "
        f"positions limited to {costs.max_adv_frac:.0%} of 20-day dollar volume.",
        "Signals at close t, entries at next open; equal-weight, non-overlapping holding periods.",
    ]
    if any((p["strategy"].get("metrics") or {}).get("periods", 0) < 12 for p in out_periods.values()):
        limitations.append("Some periods have fewer than 12 rebalances: results are statistically weak.")
    return {"status": "ok", "kind": "stocks", "horizon": horizon, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "universe": {"requested": len(symbols), "loaded": len(assets), "failures": failures, "fundamentals_failures": fact_fail,
                         "symbols": sorted(assets)},
            "survivorship": surv, "splits": splits, "tuning": {"grid": tuned["grid"], "chosen": chosen, "metric": tuned.get("selection_metric")},
            "periods": out_periods, "test_run": test.get("test_run"), "case_studies": case, "limitations": limitations,
            "disclaimer": "Historical simulation under stated assumptions. Past results do not predict future returns."}


def _summ(res: dict) -> dict:
    if res.get("error"):
        return {"error": res["error"]}
    return {"metrics": res.get("metrics"), "diagnostics": res.get("diagnostics"),
            "equity": [(d, round(v, 5)) for d, v in res.get("equity", [])], "trades_sample": res.get("trades", [])[:60]}


def _bh(res: dict) -> dict:
    return res if res.get("error") else {k: res[k] for k in ("symbol", "total_return", "cagr", "max_drawdown", "entry", "exit", "equity")}


# ---------------------------------------------------------------------------------------------
# Memecoins
def bars_to_series(symbol: str, rows: list[list], meta: dict | None = None) -> PriceSeries:
    """GeckoTerminal OHLCV rows -> PriceSeries. The `volume` field holds USD volume and `close_split`
    is set to 1.0 so that engine.adv_usd() returns average USD volume."""
    d = [datetime.fromtimestamp(r[0], timezone.utc).date().isoformat() for r in rows]
    ps = PriceSeries(symbol, d, [float(r[1]) for r in rows], [float(r[2]) for r in rows], [float(r[3]) for r in rows],
                     [float(r[4]) for r in rows], [1.0] * len(rows), [float(r[5]) for r in rows])
    ps.meta = meta or {}
    return ps


def token_exit_model(costs: E.Costs, data_end: str, exit_volume_multiple: float = 5.0, grace_bars: int = 7):
    """Exit at the first bar at/after the planned exit whose USD volume >= multiple x position; price impact
    min(50%, position/volume) is deducted. If no such bar exists before the token's data ends, the position is
    unexitable (value 0). If the period ends first, mark at the last close minus impact."""
    def model(ps: PriceSeries, e: int, x: int, position_usd: float, i_end: int):
        last_data = len(ps.dates) - 1
        lim = min(i_end, x + grace_bars)
        k = min(x, i_end)
        while k <= lim:
            v = ps.volume[k]
            if v >= exit_volume_multiple * position_usd:
                impact = min(0.5, position_usd / v)
                return ps.dates[k], ps.close[k] * (1 - impact), "exit bar with sufficient volume" + (" (delayed)" if k > x else "")
            k += 1
        dead = (date.fromisoformat(data_end) - date.fromisoformat(ps.dates[last_data])).days > 2
        if dead and last_data <= lim:
            return ps.dates[last_data], 0.0, "data ended (dead/no trades) without an exitable bar: total loss"
        v = max(ps.volume[lim], 1.0)
        impact = min(0.9, position_usd / v)
        return ps.dates[lim], ps.close[lim] * (1 - impact), "forced sale after grace period / at period end, heavy impact applied"
    return model


def meme_breakout_strategy(lookback: int = 3, min_volume_usd: float = 50_000):
    def strat(view: E.PointInTimeView, elig: list[str]):
        out = []
        for s in elig:
            ps = view.series(s)
            if len(ps) < lookback + 4:
                continue
            ret = ps.close[-1] / ps.close[-1 - lookback] - 1 if ps.close[-1 - lookback] else None
            v_recent = sum(ps.volume[-lookback:]) / lookback
            v_prior = sum(ps.volume[-lookback - 4:-lookback]) / 4 or 1
            if ret is None or v_recent < min_volume_usd:
                continue
            if ret > 0.2 and v_recent / v_prior > 1.5:
                out.append((s, ret))
        out.sort(key=lambda x: -x[1])
        return out
    return strat


def load_memecoin_universe_csv(path: Path) -> list[dict]:
    rows = []
    for r in csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()):
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        if r.get("pool_address"):
            rows.append(r)
    return rows


def run_memecoin_backtest(fetch_ohlcv, universe: list[dict], bench_rows: list[list] | None, runs_dir: Path, *,
                          universe_source: str, costs: E.Costs | None = None, position_usd: float = 1_000.0, progress=None) -> dict:
    costs = costs or E.Costs(commission_bps=50, spread_bps=50, slippage_bps=50, max_adv_frac=0.05)
    assets, failures = {}, []
    for i, u in enumerate(universe):
        try:
            rows = fetch_ohlcv(u["pool_address"])
            if len(rows) >= 5:
                assets[u.get("symbol") or u["pool_address"][:6]] = bars_to_series(u.get("symbol") or u["pool_address"][:6], rows, {"pool": u["pool_address"], "mint": u.get("mint")})
            else:
                failures.append({"pool": u["pool_address"], "error": f"only {len(rows)} daily bars"})
        except ProviderError as e:
            failures.append({"pool": u["pool_address"], "error": str(e)})
        if progress:
            progress(i + 1, len(universe) + 1, f"OHLCV {u.get('symbol') or u['pool_address'][:6]}")
    if len(assets) < 3:
        return {"status": "error", "error": f"only {len(assets)} tokens with usable history", "failures": failures}
    calendar = sorted({d for ps in assets.values() for d in ps.dates})
    end = calendar[-1]
    surv = _survivorship_report(assets, universe_source, end)
    splits = E.chronological_split(calendar)
    capital = position_usd * 5
    guard = E.ExperimentGuard(splits, runs_dir / "test_runs.jsonl", f"memecoins:{universe_source}:{len(assets)}")
    grid = [{"top_n": n, "hold_days": h, "lookback": lb} for n in (3, 5) for h in (3, 7) for lb in (2, 3)]
    exit_model = token_exit_model(costs, end)

    def fn(params, s, e):
        cfg = E.Config(start=s, end=e, hold_days=params["hold_days"], top_n=params["top_n"], capital=position_usd * params["top_n"],
                       min_history=params["lookback"] + 4, costs=costs, periods_per_year=365, unexitable_is_total_loss=True)
        return E.run(assets, meme_breakout_strategy(params["lookback"]), cfg, calendar, exit_model=exit_model)

    tuned = guard.tune(grid, fn)
    chosen = tuned["chosen"] or grid[0]
    test = guard.final_test(chosen, fn, {"tokens": sorted(assets), "costs": costs.__dict__})
    bench = bars_to_series("SOL", bench_rows) if bench_rows else None
    periods = {}
    for name in ("train", "validation", "test"):
        s, e = splits[name]
        res = test if name == "test" else (tuned.get("validation") if name == "validation" and tuned.get("validation") else fn(chosen, s, e))
        ew = E.run(assets, all_strategy(None), E.Config(start=s, end=e, hold_days=chosen["hold_days"], top_n=None, capital=capital,
                                                        min_history=2, costs=costs, periods_per_year=365, unexitable_is_total_loss=True),
                   calendar, exit_model=exit_model)
        periods[name] = {"range": [s, e], "strategy": _summ(res), "baseline_equal_weight_universe": _summ(ew),
                         "baseline_buy_hold_SOL": _bh(E.buy_and_hold(bench, s, e, costs)) if bench else {"error": "SOL benchmark unavailable"}}
    case = find_case_studies(assets, 9.0, 180, 500)
    limitations = [
        surv["statement"],
        "Price history: GeckoTerminal public API, daily bars, at most the last 180 days. Longer history needs a paid plan or another source.",
        "Historical liquidity, holder distribution, contract state and social metrics are not available point-in-time from free sources, so the "
        "backtested signal uses only price and USD volume. The dashboard's contract/holder/social factors are therefore UNTESTED.",
        "Exits need a bar whose USD volume is at least 5x the position; otherwise the exit is delayed up to 7 bars, and if the token stops trading the "
        "position is counted as a total loss. Price impact = position / bar volume (capped). These are rough approximations of AMM execution.",
        f"Costs per side: {costs.per_side * 100:.2f}% (DEX/LP fee, spread and slippage assumptions), on top of the impact model.",
        "A 10x case study is measured trough-to-peak within 180 days on daily closes; intraday spikes are missed and peaks may not have been exitable.",
    ]
    return {"status": "ok", "kind": "memecoins", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "universe": {"requested": len(universe), "loaded": len(assets), "failures": failures, "symbols": sorted(assets)},
            "survivorship": surv, "splits": splits, "tuning": {"grid": tuned["grid"], "chosen": chosen, "metric": tuned.get("selection_metric")},
            "periods": periods, "test_run": test.get("test_run"), "case_studies": case, "limitations": limitations,
            "disclaimer": "Historical simulation under stated assumptions. Past results do not predict future returns."}
