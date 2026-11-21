"""Transparent, rule-based scoring per horizon.

Each factor maps a raw value to a 0-100 sub-score with a published piecewise-linear rule (thresholds
below). The horizon score is the weight-averaged sub-score over factors that have data. Missing factors
are excluded and reduce *coverage*, which drives the confidence label. Nothing here is fitted to data;
the thresholds are heuristics and their predictive value is an open question the backtester tests.

Confidence describes data completeness and freshness — not the probability that the price rises.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

HORIZONS = {
    "short": {"label": "Short term (< 3 months)", "review": "Re-check weekly; thesis window up to ~3 months."},
    "medium": {"label": "Medium term (3-12 months)", "review": "Re-check after each quarterly filing (10-Q/10-K)."},
    "long": {"label": "Long term (1-5 years)", "review": "Re-check annually and after each 10-K; tolerate volatility."},
}

WEIGHTS = {
    "short": {"trend": 0.15, "rsi": 0.10, "macd": 0.10, "rs_1m": 0.15, "rs_3m": 0.15, "volume": 0.10,
              "sector_rs_3m": 0.10, "volatility": 0.10, "post_earnings": 0.05},
    "medium": {"rs_6m": 0.10, "rs_12_1": 0.15, "trend": 0.10, "revenue_growth": 0.15, "earnings_growth": 0.10,
               "margin_trend": 0.10, "valuation": 0.10, "sector_rs_6m": 0.10, "volatility": 0.05, "fcf_margin": 0.05},
    "long": {"revenue_growth": 0.15, "gross_margin": 0.10, "operating_margin": 0.10, "fcf_margin": 0.15,
             "balance_sheet": 0.10, "fcf_yield": 0.15, "dilution": 0.10, "rs_12_1": 0.05, "drawdown": 0.10},
}


def lin(x: float, x0: float, x1: float) -> float:
    """0 at x0, 100 at x1, clamped. Works for decreasing maps when x1 < x0."""
    if x1 == x0:
        return 50.0
    t = (x - x0) / (x1 - x0)
    return max(0.0, min(100.0, 100.0 * t))


def _pct(x):
    return None if x is None else f"{x * 100:+.1f}%"


def _pct0(x):
    return None if x is None else f"{x * 100:.1f}%"


@dataclass
class FactorResult:
    key: str
    label: str
    group: str
    value: float | None
    display: str | None
    subscore: float | None
    status: str          # ok | missing | n/a
    rule: str
    note: str | None = None


# ---- factor rules --------------------------------------------------------------------------
def f_trend(t):
    p, s50, s200, sl = t.get("last_close"), t.get("sma50"), t.get("sma200"), t.get("sma50_slope_20d")
    rule = "25 pts each: price>SMA50, price>SMA200, SMA50>SMA200, SMA50 rising over 20d"
    if p is None or s50 is None or s200 is None:
        return FactorResult("trend", "Trend (moving averages)", "technical", None, None, None, "missing", rule, "needs 200 daily bars")
    pts = 25 * (p > s50) + 25 * (p > s200) + 25 * (s50 > s200) + 25 * ((sl or 0) > 0)
    disp = f"px {p:.2f} / SMA50 {s50:.2f} / SMA200 {s200:.2f}"
    return FactorResult("trend", "Trend (moving averages)", "technical", pts, disp, float(pts), "ok", rule)


def f_rsi(t):
    r = t.get("rsi14")
    rule = "RSI<30: 30 (oversold, ambiguous); 30-50: 30->55; 50-65: 55->85; 65-75: 85->60; >75: 40 (stretched)"
    if r is None:
        return FactorResult("rsi", "RSI(14) regime", "technical", None, None, None, "missing", rule)
    if r < 30:
        s = 30.0
    elif r < 50:
        s = 30 + (r - 30) / 20 * 25
    elif r < 65:
        s = 55 + (r - 50) / 15 * 30
    elif r < 75:
        s = 85 - (r - 65) / 10 * 25
    else:
        s = 40.0
    return FactorResult("rsi", "RSI(14) regime", "technical", r, f"{r:.1f}", s, "ok", rule)


def f_macd(t):
    h, hp = t.get("macd_hist"), t.get("macd_hist_prev")
    rule = "histogram >0 & rising: 80; >0 & falling: 60; <0 & rising: 45; <0 & falling: 20"
    if h is None or hp is None:
        return FactorResult("macd", "MACD(12,26,9) histogram", "technical", None, None, None, "missing", rule)
    s = (80 if h > hp else 60) if h > 0 else (45 if h > hp else 20)
    return FactorResult("macd", "MACD(12,26,9) histogram", "technical", h, f"{h:+.3f} (5d ago {hp:+.3f})", float(s), "ok", rule)


def _rs(key, label, x0, x1):
    def f(t):
        v = t.get(key)
        rule = f"relative return vs benchmark: {x0 * 100:+.0f}% -> 0, {x1 * 100:+.0f}% -> 100"
        if v is None:
            return FactorResult(key, label, "technical" if "sector" not in key else "sector", None, None, None, "missing", rule)
        return FactorResult(key, label, "technical" if "sector" not in key else "sector", v, _pct(v), lin(v, x0, x1), "ok", rule)
    return f


def f_volume(t):
    vr, r20 = t.get("volume_ratio_20_120"), t.get("ret_20d")
    rule = "20d/120d volume ratio 0.8->0 .. 2.0->100 when 20d return >0; inverted when price fell (distribution)"
    if vr is None or r20 is None:
        return FactorResult("volume", "Volume trend", "technical", None, None, None, "missing", rule)
    s = lin(vr, 0.8, 2.0)
    s = s if r20 >= 0 else 100 - s
    return FactorResult("volume", "Volume trend", "technical", vr, f"{vr:.2f}x avg, 20d return {_pct(r20)}", s, "ok", rule)


def f_volatility(t):
    v = t.get("vol60")
    rule = "annualised 60d volatility: 20% -> 100, 80% -> 0 (lower risk scores higher)"
    if v is None:
        return FactorResult("volatility", "Volatility (risk)", "risk", None, None, None, "missing", rule)
    return FactorResult("volatility", "Volatility (risk)", "risk", v, _pct0(v), lin(v, 0.80, 0.20), "ok", rule)


def f_drawdown(t):
    d = t.get("max_drawdown_1y")
    rule = "1y max drawdown: -60% -> 0, -10% -> 100"
    if d is None:
        return FactorResult("drawdown", "Drawdown resilience (1y)", "risk", None, None, None, "missing", rule)
    return FactorResult("drawdown", "Drawdown resilience (1y)", "risk", d, _pct(d), lin(d, -0.60, -0.10), "ok", rule)


def f_post_earnings(t, ctx):
    pe = ctx.get("post_earnings")
    rule = "only if a 10-Q/10-K/8-K item 2.02 was filed in the last 45 days: excess return since filing -10% -> 0, +10% -> 100 (post-earnings drift hypothesis)"
    if pe is None:
        return FactorResult("post_earnings", "Post-earnings reaction", "catalyst", None, None, None, "n/a", rule, "no earnings filing in last 45 days")
    v = pe["excess_return"]
    return FactorResult("post_earnings", "Post-earnings reaction", "catalyst", v,
                        f"{_pct(v)} vs benchmark since {pe['form']} filed {pe['filed']}", lin(v, -0.10, 0.10), "ok", rule)


def f_rev_growth(fu):
    v = fu.get("revenue_growth")
    rule = "TTM revenue growth YoY: -5% -> 0, +30% -> 100"
    if v is None:
        return FactorResult("revenue_growth", "Revenue growth (TTM YoY)", "fundamental", None, None, None, "missing", rule)
    return FactorResult("revenue_growth", "Revenue growth (TTM YoY)", "fundamental", v, _pct(v), lin(v, -0.05, 0.30), "ok", rule)


def f_earn_growth(fu):
    g, ni, nm, nmp = fu.get("earnings_growth"), fu.get("net_income_ttm"), fu.get("net_margin"), fu.get("net_margin_prev")
    rule = "prior TTM NI >0: growth -20% -> 0, +40% -> 100; turned profitable: 75; still loss-making: net-margin change -5pp -> 0, +5pp -> 50"
    if g is not None:
        return FactorResult("earnings_growth", "Earnings growth (TTM YoY)", "fundamental", g, _pct(g), lin(g, -0.20, 0.40), "ok", rule)
    if ni is not None and ni > 0 and nmp is not None and nmp <= 0:
        return FactorResult("earnings_growth", "Earnings growth (TTM YoY)", "fundamental", None, "turned profitable", 75.0, "ok", rule)
    if nm is not None and nmp is not None:
        d = nm - nmp
        return FactorResult("earnings_growth", "Earnings growth (TTM YoY)", "fundamental", d, f"loss-making; net margin {_pct(d)} YoY",
                            lin(d, -0.05, 0.05) / 2, "ok", rule)
    return FactorResult("earnings_growth", "Earnings growth (TTM YoY)", "fundamental", None, None, None, "missing", rule)


def f_margin_trend(fu):
    a, b = fu.get("operating_margin"), fu.get("operating_margin_prev")
    rule = "operating-margin change YoY: -5pp -> 0, +5pp -> 100"
    if a is None or b is None:
        return FactorResult("margin_trend", "Operating-margin trend", "fundamental", None, None, None, "missing", rule)
    d = a - b
    return FactorResult("margin_trend", "Operating-margin trend", "fundamental", d, f"{_pct0(b)} -> {_pct0(a)}", lin(d, -0.05, 0.05), "ok", rule)


def f_valuation(fu):
    pe, ps = fu.get("pe"), fu.get("ps")
    rule = "profitable: P/E 10 -> 100, 60 -> 0; otherwise P/S 1 -> 100, 20 -> 0"
    if pe is not None:
        return FactorResult("valuation", "Valuation", "fundamental", pe, f"P/E {pe:.1f} (est.)", lin(pe, 60, 10), "ok", rule)
    if ps is not None:
        return FactorResult("valuation", "Valuation", "fundamental", ps, f"P/S {ps:.1f} (est., unprofitable)", lin(ps, 20, 1), "ok", rule)
    return FactorResult("valuation", "Valuation", "fundamental", None, None, None, "missing", rule)


def _simple(key, label, src, x0, x1, fmt, group="fundamental"):
    def f(fu):
        v = fu.get(src)
        rule = f"{label}: {fmt(x0)} -> 0, {fmt(x1)} -> 100"
        if v is None:
            return FactorResult(key, label, group, None, None, None, "missing", rule)
        return FactorResult(key, label, group, v, fmt(v), lin(v, x0, x1), "ok", rule)
    return f


def f_balance(fu):
    de, cash, debt, eq = fu.get("debt_to_equity"), fu.get("cash"), fu.get("debt"), fu.get("equity")
    rule = "debt/equity 2.0 -> 0, 0 -> 100; net cash (cash > debt) floors at 90; negative equity: 10"
    if eq is not None and eq <= 0:
        return FactorResult("balance_sheet", "Balance sheet", "fundamental", None, "negative shareholders' equity", 10.0, "ok", rule,
                            "negative equity can come from buybacks; check the filing")
    if de is None and debt is None and cash is None:
        return FactorResult("balance_sheet", "Balance sheet", "fundamental", None, None, None, "missing", rule)
    s = lin(de, 2.0, 0.0) if de is not None else 50.0
    if cash is not None and (debt or 0) < cash:
        s = max(s, 90.0)
    disp = (f"D/E {de:.2f}" if de is not None else "D/E n/a") + (f", net cash" if cash is not None and (debt or 0) < cash else "")
    return FactorResult("balance_sheet", "Balance sheet", "fundamental", de, disp, s, "ok", rule)




def factor_table(tech: dict, fund: dict, ctx: dict) -> dict[str, FactorResult]:
    fs = [
        f_trend(tech), f_rsi(tech), f_macd(tech),
        _rs("rs_1m", "Relative strength 1m vs SPY", -0.10, 0.10)(tech),
        _rs("rs_3m", "Relative strength 3m vs SPY", -0.15, 0.15)(tech),
        _rs("rs_6m", "Relative strength 6m vs SPY", -0.25, 0.25)(tech),
        _rs("rs_12_1", "12-1 month momentum vs SPY", -0.30, 0.30)(tech),
        _rs("sector_rs_3m", "Sector ETF vs SPY, 3m", -0.08, 0.08)(tech),
        _rs("sector_rs_6m", "Sector ETF vs SPY, 6m", -0.12, 0.12)(tech),
        f_volume(tech), f_volatility(tech), f_drawdown(tech), f_post_earnings(tech, ctx),
        f_rev_growth(fund), f_earn_growth(fund), f_margin_trend(fund), f_valuation(fund),
        _simple("gross_margin", "Gross margin (TTM)", "gross_margin", 0.20, 0.70, _pct0)(fund),
        _simple("operating_margin", "Operating margin (TTM)", "operating_margin", -0.10, 0.30, _pct0)(fund),
        _simple("fcf_margin", "Free-cash-flow margin (TTM)", "fcf_margin", -0.10, 0.25, _pct0)(fund),
        _simple("fcf_yield", "FCF yield (est.)", "fcf_yield", -0.05, 0.08, _pct0)(fund),
        _simple("dilution", "Share count change YoY", "share_change_yoy", 0.10, -0.03, _pct)(fund),
        f_balance(fund),
    ]
    return {f.key: f for f in fs}


def score_horizon(table: dict[str, FactorResult], horizon: str, data_mode: str = "live", stale: bool = False) -> dict:
    w = WEIGHTS[horizon]
    num = den = missing_w = na_w = 0.0
    contrib = []
    for k, wt in w.items():
        f = table[k]
        if f.status == "ok" and f.subscore is not None:
            num += wt * f.subscore
            den += wt
            contrib.append((k, wt, f.subscore))
        elif f.status == "n/a":
            na_w += wt
        else:
            missing_w += wt
    total_applicable = sum(w.values()) - na_w
    coverage = den / total_applicable if total_applicable else 0.0
    score = num / den if den else None
    reasons_pos, reasons_neg = [], []
    if den:
        scored = sorted(((wt / den) * (s - 50), k) for k, wt, s in contrib)
        for impact, k in reversed(scored):
            if impact > 1 and len(reasons_pos) < 3:
                reasons_pos.append({"factor": table[k].label, "display": table[k].display, "impact": round(impact, 1)})
        for impact, k in scored:
            if impact < -1 and len(reasons_neg) < 3:
                reasons_neg.append({"factor": table[k].label, "display": table[k].display, "impact": round(impact, 1)})
    if data_mode == "sample":
        conf = "Sample data"
    elif score is None:
        conf = "None"
    else:
        conf = "High" if coverage >= 0.85 else "Medium" if coverage >= 0.6 else "Low"
        if stale:  # stale data downgrades one level
            conf = {"High": "Medium", "Medium": "Low"}.get(conf, conf)
    return {
        "horizon": horizon, "label": HORIZONS[horizon]["label"], "score": None if score is None else round(score, 1),
        "coverage": round(coverage, 2), "confidence": conf,
        "confidence_basis": f"{coverage * 100:.0f}% of applicable factor weight has data" + ("; data stale" if stale else ""),
        "missing": [table[k].label for k in w if table[k].status == "missing"],
        "not_applicable": [table[k].label for k in w if table[k].status == "n/a"],
        "reasons_for": reasons_pos, "reasons_against": reasons_neg,
        "weights": {table[k].label: wt for k, wt in w.items()},
        "review": HORIZONS[horizon]["review"],
    }


def factors_json(table: dict[str, FactorResult]) -> list[dict]:
    return [asdict(f) for f in table.values()]
