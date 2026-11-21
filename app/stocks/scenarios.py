"""Bull / base / bear scenario arithmetic and rule-generated catalysts, risks and invalidation levels.

Scenarios are *conditional arithmetic*, not forecasts: "if revenue grows X and the market pays multiple
Y, the price would be about Z". Results are rounded to two significant figures and always shown with
their assumptions.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

HORIZON_YEARS = {"short": 0.25, "medium": 1.0, "long": 3.0}


def sig2(x: float | None) -> float | None:
    if x is None or x <= 0 or not math.isfinite(x):
        return None
    d = 2 - int(math.floor(math.log10(abs(x)))) - 1
    return round(x, d)


def volatility_band(price: float, vol: float | None, years: float) -> dict | None:
    if not price or not vol:
        return None
    s = vol * math.sqrt(years)
    return {
        "method": "Lognormal +/-1 standard deviation of trailing 60-day realised volatility, zero drift (no edge assumed). "
                  "Under that model about 68% of outcomes land inside the band; real returns have fat tails, so larger moves are more common than the model implies.",
        "bear": sig2(price * math.exp(-s)), "base": sig2(price), "bull": sig2(price * math.exp(s)),
        "assumptions": {"annual_volatility": round(vol, 3), "years": years},
    }


def fundamental_scenarios(price: float, fu: dict, years: float) -> dict | None:
    """Revenue x price-to-sales multiple, holding share count constant (dilution ignored — flagged)."""
    rev, ps, g = fu.get("revenue_ttm"), fu.get("ps"), fu.get("revenue_growth")
    if not price or not rev or not ps or g is None or rev <= 0:
        return None
    base_g = max(min(g, 0.30), -0.10)

    def grow(g0: float) -> float:
        r, gg = 1.0, g0
        for _ in range(max(1, round(years))):
            r *= 1 + gg
            gg = gg + (0.05 - gg) * 0.25  # growth fades 25%/yr toward 5%
        if years < 1:
            r = (1 + g0) ** years
        return r

    cases = {
        "bear": {"growth": max(base_g - 0.10, -0.15), "multiple_change": -0.35},
        "base": {"growth": base_g, "multiple_change": 0.0},
        "bull": {"growth": base_g + 0.05, "multiple_change": 0.20},
    }
    out = {"method": "Price = (revenue grown at the stated rate, fading 25%/yr toward 5%) x (current P/S x (1 + multiple change)) / shares. "
                     "Share count held constant; dilution, buybacks and margin changes are not modelled.",
           "assumptions": {"current_ps": round(ps, 2), "trailing_revenue_growth": round(g, 3), "years": years}}
    for k, c in cases.items():
        out[k] = sig2(price * grow(c["growth"]) * (1 + c["multiple_change"]))
        out[f"{k}_assumption"] = f"revenue growth starts at {c['growth'] * 100:+.0f}%/yr, P/S multiple {c['multiple_change'] * 100:+.0f}%"
    return out


def build_scenarios(horizon: str, tech: dict, fu: dict) -> dict:
    yrs = HORIZON_YEARS[horizon]
    price = tech.get("last_close_raw") or tech.get("last_close")
    out = {"years": yrs, "volatility": volatility_band(price, tech.get("vol60"), yrs)}
    if horizon != "short":
        out["fundamental"] = fundamental_scenarios(price, fu, yrs)
        if out["fundamental"] is None:
            out["fundamental_unavailable"] = "needs revenue, revenue growth and an estimated P/S (missing or pre-revenue)"
    out["disclaimer"] = "Illustrative arithmetic under stated assumptions. Not a price target or forecast."
    return out


def estimate_next_report(filings: list[dict], today: date | None = None) -> dict | None:
    """Next earnings release estimated from the most recent earnings event (8-K item 2.02, else 10-Q/10-K)."""
    today = today or date.today()
    events = [f for f in filings if (f["form"] == "8-K" and "2.02" in (f.get("items") or ""))]
    kind = "8-K item 2.02 (earnings release)"
    if not events:
        events = [f for f in filings if f["form"] in ("10-Q", "10-K")]
        kind = None
    if not events:
        return None
    last = events[0]
    d = date.fromisoformat(last["filed"])
    nxt = d + timedelta(days=91)
    while nxt < today - timedelta(days=10):
        nxt += timedelta(days=91)
    return {"estimated_date": nxt.isoformat(), "basis": f"last {kind or last['form']} filed {last['filed']} + ~91 days",
            "status": "estimated", "note": "Not a confirmed date. Check the company's investor-relations calendar."}


def catalysts(filings: list[dict], next_report: dict | None, items_map: dict, red_flags: set) -> list[dict]:
    out = []
    if next_report:
        out.append({"type": "Next earnings release (estimated)", "date": next_report["estimated_date"],
                    "detail": next_report["basis"], "status": "estimated"})
    for f in filings[:12]:
        if f["form"] == "8-K" and f.get("items"):
            codes = [c.strip() for c in f["items"].split(",") if c.strip()]
            desc = "; ".join(items_map.get(c, c) for c in codes if c not in ("9.01",))
            if not desc:
                continue
            out.append({"type": "8-K filed" + (" — RED FLAG" if any(c in red_flags for c in codes) else ""),
                        "date": f["filed"], "detail": desc, "url": f["url"], "status": "primary source"})
        elif f["form"] in ("S-1", "S-3", "424B5"):
            out.append({"type": f"{f['form']} (possible share issuance)", "date": f["filed"], "detail": "registration/prospectus filing",
                        "url": f["url"], "status": "primary source"})
    return out[:10]


def risks(tech: dict, fu: dict, filings: list[dict], red_flags: set) -> list[str]:
    r = []
    v = tech.get("vol60")
    if v and v > 0.6:
        r.append(f"High volatility: {v * 100:.0f}% annualised (60d) — large swings in either direction are routine.")
    dd = tech.get("max_drawdown_1y")
    if dd is not None and dd < -0.4:
        r.append(f"Deep drawdown in the last year ({dd * 100:.0f}%).")
    if fu.get("pe") and fu["pe"] > 60:
        r.append(f"Rich earnings multiple (P/E ~{fu['pe']:.0f}, est.): sensitive to growth disappointments and rising rates.")
    if fu.get("ps") and fu["ps"] > 15:
        r.append(f"Rich sales multiple (P/S ~{fu['ps']:.0f}, est.).")
    if fu.get("fcf_ttm") is not None and fu["fcf_ttm"] < 0:
        r.append("Negative trailing free cash flow — may need external financing.")
    if fu.get("net_income_ttm") is not None and fu["net_income_ttm"] < 0:
        r.append("Loss-making on a trailing-twelve-month basis.")
    if fu.get("debt_to_equity") and fu["debt_to_equity"] > 2:
        r.append(f"High leverage: debt/equity {fu['debt_to_equity']:.1f}.")
    if fu.get("share_change_yoy") and fu["share_change_yoy"] > 0.05:
        r.append(f"Share count up {fu['share_change_yoy'] * 100:.1f}% YoY (dilution).")
    if fu.get("revenue_growth") is not None and fu["revenue_growth"] < 0:
        r.append(f"Revenue shrinking ({fu['revenue_growth'] * 100:.1f}% TTM YoY).")
    for f in filings[:20]:
        if f["form"] == "8-K" and any(c.strip() in red_flags for c in (f.get("items") or "").split(",")):
            r.append(f"8-K red-flag item filed {f['filed']} ({f['items']}). Read the filing.")
            break
    if any(f["form"] in ("S-3", "424B5") for f in filings[:15]):
        r.append("Recent shelf registration / prospectus supplement — possible equity issuance.")
    if (tech.get("adv20_usd") or 1e12) < 5e6:
        r.append(f"Thin liquidity: ~${tech['adv20_usd'] / 1e6:.1f}M average daily dollar volume.")
    if not r:
        r.append("No rule-based risk flags triggered. That is not the same as low risk: check sector, competition and filings.")
    return r


def invalidation(horizon: str, tech: dict, fu: dict) -> list[str]:
    out = []
    p, s50, s200, atr = tech.get("last_close"), tech.get("sma50"), tech.get("sma200"), tech.get("atr14")
    if horizon == "short":
        if s50:
            out.append(f"Daily close below the 50-day average (~{sig2(s50)} on adjusted prices).")
        if p and atr:
            out.append(f"Drop of more than 2x ATR(14) from here (~{sig2(p - 2 * atr)}); a review level, not an order.")
        out.append("Relative strength vs SPY over 1 month turns negative.")
    elif horizon == "medium":
        if s200:
            out.append(f"Sustained trade below the 200-day average (~{sig2(s200)}).")
        out.append("Next 10-Q shows revenue growth decelerating sharply or turning negative.")
        out.append("Operating margin contracts year over year for a second consecutive quarter.")
    else:
        out.append("Free cash flow turns negative for two consecutive years without a clear investment rationale.")
        out.append("Share count grows >5%/yr without matching revenue growth.")
        out.append("Debt/equity rises above 2 or a going-concern / non-reliance (8-K 4.02) disclosure appears.")
    return out
