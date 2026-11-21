"""Daily equity price adapters. All return a PriceSeries; swap providers via PRICE_PROVIDER.

Conventions
- `close`, `open`, `high`, `low` are TOTAL-RETURN adjusted (splits + dividends) so returns and
  indicators are not distorted by corporate actions.
- `close_split` is split-adjusted only (no dividend adjustment) and is what valuation math uses,
  together with share counts converted to the same split basis.
- `volume` is as reported by the provider (Yahoo/Tiingo report split-adjusted volume).
"""
from __future__ import annotations

import csv
import hashlib
import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..net import FetchError, HttpClient, iso


class ProviderError(Exception):
    pass


@dataclass
class PriceSeries:
    symbol: str
    dates: list[str]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    close_split: list[float]
    volume: list[float]
    dividends: dict[str, float] = field(default_factory=dict)
    splits: dict[str, float] = field(default_factory=dict)   # date -> ratio (e.g. 10.0 for 10:1)
    meta: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)              # {name, url, retrieved_at, status, detail}

    def __len__(self):
        return len(self.dates)

    @property
    def last_date(self) -> str | None:
        return self.dates[-1] if self.dates else None

    def slice_until(self, d: str) -> "PriceSeries":
        """Point-in-time copy containing only bars dated <= d."""
        import bisect
        k = bisect.bisect_right(self.dates, d)
        return PriceSeries(self.symbol, self.dates[:k], self.open[:k], self.high[:k], self.low[:k],
                           self.close[:k], self.close_split[:k], self.volume[:k],
                           {a: b for a, b in self.dividends.items() if a <= d},
                           {a: b for a, b in self.splits.items() if a <= d}, dict(self.meta), dict(self.source))

    def index_on_or_before(self, d: str) -> int | None:
        import bisect
        k = bisect.bisect_right(self.dates, d) - 1
        return k if k >= 0 else None


def _ts_to_date(ts: int, tz_offset: int = 0) -> str:
    return datetime.fromtimestamp(ts + tz_offset, timezone.utc).date().isoformat()


