"""What happened, how certain it is, and whether it is good or bad news.

Rules on the headline first, then the summary. The certainty rules are strict on purpose: "plans to procure 6,130
buses" is a proposal, never an order somebody received. Nothing is concluded that the text doesn't say.
"""
from __future__ import annotations

import re

R = lambda p: re.compile(p, re.I)                          # noqa: E731
_ORDER = r"(orders?(?! book)(?! of)|contracts?|projects?|deals?|loa|letter of (?:award|intent|acceptance)|work orders?|mandate|tenders?|bids?)"
# (type, label, base impact, significance 0-1, pattern) - the first that matches
TYPES = [
    ("order_cancelled", "Order cancelled", -1, .8, R(rf"\b{_ORDER}\b.{{0,40}}\b(cancel+ed|cancels|terminated|scrapped|annulled|withdrawn)\b|\b(cancels|terminates|scraps)\b.{{0,40}}\b{_ORDER}\b")),
    ("guidance", "Company outlook", 0, .3, R(r"\b(guidance|expects?|outlines|eyes|aims (to|for)|confident|bullish on|targets? .{0,30}(revenue|growth|profit|margin|order book)|growth plan|to drive)\b.{0,80}\b(revenue|growth|margin|order book|sales|profit|market|industry|fy\d\d)\b|\border book\b")),
    ("order_received", "Order received", 1, .8, R(rf"\b(bags?|bagged|wins?|won|secures?|secured|clinche[sd]|lands|receives?|received|gets|got|awarded|emerges)\b.{{0,70}}\b{_ORDER}\b|\border (win|inflow)s?\b|\b(order|contract)\b.{{0,60}}\bwon\b|\b(largest|biggest)(-ever)? order\b")),
    ("tender_awarded", "Contract awarded", 1, .8, R(rf"\b(awards|awarded|signs?|signed|inks?|inked|places?|placed)\b.{{0,60}}\b{_ORDER}\b")),
    ("tender_announced", "Tender / procurement", 1, .7, R(r"\b(invites?|floats?|issues?|calls? for|opens?|announces?)\b.{0,30}\b(tenders?|bids?|rfp|eoi|expression of interest)\b|\bprocure(s|ment)?\b|\btenders? for\b|\bto (buy|purchase|induct|add|deploy)\b.{0,30}\b\d[\d,]+\b|\bto induct\b")),
    ("acquisition", "Acquisition / merger", 0, .8, R(r"\bacqui(res?|red|ring|sition)\b|\btakeover\b|\bmerg(er|es?|ing)\b|\bamalgamation\b|\b(buys?|bought|picks? up|sells?|sold|offloads?|divests?)\b.{0,70}\bstake\b|\bopen offer\b")),
    ("policy_delay", "Policy deferred or withdrawn", 0, .8, R(r"\b(govt|government|centre|ministry|rbi|sebi|cabinet|state|npci|rollout|scheme|policy|rules?|norms?|levy|tax|duty)\b.{0,80}\b(defer(s|red|ral)?|postpone[sd]?|put(s)? off|rolls? back|withdraws?|withdrawn|scraps?|scrapped)\b|\b(defers?|postpones?|rolls? back|withdraws?)\b.{0,60}\b(rules?|norms?|levy|tax|duty|scheme|policy|mdr|rollout)\b")),
    ("promoter", "Fund raising / share deal", 0, .5, R(r"\b(promoters?|block deal|bulk deal|pledge[ds]?|fund ?rais\w*|qip|rights issue|bonus issue|buyback|buy-back|repurchase|dividend|stock split|demerger|ipo|"
        r"commercial papers?|debentures?|ncds?|bond issue|stake sale)\b")),
    ("approval", "Approval granted", 1, .7, R(r"\b(approv(es|ed|al)|clears|cleared|clearance|nod|green ?light|grants?|granted|licen[cs]e)\b.{0,60}|\bgets? .{0,30}\b(nod|approval|clearance)\b")),
    ("regulatory_action", "Regulatory action", -1, .7, R(r"\b(penalt(y|ies)|fined?|fines|raids?|show[- ]cause|warning letter|import alert|probe|investigat|bars|barred|bans?|banned|tax demand|notice from|seizes|insolvency)\b")),
    ("results", "Financial results", 0, .6, R(r"\bq[1-4]\b.{0,60}\b(results?|profit|loss|revenue|net|ebitda|margin|earnings)|\b(net |consolidated |standalone )?(profit|loss|revenue|earnings)\b.{0,40}\b(rises?|jumps?|surges?|falls?|drops?|slips?|declines?|widens?|narrows?|up|down|zooms?|soars?|plunges?|beats?|misses?)\b|\bposts?\b.{0,30}\b(profit|loss)\b")),
    ("capacity", "Capacity / new plant", 1, .7, R(r"\b(expan(ds?|sion)|adds?|doubl(es|ing)|ramp(s|ing)? up|boosts?|raises?)\b.{0,40}\b(capacity|plants?|production|manufactur\w*|facilit(y|ies)|factor(y|ies))\b|\bcapacity (expansion|addition)|\bgreenfield\b|\bbrownfield\b|\binaugurat\w*|\bcommission(s|ed|ing)\b|\b(sets?|setting|to set) up\b.{0,50}\b(plant|unit|factory|facility|centre|hub|park)\b|\bnew (plant|factory|facility|manufacturing unit)\b|\bstarts? (commercial )?production\b")),
    ("partnership", "Partnership", 1, .5, R(r"\b(partner(s|ed|ship)?|joint venture|\bjv\b|mou|tie[- ]?up|ties up|collaborat|alliance)\b")),
    ("trade_agreement", "Trade agreement", 1, .8, R(r"\btrade (deal|agreement|pact|truce)\b|\bfta\b|\bcepa\b|\btruce\b|\bceasefire\b")),
    ("tariff", "Tariff / duty", -1, .8, R(r"\b(tariffs?|import dut(y|ies)|export dut(y|ies)|safeguard duty|anti[- ]dumping|export (ban|curb)s?|import (ban|curb)s?|sanctions?)\b")),
    ("rate_decision", "Rate decision", 0, .8, R(r"\brepo rate\b|\brate (cut|hike|decision|pause)s?\b|\b(rbi|fed|federal reserve|ecb|bank of japan|boj|bank of england|central bank|mpc|fomc)\b.{0,50}\brates?\b|\bmonetary policy\b")),
    ("price_move", "Commodity / currency move", 0, .6, R(r"(\b(crude|brent|oil|gold|silver|copper|rupee|bullion|wti)\b|\b(aluminium|aluminum|steel|zinc|gas|coal|cement|sugar|palm oil) prices?\b).{0,60}\b(rises?|jumps?|surges?|soars?|climbs?|rall(y|ies)|gains?|hits?|falls?|drops?|slumps?|slips?|plunges?|tumbles?|eases?|declines?|weakens?|strengthens?|settles?|record|high|low|sinks?|up|down)\b")),
    ("policy", "Government policy", 1, .8, R(r"\b(cabinet|centre|govt|government|ministry|minister|sebi|rbi|state|parliament|bill|budget)\b.{0,80}\b(approv\w+|announce[sd]?|launch(es|ed)?|notif(ies|ied)|schemes?|polic(y|ies)|subsid(y|ies)|incentives?|pli|allocat\w+|amend\w*|rules?|norms?|guidelines?|reforms?|eases?|tightens?|proposes?|plans?|outlay|mission)\b|\b(scheme|subsidy|policy|incentive)\b")),
    ("conflict", "Conflict / geopolitics", -1, .8, R(r"\b(war|airstrikes?|strikes? on|invasion|missile attack|border clash|attacks?)\b")),
    ("management", "Management change", 0, .4, R(r"\b(appoints?|appointed|resigns?|resigned|steps down|new (ceo|md|cfo|chairman))\b")),
    ("launch", "Product launch", 1, .4, R(r"\b(launch(es|ed)?|unveils?|introduces?|rolls? out)\b")),
    ("outlook", "Demand / output data", 0, .5, R(r"\b(exports?|imports?|sales|production|output|demand|volumes?)\b.{0,50}\b(rises?|jumps?|surges?|grows?|growth|falls?|drops?|declines?|slumps?|record|up|down|hits?)\b")),
]
LABELS = {t[0]: t[1] for t in TYPES} | {"other": "News"} if hasattr(dict, "__or__") else {**{t[0]: t[1] for t in TYPES}, "other": "News"}
SIGNIFICANCE = {**{t[0]: t[3] for t in TYPES}, "other": .3}

