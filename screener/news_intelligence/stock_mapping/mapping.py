"""Event -> listed companies: those the news names, and those whose business it is about.

* A named company is tied to what the text says about it (it won the order, it is the customer, it is being bought).
* When the news isn't about one company, the companies exposed to its themes are candidates: "potential", with their
  relationship and the reason from company_relationships.json. An inferred company is never shown as a confirmed one.
* When one company won an order, its rivals did not: they are listed as competitors with an uncertain impact.
"""
from __future__ import annotations

from ..processing.event_extraction import UNSURE, impact_word
from .company_relationships import DIRECT, RELATIONSHIPS, CompanyRelationships

MAX_RIVALS = 3
COMPANY_EVENTS = {"order_received", "tender_awarded", "order_cancelled", "acquisition", "results", "capacity", "partnership", "approval", "regulatory_action",
                  "management", "promoter", "launch"}


def scope_of(event: dict, cls: dict, named: list, db: CompanyRelationships) -> str:
    if named or event["parties"].get("outsider"):
        return "company"
    themes = [db.by_id[t] for t in cls["themes"] if t in db.by_id]
    if any(t.id in ("interest_rates", "capital_markets") for t in themes) or event["type"] == "rate_decision":
        return "market" if cls["india"] else "global"
    if themes and all(t.glob for t in themes) and not cls["india"]:
        return "global"
    return "sector" if themes else "market" if cls["india"] else "global"


def map_stocks(event: dict, cls: dict, entities: dict, db: CompanyRelationships) -> tuple[str, list[dict]]:
    """(scope, [{"symbol", "relationship", "direct", "named", "strength", "sign", "impact", "why", "theme"}])."""
    named = [c for c in entities["companies"] if c["in_title"]]
    if not named and not cls["themes"] and len(entities["companies"]) <= 2 and event["type"] in COMPANY_EVENTS - {"promoter", "launch", "management"}:
        named = entities["companies"]                      # only the summary names them
    scope = scope_of(event, cls, named, db)
    out: dict[str, dict] = {}
    certain = event["status"] in ("confirmed", "reported")

    def put(sym, rel, named_, strength, sign, why, theme=None):
        old = out.get(sym)
        if old and old["strength"] >= strength:
            return
        out[sym] = {"symbol": sym, "relationship": rel, "direct": rel in DIRECT, "named": named_, "strength": strength, "sign": sign,
                    "impact": impact_word(0 if event["status"] in UNSURE else sign, event["strong"], certain), "why": why, "theme": theme}

    p = event["parties"]
    if len(named) <= 6:                                    # more: a list of stocks, not an event about them
        for c in named:
            sym, sign = c["symbol"], event["sign"]
            rel, why, strength = "named", f"the news names {c['name']}", 1.0 if c["in_title"] else .7
            if c.get("unclear"):
                why += ", which is now two listed companies; it doesn't say which"
            if c["role"] != "company":
                rel, why = {"subsidiary": ("parent", f"the news names its subsidiary {c['name']}"),
                            "joint_venture": ("joint_venture", f"the news names its joint venture {c['name']}")}[c["role"]]
                strength = .8
            if sym in p.get("other", ()):
                if event["type"] == "acquisition":
                    why, sign = f"the news names {c['name']} as the other side of the deal", 0
                else:
                    rel, strength, sign, why = "customer", .5, 0, f"the news names {c['name']} as the customer, not as the winner"
            put(sym, rel, True, strength, sign, why)
    won = bool(p.get("winner")) or bool(p.get("outsider"))
    about_one = scope == "company" and (won or event["type"] in COMPANY_EVENTS)
    for tid, seen in sorted(cls["themes"].items(), key=lambda x: -x[1]):
        t = db.by_id.get(tid)
        if t is None:
            continue
        rivals = 0
        for x in t.companies:
            if x.symbol in out:
                continue
            if about_one:
                if not x.direct or x.strength < .7 or rivals >= MAX_RIVALS or event["type"] not in ("order_received", "tender_awarded"):
                    continue
                rivals += 1
                put(x.symbol, "competitor", False, .3, 0, f"competes in {t.name.lower()}; the order went to another company", tid)
                continue
            sign = event["sign"] * x.effect if event["sign"] else 0
            rel = x.relationship
            if x.relationship == "negatively_affected" and sign > 0:
                rel = "industry_beneficiary"               # e.g. an oil price that falls
            put(x.symbol, rel, False, x.strength * seen, sign, f"{x.note} ({t.name})", tid)
    return scope, sorted(out.values(), key=lambda m: -m["strength"])


def explain(m: dict, event: dict) -> str:
    """One or two plain sentences: why the stock is here and what is (not) known."""
    head = f"{RELATIONSHIPS[m['relationship']]}: {m['why']}."
    if m["named"]:
        return head
    if m["relationship"] == "competitor":
        return head
    tender = event["type"] in ("tender_announced", "tender_awarded", "order_received")
    tail = {"proposed": " Nothing has been awarded; the companies are a match by business only." if tender else " It is a plan so far, and the news doesn't name this company.",
            "expected": " The outcome isn't confirmed.", "rumour": " Based on unconfirmed reports.", "speculation": " The event itself is uncertain.",
            "analyst": " This is an analyst's view, not an event.", "denied": " The report was denied."}.get(
                event["status"], " The news doesn't name this company.")
    return head + tail
