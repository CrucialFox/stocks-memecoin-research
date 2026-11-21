"""Macro (FRED, no key) and news/tone (GDELT DOC 2.0, no key) adapters."""
from __future__ import annotations

import urllib.parse
from datetime import date, timedelta

from ..net import FetchError, HttpClient, iso
from .prices import ProviderError

FRED_SERIES = {
    "DGS10": ("10-year Treasury yield", "%"),
    "DGS2": ("2-year Treasury yield", "%"),
    "T10Y2Y": ("10y minus 2y spread", "pp"),
    "FEDFUNDS": ("Effective fed funds rate (monthly)", "%"),
    "CPIAUCSL": ("CPI, all urban consumers (index)", "index"),
    "UNRATE": ("Unemployment rate (monthly)", "%"),
    "VIXCLS": ("CBOE VIX close", "index"),
    "BAMLH0A0HYM2": ("US high-yield OAS", "pp"),
}


class Fred:
    """FRED graph CSV download. Values are the latest vintage (revised), which is fine for current
    context but NOT point-in-time; the backtester therefore does not use macro series as signals."""
    name = "FRED (St. Louis Fed)"

    def __init__(self, http: HttpClient):
        self.http = http

    def series(self, sid: str, years: int = 3) -> dict:
        start = (date.today() - timedelta(days=365 * years)).isoformat()
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}"
        try:
            res = self.http.get(url, ttl=12 * 3600)
        except FetchError as e:
            raise ProviderError(f"FRED {sid}: {e}") from e
        pts = []
        for line in res.text().splitlines()[1:]:
            parts = line.split(",")
            if len(parts) != 2 or parts[1] in (".", ""):
                continue
            try:
                pts.append((parts[0], float(parts[1])))
            except ValueError:
                continue
        if not pts:
            raise ProviderError(f"FRED {sid}: no observations")
        return {"id": sid, "points": pts, "retrieved_at": iso(res.fetched_at), "status": res.status_label,
                "url": f"https://fred.stlouisfed.org/series/{sid}", "detail": res.error}


def _change(points, days: int):
    if not points:
        return None
    last_d = date.fromisoformat(points[-1][0])
    target = last_d - timedelta(days=days)
    prior = [p for p in points if date.fromisoformat(p[0]) <= target]
    return points[-1][1] - prior[-1][1] if prior else None


def macro_snapshot(fred: Fred) -> dict:
    """Latest value, 3-month change and observation date for each series, plus a plain-language regime
    read. Errors are collected per series so one failure does not blank the panel."""
    out, errors = [], []
    for sid, (label, unit) in FRED_SERIES.items():
        try:
            s = fred.series(sid)
        except ProviderError as e:
            errors.append({"series": sid, "error": str(e)})
            out.append({"id": sid, "label": label, "unit": unit, "status": "error", "detail": str(e)})
            continue
        pts = s["points"]
        val = pts[-1][1]
        chg = _change(pts, 91)
        if sid == "CPIAUCSL":
            yr = [p for p in pts if date.fromisoformat(p[0]) <= date.fromisoformat(pts[-1][0]) - timedelta(days=365)]
            val_disp = (pts[-1][1] / yr[-1][1] - 1) * 100 if yr else None
            label, unit = "CPI inflation, year over year", "%"
            prev = [p for p in pts if date.fromisoformat(p[0]) <= date.fromisoformat(pts[-1][0]) - timedelta(days=91)]
            yr_prev = [p for p in pts if prev and date.fromisoformat(p[0]) <= date.fromisoformat(prev[-1][0]) - timedelta(days=365)]
            chg = (val_disp - (prev[-1][1] / yr_prev[-1][1] - 1) * 100) if (val_disp is not None and prev and yr_prev) else None
            val = val_disp
        out.append({"id": sid, "label": label, "unit": unit, "value": val, "change_3m": chg, "observation_date": pts[-1][0],
                    "retrieved_at": s["retrieved_at"], "status": s["status"], "url": s["url"],
                    "spark": [p[1] for p in pts[-260:]] if sid != "CPIAUCSL" else None})
    by = {o["id"]: o for o in out if o.get("value") is not None}
    notes = []
    if "T10Y2Y" in by:
        notes.append("Yield curve inverted (10y < 2y)" if by["T10Y2Y"]["value"] < 0 else "Yield curve positively sloped (10y > 2y)")
    if "DGS10" in by and by["DGS10"].get("change_3m") is not None:
        c = by["DGS10"]["change_3m"]
        notes.append(f"10y yield {'up' if c > 0 else 'down'} {abs(c):.2f}pp over ~3 months — "
                     + ("headwind for long-duration / high-multiple equities" if c > 0.25 else
                        "tailwind for long-duration equities" if c < -0.25 else "little change"))
    if "BAMLH0A0HYM2" in by:
        v = by["BAMLH0A0HYM2"]["value"]
        notes.append(f"High-yield spread {v:.2f}pp — " + ("stressed credit conditions" if v > 5 else "benign credit conditions" if v < 3.5 else "moderate credit conditions"))
    if "VIXCLS" in by:
        v = by["VIXCLS"]["value"]
        notes.append(f"VIX {v:.1f} — " + ("elevated equity volatility" if v > 25 else "calm equity volatility" if v < 15 else "normal equity volatility"))
    return {"series": out, "regime_notes": notes, "errors": errors,
            "caveat": "FRED values are latest-vintage (revised) data; context only, not used as a scored factor."}