DENIED = R(r"\b(denies|denied|refutes?|dismisses|clarifies|no plans?|rules out|not true|rejects)\b")
ANALYST = R(r"\b(brokerages?|analysts?|favours?|prefers?|names \d+|sharekhan|gtri|experts?|target price|price target|buy (rating|call)|overweight|underweight|outperform|initiates coverage|upgrades?|downgrades?|motilal|jefferies|"
            r"goldman|morgan stanley|nomura|clsa|citi|ubs|emkay|nuvama|sees \d+% upside|upside)\b")
RUMOUR = R(r"\b(sources( say| said)?|reportedly|rumou?rs?|people (familiar|aware)|according to sources|likely sources|buzz|speculation)\b")
SPECULATIVE = R(r"\b(may|might|could|likely to|likely|consider(s|ing)|mull(s|ing)|weigh(s|ing)|explor(es|ing)|in talks|eyes|eyeing|possible|potential(ly)?|expected to|hopes?)\b")
EXPECTED = R(r"\b(l1|lowest bidder|front ?runner|preferred bidder|expected to (win|bag|get|secure|receive))\b")
PROPOSED = R(r"\b(plans?|planning|planned|propos(es|ed|al)|to (procure|buy|purchase|acquire|invest|build|set up|launch|raise|spend|add|deploy|induct|open|expand|establish|double|develop|allocate|roll out|sell)|"
             r"draft|intends?|aims?|seeks?|targets?|set to|will|upcoming|soon|by 20[2-4]\d|by fy\d\d|invites?|floats?|tenders? for|bids? for)\b")
