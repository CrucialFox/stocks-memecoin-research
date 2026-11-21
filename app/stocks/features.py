"""Feature extraction shared by the live dashboard and the backtester (so the backtest tests the same
model the dashboard shows). All functions take point-in-time inputs: price series already sliced to the
decision date and a Fundamentals object built with `as_of` = decision date."""
from __future__ import annotations

from .. import indicators as ind
from ..providers.prices import PriceSeries
from .fundamentals import Fundamentals, split_factor_since


def aligned_return(a: PriceSeries, b: PriceSeries | None, n: int) -> tuple[float | None, float | None]:
    """n-bar return of `a`, and of `b` over the same calendar dates (benchmark)."""
    if len(a) <= n:
        return None, None
    ra = a.close[-1] / a.close[-1 - n] - 1
    if b is None or not len(b):
        return ra, None
    start_d, end_d = a.dates[-1 - n], a.dates[-1]
    i0, i1 = b.index_on_or_before(start_d), b.index_on_or_before(end_d)
    if i0 is None or i1 is None or i1 <= i0:
        return ra, None
    return ra, b.close[i1] / b.close[i0] - 1


def technical_features(px: PriceSeries, bench: PriceSeries | None, sector: PriceSeries | None) -> dict:
    c = px.close
    f: dict = {"last_close": c[-1] if c else None, "last_date": px.last_date, "bars": len(c)}
    if len(c) < 30:
        return f
    s50, s200 = ind.sma(c, 50), ind.sma(c, 200)
    f["sma50"], f["sma200"] = ind.last(s50), (s200[-1] if s200 else None)
    f["sma50_slope_20d"] = (s50[-1] / s50[-21] - 1) if len(s50) > 21 and s50[-21] and s50[-1] else None
    f["rsi14"] = ind.last(ind.rsi(c, 14))
    line, sig, hist = ind.macd(c)
    f["macd"], f["macd_signal"], f["macd_hist"] = ind.last(line), ind.last(sig), ind.last(hist)
    f["macd_hist_prev"] = hist[-6] if len(hist) > 6 else None
    a = ind.atr(px.high, px.low, c, 14)
    f["atr14"] = ind.last(a)
    f["vol20"] = ind.realized_vol(c, 20)
    f["vol60"] = ind.realized_vol(c, 60)
    f["ret_1m"], b1 = aligned_return(px, bench, 21)
    f["ret_3m"], b3 = aligned_return(px, bench, 63)
    f["ret_6m"], b6 = aligned_return(px, bench, 126)
    f["ret_12m"], b12 = aligned_return(px, bench, 252)
    f["bench_ret_1m"], f["bench_ret_3m"], f["bench_ret_6m"], f["bench_ret_12m"] = b1, b3, b6, b12
    f["rs_1m"] = ind.relative_return(f["ret_1m"], b1)
    f["rs_3m"] = ind.relative_return(f["ret_3m"], b3)
    f["rs_6m"] = ind.relative_return(f["ret_6m"], b6)
    f["mom_12_1"] = ind.momentum_12_1(c)
    if bench is not None and len(c) >= 253:
        i0 = bench.index_on_or_before(px.dates[-253])
        i1 = bench.index_on_or_before(px.dates[-22])
        if i0 is not None and i1 is not None and i1 > i0:
            f["rs_12_1"] = ind.relative_return(f["mom_12_1"], bench.close[i1] / bench.close[i0] - 1)
    if len(px.volume) >= 120 and sum(px.volume[-120:]) > 0:
        v20 = sum(px.volume[-20:]) / 20
        v120 = sum(px.volume[-120:]) / 120
        f["volume_ratio_20_120"] = v20 / v120 if v120 else None
        f["ret_20d"] = c[-1] / c[-21] - 1 if len(c) > 21 else None
        f["adv20_usd"] = sum(px.close_split[-20 + i] * px.volume[-20 + i] for i in range(20)) / 20
    f["max_drawdown_1y"] = ind.max_drawdown(c[-252:])
    if sector is not None and len(sector) > 130:
        sr3, sb3 = aligned_return(sector, bench, 63)
        sr6, sb6 = aligned_return(sector, bench, 126)
        f["sector_rs_3m"] = ind.relative_return(sr3, sb3)
        f["sector_rs_6m"] = ind.relative_return(sr6, sb6)
    return f


def fundamental_features(fund: Fundamentals | None, px: PriceSeries, splits_all: dict | None = None) -> dict:
    """Valuation uses split-adjusted price x share count converted to the same split basis."""
    if fund is None:
        return {}
    s = fund.summary()
    g = lambda k: (s.get(k) or {}).get("val") if isinstance(s.get(k), dict) else None
    f = {
        "revenue_ttm": g("revenue_ttm"), "net_income_ttm": g("net_income_ttm"),
        "revenue_growth": g("revenue_growth_yoy"), "earnings_growth": g("earnings_growth_yoy"),
        "gross_margin": g("gross_margin"), "operating_margin": g("operating_margin"),
        "operating_margin_prev": g("operating_margin_prev"), "net_margin": g("net_margin"),
        "net_margin_prev": g("net_margin_prev"), "fcf_ttm": g("fcf_ttm"), "fcf_margin": g("fcf_margin"),
        "debt_to_equity": g("debt_to_equity"), "cash": g("cash"), "debt": g("debt"), "equity": g("equity"),
        "share_change_yoy": g("share_change_yoy"), "latest_period_end": s.get("latest_period_end"),
        "latest_filed": s.get("latest_filed"), "_summary": s,
    }
    sh = s.get("shares")
    if sh and px.close_split:
        basis = split_factor_since(splits_all if splits_all is not None else px.splits, sh["end"])
        mcap = px.close_split[-1] * sh["val"] * basis
        f["market_cap"] = mcap
        f["market_cap_note"] = (f"estimated: last split-adjusted close x {sh['val']:,.0f} shares (cover page {sh['end']})"
                                + (f" x split factor {basis:g}" if basis != 1 else ""))
        if f["revenue_ttm"]:
            f["ps"] = mcap / f["revenue_ttm"] if f["revenue_ttm"] > 0 else None
        if f["net_income_ttm"] and f["net_income_ttm"] > 0:
            f["pe"] = mcap / f["net_income_ttm"]
        if f["fcf_ttm"] is not None:
            f["fcf_yield"] = f["fcf_ttm"] / mcap
        if f["debt"] is not None or f["cash"] is not None:
            f["enterprise_value"] = mcap + (f["debt"] or 0) - (f["cash"] or 0)
    return f
