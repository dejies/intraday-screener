"""Fundamental catalysts of each stock: NSE filings (announcements.py), news events (news_intelligence) and quarterly results.

Those modules read, label and de-duplicate; here one list per stock is made of what they found, each item is scored on what is known
(an unknown amount scores 0 for that part and says so) and gets a direction. A plan is not an order: it counts for half.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from ..news_intelligence.processing.entities import money
from .config import DiscoveryConfig
from .signals import clamp

TS = "%Y-%m-%d %H:%M:%S"
CERTAIN = {"confirmed": 1.0, "reported": .9, "proposed": .5, "expected": .4, "analyst": .2, "rumour": .15, "speculation": .1, "historical": 0.0, "denied": 0.0}
ORDER_WORDS = ("order", "contract", "bagged", "letter of award", "letter of intent", "loa", "work order")


def _t(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.strptime(x if len(x) > 16 else x + ":00", TS)


def order_crore(text: str) -> float | None:
    """The largest amount in the text, in Rs crore, when it is about an order."""
    low = text.lower()
    if not any(w in low for w in ORDER_WORDS):
        return None
    v = [m["crore"] for m in money(text) if m.get("crore")]
    return max(v, default=None)


def rate(kind: str, sign: int, strength: float, importance: float, certain: float, source: float, age_h: float, crore: float | None, revenue_cr: float | None,
         growth: float | None, market: float | None, cfg: DiscoveryConfig) -> tuple[int, dict]:
    """(score 0-100, {part: [points, of, note]})."""
    w, total = cfg.catalyst_weights, sum(cfg.catalyst_weights.values())
    size = crore / revenue_cr if crore and revenue_cr and revenue_cr > 0 else None
    fin = growth if growth is not None else clamp(size / .25) if size is not None else None
    vals = {"financial": (fin, "" if fin is not None else "not known"), "business": (importance * strength, ""), "novelty": (clamp(1 - max(0.0, age_h - 6) / 66), f"{age_h:.0f} h old"),
            "order_value": (clamp(size / .15) if size is not None else None, f"{size:.0%} of a year's revenue" if size is not None else "not known"), "source": (source, ""),
            "market": (market, "" if market is not None else "not known yet")}
    parts = {k: [round((v or 0) * w[k] / total * 100 * (certain if k in ("financial", "business", "order_value") else 1), 1), round(w[k] / total * 100, 1), note] for k, (v, note) in vals.items()}
    return round(sum(p[0] for p in parts.values())), parts


class CatalystBook:
    def __init__(self, cfg: DiscoveryConfig, announce=None, news_view=None, results=None):
        self.cfg, self.announce, self.news_view, self.results = cfg, announce, news_view, results

    def collect(self, now: datetime, rows: dict[str, dict]) -> dict[str, list[dict]]:
        """{symbol: [catalyst, ...]} newest first, of the last three days. Only what was published by `now`."""
        out: dict[str, list[dict]] = {}
        for c in [*self._filings(now), *self._news(now), *self._results(now)]:
            if c["published"] > now:
                continue
            r = rows.get(c["symbol"]) or {}
            chg = r.get("chg_pct")
            m = None if chg is None or not c["sign"] else clamp(.5 + chg * c["sign"] / 4)
            age = (now - c["published"]).total_seconds() / 3600
            c["score"], c["parts"] = rate(c["kind"], c["sign"], c.pop("strength"), c.pop("importance"), c["certain"], c.pop("credibility"), age, c.get("crore"), self._revenue(c["symbol"], now), c.pop("growth", None), m, self.cfg)
            c.update(age_h=round(age, 1), fresh=age <= self.cfg.fresh_hours, direction={1: "bullish", -1: "bearish", 0: "neutral"}[c["sign"]])
            out.setdefault(c["symbol"], []).append(c)
        for sym, l in out.items():                          # noqa: E741
            filed = {x["link"] for x in l if x["kind"] == "filing"}
            l[:] = sorted((x for x in l if not (x["kind"] == "news" and x.get("filing") in filed)), key=lambda x: x["published"], reverse=True)
        return out

    def _revenue(self, sym: str, now: datetime) -> float | None:
        """A year's revenue in crore from the last results (four quarters, or the latest one times what makes a year)."""
        if self.results is None:
            return None
        x = self.results.latest(sym, as_of=now)
        r = x and x["result"]
        return r["revenue"] * 12 / r["months"] / 1e7 if r and r.get("revenue") and r.get("months") else None

    def _filings(self, now: datetime):
        a = self.announce
        if a is None:
            return
        from ..announcements import display_subject, fold
        rules, since = a.rules.by_id(), (now - timedelta(days=4)).strftime("%Y-%m-%d")
        with a._data:
            groups = [(sym, [dict(a.items[i]) for i in ids if i in a.items]) for (sym, d), ids in a._cards.items() if d >= since]
        for sym, items in groups:
            for e in fold(items):
                if e["sentiment"] in ("ignore", "other") or _t(e["published"]) < now - timedelta(days=3):
                    continue
                labels = [rules[r].label for r in e.get("rules") or [] if r in rules and rules[r].sentiment != "ignore"]
                sign = {"bullish": 1, "bearish": -1}.get(e["sentiment"], 0)
                text = f"{display_subject(e['subject'])}: {e['text']}"
                yield {"kind": "filing", "symbol": sym, "category": labels[0] if labels else display_subject(e["subject"]), "headline": text, "sign": sign, "strength": min(1, abs(e.get("score") or 1) / 3),
                       "importance": 1.0, "certain": 1.0, "certainty": "company filing", "credibility": 1.0, "crore": order_crore(text), "published": _t(e["published"]),
                       "fetched": min((m.get("fetched_at") or m["published"] for m in items if m["link"] == e["link"]), default=e["published"]), "source": "NSE filing", "link": e["link"]}

    def _news(self, now: datetime):
        view = self.news_view() if self.news_view else None
        for e in (view or {}).get("events", []):
            when, art = _t(e["published"]), e["articles"][0]
            if when < now - timedelta(days=3):
                continue
            for s in e["stocks"]:
                if not (s["named"] or (s["direct"] and s["score"] >= 70)):
                    continue
                imp = s["impact"]
                sign = 1 if "Positive" in imp else -1 if "Negative" in imp else 0
                yield {"kind": "news", "symbol": s["symbol"], "category": e["label"], "headline": e["title"], "sign": sign, "strength": 1.0 if "Strongly" in imp else .65,
                       "importance": s["score"] / 100 * (1 if s["named"] else .6), "certain": CERTAIN.get(e["status"], .5), "certainty": e["status"] + ("" if s["named"] else ", company inferred"),
                       "credibility": {"official": 1.0, "reported": .7}.get(e["evidence"], .3), "crore": order_crore(e["title"] + " " + e["summary"]) if s["named"] else None, "published": when,
                       "fetched": art.get("fetched_at") or e["published"], "source": art["source"], "link": art["link"], "filing": ((e.get("facts") or {}).get("filing") or {}).get("link")}

    def _results(self, now: datetime):
        m = self.results
        if m is None:
            return
        with m._lock:
            recent = [s for s, l in m.by_symbol.items() if l and l[-1]["published"] >= now - timedelta(days=3)]      # noqa: E741
        for sym in recent:
            x = m.latest(sym, as_of=now)
            f = x and x["result"]["filing"]
            if not f or f["published"] < now - timedelta(days=3) or f["revision"]:
                continue                                    # a correction: the results themselves were news earlier
            board = f.get("board_date")
            if board and (f["published"].date() - board).days > 3:
                continue                                    # approved (and announced) long before this file reached NSE
            from ..financial_results.xbrl import quarter_name
            v = x["verdict"]
            if (f["published"].date() - x["result"]["end"]).days > 120:
                continue                                    # filed very late: the figures are old news
            yield {"kind": "results", "symbol": sym, "category": "Quarterly results", "headline": f"{quarter_name(x['result']['end'], x['result']['months'])} results: " + ("; ".join(v["why"]) or "nothing to compare with yet"),
                   "sign": {"bullish": 1, "bearish": -1}.get(v["direction"], 0), "strength": .6 + .4 * v["strength"], "importance": 1.0, "certain": 1.0, "certainty": "company filing", "credibility": 1.0,
                   "growth": v["strength"] if v["direction"] != "neutral" else None, "published": f["published"], "fetched": f["fetched"].strftime(TS), "source": "NSE results filing", "link": f["link"]}


def signal(items: list[dict] | None, g: int) -> dict:
    """The catalyst signal for one side: the best agreeing item; 0 when the strongest one says the opposite; None when there is no news."""
    known = [c for c in items or [] if c["sign"]]
    if not known:
        return {"value": None, "why": ["no company news found"], "agrees": False, "fresh": False}
    best = max(known, key=lambda c: c["score"])
    mine = [c for c in known if c["sign"] == g]
    if not mine or best["sign"] != g:
        return {"value": 0.0, "why": [f"news points the other way: {best['category']}"], "agrees": False, "fresh": False}
    return {"value": best["score"] / 100, "why": [f"{best['category']} ({best['source']}, {best['age_h']:.0f} h ago)"], "agrees": True, "fresh": best["fresh"]}
