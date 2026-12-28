"""ResultsManager: collects quarterly results and answers questions about them.

Every RESULTS_POLL_MINUTES it reads NSE's public feed of integrated filings (the 20 newest) and then the XBRL file of each new one, one
request a second at most, on its own thread. Older quarters come from a list you export on NSE's results page and import here: only
its links to nsearchives.nseindia.com are used. Nothing is scraped and no session or bot check is worked around.
"""
from __future__ import annotations

import logging
import re
import threading
import time as _time
from datetime import date, datetime

from .. import clock
from ..announcements import FeedError, fetch_feed, parse_feed
from . import metrics
from .repository import ResultsRepository
from .xbrl import EBITDA_NOTE, FilingError, derive_first_quarter, parse, quarter_name

log = logging.getLogger(__name__)
LINK = re.compile(r"https?://(?:nsearchives|archives)\.nseindia\.com/corporate/xbrl/[A-Za-z0-9_\-]+\.xml", re.I)
WHEN = re.compile(r"\b(\d{1,2}-[A-Za-z]{3}-\d{4} \d{1,2}:\d{2}(?::\d{2})?)")
NAME_DAY = re.compile(r"_(\d{2})(\d{2})(\d{4})\d{6}(?:_WEB)?\.xml$", re.I)
TRIES, IMPORT_MAX = 4, 20_000
FEED_SIZE = 20
NOT_LISTED = "not in the stock list (watchlist.csv)"


def published_in(text: str) -> datetime | None:
    """The latest time written in an exported row (its broadcast time)."""
    found = []
    for t in WHEN.findall(text):
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
            try:
                found.append(datetime.strptime(t, fmt))
                break
            except ValueError:
                pass
    return max(found, default=None)