class Gdelt:
    """GDELT DOC 2.0 API: headlines from worldwide online news over a rolling ~3-month window, with a
    machine-computed tone score. Free, no key, about 1 request per 5 seconds. Tone is noisy and is shown
    as context only (not scored)."""
    name = "GDELT DOC 2.0"

    def __init__(self, http: HttpClient):
        self.http = http

    def articles(self, query: str, max_records: int = 15, timespan: str = "1month") -> tuple[list[dict], dict]:
        q = urllib.parse.quote(query)
        url = (f"https://api.gdeltproject.org/api/v2/doc/doc?query={q}&mode=artlist&format=json"
               f"&maxrecords={max_records}&timespan={timespan}&sort=datedesc")
        try:
            res = self.http.get(url, ttl=3 * 3600, retries=0)
            data = res.json() if res.body.strip().startswith(b"{") else {}
        except (FetchError, ValueError) as e:
            raise ProviderError(f"GDELT: {e}") from e
        arts = [{"title": a.get("title"), "url": a.get("url"), "domain": a.get("domain"),
                 "seen": _gdelt_date(a.get("seendate")), "language": a.get("language"), "country": a.get("sourcecountry")}
                for a in data.get("articles", [])]
        return arts, {"retrieved_at": iso(res.fetched_at), "status": res.status_label, "url": url, "detail": res.error}

    def tone(self, query: str, timespan: str = "3months") -> tuple[list[tuple[str, float]], dict]:
        q = urllib.parse.quote(query)
        url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={q}&mode=timelinetone&format=json&timespan={timespan}"
        try:
            res = self.http.get(url, ttl=6 * 3600, retries=0)
            data = res.json() if res.body.strip().startswith(b"{") else {}
        except (FetchError, ValueError) as e:
            raise ProviderError(f"GDELT tone: {e}") from e
        pts = []
        for tl in data.get("timeline", []):
            for p in tl.get("data", []):
                pts.append((_gdelt_date(p.get("date")), float(p.get("value", 0))))
        return pts, {"retrieved_at": iso(res.fetched_at), "status": res.status_label, "url": url, "detail": res.error}


def _gdelt_date(s: str | None) -> str | None:
    if not s or len(s) < 8:
        return s
    t = s.replace("T", "").replace("Z", "")
    out = f"{t[0:4]}-{t[4:6]}-{t[6:8]}"
    if len(t) >= 12:
        out += f"T{t[8:10]}:{t[10:12]}Z"
    return out


# Approximate SIC -> SPDR sector ETF mapping, used for sector relative strength. Documented as approximate.
def sic_to_sector_etf(sic: int | None) -> tuple[str, str]:
    if sic is None:
        return "SPY", "Unknown (market)"
    r = [
        ((1300, 1399), "XLE", "Energy"), ((2900, 2999), "XLE", "Energy"), ((1000, 1499), "XLB", "Materials"),
        ((1500, 1799), "XLI", "Industrials"), ((2000, 2199), "XLP", "Consumer Staples"),
        ((2830, 2836), "XLV", "Health Care"), ((2840, 2844), "XLP", "Consumer Staples"),
        ((2200, 2399), "XLY", "Consumer Discretionary"), ((2500, 2599), "XLY", "Consumer Discretionary"),
        ((2700, 2799), "XLC", "Communication Services"), ((2400, 3399), "XLB", "Materials"),
        ((3570, 3579), "XLK", "Technology"), ((3630, 3639), "XLY", "Consumer Discretionary"),
        ((3600, 3699), "XLK", "Technology"), ((3710, 3716), "XLY", "Consumer Discretionary"),
        ((3841, 3851), "XLV", "Health Care"), ((3800, 3829), "XLK", "Technology"),
        ((3400, 3899), "XLI", "Industrials"), ((3900, 3999), "XLY", "Consumer Discretionary"),
        ((4800, 4899), "XLC", "Communication Services"), ((4900, 4999), "XLU", "Utilities"),
        ((4000, 4799), "XLI", "Industrials"), ((5400, 5499), "XLP", "Consumer Staples"),
        ((5912, 5912), "XLP", "Consumer Staples"), ((5200, 5999), "XLY", "Consumer Discretionary"),
        ((5000, 5199), "XLI", "Industrials"), ((6500, 6553), "XLRE", "Real Estate"), ((6798, 6798), "XLRE", "Real Estate"),
        ((6000, 6799), "XLF", "Financials"), ((7370, 7379), "XLK", "Technology"),
        ((7800, 7999), "XLC", "Communication Services"), ((8000, 8099), "XLV", "Health Care"),
        ((7000, 7299), "XLY", "Consumer Discretionary"), ((7300, 8999), "XLI", "Industrials"),
    ]
    for (a, b), etf, name in r:
        if a <= sic <= b:
            return etf, name
    return "SPY", "Other (market)"