HISTORICAL = R(r"\b(years? ago|anniversary|looking back|a look back|in history|timeline|recap|year in review|year-ender|yearender|best of 20\d\d|throwback)\b")

GOOD = R(r"\b(rises?|jumps?|surges?|soars?|zooms?|grows?|growth|gains?|rall(y|ies)|beats?|record|strong|robust|boosts?|higher|narrows?|expands?|eases?|relief|incentives?|subsid(y|ies)|extends?|"
         r"wins?|bags?|secures?|approv(es|ed|al)|upgrades?|cuts? (tariff|tax|gst|duty)|largest|biggest|positive|up \d)")
BAD = R(r"\b(falls?|drops?|slumps?|plunges?|tumbles?|slips?|declines?|misses?|weak|loss(es)?|widens?|crash(es)?|hit by|hurts?|curbs?|bans?|penalt(y|ies)|fined?|fraud|scam|probe|raids?|default|"
        r"resigns?|recall|shut(s|down)?|strike|layoffs?|slowdown|delays?|concerns?|warns?|downgrades?|cancel|negative|tightens?|withdraws?|down \d)")
UP = R(r"\b(rises?|jumps?|surges?|soars?|climbs?|rall(y|ies)|gains?|higher|record|hikes?|raises?|raised|increases?|spikes?|advances?|strengthens?|up|imposes?|extends?|recovers?|rebounds?)\b")
DOWN = R(r"\b(falls?|drops?|slumps?|slips?|plunges?|tumbles?|eases?|declines?|lower|cuts?|cut|reduces?|sinks?|retreats?|weakens?|down|softens?|cools?|slides?|removes?|scraps?)\b")
STRONG = R(r"\b(largest|biggest|record|massive|mega|landmark|historic|soars?|plunges?|crash(es)?|surges?|slumps?|major)\b")