class ResultsManager:
    def __init__(self, cfg, store, listing=None, http=None, now_fn=clock.now_ist, sleep=None):
        self.cfg, self.repo, self.listing, self.http, self.now = cfg, ResultsRepository(store), listing, http, now_fn
        self._wait = sleep
        self._lock = threading.RLock()                      # guards by_symbol, version and the status
        self._net = threading.Lock()                        # one download run at a time
        self._wake = threading.Event()
        self.by_symbol: dict[str, list[dict]] = {}
        self.version = 0
        self.last: dict | None = None
        self.gap = False
        for f in self.repo.load():
            self._add(f)

    def _listed(self) -> dict:
        """The listed stocks; `listing` may be My watchlist, whose own listing is replaced when the stock list is updated."""
        return getattr(getattr(self.listing, "listing", self.listing), "rows", None) or {}

    # ---------------------------------------------------------------- collecting
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "RESULTS_ENABLED", True))

    def start(self, stop: threading.Event) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(stop,), daemon=True, name="financial-results")
        t.start()
        return t

    def run(self, stop: threading.Event) -> None:
        due = 0.0
        while not stop.is_set():
            self._wake.clear()
            try:
                if self.enabled:
                    if _time.monotonic() >= due:
                        self.check()
                        due = _time.monotonic() + 60 * max(2, float(getattr(self.cfg, "RESULTS_POLL_MINUTES", 5)))
                    self.read_waiting(stop)
            except Exception:
                log.exception("Financial results: the check failed")
            self._wake.wait(30)

    def check(self) -> dict:
        """Read the feed and queue the filings not seen before."""
        now = self.now()
        try:
            items = parse_feed(fetch_feed(self.cfg.RESULTS_FEED_URL, self.http), now)
            q = []
            for i in items:
                if LINK.fullmatch(i["link"]):
                    kind = (i["text"].split("|") + ["", ""])[1:3]
                    q.append({"link": i["link"], "published": datetime.strptime(i["published"], "%Y-%m-%d %H:%M:%S"), "revision": "revis" in kind[0].lower(), "note": kind[1]})
            new = self.repo.queue(q, now)
            with self._lock:                                # every item new: older ones may have dropped out of the feed unseen
                self.gap = bool(self.last and self.last.get("ok") and len(q) >= FEED_SIZE and new >= len(q))
                self.last = {"ok": True, "at": now, "new": new}
        except FeedError as exc:
            with self._lock:
                self.last = {"ok": False, "at": now, "error": str(exc), "new": 0}
        return self.last

    def read_waiting(self, stop: threading.Event | None = None, limit: int = 100_000) -> int:
        n = 0
        with self._net:
            while n < limit and self.enabled and not (stop is not None and stop.is_set()):
                todo = self.repo.waiting()
                if not todo:
                    break
                self._read(todo[0])
                n += 1
                if self._wait is not None:
                    self._wait(1.0)
                elif stop is not None:
                    stop.wait(1.0)
                else:
                    _time.sleep(1.0)
        return n

    def _read(self, item: dict) -> None:
        try:
            f = parse(fetch_feed(item["link"], self.http))
        except FeedError as exc:                            # network, 404: a few more tries
            self.repo.failed(item["link"], str(exc), item["tries"] + 1 >= TRIES or "404" in str(exc))
            return
        except FilingError as exc:
            self.repo.failed(item["link"], str(exc), True)
            return
        rows = self._listed()
        if rows and f["symbol"] not in rows:
            self.repo.failed(item["link"], f"{f['symbol']}: {NOT_LISTED}", True)
            return
        now, when = self.now(), item["published"]
        known = when is not None
        if when is None:                                    # only the day is known (file name): treated as published at its end
            m = NAME_DAY.search(item["link"])
            try:
                when = datetime(int(m[3]), int(m[2]), int(m[1]), 23, 59) if m else now
            except ValueError:
                when = now
        f.update(link=item["link"], published=when, time_known=known, fetched=now, revision=item["revision"], note=item["note"] or "")
        self.repo.save(f)
        with self._lock:
            self._add(f)

    def _add(self, f: dict) -> None:
        l = self.by_symbol.setdefault(f["symbol"], [])      # noqa: E741
        if all(x["link"] != f["link"] for x in l):
            l.append(f)
            l.sort(key=lambda x: x["published"])
            self.version += 1

    def refresh(self) -> None:
        """Check the feed now, on the worker."""
        threading.Thread(target=self._refresh, daemon=True, name="results-refresh").start()

    def _refresh(self) -> None:
        self.check()
        self._wake.set()

    def import_text(self, text: str) -> dict:
        """Links to XBRL filings anywhere in a CSV (or any text) exported from NSE."""
        items: dict[str, dict] = {}
        for line in text.splitlines():
            for link in LINK.findall(line):
                items.setdefault(link, {"link": link, "published": published_in(line), "revision": bool(re.search(r"revis", line, re.I)), "note": ""})
        if not items:
            raise ValueError("no links to NSE's XBRL filings found in it. Export the list on NSE's results page with its XBRL column")
        if len(items) > IMPORT_MAX:
            raise ValueError(f"{len(items):,} filings at once is too many (at most {IMPORT_MAX:,})")
        new = self.repo.queue(list(items.values()), self.now())
        self._wake.set()
        return {"found": len(items), "new": new}

    # ---------------------------------------------------------------- answers
    def series(self, symbol: str, nature: str, as_of: datetime | None = None) -> dict[date, dict]:
        """{period end: result} using the newest version of each filing published by `as_of`; Q1 is worked out from Q2 where its own filing isn't here."""
        out: dict[date, dict] = {}
        with self._lock:
            fs = [f for f in self.by_symbol.get(symbol, []) if f["nature"] == nature and (as_of is None or f["published"] <= as_of)]
        for f in fs:                                        # oldest first: a later version replaces an earlier one
            q = f["quarter"]
            out[f["end"]] = {**q, "derived": False, "filing": f, "versions": out.get(f["end"], {}).get("versions", 0) + 1}
        for f in fs:
            d = derive_first_quarter(f)
            if d and d["end"] not in out:
                out[d["end"]] = {**d, "derived": True, "filing": f, "versions": 0}
        return out

    def latest(self, symbol: str, nature: str | None = None, as_of: datetime | None = None) -> dict | None:
        """The newest reporting period (not the newest publication); consolidated unless asked otherwise or there is none."""
        best = None
        for n in ([nature] if nature else ["consolidated", "standalone"]):
            s = {e: r for e, r in self.series(symbol, n, as_of).items() if not r["derived"]}
            if s and (best is None or max(s) > best[1]):
                best = (n, max(s))
        if best is None:
            return None
        s = self.series(symbol, best[0], as_of)
        r = s[best[1]]
        c = metrics.compare(s, best[1])
        return {"symbol": symbol, "nature": best[0], "result": r, "compare": c, "verdict": metrics.verdict(r, c, float(getattr(self.cfg, "RESULTS_STRONG_GROWTH", 20)))}

    def _row(self, x: dict) -> dict:
        f, r, c = x["result"]["filing"], x["result"], x["compare"]
        m = self._listed().get(x["symbol"], {})
        return {"symbol": x["symbol"], "company": m.get("company") or f["company"], "sector": m.get("sector"), "period": quarter_name(r["end"], r["months"]), "end": r["end"].isoformat(),
                "months": r["months"], "published": f["published"].strftime("%Y-%m-%d %H:%M"), "time_known": f["time_known"], "fetched": f["fetched"].strftime("%Y-%m-%d %H:%M"), "nature": x["nature"],
                "audited": f["audited"], "revision": f["revision"], "note": f["note"], "rounding": f["rounding"], "bank": f["bank"], **{k: r.get(k) for k in ("revenue", "ebitda", "pat", "eps")},
                "margin": c["margin"], "revenue_yoy": c["revenue_yoy"], "revenue_qoq": c["revenue_qoq"], "pat_yoy": c["pat_yoy"], "pat_qoq": c["pat_qoq"], "verdict": x["verdict"], "link": f["link"]}

    def table(self) -> list[dict]:
        with self._lock:
            syms = list(self.by_symbol)
        out = [self._row(x) for x in (self.latest(s) for s in syms) if x]
        # both kinds, so the page can switch without asking again
        for r in out:
            both = {f["nature"] for f in self.by_symbol[r["symbol"]]}
            r["natures"] = sorted(both)
        return sorted(out, key=lambda r: r["published"], reverse=True)

    def rows_of(self, nature: str) -> list[dict]:
        with self._lock:
            syms = list(self.by_symbol)
        out = [self._row(x) for x in (self.latest(s, nature) for s in syms) if x]
        return sorted(out, key=lambda r: r["published"], reverse=True)

    def detail(self, symbol: str, nature: str | None = None, periods: int = 9) -> dict | None:
        x = self.latest(symbol, nature)
        if x is None:
            return None
        s = self.series(symbol, x["nature"])
        same = sorted(e for e in s if s[e]["months"] == x["result"]["months"])[-periods:]
        hist = []
        for e in same:
            r, c = s[e], metrics.compare(s, e)
            hist.append({"period": quarter_name(e, r["months"]), "end": e.isoformat(), "derived": r["derived"], "versions": r["versions"], "margin": c["margin"],
                         **{k: r.get(k) for k in ("revenue", "other_income", "total_income", "expenses", "depreciation", "finance_costs", "ebitda", "exceptional", "pbt", "tax", "pat", "eps")},
                         **{k: c[k] for k in ("revenue_yoy", "revenue_qoq", "pat_yoy", "pat_qoq")}, "published": r["filing"]["published"].strftime("%Y-%m-%d %H:%M"), "link": r["filing"]["link"]})
        with self._lock:
            docs = [{"period": quarter_name(f["end"], f["months"]), "nature": f["nature"], "published": f["published"].strftime("%Y-%m-%d %H:%M"), "revision": f["revision"], "note": f["note"], "link": f["link"]}
                    for f in reversed(self.by_symbol[symbol])]
            natures = sorted({f["nature"] for f in self.by_symbol[symbol]})
        c = x["compare"]
        return {**self._row(x), "natures": natures, "history": hist, "documents": docs, "ebitda_note": EBITDA_NOTE,
                "previous": quarter_name(c["previous"], x["result"]["months"]) if c["previous"] else None, "year_ago": quarter_name(c["year_ago"], x["result"]["months"]) if c["year_ago"] else None}

    def status(self) -> dict:
        with self._lock:
            l, n = self.last, len(self.by_symbol)           # noqa: E741
            q = self.repo.counts()
            return {"enabled": self.enabled, "companies": n, "filings": sum(map(len, self.by_symbol.values())), "waiting": q.get("waiting", 0), "failed": q.get("failed", 0), "unlisted": q.get("unlisted", 0), "version": self.version,
                    "last_check": l["at"].strftime("%Y-%m-%d %H:%M") if l else None, "ok": l["ok"] if l else None, "error": (l or {}).get("error"), "gap": self.gap}
