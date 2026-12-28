"""Growth, margins and what a set of results says. A percentage is given only where it means something."""
from __future__ import annotations

from .xbrl import quarter_before


def growth(cur: float | None, prev: float | None) -> dict:
    """{"pct": 12.3, "note": ""} or {"pct": None, "note": why}. No percentage across a change of sign or from a loss."""
    if cur is None or prev is None:
        return {"pct": None, "note": "no figure to compare with"}
    if prev == 0:
        return {"pct": None, "note": "the earlier figure is zero"}
    if prev < 0:
        return {"pct": None, "note": "loss to profit" if cur > 0 else "loss narrowed" if cur > prev else "loss widened" if cur < prev else "same loss"}
    if cur < 0:
        return {"pct": None, "note": "profit to loss"}
    return {"pct": round((cur / prev - 1) * 100, 2), "note": ""}


def margin(r: dict | None) -> float | None:
    return round(r["ebitda"] / r["revenue"] * 100, 2) if r and r.get("ebitda") is not None and (r.get("revenue") or 0) > 0 else None


def compare(series: dict, end) -> dict:
    """`series`: {period end: result} of one company and one nature. The result of `end` against the period before and the same one last year."""
    cur = series[end]
    m = cur["months"] or 3
    prev, year = series.get(quarter_before(end, m)), series.get(quarter_before(end, 12))
    if prev is not None and prev["months"] != m:
        prev = None
    if year is not None and year["months"] != m:
        year = None
    out = {"previous": prev["end"] if prev else None, "year_ago": year["end"] if year else None, "margin": margin(cur)}
    for k in ("revenue", "pat", "ebitda"):
        out[f"{k}_qoq"], out[f"{k}_yoy"] = growth(cur.get(k), (prev or {}).get(k)), growth(cur.get(k), (year or {}).get(k))
    for name, o in (("qoq", prev), ("yoy", year)):
        a, b = margin(cur), margin(o)
        out[f"margin_{name}"] = round(a - b, 2) if a is not None and b is not None else None
    return out


def one_off(r: dict) -> bool:
    """Exceptional items make up a real part of the profit before tax."""
    x, p = r.get("exceptional"), r.get("pbt")
    return bool(x) and p is not None and abs(x) >= 0.1 * max(abs(p), 1)


def findings(r: dict, c: dict, strong: float = 20.0) -> list[dict]:
    """What the results say: [{"kind", "sign" (+1 / -1 / 0), "text"}]. Growth in revenue or profit alone is not called bullish."""
    out = []

    def add(kind, sign, text):
        out.append({"kind": kind, "sign": sign, "text": text})
    basis = "yoy" if c["year_ago"] else "qoq" if c["previous"] else None
    if basis is None:
        return out
    than = "a year ago" if basis == "yoy" else "the period before"
    rev, pat, mg = c[f"revenue_{basis}"], c[f"pat_{basis}"], c[f"margin_{basis}"]
    if rev["pct"] is not None and abs(rev["pct"]) >= strong / 2:
        add("revenue", 1 if rev["pct"] > 0 else -1, f"revenue {rev['pct']:+.0f}% vs {than}")
    if pat["note"] in ("loss to profit", "profit to loss"):
        add("turnaround", 1 if pat["note"] == "loss to profit" else -1, f"from {pat['note']} vs {than}")
    elif pat["pct"] is not None and abs(pat["pct"]) >= strong / 2:
        add("profit", 1 if pat["pct"] > 0 else -1, f"net profit {pat['pct']:+.0f}% vs {than}")
    elif pat["note"] in ("loss widened", "loss narrowed"):
        add("profit", -1 if pat["note"] == "loss widened" else 0, f"{pat['note']} vs {than}")
    if mg is not None and abs(mg) >= 1.5:
        add("margin", 1 if mg > 0 else -1, f"EBITDA margin {mg:+.1f} points vs {than}")
    if one_off(r):
        add("one_off", 0, f"exceptional {'income' if r['exceptional'] > 0 else 'loss'} is a large part of the profit before tax")
    return out


def verdict(r: dict, c: dict, strong: float = 20.0) -> dict:
    """{"direction": "bullish" / "bearish" / "neutral", "strength": 0-1, "why": [...]}: bullish only when profit AND (revenue or margin)
    improve and the profit isn't a one-off; bearish likewise."""
    f = findings(r, c, strong)
    by = {x["kind"]: x["sign"] for x in f}
    p, other = by.get("turnaround") or by.get("profit") or 0, [by.get("revenue", 0), by.get("margin", 0)]
    d = 1 if p > 0 and max(other) > 0 and min(other) >= 0 else -1 if p < 0 and min(other) < 0 else 0
    if d > 0 and r.get("exceptional") and r["exceptional"] > 0 and "one_off" in by:
        d = 0
    basis = "yoy" if c["year_ago"] else "qoq"
    size = abs((c[f"pat_{basis}"]["pct"] if c[f"pat_{basis}"]["pct"] is not None else 100 if "turnaround" in by else strong)) / (2.5 * strong)
    return {"direction": {1: "bullish", -1: "bearish", 0: "neutral"}[d], "strength": round(min(1.0, size) * (1 if basis == "yoy" else .7), 2) if d else 0.0, "why": [x["text"] for x in f]}
