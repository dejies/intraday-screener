"""Catalyst relevance 0-100: how much a news event concerns a stock. NOT the chance that its price rises.

    business 30   how much of the company's business the event is about      event 15       how significant the event is
    company  20   named in the news / direct / indirect                     financial 15   size of the amount, certainty
    source   10   official, established paper, how many report it           freshness 10   1 at once, half after 12 hours
"""
from __future__ import annotations

import math

from ..processing.event_extraction import CERTAINTY, SIGNIFICANCE

BANDS = ((85, "Very High"), (70, "High"), (50, "Moderate"), (0, "Low"))
ESTABLISHED = ("reuters", "bloomberg", "economic times", "et ", "mint", "business standard", "bs ", "moneycontrol", "cnbc", "bbc", "ndtv profit", "financial express", "hindu businessline")


def label(score: int) -> str:
    return next(n for limit, n in BANDS if score >= limit)


def credibility(articles: list[dict]) -> float:
    best = max((1.0 if a["official"] else .8 if any(s in f"{a['source'].lower()} " for s in ESTABLISHED) else .55 for a in articles), default=.4)
    return min(1.0, best + .05 * (len({a["source"] for a in articles}) - 1))


def freshness(hours: float) -> float:
    return .5 ** (max(0.0, hours) / 12)


def score(m: dict, event: dict, articles: list[dict], hours: float, weights: dict) -> tuple[int, dict]:
    sure = CERTAINTY.get(event["status"], .6)
    size = event.get("value_cr")
    money = .4 if size is None else min(1.0, .3 + .7 * math.log10(1 + size) / 4)        # ₹10,000 crore = 1
    parts = {
        "business": m["strength"],
        "company": (1.0 if m["strength"] >= .8 else .6) if m["named"] and m["relationship"] != "customer" else .5 if m["named"] or m["direct"] else .25,
        "event": SIGNIFICANCE.get(event["type"], .3) * sure * (1.0 if not event["strong"] else 1.2),
        "financial": money * sure,
        "source": credibility(articles),
        "freshness": freshness(hours)}
    if m["relationship"] == "competitor":
        parts["company"] = 0.0
    total = sum(weights.values())
    pts = {k: round(min(1.0, v) * weights[k] / total * 100, 1) for k, v in parts.items()}
    return round(sum(pts.values())), pts
