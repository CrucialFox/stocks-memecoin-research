"""SYNTHETIC XBRL-shaped company facts for DEMO* symbols, so sample mode exercises the same code path
as live SEC data. Every number here is made up."""
from __future__ import annotations

import hashlib
import random
from datetime import date, timedelta


def _q_ends(n: int, last: date) -> list[date]:
    out, d = [], last
    for _ in range(n):
        out.append(d)
        d = (d.replace(day=1) - timedelta(days=1))  # end of previous month
        d = (d.replace(day=1) - timedelta(days=1))
        d = (d.replace(day=1) - timedelta(days=1))
    return list(reversed(out))


def sample_facts(symbol: str, quarters: int = 20, last_end: date = date(2025, 9, 30)) -> dict:
    rng = random.Random(int(hashlib.sha256(("f" + symbol).encode()).hexdigest()[:8], 16))
    rev = rng.uniform(200e6, 5e9) / 4
    growth_q = rng.uniform(-0.02, 0.08)
    gm, om = rng.uniform(0.25, 0.75), rng.uniform(-0.15, 0.30)
    shares = rng.uniform(50e6, 1.5e9)
    dil = rng.uniform(-0.01, 0.03) / 4
    ends = _q_ends(quarters, last_end)
    us = {k: {"units": {"USD": []}} for k in ("Revenues", "GrossProfit", "OperatingIncomeLoss", "NetIncomeLoss",
                                               "NetCashProvidedByUsedInOperatingActivities", "PaymentsToAcquirePropertyPlantAndEquipment",
                                               "CashAndCashEquivalentsAtCarryingValue", "LongTermDebt", "StockholdersEquity")}
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": []}}}
    for i, e in enumerate(ends):
        s = ends[i - 1] + timedelta(days=1) if i > 0 else e - timedelta(days=90)
        filed = (e + timedelta(days=rng.randint(30, 45))).isoformat()
        rev *= 1 + growth_q + rng.gauss(0, 0.02)
        om_q = om + rng.gauss(0, 0.03)
        vals = {"Revenues": rev, "GrossProfit": rev * (gm + rng.gauss(0, 0.01)), "OperatingIncomeLoss": rev * om_q,
                "NetIncomeLoss": rev * om_q * 0.78, "NetCashProvidedByUsedInOperatingActivities": rev * (om_q + 0.05),
                "PaymentsToAcquirePropertyPlantAndEquipment": rev * 0.04}
        for k, v in vals.items():
            us[k]["units"]["USD"].append({"start": s.isoformat(), "end": e.isoformat(), "val": round(v), "filed": filed, "form": "10-Q",
                                          "accn": f"SAMPLE-{e.isoformat()}"})
        for k, v in {"CashAndCashEquivalentsAtCarryingValue": rev * rng.uniform(0.5, 3), "LongTermDebt": rev * rng.uniform(0, 4),
                     "StockholdersEquity": rev * rng.uniform(1, 6)}.items():
            us[k]["units"]["USD"].append({"end": e.isoformat(), "val": round(v), "filed": filed, "form": "10-Q", "accn": f"SAMPLE-{e.isoformat()}"})
        shares *= 1 + dil
        dei["EntityCommonStockSharesOutstanding"]["units"]["shares"].append(
            {"end": (e + timedelta(days=25)).isoformat(), "val": round(shares), "filed": filed, "form": "10-Q", "accn": f"SAMPLE-{e.isoformat()}"})
    return {"cik": 0, "entityName": f"{symbol} (SAMPLE)", "facts": {"us-gaap": us, "dei": dei}}