class YahooChartProvider:
    """Yahoo Finance v8 chart endpoint. UNOFFICIAL and undocumented: no key, may change or block at any
    time, and has no data for delisted symbols (survivorship bias). Personal-use terms apply."""
    name = "Yahoo Finance chart API (unofficial)"
    data_mode = "live"

    def __init__(self, http: HttpClient, years: int = 10):
        self.http = http
        self.years = years

    def daily(self, symbol: str) -> PriceSeries:
        ysym = symbol.replace(".", "-")
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}?range={self.years}y"
               f"&interval=1d&events=div%2Csplits&includeAdjustedClose=true")
        try:
            res = self.http.get(url, ttl=6 * 3600)
            payload = res.json()
        except FetchError as e:
            raise ProviderError(f"{self.name}: {e}") from e
        except ValueError as e:
            raise ProviderError(f"{self.name}: unparseable response") from e
        chart = payload.get("chart") or {}
        if chart.get("error") or not chart.get("result"):
            err = (chart.get("error") or {}).get("description", "no result")
            raise ProviderError(f"{self.name}: {symbol}: {err}")
        r = chart["result"][0]
        meta = r.get("meta", {})
        ts = r.get("timestamp") or []
        q = (r.get("indicators", {}).get("quote") or [{}])[0]
        adj = ((r.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or q.get("close")
        off = int(meta.get("gmtoffset") or 0)
        out = PriceSeries(symbol, [], [], [], [], [], [], [], meta={
            "currency": meta.get("currency"), "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
            "instrument_type": meta.get("instrumentType"), "long_name": meta.get("longName"),
            "regular_market_time": iso(datetime.fromtimestamp(meta["regularMarketTime"], timezone.utc))
            if meta.get("regularMarketTime") else None,
        })
        for i, t in enumerate(ts):
            c, a = q.get("close", [None])[i], adj[i] if i < len(adj) else None
            o, h, l, v = q.get("open", [None])[i], q.get("high", [None])[i], q.get("low", [None])[i], q.get("volume", [None])[i]
            if c is None or a is None or c <= 0:
                continue
            f = a / c
            out.dates.append(_ts_to_date(t, off))
            out.close_split.append(c)
            out.close.append(a)
            out.open.append((o if o else c) * f)
            out.high.append((h if h else c) * f)
            out.low.append((l if l else c) * f)
            out.volume.append(float(v or 0))
        ev = r.get("events") or {}
        for d in (ev.get("dividends") or {}).values():
            out.dividends[_ts_to_date(d["date"], off)] = float(d["amount"])
        for s in (ev.get("splits") or {}).values():
            if s.get("denominator"):
                out.splits[_ts_to_date(s["date"], off)] = float(s["numerator"]) / float(s["denominator"])
        out.source = {"name": self.name, "url": f"https://finance.yahoo.com/quote/{ysym}/history",
                      "retrieved_at": iso(res.fetched_at), "status": res.status_label, "detail": res.error}
        if not out.dates:
            raise ProviderError(f"{self.name}: {symbol}: no usable bars")
        return out


class TiingoProvider:
    """Tiingo end-of-day prices (free API key required). Tiingo also lists delisted tickers with
    start/end dates, which makes survivorship-aware universes possible. Implemented against Tiingo's
    public docs; not exercised live during development because no key was available."""
    name = "Tiingo EOD"
    data_mode = "live"

    def __init__(self, http: HttpClient, api_key: str, years: int = 10):
        if not api_key:
            raise ProviderError("Tiingo selected but TIINGO_API_KEY is not set")
        self.http, self.key, self.years = http, api_key, years

    def daily(self, symbol: str) -> PriceSeries:
        start = (date.today() - timedelta(days=365 * self.years)).isoformat()
        url = f"https://api.tiingo.com/tiingo/daily/{symbol.lower()}/prices?startDate={start}"
        try:
            res = self.http.get(url, ttl=6 * 3600, headers={"Authorization": f"Token {self.key}"}, cache_key="tiingo:" + url)
            rows = res.json()
        except (FetchError, ValueError) as e:
            raise ProviderError(f"{self.name}: {e}") from e
        if not isinstance(rows, list) or not rows:
            raise ProviderError(f"{self.name}: {symbol}: no data ({str(rows)[:120]})")
        out = PriceSeries(symbol, [], [], [], [], [], [], [])
        cum_split = 1.0
        splits_desc = []
        for r in rows:
            if r.get("splitFactor") and float(r["splitFactor"]) != 1.0:
                splits_desc.append((r["date"][:10], float(r["splitFactor"])))
        for d, f in splits_desc:
            out.splits[d] = f
        # split-only adjusted close: divide raw close by product of later split factors
        later = {d: f for d, f in splits_desc}
        factors = []
        for r in reversed(rows):
            factors.append(cum_split)
            if r["date"][:10] in later:
                cum_split *= later[r["date"][:10]]
        factors.reverse()
        for r, sf in zip(rows, factors):
            if not r.get("adjClose"):
                continue
            out.dates.append(r["date"][:10])
            out.close.append(float(r["adjClose"]))
            out.open.append(float(r.get("adjOpen") or r["adjClose"]))
            out.high.append(float(r.get("adjHigh") or r["adjClose"]))
            out.low.append(float(r.get("adjLow") or r["adjClose"]))
            out.close_split.append(float(r["close"]) / sf)
            out.volume.append(float(r.get("adjVolume") or r.get("volume") or 0))
            if r.get("divCash"):
                out.dividends[r["date"][:10]] = float(r["divCash"])
        out.source = {"name": self.name, "url": f"https://www.tiingo.com/{symbol.lower()}/overview",
                      "retrieved_at": iso(res.fetched_at), "status": res.status_label, "detail": res.error}
        return out


class CsvPriceProvider:
    """User-imported CSVs at data/imports/prices/<SYMBOL>.csv with header
    date,open,high,low,close[,adj_close],volume. Use this for delisted stocks or any data you license."""
    name = "CSV import"
    data_mode = "import"

    def __init__(self, folder: Path):
        self.folder = folder

    def available(self) -> list[str]:
        return sorted(p.stem.upper() for p in self.folder.glob("*.csv"))

    def daily(self, symbol: str) -> PriceSeries:
        path = self.folder / f"{symbol.upper()}.csv"
        if not path.exists():
            raise ProviderError(f"CSV import: {path.name} not found in {self.folder}")
        return parse_price_csv(symbol.upper(), path.read_text(encoding="utf-8-sig"),
                               retrieved_at=iso(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)),
                               origin=f"file {path.name}")


def parse_price_csv(symbol: str, text: str, retrieved_at: str | None = None, origin: str = "upload") -> PriceSeries:
    reader = csv.DictReader(text.splitlines())
    cols = {c.lower().strip(): c for c in (reader.fieldnames or [])}
    need = {"date", "close"}
    if not need.issubset(cols):
        raise ProviderError(f"CSV for {symbol} must have at least columns {sorted(need)}; got {list(cols)}")
    rows = []
    for r in reader:
        try:
            d = date.fromisoformat(r[cols["date"]].strip()[:10]).isoformat()
            c = float(r[cols["close"]])
        except (ValueError, KeyError):
            continue
        adj = float(r[cols["adj_close"]]) if "adj_close" in cols and r[cols["adj_close"]] else c
        f = adj / c if c else 1.0
        g = lambda k: float(r[cols[k]]) if k in cols and r[cols[k]] not in ("", None) else c
        rows.append((d, g("open") * f, g("high") * f, g("low") * f, adj, c,
                     float(r[cols["volume"]]) if "volume" in cols and r[cols["volume"]] else 0.0))
    rows.sort()
    if not rows:
        raise ProviderError(f"CSV for {symbol} contained no parseable rows")
    ps = PriceSeries(symbol, [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows],
                     [r[3] for r in rows], [r[4] for r in rows], [r[5] for r in rows], [r[6] for r in rows])
    ps.source = {"name": f"CSV import ({origin})", "url": None, "retrieved_at": retrieved_at, "status": "import",
                 "detail": "User-supplied data; accuracy not verified by this tool. Corporate actions must already be reflected in adj_close."}
    return ps


class SamplePriceProvider:
    """Deterministic SYNTHETIC prices for demo/offline use. Symbols are prefixed DEMO so they can never
    be confused with real tickers. Not market data."""
    name = "SAMPLE (synthetic)"
    data_mode = "sample"
    SYMBOLS = [f"DEMO{c}" for c in "ABCDEFGHIJKL"] + ["DEMOSPY"]

    def __init__(self, end: date | None = None, days: int = 252 * 6):
        self.end = end or date(2026, 1, 2)   # fixed so results are reproducible; NOT "today"
        self.days = days

    def daily(self, symbol: str) -> PriceSeries:
        symbol = symbol.upper()
        if not symbol.startswith("DEMO"):
            raise ProviderError("Sample provider only serves DEMO* symbols (synthetic data)")
        seed = int(hashlib.sha256(symbol.encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)
        drift = rng.uniform(-0.10, 0.35) if symbol != "DEMOSPY" else 0.08
        vol = rng.uniform(0.18, 0.70) if symbol != "DEMOSPY" else 0.16
        dates, d = [], self.end
        while len(dates) < self.days:
            if d.weekday() < 5:
                dates.append(d.isoformat())
            d -= timedelta(days=1)
        dates.reverse()
        p = rng.uniform(15, 250)
        dead_at = int(self.days * rng.uniform(0.55, 0.9)) if symbol in ("DEMOK", "DEMOL") else None
        o, h, l, c, v = [], [], [], [], []
        dt = 1 / 252
        for i in range(len(dates)):
            if dead_at and i >= dead_at:
                break
            shock = rng.gauss(0, 1)
            regime = 1.6 if (i // 120) % 3 == 0 else 0.6
            ret = (drift - 0.5 * vol ** 2) * dt * regime + vol * math.sqrt(dt) * shock
            if dead_at and i > dead_at - 60:
                ret -= 0.02  # synthetic collapse before "delisting"
            op = p
            p = max(0.05, p * math.exp(ret))
            o.append(op)
            c.append(p)
            h.append(max(op, p) * (1 + abs(rng.gauss(0, 0.006))))
            l.append(min(op, p) * (1 - abs(rng.gauss(0, 0.006))))
            v.append(float(int(rng.uniform(0.5, 1.5) * 2_000_000 * (1 + max(0, shock)))))
        ps = PriceSeries(symbol, dates[:len(c)], o, h, l, c, list(c), v)
        ps.meta = {"instrument_type": "SAMPLE", "exchange": "SYNTHETIC", "delisted": bool(dead_at)}
        ps.source = {"name": self.name, "url": None, "retrieved_at": None, "status": "sample",
                     "detail": "Synthetic random-walk data generated locally for demonstration. Not market data."}
        return ps


def make_price_provider(settings, http: HttpClient):
    p = settings.price_provider
    if p == "tiingo":
        return TiingoProvider(http, settings.tiingo_api_key)
    if p == "csv":
        return CsvPriceProvider(settings.imports_dir / "prices")
    return YahooChartProvider(http)