def _first(rx, text) -> int:
    m = rx.search(text)
    return m.start() if m else 10 ** 6


_COURT = R(r"\b(court|tribunal|high court|stay|tax demand|demand order|cease) ?(orders?)?\b")


def event_type(title: str, summary: str) -> str:
    for text in (title, summary):
        for key, _, _, _, rx in TYPES:
            if text and rx.search(text):
                if key in ("order_received", "tender_awarded") and _COURT.search(text):
                    continue                              # "wins court order" isn't business
                return key
        # a summary only speaks when the headline said nothing recognisable
    return "other"


def status_of(title: str, summary: str, kind: str, official: bool) -> str:
    """denied | historical | analyst | rumour | expected | speculation | proposed | confirmed | reported"""
    if DENIED.search(title):
        return "denied"
    if HISTORICAL.search(title):
        return "historical"
    if ANALYST.search(title):
        return "analyst"
    if EXPECTED.search(title) or EXPECTED.search(summary):
        return "expected"
    if RUMOUR.search(title) or RUMOUR.search(summary[:160]):
        return "rumour"
    if SPECULATIVE.search(title):
        return "speculation"
    if kind == "tender_announced":
        return "proposed"                                  # announced or invited: nothing has been bought or awarded
    # "bags order to supply ..." has happened, although "to supply" lies ahead
    done = kind in ("order_received", "tender_awarded", "order_cancelled", "policy_delay", "results", "price_move", "outlook", "management") or (
        kind == "approval" and re.search(r"\b(approves|approved|clears|cleared|gets|granted|receives)\b", title, re.I))
    if not done and PROPOSED.search(title):
        return "proposed"
    if done or official or re.search(r"\b\w+(ed|es)\b|\b(signs|inks|wins|bags|buys|sells|cuts|hikes|holds|hits|sets up|begins|starts)\b", title, re.I):
        return "confirmed"
    return "reported"


_REACTION = R(r"\b(shares?|stocks?|makers)\b.{0,40}\b(crash\w*|tank\w*|tumbl\w*|fall\w*|plung\w*|slid\w*|slump\w*|drop\w*|surg\w*|jump\w*|rall\w*|soar\w*|zoom\w*|rise\w*|gain\w*)\b")


def direction(title: str, summary: str, kind: str, base: int, price_theme: bool) -> int | None:
    """+1 good (or the price rises), -1 bad (or falls), 0 no clear direction."""
    if price_theme and kind in ("price_move", "rate_decision", "tariff", "policy", "outlook", "other", "approval", "results"):
        u, d = _first(UP, title), _first(DOWN, title)
        if u == d:
            u, d = _first(UP, summary), _first(DOWN, summary)
        return 0 if u == d else 1 if u < d else -1
    if kind == "tariff" and re.search(r"\b(cuts?|removes?|exempts?|waives?|lowers?|reduces?|relief|scraps?|rolls? back|suspends?|paus(e|es|ed))\b", title, re.I):
        return 1
    if kind == "policy" and re.search(r"\b(curbs?|tightens?|bans?|tax hike|withdraws?|ends? subsid\w*|restrict\w*)\b", title, re.I):
        return -1
    if kind == "trade_agreement" and re.search(r"\b(collapses?|fails?|ends?|suspends?|breaks?|stalls?)\b", title, re.I):
        return -1
    if kind == "regulatory_action" and re.search(r"\b(quash\w*|sets? aside|no penalt\w*|clean chit|dismiss\w*|relief|wins?|drops? (case|probe))\b", title, re.I):
        return 1
    m = _REACTION.search(title) if kind in ("policy", "tariff", "policy_delay") else None
    if m:
        return -1 if re.search(r"crash|tank|tumbl|fall|plung|slid|slump|drop", m[0], re.I) else 1       # how the market read it
    if base:
        return base
    g, b = _first(GOOD, title), _first(BAD, title)
    if g == b:
        g, b = _first(GOOD, summary), _first(BAD, summary)
    return 0 if g == b else 1 if g < b else -1


