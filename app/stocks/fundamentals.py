"""Point-in-time fundamentals from SEC XBRL company facts.

Every XBRL fact carries the date it was `filed`. `Fundamentals(facts, as_of=D)` only uses facts filed
strictly before D, and for each fiscal period keeps the latest version filed before D (so restatements
appear only once they were public). This is what makes fundamentals usable in backtests without
look-ahead.

Limitations (also surfaced in the UI): companies use different tags; we try a priority list per
concept. Guidance is not in XBRL. Foreign private issuers (20-F/IFRS) are mostly not covered.
"""
from __future__ import annotations

from datetime import date
from typing import Iterable

REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
           "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet", "RevenuesNetOfInterestExpense"]
NET_INCOME = ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"]
GROSS_PROFIT = ["GrossProfit"]
COST_OF_REVENUE = ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"]
OPERATING_INCOME = ["OperatingIncomeLoss"]
OCF = ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
CAPEX = ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]
CASH = ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"]
DEBT_TOTAL = ["LongTermDebt", "DebtLongtermAndShorttermCombinedAmount"]
DEBT_NONCURRENT = ["LongTermDebtNoncurrent"]
DEBT_CURRENT = ["LongTermDebtCurrent", "DebtCurrent"]
SHORT_TERM = ["ShortTermBorrowings", "CommercialPaper"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _days(a: str, b: str) -> int:
    return (_d(b) - _d(a)).days


class Fundamentals:
    def __init__(self, facts: dict, as_of: str | None = None, cik: int | None = None):
        self.raw = facts.get("facts", {}) if facts else {}
        self.as_of = as_of  # ISO date; None = use everything
        self.cik = cik or (facts or {}).get("cik")

    # ---- fact selection -------------------------------------------------------------------
    def _units(self, taxonomy: str, concept: str, unit: str) -> list[dict]:
        node = self.raw.get(taxonomy, {}).get(concept)
        if not node:
            return []
        rows = node.get("units", {}).get(unit, [])
        if self.as_of:
            rows = [r for r in rows if r.get("filed") and r["filed"] < self.as_of]
        return rows

    def _period_values(self, concepts: Iterable[str], unit: str = "USD", taxonomy: str = "us-gaap") -> dict:
        """(start,end)->fact for duration facts, merging concepts in priority order; latest filing wins."""
        out: dict[tuple, dict] = {}
        for concept in concepts:
            best: dict[tuple, dict] = {}
            for r in self._units(taxonomy, concept, unit):
                if "start" not in r:
                    continue
                k = (r["start"], r["end"])
                if k not in best or r["filed"] > best[k]["filed"]:
                    best[k] = dict(r, concept=concept)
            for k, v in best.items():
                out.setdefault(k, v)  # earlier concept in the priority list wins
        return out

    def _instant_latest(self, concepts: Iterable[str], unit: str = "USD", taxonomy: str = "us-gaap") -> dict | None:
        cands = []
        for concept in concepts:
            for r in self._units(taxonomy, concept, unit):
                if "start" in r:
                    continue
                cands.append(dict(r, concept=concept))
            if cands:
                break
        if not cands:
            return None
        cands.sort(key=lambda r: (r["end"], r["filed"]))
        return cands[-1]

    def _instant_at(self, concepts: Iterable[str], end: str, unit: str = "USD") -> dict | None:
        for concept in concepts:
            rows = [r for r in self._units("us-gaap", concept, unit) if "start" not in r and r["end"] == end]
            if rows:
                rows.sort(key=lambda r: r["filed"])
                return dict(rows[-1], concept=concept)
        return None

    # ---- quarterly / TTM ------------------------------------------------------------------
    def quarterly(self, concepts: Iterable[str]) -> list[dict]:
        """Discrete fiscal quarters, oldest first. Q4 is derived as FY minus Q1..Q3 when not reported."""
        pv = self._period_values(concepts)
        q: dict[str, dict] = {}
        annual = []
        for (s, e), f in pv.items():
            n = _days(s, e)
            if 75 <= n <= 105:
                q[e] = {"start": s, "end": e, "val": float(f["val"]), "filed": f["filed"], "form": f.get("form"),
                        "accn": f.get("accn"), "concept": f["concept"], "derived": False}
            elif 340 <= n <= 390:
                annual.append((s, e, f))
        for s, e, f in annual:
            if e in q:
                continue
            inside = sorted((v for v in q.values() if v["start"] >= s and v["end"] < e and _days(s, v["start"]) >= -5),
                            key=lambda v: v["end"])
            if len(inside) == 3:
                q[e] = {"start": inside[-1]["end"], "end": e, "val": float(f["val"]) - sum(v["val"] for v in inside),
                        "filed": f["filed"], "form": f.get("form"), "accn": f.get("accn"), "concept": f["concept"],
                        "derived": True}
        return [q[k] for k in sorted(q)]

    @staticmethod
    def _consecutive(qs: list[dict]) -> bool:
        return all(75 <= _days(qs[i - 1]["end"], qs[i]["end"]) <= 105 for i in range(1, len(qs)))

    def ttm(self, concepts: Iterable[str], offset_quarters: int = 0) -> dict | None:
        """Trailing-twelve-month sum ending `offset_quarters` quarters before the latest quarter."""
        qs = self.quarterly(concepts)
        end = len(qs) - offset_quarters
        if end < 4:
            return self._annual_fallback(concepts) if offset_quarters == 0 else None
        window = qs[end - 4:end]
        if not self._consecutive(window):
            return self._annual_fallback(concepts) if offset_quarters == 0 else None
        return {"val": sum(w["val"] for w in window), "end": window[-1]["end"], "filed": max(w["filed"] for w in window),
                "accn": window[-1]["accn"], "concept": window[-1]["concept"], "basis": "TTM (sum of 4 quarters)",
                "derived_q4": any(w["derived"] for w in window)}

    def _annual_fallback(self, concepts) -> dict | None:
        pv = self._period_values(concepts)
        ann = [(e, f) for (s, e), f in pv.items() if 340 <= _days(s, e) <= 390]
        if not ann:
            return None
        e, f = max(ann, key=lambda x: x[0])
        return {"val": float(f["val"]), "end": e, "filed": f["filed"], "accn": f.get("accn"), "concept": f["concept"],
                "basis": "latest fiscal year (TTM unavailable)", "derived_q4": False}

    def ttm_yoy(self, concepts) -> tuple[dict | None, dict | None]:
        return self.ttm(concepts), self.ttm(concepts, offset_quarters=4)

    # ---- shares --------------------------------------------------------------------------
    def shares_outstanding(self) -> dict | None:
        """Cover-page shares (dei). Multi-class issuers report one fact per class with the same end date
        and accession number; those are summed."""
        rows = self._units("dei", "EntityCommonStockSharesOutstanding", "shares")
        if not rows:
            r = self._instant_latest(["CommonStockSharesOutstanding"], unit="shares")
            return {"val": float(r["val"]), "end": r["end"], "filed": r["filed"], "concept": r["concept"]} if r else None
        latest_end = max(r["end"] for r in rows)
        same = [r for r in rows if r["end"] == latest_end]
        latest_accn = max(same, key=lambda r: r["filed"])["accn"]
        vals = [r for r in same if r["accn"] == latest_accn]
        return {"val": float(sum(r["val"] for r in vals)), "end": latest_end, "filed": vals[0]["filed"],
                "concept": "dei:EntityCommonStockSharesOutstanding", "classes_summed": len(vals)}

    def shares_year_ago(self, ref_end: str) -> dict | None:
        rows = self._units("dei", "EntityCommonStockSharesOutstanding", "shares")
        target = _d(ref_end).toordinal() - 365
        cands = [r for r in rows if abs(_d(r["end"]).toordinal() - target) <= 60]
        if not cands:
            return None
        best_end = min(cands, key=lambda r: abs(_d(r["end"]).toordinal() - target))["end"]
        same = [r for r in rows if r["end"] == best_end]
        accn = max(same, key=lambda r: r["filed"])["accn"]
        return {"val": float(sum(r["val"] for r in same if r["accn"] == accn)), "end": best_end}

    # ---- summary -------------------------------------------------------------------------
    def summary(self) -> dict:
        """All derived metrics with the period end / filing date each came from."""
        m: dict[str, dict | None] = {}
        rev, rev_prev = self.ttm_yoy(REVENUE)
        ni, ni_prev = self.ttm_yoy(NET_INCOME)
        gp = self.ttm(GROSS_PROFIT)
        if gp is None and rev:
            cogs = self.ttm(COST_OF_REVENUE)
            if cogs and cogs["end"] == rev["end"]:
                gp = dict(cogs, val=rev["val"] - cogs["val"], basis=cogs["basis"] + "; revenue minus cost of revenue")
        op, op_prev = self.ttm_yoy(OPERATING_INCOME)
        ocf = self.ttm(OCF)
        capex = self.ttm(CAPEX)

        def ratio(a, b):
            return a["val"] / b["val"] if a and b and b["val"] else None

        m["revenue_ttm"] = rev
        m["net_income_ttm"] = ni
        m["revenue_growth_yoy"] = _metric(ratio(rev, rev_prev) - 1 if ratio(rev, rev_prev) is not None and rev_prev["val"] > 0 else None, rev)
        if ni and ni_prev and ni_prev["val"] > 0:
            m["earnings_growth_yoy"] = _metric(ni["val"] / ni_prev["val"] - 1, ni)
        else:
            m["earnings_growth_yoy"] = _metric(None, ni, note="prior-year TTM net income not positive or unavailable")
        m["gross_margin"] = _metric(ratio(gp, rev) if gp and rev and gp["end"] == rev["end"] else None, gp)
        m["operating_margin"] = _metric(ratio(op, rev) if op and rev and op["end"] == rev["end"] else None, op)
        rev_prev_for_margin = rev_prev
        m["operating_margin_prev"] = _metric(ratio(op_prev, rev_prev_for_margin) if op_prev and rev_prev_for_margin else None, op_prev)
        m["net_margin"] = _metric(ratio(ni, rev) if ni and rev and ni["end"] == rev["end"] else None, ni)
        ni_margin_prev = ratio(ni_prev, rev_prev) if ni_prev and rev_prev else None
        m["net_margin_prev"] = _metric(ni_margin_prev, ni_prev)
        fcf = None
        if ocf and capex and ocf["end"] == capex["end"]:
            fcf = dict(ocf, val=ocf["val"] - capex["val"], basis=ocf["basis"] + "; operating cash flow minus capex")
        elif ocf and not capex:
            fcf = dict(ocf, basis=ocf["basis"] + "; capex tag missing, FCF = operating cash flow (overstated)")
        m["fcf_ttm"] = fcf
        m["fcf_margin"] = _metric(ratio(fcf, rev) if fcf and rev else None, fcf)

        cash = self._instant_latest(CASH)
        debt = self._instant_latest(DEBT_TOTAL)
        if debt is None:
            nc = self._instant_latest(DEBT_NONCURRENT)
            if nc:
                cur = self._instant_at(DEBT_CURRENT, nc["end"])
                debt = dict(nc, val=float(nc["val"]) + (float(cur["val"]) if cur else 0.0), concept="LongTermDebtNoncurrent+Current")
        if debt:
            st = self._instant_at(SHORT_TERM, debt["end"])
            if st:
                debt = dict(debt, val=float(debt["val"]) + float(st["val"]))
        equity = self._instant_latest(EQUITY)
        m["cash"] = _inst(cash)
        m["debt"] = _inst(debt)
        m["equity"] = _inst(equity)
        m["debt_to_equity"] = _metric(float(debt["val"]) / float(equity["val"]) if debt and equity and float(equity["val"]) > 0 else None,
                                      equity, note="equity <= 0" if equity and float(equity["val"]) <= 0 else None)
        sh = self.shares_outstanding()
        m["shares"] = sh
        if sh:
            prev = self.shares_year_ago(sh["end"])
            m["share_change_yoy"] = _metric(sh["val"] / prev["val"] - 1 if prev and prev["val"] else None, sh)
        else:
            m["share_change_yoy"] = None
        m["latest_period_end"] = rev["end"] if rev else None
        m["latest_filed"] = max((v["filed"] for v in (rev, ni, ocf) if v), default=None)
        return m


def _metric(value, basis: dict | None, note: str | None = None) -> dict | None:
    if basis is None and value is None:
        return None
    return {"val": value, "end": basis.get("end") if basis else None, "filed": basis.get("filed") if basis else None,
            "concept": basis.get("concept") if basis else None, "basis": basis.get("basis") if basis else None, "note": note}


def _inst(r: dict | None) -> dict | None:
    return {"val": float(r["val"]), "end": r["end"], "filed": r["filed"], "concept": r["concept"]} if r else None


def split_factor_since(splits: dict[str, float], since: str) -> float:
    """Product of split ratios with ex-date after `since` — converts an older share count to today's basis."""
    f = 1.0
    for d, r in splits.items():
        if d > since:
            f *= r
    return f
