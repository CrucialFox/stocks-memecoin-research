"""SEC EDGAR adapter (primary source). Free, no key; SEC requires a descriptive User-Agent with a
contact email (set SEC_USER_AGENT) and at most 10 requests/second.

Endpoints
- https://www.sec.gov/files/company_tickers_exchange.json   ticker -> CIK, exchange (current listings only)
- https://data.sec.gov/submissions/CIK##########.json       company profile (SIC), recent filings
- https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json  every XBRL fact with its `filed` date
"""
from __future__ import annotations

import threading

from ..net import FetchError, HttpClient, FetchResult
from .prices import ProviderError

TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"


class SecEdgar:
    name = "SEC EDGAR"

    def __init__(self, http: HttpClient):
        self.http = http
        self._tickers: dict[str, dict] | None = None
        self._tickers_result: FetchResult | None = None
        self._lock = threading.Lock()

    def _get(self, url: str, ttl: float) -> FetchResult:
        try:
            return self.http.get(url, ttl=ttl)
        except FetchError as e:
            hint = ""
            if e.status == 403:
                hint = (" — SEC rejects requests without a contact User-Agent. Set SEC_USER_AGENT="
                        "\"Your Name you@example.com\" in .env")
            raise ProviderError(f"SEC EDGAR: {e}{hint}") from e

    def ticker_map(self) -> dict[str, dict]:
        with self._lock:
            if self._tickers is None:
                res = self._get(TICKERS_URL, ttl=7 * 86400)
                data = res.json()
                fields = data["fields"]
                m = {}
                for row in data["data"]:
                    rec = dict(zip(fields, row))
                    m[str(rec["ticker"]).upper()] = {"cik": int(rec["cik"]), "name": rec["name"],
                                                     "exchange": rec.get("exchange")}
                self._tickers, self._tickers_result = m, res
            return self._tickers

    def lookup(self, ticker: str) -> dict | None:
        return self.ticker_map().get(ticker.upper().replace(".", "-")) or self.ticker_map().get(ticker.upper())

    def submissions(self, cik: int) -> tuple[dict, FetchResult]:
        res = self._get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", ttl=6 * 3600)
        return res.json(), res

    def company_facts(self, cik: int) -> tuple[dict, FetchResult]:
        res = self._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", ttl=24 * 3600)
        return res.json(), res


def recent_filings(subs: dict, forms=("10-K", "10-Q", "8-K", "10-K/A", "10-Q/A", "S-1", "S-3", "424B5", "DEF 14A"),
                   limit: int = 25) -> list[dict]:
    rec = (subs.get("filings") or {}).get("recent") or {}
    cik = int(subs.get("cik", 0))
    out = []
    for i, form in enumerate(rec.get("form", [])):
        if form not in forms:
            continue
        accn = rec["accessionNumber"][i]
        doc = rec.get("primaryDocument", [""] * (i + 1))[i]
        out.append({
            "form": form,
            "filed": rec["filingDate"][i],
            "report_date": (rec.get("reportDate") or [None] * (i + 1))[i] or None,
            "accepted": (rec.get("acceptanceDateTime") or [None] * (i + 1))[i],
            "items": (rec.get("items") or [""] * (i + 1))[i],
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/{doc}",
            "index_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}/",
        })
        if len(out) >= limit:
            break
    return out


EIGHT_K_ITEMS = {
    "1.01": "Entry into a material agreement", "1.02": "Termination of a material agreement",
    "1.03": "Bankruptcy or receivership", "2.01": "Acquisition/disposition completed",
    "2.02": "Results of operations (earnings)", "2.03": "New direct financial obligation",
    "2.05": "Exit/restructuring costs", "2.06": "Material impairments", "3.01": "Delisting notice",
    "3.02": "Unregistered equity sale", "4.01": "Auditor change", "4.02": "Non-reliance on prior financials",
    "5.02": "Officer/director change", "5.07": "Shareholder vote results", "7.01": "Reg FD disclosure",
    "8.01": "Other events", "9.01": "Financial statements and exhibits",
}

RED_FLAG_ITEMS = {"1.03", "3.01", "4.01", "4.02", "2.06"}
