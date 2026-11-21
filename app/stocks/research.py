"""Stock research orchestration: fetch -> features -> factor table -> horizon scores -> narrative.

Each provider call is isolated: if one fails the report still renders with what was retrieved and a
clear statement of what is missing and why.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

from ..providers.macro_news import Gdelt, sic_to_sector_etf
from ..providers.prices import PriceSeries, ProviderError, SamplePriceProvider
from ..providers.sec_edgar import EIGHT_K_ITEMS, RED_FLAG_ITEMS, SecEdgar, recent_filings
from ..provenance import SourceLog, price_freshness
from . import scenarios as sc
from .features import fundamental_features, technical_features
from .fundamentals import Fundamentals
from .sample_fundamentals import sample_facts
from .scoring import HORIZONS, factor_table, factors_json, score_horizon

DISCLAIMER = ("Research screen only. Scores are transparent heuristics, not recommendations or predictions. "
              "No trades are placed. Verify everything against the linked primary sources.")


class StockResearch:
    def __init__(self, prices, sec: SecEdgar | None, gdelt: Gdelt | None, data_mode: str = "live"):
        self.prices = prices
        self.sec = sec
        self.gdelt = gdelt
        self.data_mode = data_mode
        self._series: dict[str, PriceSeries | Exception] = {}
        self._lock = threading.Lock()

    @classmethod
    def sample(cls):
        return cls(SamplePriceProvider(), None, None, data_mode="sample")

    def series(self, symbol: str) -> PriceSeries:
        with self._lock:
            cached = self._series.get(symbol)
        if cached is None:
            try:
                cached = self.prices.daily(symbol)
            except ProviderError as e:
                cached = e
            with self._lock:
                self._series[symbol] = cached
        if isinstance(cached, Exception):
            raise cached
        return cached

    def benchmark_symbol(self) -> str:
        return "DEMOSPY" if self.data_mode == "sample" else "SPY"

    # ------------------------------------------------------------------------------------
    def analyze(self, symbol: str, include_news: bool = False) -> dict:
        symbol = symbol.upper().strip()
        log = SourceLog()
        warnings: list[str] = []
        report: dict = {"symbol": symbol, "data_mode": self.data_mode, "disclaimer": DISCLAIMER}

        # --- prices ---
        try:
            px = self.series(symbol)
            log.static("prices", px.source.get("name", "prices"), px.source.get("status", "live"), px.source.get("url"),
                       px.source.get("retrieved_at"), px.last_date, px.source.get("detail"))
        except ProviderError as e:
            log.error("prices", getattr(self.prices, "name", "prices"), None, str(e))
            report.update(status="error", error=f"Price data unavailable: {e}", sources=log.to_list())
            return report
        fresh, why = price_freshness(px.last_date) if self.data_mode == "live" else ("ok", None)
        stale = fresh == "stale"
        if stale:
            log.mark_stale("prices", why)
            warnings.append(f"Prices are stale: {why}.")
        it = (px.meta or {}).get("instrument_type")
        if self.data_mode == "live" and it and it not in ("EQUITY",):
            warnings.append(f"Instrument type reported as {it}; this screen targets US-listed common stocks.")

        bench = None
        try:
            bench = self.series(self.benchmark_symbol())
            log.static("benchmark", f"{self.benchmark_symbol()} prices ({bench.source.get('name')})", bench.source.get("status", "live"),
                       bench.source.get("url"), bench.source.get("retrieved_at"), bench.last_date)
        except ProviderError as e:
            log.error("benchmark", "Benchmark prices", None, str(e))
            warnings.append("Benchmark (SPY) unavailable: relative-strength factors missing.")

        # --- SEC profile, filings, fundamentals ---
        facts, filings, profile, sector_etf, sector_name = None, [], {}, "SPY", "Unknown"
        if self.data_mode == "sample":
            facts = sample_facts(symbol)
            log.static("fundamentals", "SAMPLE fundamentals (synthetic)", "sample", detail="Synthetic numbers for demonstration only")
            sector_etf, sector_name = "DEMOSPY", "Sample sector"
        elif self.sec is None:
            log.unavailable("sec", "SEC EDGAR", "SEC adapter not configured")
        else:
            try:
                info = self.sec.lookup(symbol)
                if not info:
                    log.unavailable("sec", "SEC EDGAR", f"{symbol} not found in SEC ticker list (ETF, foreign issuer, or not an SEC registrant?)")
                    warnings.append("No SEC registrant found: fundamentals and filings unavailable.")
                else:
                    cik = info["cik"]
                    profile = {"name": info["name"], "cik": cik, "exchange": info.get("exchange")}
                    try:
                        subs, sres = self.sec.submissions(cik)
                        log.fetched("sec_submissions", "SEC EDGAR submissions (filings index)", sres,
                                    public_url=f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=&dateb=&owner=include&count=40")
                        filings = recent_filings(subs)
                        sic = int(subs["sic"]) if subs.get("sic") else None
                        profile.update(sic=sic, sic_description=subs.get("sicDescription"), fiscal_year_end=subs.get("fiscalYearEnd"),
                                       state=subs.get("stateOfIncorporation"))
                        sector_etf, sector_name = sic_to_sector_etf(sic)
                    except ProviderError as e:
                        log.error("sec_submissions", "SEC EDGAR submissions", None, str(e))
                        warnings.append("SEC filings index unavailable.")
                    try:
                        facts, fres = self.sec.company_facts(cik)
                        log.fetched("fundamentals", "SEC EDGAR XBRL company facts", fres,
                                    public_url=f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
                    except ProviderError as e:
                        log.error("fundamentals", "SEC EDGAR XBRL company facts", None, str(e))
                        warnings.append("XBRL fundamentals unavailable.")
            except ProviderError as e:
                log.error("sec", "SEC EDGAR ticker list", "https://www.sec.gov/files/company_tickers_exchange.json", str(e))
                warnings.append(str(e))

        sector = None
        if sector_etf not in ("SPY", "DEMOSPY"):
            try:
                sector = self.series(sector_etf)
                log.static("sector", f"{sector_etf} sector ETF prices", sector.source.get("status", "live"), sector.source.get("url"),
                           sector.source.get("retrieved_at"), sector.last_date)
            except ProviderError as e:
                log.error("sector", f"{sector_etf} sector ETF prices", None, str(e))

        tech = technical_features(px, bench, sector)
        tech["last_close_raw"] = px.close_split[-1]
        fund_obj = Fundamentals(facts, cik=profile.get("cik")) if facts else None
        fu = fundamental_features(fund_obj, px) if fund_obj else {}
        summary = fu.pop("_summary", None)
        if fu and summary and summary.get("latest_filed"):
            age = (date.today() - date.fromisoformat(summary["latest_filed"])).days
            if age > 140 and self.data_mode == "live":
                warnings.append(f"Latest XBRL financials were filed {age} days ago — fundamentals may be stale.")
                log.mark_stale("fundamentals", f"latest financial data filed {summary['latest_filed']}")

        ctx = {"post_earnings": self._post_earnings(filings, px, bench)}
        table = factor_table(tech, fu, ctx)
        horizons = {}
        for h in HORIZONS:
            s = score_horizon(table, h, self.data_mode, stale)
            s["scenarios"] = sc.build_scenarios(h, tech, fu)
            s["invalidation"] = sc.invalidation(h, tech, fu)
            horizons[h] = s
        nxt = sc.estimate_next_report(filings) if filings else None
        report.update({
            "status": "ok" if not warnings else "partial",
            "name": profile.get("name") or (px.meta or {}).get("long_name") or symbol,
            "profile": profile, "sector": {"etf": sector_etf, "name": sector_name,
                                           "note": "Sector inferred from SEC SIC code via an approximate SIC->SPDR mapping."},
            "price": {"last": px.close_split[-1], "date": px.last_date, "currency": (px.meta or {}).get("currency"),
                      "exchange": (px.meta or {}).get("exchange"), "freshness": fresh,
                      "chart": {"dates": px.dates[-260:], "close": [round(x, 4) for x in px.close[-260:]]}},
            "technicals": {k: v for k, v in tech.items()},
            "fundamentals": {k: v for k, v in fu.items()},
            "fundamentals_detail": summary,
            "factors": factors_json(table),
            "horizons": horizons,
            "catalysts": sc.catalysts(filings, nxt, EIGHT_K_ITEMS, RED_FLAG_ITEMS),
            "risks": sc.risks(tech, fu, filings, RED_FLAG_ITEMS),
            "filings": filings[:15],
            "guidance": {"status": "unavailable", "detail": "Management guidance is not in XBRL data. Read the latest 8-K item 2.02 exhibit (earnings release) linked under filings."},
            "macro_sensitivity": self._macro_notes(sector_etf, fu),
            "warnings": warnings,
        })
        if include_news:
            report["news"] = self._news(symbol, report["name"], log)
        report["sources"] = log.to_list()
        return report

    def _post_earnings(self, filings, px: PriceSeries, bench: PriceSeries | None):
        today = date.fromisoformat(px.last_date)
        for f in filings:
            is_earn = f["form"] in ("10-Q", "10-K") or (f["form"] == "8-K" and "2.02" in (f.get("items") or ""))
            if not is_earn:
                continue
            fd = date.fromisoformat(f["filed"])
            if (today - fd).days > 45 or fd > today:
                return None
            # last close strictly before the filing day (filings can land intraday or after the close)
            i0 = px.index_on_or_before((fd - timedelta(days=1)).isoformat())
            if i0 is None:
                return None
            r = px.close[-1] / px.close[i0] - 1
            br = 0.0
            if bench is not None:
                j0, j1 = bench.index_on_or_before(px.dates[i0]), bench.index_on_or_before(px.last_date)
                if j0 is not None and j1 is not None:
                    br = bench.close[j1] / bench.close[j0] - 1
            return {"excess_return": (1 + r) / (1 + br) - 1, "filed": f["filed"], "form": f["form"]}
        return None

    @staticmethod
    def _macro_notes(etf: str, fu: dict) -> list[str]:
        n = []
        if (fu.get("pe") or 0) > 40 or (fu.get("ps") or 0) > 10:
            n.append("High multiple: valuation is typically sensitive to long-term interest rates (10y yield).")
        if (fu.get("debt_to_equity") or 0) > 1.5:
            n.append("Leveraged balance sheet: sensitive to credit spreads and refinancing rates.")
        cyc = {"XLI": "industrial activity", "XLB": "commodity prices and global growth", "XLE": "oil and gas prices",
               "XLF": "the yield curve and credit losses", "XLY": "consumer spending and employment", "XLRE": "interest rates and cap rates",
               "XLU": "interest rates (bond-proxy behaviour)", "XLK": "rates (duration) and capex cycles",
               "XLC": "advertising cycles", "XLV": "drug pricing policy and reimbursement", "XLP": "input costs and consumer trade-down"}
        if etf in cyc:
            n.append(f"Sector ({etf}) is usually sensitive to {cyc[etf]}.")
        return n

    def _news(self, symbol: str, name: str, log: SourceLog) -> dict:
        if self.data_mode == "sample":
            return {"status": "sample", "articles": [], "note": "No news for synthetic symbols."}
        if not self.gdelt:
            log.unavailable("news", "GDELT news", "GDELT disabled (ENABLE_GDELT=0)")
            return {"status": "unavailable", "articles": []}
        clean = name.replace(",", "").replace(".", "")
        for suffix in (" Inc", " Corp", " Corporation", " Holdings", " Co", " Ltd", " plc", " Group", " Platforms", " Technologies"):
            clean = clean.replace(suffix, "")
        q = f'"{clean.strip()}"'
        out = {"query": q, "articles": [], "tone": []}
        try:
            arts, meta = self.gdelt.articles(q)
            log.static("news", "GDELT DOC 2.0 article list", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
            out["articles"] = arts
        except ProviderError as e:
            log.error("news", "GDELT DOC 2.0 article list", None, str(e))
            out["error"] = str(e)
        try:
            pts, meta = self.gdelt.tone(q)
            log.static("tone", "GDELT DOC 2.0 tone timeline", meta["status"], meta["url"], meta["retrieved_at"], detail=meta.get("detail"))
            out["tone"] = pts
            if pts:
                recent = [v for _, v in pts[-14:]]
                out["tone_recent_avg"] = sum(recent) / len(recent)
        except ProviderError as e:
            log.error("tone", "GDELT tone", None, str(e))
            out["tone_error"] = str(e)
        out["note"] = ("Headline match by company name; may include unrelated articles. Tone is GDELT's machine-scored average "
                       "(negative = negative wording). Context only — not part of the score; correlation with returns is not established here.")
        return out

    # ------------------------------------------------------------------------------------
    def screen(self, symbols: list[str], progress=None, max_workers: int = 4) -> dict:
        results, errors = [], []
        done = 0
        # warm shared series first so threads do not race on them
        for s in (self.benchmark_symbol(),):
            try:
                self.series(s)
            except ProviderError:
                pass
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = {ex.submit(self.analyze, s): s for s in symbols}
            for fut in as_completed(futs):
                s = futs[fut]
                try:
                    r = fut.result()
                except Exception as e:  # defensive: never let one ticker kill the screen
                    r = {"symbol": s, "status": "error", "error": f"{type(e).__name__}: {e}"}
                (errors if r.get("status") == "error" else results).append(_compact(r) if r.get("status") != "error" else r)
                done += 1
                if progress:
                    progress(done, len(symbols), s)
        rankings = {}
        for h in HORIZONS:
            ranked = sorted((r for r in results if r["horizons"][h]["score"] is not None),
                            key=lambda r: (-r["horizons"][h]["score"], -r["horizons"][h]["coverage"]))
            rankings[h] = [r["symbol"] for r in ranked]
        return {"data_mode": self.data_mode, "results": results, "errors": errors, "rankings": rankings, "disclaimer": DISCLAIMER}


def _compact(r: dict) -> dict:
    """Screen-table version of a report (drops charts/filings to keep payloads small)."""
    keep = ("symbol", "name", "status", "data_mode", "sector", "warnings")
    out = {k: r.get(k) for k in keep}
    p = r.get("price", {})
    out["price"] = {k: p.get(k) for k in ("last", "date", "freshness", "currency")}
    out["horizons"] = {h: {k: v[k] for k in ("score", "confidence", "coverage", "reasons_for", "reasons_against", "missing")}
                       for h, v in r["horizons"].items()}
    fu = r.get("fundamentals", {})
    out["key"] = {"market_cap": fu.get("market_cap"), "revenue_growth": fu.get("revenue_growth"), "pe": fu.get("pe"), "ps": fu.get("ps"),
                  "rs_3m": r["technicals"].get("rs_3m"), "rsi14": r["technicals"].get("rsi14"), "vol60": r["technicals"].get("vol60")}
    out["source_status"] = {s["id"]: s["status"] for s in r.get("sources", [])}
    return out