IMPACTS = ("Strongly Negative", "Negative", "Neutral", "Positive", "Strongly Positive")


def impact_word(sign: int, strong: bool, certain: bool) -> str:
    if sign == 0:
        return "Uncertain"
    return IMPACTS[2 + sign * (2 if strong and certain else 1)]


UNSURE = ("rumour", "speculation", "denied")
CERTAINTY = {"confirmed": 1.0, "reported": .85, "expected": .7, "proposed": .75, "analyst": .5, "speculation": .5, "rumour": .4, "historical": .2, "denied": .2}


def extract_event(title: str, summary: str, entities: dict, official: bool, price_theme: bool) -> dict:
    kind = event_type(title, summary)
    base = next((t[2] for t in TYPES if t[0] == kind), 0)
    status = status_of(title, summary, kind, official)
    sign = 0 if status in ("denied", "historical") else direction(title, summary, kind, base, price_theme)
    value = entities["values"][0]["crore"] if entities["values"] and kind not in ("price_move", "results") else None
    strong = bool(STRONG.search(title)) or (value or 0) >= 1000
    in_title = kind != "other" and next(t[4] for t in TYPES if t[0] == kind).search(title) is not None
    return {"type": kind, "in_title": in_title, "label": LABELS[kind], "status": status, "sign": sign, "strong": strong, "value_cr": value,
            "impact": impact_word(0 if status in UNSURE else sign, strong, status in ("confirmed", "reported")), "parties": parties(title, kind, entities)}


_TO = re.compile(r"\b(?:to|with|by)\b", re.I)
_BODY = re.compile(r"\b(govt|government|ministry|centre|cabinet|state|railways?|nhai|defence|navy|army|air force|delhi|mumbai|city|corporation|authority|india|discom|court|minister|"
                   r"department|council|commission|board|sebi|rbi)\b", re.I)


def parties(title: str, kind: str, entities: dict) -> dict:
    """Who won an order (or buys / is bought), by the place in the headline: {"winner": [symbols], "other": [symbols],
    "outsider": True when somebody not listed here won it}."""
    named = [c for c in entities["companies"] if c["in_title"]]
    if kind not in ("order_received", "tender_awarded", "acquisition"):
        return {}
    rx = next(t[4] for t in TYPES if t[0] == kind)
    m = rx.search(title)
    if not m:
        return {}
    verb = m.start()
    before, after = [c["symbol"] for c in named if c["at"] < verb], [c for c in named if c["at"] >= verb]
    if kind == "tender_awarded" and re.match(r"(awards|awarded|places?|placed)", m[0], re.I):
        to = _TO.search(title, m.start())
        won = [c["symbol"] for c in after if to and c["at"] > to.start()]
        return {"winner": won, "other": before + [c["symbol"] for c in after if c["symbol"] not in won], "outsider": not won and bool(to) and not _BODY.search(title[to.end():to.end() + 40])}
    if kind == "order_received" and not before and re.search(r"\b(?:awarded|goes) to\b", title, re.I):
        return {"winner": [c["symbol"] for c in after], "other": []}
    subject = title[:verb].strip()
    return {"winner": before, "other": [c["symbol"] for c in after],
            "outsider": not before and bool(re.match(r"[A-Z]", subject)) and not _BODY.search(subject) and kind == "order_received"}
