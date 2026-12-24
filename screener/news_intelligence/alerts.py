"""Priority of an event, whether it deserves an alert, and when the alert expires."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..market_calendar import get_calendar
from .config import PRIORITIES

FIRM = ("confirmed", "reported")
ROUTINE = {"other", "management", "launch", "outlook", "promoter", "guidance"}
MACRO = {"policy", "policy_delay", "rate_decision", "tariff", "trade_agreement", "conflict", "price_move"}


def priority(event: dict, scope: str, evidence: str, noise: bool, n_direct: int, n_stocks: int, themes, cfg) -> str:
    kind, status, value = event["type"], event["status"], event.get("value_cr") or 0
    if noise or status in ("historical", "analyst", "denied") or not event.get("in_title", True) and evidence != "official":
        return "low"
    if not n_stocks and not (kind in MACRO and themes):
        return "low"                                       # nobody listed and no business theme: not a catalyst here
    firm = status in FIRM
    if firm and (value >= cfg.critical_value_cr and kind in ("order_received", "tender_awarded", "policy", "approval", "acquisition", "order_cancelled")
                 or evidence == "official" and kind in ("policy", "rate_decision", "tariff") and (n_direct or kind == "rate_decision")
                 or kind in ("trade_agreement", "tariff") and n_direct >= 2
                 or kind == "rate_decision" and scope == "market"):
        return "critical"
    if value >= cfg.high_value_cr and kind not in ROUTINE or (kind in ("tender_announced", "policy", "policy_delay", "tariff", "trade_agreement", "order_cancelled") and n_direct) \
            or (firm and kind in ("order_received", "acquisition", "regulatory_action")):
        return "high" if status not in ("rumour", "speculation") else "medium"
    if kind in ROUTINE:
        return "medium" if kind == "outlook" and n_direct else "low"
    return "medium"


def wants_alert(ev: dict, now: datetime, cfg) -> bool:
    if PRIORITIES.index(ev["priority"]) > PRIORITIES.index(cfg.alert_min_priority):
        return False
    if now - ev["published"] > timedelta(hours=cfg.alert_max_age_hours):
        return False                                       # old news read for the first time: listed, not alerted
    if ev["stocks"]:
        return ev["stocks"][0]["score"] >= cfg.alert_min_relevance
    return ev["priority"] in ("critical", "high") and ev["type"] in MACRO and bool(ev["themes"])


def expires_at(published: datetime) -> datetime:
    """The close of the first session that starts after the news (news during a session: the next one's close)."""
    cal, d = get_calendar(), published.date()
    st = cal.session_times(d)
    if not (st and published.time() < st[0]):
        d = cal.next_trading_day(d)
    st = cal.session_times(d)
    return datetime.combine(d, st[1])


def message(ev: dict) -> str:
    names = ", ".join(s["symbol"] for s in ev["stocks"][:4])
    return f"{ev['title']} ({ev['label']}, {ev['status']})" + (f" - may concern {names}" if names else "")
