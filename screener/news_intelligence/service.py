"""NewsIntelligenceService: collect -> understand -> group -> map -> confirm -> alert.

Three jobs, each on its own thread and independent of the others:
* the collector (screener/news.py): every NEWS_POLL_MINUTES;
* the analysis (this worker): stories as they arrive, in batches; one bad story never stops the rest;
* the market check: every NEWS_CONFIRM_SECONDS, from the screener's rows.
Nothing here touches the market feed, the scanner or the page's thread.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timedelta

from . import alerts, market_confirmation
from .config import NewsIntelligenceConfig
from .processing.classifier import classify
from .processing.entities import extract
from .processing.event_extraction import CERTAINTY, LABELS, extract_event
from .processing.grouping import Grouper
from .stock_mapping import relevance
from .stock_mapping.company_relationships import RELATIONSHIPS, CompanyRelationships
from .stock_mapping.mapping import explain, map_stocks

log = logging.getLogger(__name__)

BATCH = 60
QUEUE_MAX = 3000             # links waiting; a fuller queue drops the oldest (they are read again at the next start)
VIEW_MAX = 300
FMT = "%Y-%m-%d %H:%M:%S"


def when(a: dict) -> datetime:
    return datetime.strptime(a["published"], FMT)


class NewsIntelligenceService:
    def __init__(self, cfg: NewsIntelligenceConfig, news, repo, db: CompanyRelationships, rows_fn, now_fn, filings_fn=None):
        self.cfg, self.news, self.repo, self.db = cfg, news, repo, db
        self.rows_fn, self.now, self.filings_fn = rows_fn, now_fn, filings_fn
        self._lock = threading.RLock()                      # events, alerts, rev
        self._wake = threading.Event()
        self._refresh = self._wake                          # (the lifecycle controller sets it to end a wait)
        self._queue: deque[str] = deque(maxlen=QUEUE_MAX)
        self.events: dict[int, dict] = {}
        self.alerts: dict[int, dict] = {}
        self.by_link: dict[str, int] = {}
        self.done: dict[str, str | None] = {}               # link -> the content hash analysed
        self.group = Grouper(cfg.group_hours)
        self.rev = int(datetime.now().timestamp() * 1000)
        self.stats = {"analysed": 0, "events": 0, "alerts": 0, "errors": 0, "last_error": None, "last_analysis": None}
        self._threads: list[threading.Thread] = []

    # ---------------------------------------------------------------- lifecycle (called by the controller)
    def initialize(self, stop: threading.Event) -> None:
        with self.news._data:
            articles = {k: dict(v) for k, v in self.news.items.items()}
        since = self.now() - timedelta(days=max(self.cfg.keep_days, 1))
        self.repo.prune(since)
        with self._lock:
            events = self.repo.load_events(since, articles)
            self.repo.drop_alerts_except([e["id"] for e in events])      # an alert that can't be shown must not be counted
            self.alerts = self.repo.alerts()
            for ev in events:
                self._remember(ev)
                for a in ev["articles"]:
                    self.done[a["link"]] = a.get("hash")
        self.news.on_new = self.on_new
        # stories saved while this was off (or before it existed): analysed for the tabs, but too old to alert
        self._queue.extend(k for k, _ in sorted(((k, a["published"]) for k, a in articles.items() if k not in self.done), key=lambda x: x[1]))

    def run(self, stop: threading.Event) -> None:
        self._threads = [threading.Thread(target=self.news.run, args=(stop,), daemon=True, name="news-collector"),
                         threading.Thread(target=self._confirm_loop, args=(stop,), daemon=True, name="news-confirm")]
        for t in self._threads:
            t.start()
        while not stop.is_set():
            self._wake.clear()
            while self._queue and not stop.is_set():
                self.analyse()
            self._wake.wait(30)
        for t in self._threads:
            t.join(3)                                       # a download in progress ends on its own time limit

    def close(self) -> None:
        if self.news.on_new == self.on_new:
            self.news.on_new = None

    def _confirm_loop(self, stop: threading.Event) -> None:
        while not stop.wait(self.cfg.confirm_seconds):
            try:
                if self.db.reload():
                    log.info("News: company relationships loaded again (%d themes)", len(self.db.themes))
                self._prune(self.now())
                self.confirm()
            except Exception as exc:
                self._error("market check", exc)

    def _error(self, what: str, exc: Exception) -> None:
        log.warning("News intelligence: %s failed: %s", what, exc, exc_info=True)
        with self._lock:
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{what}: {type(exc).__name__}: {exc}"

    # ---------------------------------------------------------------- from other threads
    def on_new(self, change: dict) -> None:
        for a in sorted(change["new"], key=lambda x: x["published"]) + change["updated"]:
            self._queue.append(a["link"])
        self._wake.set()

    def apply_config(self, cfg: NewsIntelligenceConfig) -> None:
        self.cfg = cfg
        self.group.hours = cfg.group_hours
        self.confirm()

    # ---------------------------------------------------------------- analysis
    def analyse(self) -> int:
        """One batch of waiting stories."""
        n = 0
        while self._queue and n < BATCH:
            link = self._queue.popleft()
            with self.news._data:
                a = self.news.items.get(link)
                a = dict(a) if a else None
            if a is None or self.done.get(link, "") == (a.get("hash") or None) and link in self.done:
                continue
            try:
                self._article(a)
            except Exception as exc:
                self._error(f"“{a['title'][:60]}”", exc)
            self.done[link] = a.get("hash")
            n += 1
        now = self.now()
        with self._lock:
            self.stats["analysed"] += n
            self.stats["last_analysis"] = now.strftime(FMT)
        if n:
            self._prune(now)
        return n

    def read(self, a: dict) -> dict | None:
        """What one story says: classification, entities, event. None = not an event (a round-up, a live page, tips)."""
        cls = classify(a["title"], a["summary"], self.db.themes, a["group"])
        if cls["noise"]:
            return None
        ents = extract(a["title"], a["summary"], self.db.index)
        price = any(self.db.by_id[t].price for t in cls["themes"] if t in self.db.by_id)
        ev = extract_event(a["title"], a["summary"], ents, a["official"], price)
        named = [c["symbol"] for c in ents["companies"] if c["in_title"]]
        if ev["type"] == "other" and not cls["themes"] and not named:
            return None
        if not cls["india"] and not cls["themes"] and not named and not (cls["categories"] and ev["type"] != "other"):
            return None
        return {"cls": cls, "ents": ents, "ev": ev,
                "key": {"companies": named, "themes": [t for t, v in cls["themes"].items() if v == 1], "type": ev["type"],
                        "numbers": [v["text"] for v in ents["values"]] + [q.split()[0] for q in ents["quantities"]]}}

    def _article(self, a: dict) -> None:
        eid = self.by_link.get(a["link"]) or self.by_link.get(a.get("dup_of") or "")
        got = self.read(a)
        if got is None and eid is None:
            return
        with self._lock:
            if eid is None:
                eid = self.group.find(a["title"], when(a), got["key"])
            old = self.events.get(eid) if eid else None
            articles = [x for x in (old["articles"] if old else []) if x["link"] != a["link"]] + [a]
        self._build(old, articles, a, got)

    def _build(self, old: dict | None, articles: list[dict], a: dict, got: dict | None) -> None:
        # the story that is surest about what happened leads; official ones first, then the earliest
        reads = [(x, got if x is a else self.read(x)) for x in articles]
        reads = [(x, r) for x, r in reads if r is not None]
        if not reads:
            return
        reads.sort(key=lambda p: (not p[0]["official"], -CERTAINTY.get(p[1]["ev"]["status"], 0) if p[1]["ev"]["type"] != "other" else 1, p[0]["published"]))
        lead, r = reads[0]
        cls, ents, e = r["cls"], r["ents"], r["ev"]
        scope, stocks = map_stocks(e, cls, ents, self.db)
        published = min(when(x) for x in articles)
        filing = self._filing(stocks, e, published)
        sources = {x["source"] for x in articles}
        evidence = "official" if lead["official"] or filing else "unverified" if e["status"] in ("rumour", "speculation") else "reported"
        now = self.now()
        for m in stocks:
            m["why"] = explain(m, e)
            m["score"], m["parts"] = relevance.score(m, e, articles, (now - published).total_seconds() / 3600, self.cfg.relevance_weights)
            m["market"] = {}
        stocks = sorted((m for m in stocks if m["score"] >= self.cfg.show_min_relevance), key=lambda m: -m["score"])[: self.cfg.max_stocks]
        conf = min(95, 40 + 20 * (e["type"] != "other") + 10 * (e["status"] in ("confirmed", "proposed")) + 15 * (evidence == "official") + 5 * min(3, len(sources) - 1) + 5 * bool(stocks))
        ev = {"id": old["id"] if old else None, "title": lead["title"], "summary": lead["summary"], "categories": cls["categories"], "type": e["type"], "label": e["label"],
              "published": published, "status": e["status"], "evidence": evidence, "impact": e["impact"], "scope": scope, "region": "India" if cls["india"] else "Global",
              "priority": alerts.priority(e, scope, evidence, False, sum(m["direct"] for m in stocks), len(stocks), cls["themes"], self.cfg), "confidence": conf, "themes": list(cls["themes"]),
              "in_title": e["in_title"], "facts": {"companies": [{"symbol": c["symbol"], "name": c["name"]} for c in ents["companies"]], **{k: ents[k] for k in ("bodies", "countries", "places", "values", "quantities", "dates")},
                        "value_cr": e["value_cr"], "strong": e["strong"], "sign": e["sign"], "filing": filing},
              "expires": alerts.expires_at(published), "articles": articles, "stocks": stocks, "updated": now}
        self._market(ev, self.rows_fn(), now)
        self.repo.save_event(ev, now)
        with self._lock:
            news_event = old is None
            self._remember(ev, a, r["key"] if got is None else got["key"])
            alerted = self.alerts.get(ev["id"])
            grew = old is not None and (CERTAINTY.get(ev["status"], 0) > CERTAINTY.get(old["status"], 0) and ev["status"] == "confirmed" and old["status"] != "reported"
                                        or alerts.PRIORITIES.index(ev["priority"]) < alerts.PRIORITIES.index(old["priority"]))
            if alerts.wants_alert({**ev, "label": ev["label"]}, now, self.cfg) and (alerted is None or grew):
                self.repo.save_alert(ev, alerts.message(ev), now)
                self.alerts = self.repo.alerts()
                self.stats["alerts"] += 1
            self.stats["events"] += news_event
            self.rev += 1

    def _filing(self, stocks: list[dict], e: dict, published: datetime) -> dict | None:
        """An exchange filing of the named company about the same time and kind: the primary source."""
        if self.filings_fn is None or e["type"] not in ("order_received", "tender_awarded", "acquisition", "results", "capacity", "partnership", "approval", "management", "promoter"):
            return None
        words = {"order_received": "order contract award", "tender_awarded": "order contract award", "acquisition": "acquisition amalgamation merger", "results": "result financial",
                 "capacity": "capacity expansion commenc plant", "partnership": "agreement joint venture mou", "approval": "approval usfda grant", "management": "director personnel resign appoint",
                 "promoter": "buyback dividend bonus fund raising"}[e["type"]].split()
        for m in stocks:
            if not m["named"]:
                continue
            for f in self.filings_fn(m["symbol"]):
                text = f"{f['subject']} {f['text']}".lower()
                if abs(datetime.strptime(f["published"], FMT) - published) <= timedelta(hours=36) and any(w in text for w in words):
                    return {"symbol": m["symbol"], "subject": f["subject"], "link": f["link"], "published": f["published"]}
        return None

    def _remember(self, ev: dict, a: dict | None = None, key: dict | None = None) -> None:
        self.events[ev["id"]] = ev
        ev.setdefault("label", LABELS.get(ev["type"], "News"))
        for x in ev["articles"]:
            self.by_link[x["link"]] = ev["id"]
        if a is None:                                       # loaded from the database: teach the grouping every headline
            f = ev["facts"]
            key = {"companies": [c["symbol"] for c in f.get("companies", []) if any(c["name"] in x["title"] for x in ev["articles"])], "themes": ev["themes"], "type": ev["type"],
                   "numbers": [v["text"] for v in f.get("values", [])] + [q.split()[0] for q in f.get("quantities", [])]}
            for x in ev["articles"]:
                self.group.add(ev["id"], x["title"], when(x), key)
        else:
            self.group.add(ev["id"], a["title"], when(a), key)

    def _prune(self, now: datetime) -> None:
        cut = now - timedelta(days=self.cfg.keep_days)
        with self._lock:
            gone = [k for k, e in self.events.items() if e["published"] < cut]
            for k in gone:
                for x in self.events.pop(k)["articles"]:
                    self.by_link.pop(x["link"], None)
                    self.done.pop(x["link"], None)
            if gone:
                self.group.drop(gone)
        if gone:
            self.repo.prune(cut)
            with self._lock:
                self.alerts = self.repo.alerts()
                self.rev += 1

    # ---------------------------------------------------------------- market check
    def _market(self, ev: dict, rows: dict, now: datetime) -> bool:
        changed = False
        for s in ev["stocks"]:
            m = market_confirmation.confirm(rows.get(s["symbol"]), s["sign"], ev["published"], now, self.cfg)
            changed |= m != s.get("market")
            s["market"] = m
        ev["peers"] = market_confirmation.compare(ev["stocks"])
        return changed

    def confirm(self) -> None:
        now, rows = self.now(), self.rows_fn()
        changed, top = [], {}
        with self._lock:
            for ev in self.events.values():
                if ev["expires"] < now:
                    continue
                e = {"type": ev["type"], "status": ev["status"], "strong": ev["facts"].get("strong"), "value_cr": ev["facts"].get("value_cr")}
                hit = self._market(ev, rows, now)
                for s in ev["stocks"]:
                    score, s["parts"] = relevance.score(s, e, ev["articles"], (now - ev["published"]).total_seconds() / 3600, self.cfg.relevance_weights)
                    hit |= score != s["score"]
                    s["score"] = score
                if hit:
                    changed.append(ev)
                    if ev["stocks"] and ev["id"] in self.alerts:
                        top[ev["id"]] = ev["stocks"][0]["market"]["state"]
            if changed:
                self.rev += 1
                self.repo.save_market(changed, top)

    # ---------------------------------------------------------------- for the page
    def state_of(self, ev: dict, now: datetime) -> str:
        if ev["expires"] < now:
            return "expired"
        if not ev["stocks"]:
            return "detected"
        states = {s["market"].get("state") for s in ev["stocks"]}
        return "positive" if "positive" in states else "negative" if "negative" in states else "pending"

    def public(self, ev: dict, now: datetime) -> dict:
        al = self.alerts.get(ev["id"])
        return {**{k: ev[k] for k in ("id", "title", "summary", "categories", "type", "label", "status", "evidence", "impact", "scope", "region", "priority", "confidence", "facts")},
                "peers": ev.get("peers", ""), "published": ev["published"].strftime(FMT), "expires": ev["expires"].strftime(FMT), "updated": ev["updated"].strftime(FMT),
                "state": self.state_of(ev, now), "themes": [self.db.by_id[t].name for t in ev["themes"] if t in self.db.by_id],
                "alert": None if al is None else {"unread": not al["read"], "at": al["updated"].strftime(FMT)},
                "articles": [{k: x.get(k) for k in ("link", "title", "source", "published", "official", "dated", "updated_at", "fetched_at")} for x in sorted(ev["articles"], key=lambda x: x["published"])],
                "stocks": [{**{k: s[k] for k in ("symbol", "direct", "named", "score", "parts", "why", "impact", "market")}, "company": self.db.company(s["symbol"]),
                            "relationship": RELATIONSHIPS[s["relationship"]], "level": relevance.label(s["score"])} for s in ev["stocks"]]}

    def snapshot(self) -> dict:
        now = self.now()
        with self._lock:
            evs = sorted(self.events.values(), key=lambda e: e["published"], reverse=True)
            keep = evs[:VIEW_MAX] + [e for e in evs[VIEW_MAX:] if e["id"] in self.alerts and not self.alerts[e["id"]]["read"]]
            return {"rev": self.rev, "events": [self.public(e, now) for e in keep]}

    def status(self) -> dict:
        with self._lock:
            return {**self.stats, "tracked": len(self.events), "waiting": len(self._queue), "themes": len(self.db.themes), "companies": len(self.db.companies),
                    "file_errors": list(self.db.errors)}

    def mark(self, event_ids: list[int] | None) -> int:
        with self._lock:
            n = self.repo.mark_read(event_ids, self.now())
            self.alerts = self.repo.alerts()
            self.rev += 1
        return n

    def clear_old(self) -> int:
        with self._lock:
            n = self.repo.clear_old(self.now())
            self.alerts = self.repo.alerts()
            self.rev += 1
        return n
