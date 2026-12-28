"""Reads one quarterly-results filing (XBRL, SEBI's Integrated Filing) into plain numbers.

Every amount in the file is in rupees, whatever unit the company prints in its PDF (`rounding` says which). Contexts: OneD = the
reported quarter (or half-year for SME companies), FourD = the financial year so far. Tags are matched by local name, so the Ind-AS,
non-Ind-AS, NBFC and bank formats, and the older ones, go through the same code. A figure that isn't there stays None.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta

MAX_BYTES = 8_000_000


class FilingError(ValueError):
    pass


# our name -> the tags it is taken from, first match wins
TAGS = {
    "revenue": ("RevenueFromOperations", "InterestEarned"),
    "other_income": ("OtherIncome",),
    "total_income": ("Income", "TotalIncome"),
    "expenses": ("Expenses", "ExpenditureExcludingProvisionsAndContingencies"),
    "finance_costs": ("FinanceCosts", "InterestExpended"),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense", "DepreciationAndAmortisationExpense"),
    "pbt_before_exceptional": ("ProfitBeforeExceptionalItemsAndTax", "ProfitBeforeExceptionalAndExtraordinaryItemsAndTax"),
    "exceptional": ("ExceptionalItemsBeforeTax", "ExceptionalItems"),
    "pbt": ("ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax"),
    "tax": ("TaxExpense",),
    "pat": ("ProfitLossForPeriod", "ProfitLossForThePeriod"),
    "pat_owners": ("ProfitOrLossAttributableToOwnersOfParent",),
}
EPS = ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "BasicEarningsLossPerShareFromContinuingOperations",
       "BasicEarningsPerShareAfterExtraordinaryItems", "BasicEarningsPerShareBeforeExtraordinaryItems")
AMOUNTS = (*TAGS, "ebitda")
EBITDA_NOTE = "calculated: profit before exceptional items and tax + finance costs + depreciation − other income"


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _date(v) -> date | None:
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        return None


def _period(facts: dict, start: date | None, end: date | None, bank: bool) -> dict:
    out = {k: next((x for x in (_num(facts.get(t)) for t in tags) if x is not None), None) for k, tags in TAGS.items()}
    out["eps"] = next((x for x in (_num(facts.get(t)) for t in EPS) if x is not None), None)
    p = [out[k] for k in ("pbt_before_exceptional", "finance_costs", "depreciation", "other_income")]
    out["ebitda"] = p[0] + p[1] + p[2] - p[3] if None not in p and not bank else None       # (a lender's interest is its raw material)
    out.update(start=start, end=end, months=round(((end - start).days + 1) / 30.4) if start and end else None)
    return out


def parse(raw: bytes) -> dict:
    """{"symbol", "company", "nature", "audited", "end", "months", ..., "quarter": {...}, "ytd": {...} | None}"""
    if len(raw) > MAX_BYTES:
        raise FilingError("the filing is larger than 8 MB")
    if b"<!ENTITY" in raw[:50_000].upper() or b"<!DOCTYPE" in raw[:50_000].upper():
        raise FilingError("the filing declares a DTD (refused)")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FilingError(f"not valid XML ({exc})") from None
    facts: dict[str, dict] = {}
    for el in root:
        ctx = el.get("contextRef")
        if ctx in ("OneD", "FourD", "OneI") and el.text is not None:
            facts.setdefault(ctx, {}).setdefault(el.tag.rsplit("}", 1)[-1], el.text.strip())
    one, four = facts.get("OneD") or {}, facts.get("FourD") or {}
    start, end = _date(one.get("DateOfStartOfReportingPeriod")), _date(one.get("DateOfEndOfReportingPeriod"))
    symbol = (one.get("Symbol") or "").upper()
    if not end or not start or end <= start:
        raise FilingError("no reporting period in the filing")
    if not symbol or symbol in ("NOTLISTED", "NA"):
        raise FilingError("no NSE symbol in the filing")
    nature = (one.get("NatureOfReportStandaloneConsolidated") or "").lower()
    aud = (one.get("WhetherResultsAreAuditedOrUnaudited") or "").lower()
    head = raw[:3000].decode("utf-8", "replace")
    m = re.search(r"IntegratedFinance_(\w+)", head)
    bank = "InterestEarned" in one and "RevenueFromOperations" not in one
    q = _period(one, start, end, bank)
    if q["revenue"] is None and q["total_income"] is None and q["pat"] is None:
        raise FilingError("no income statement in the filing")
    ys, ye = _date(four.get("DateOfStartOfReportingPeriod")), _date(four.get("DateOfEndOfReportingPeriod"))
    return {"symbol": symbol, "company": one.get("NameOfTheCompany") or symbol, "isin": one.get("ISIN"), "nature": "consolidated" if "consol" in nature else "standalone",
            "audited": None if not aud else "un" not in aud, "end": end, "start": start, "months": q["months"], "fy_start": _date(one.get("DateOfStartOfFinancialYear")),
            "rounding": one.get("LevelOfRounding"), "board_date": _date(one.get("DateOfBoardMeetingWhenFinancialResultsWereApproved")),
            "format": m.group(1) if m else None, "bank": bank, "quarter": q, "ytd": _period(four, ys, ye, bank) if ys and ye == end and ys < start else None}


def quarter_name(end: date, months: int | None) -> str:
    """2026-09-30 -> 'Q2 FY27' (the financial year ends in March); six months -> 'H1 FY27'."""
    fy = end.year + (end.month > 3)
    n = {6: 1, 9: 2, 12: 3, 3: 4}.get(end.month)
    if months and 5 <= months <= 7 and n in (2, 4):
        return f"H{n // 2} FY{fy % 100:02d}"
    if months and months >= 11:
        return f"FY{fy % 100:02d}"
    return f"Q{n} FY{fy % 100:02d}" if n else end.strftime("%b %Y")


def quarter_before(end: date, months: int, n: int = 1) -> date:
    """The end of the period n periods of `months` before."""
    y, m = end.year, end.month - months * n
    while m <= 0:
        y, m = y - 1, m + 12
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def derive_first_quarter(f: dict) -> dict | None:
    """A Q2 filing also gives the half-year, so Q1 = half-year − Q2. None for any other filing. (No EPS: shares may have changed.)"""
    y, q = f.get("ytd"), f["quarter"]
    if not y or f["months"] != 3 or y["months"] != 6:
        return None
    out = {k: y[k] - q[k] if y.get(k) is not None and q.get(k) is not None else None for k in AMOUNTS}
    if out["revenue"] is None and out["pat"] is None:
        return None
    return {**out, "eps": None, "start": y["start"], "end": q["start"] - timedelta(days=1), "months": 3}
