"""The news collector: public RSS / Atom feeds, for the News window (screener/news_intelligence/) and My watchlist.

Only what each publisher puts in its own feed is used: the headline, the time, a short summary and the
link. Full articles open on the publisher's site. Each fetch has a time limit and runs in its own thread,
so a slow or broken feed can never hold up the screener. The same headline from two feeds is shown once
(`dup_of`; every link is kept), stories are tagged by topic and region with keyword rules, kept in SQLite for
NEWS_KEEP_DAYS and shown grouped: World, India, and India markets in its own section.

Schedule: every NEWS_POLL_MINUTES (5), feeds with their own `interval_min` less often; or, with 0, at
NEWS_FETCH_TIMES (IST). Also at startup and with "Refresh now". Only what changed is downloaded where the site
supports it (ETag / Last-Modified). A failing feed waits twice as long after each failure (at most 2 hours, or what
the site asks for) and never delays the others; feeds of one site are read one after the other.
Feeds are in config.NEWS_FEEDS plus your own in news_sources.json; NEWS_SOURCES (Settings) switches them on or off.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import threading
import time as _time
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import clock

log = logging.getLogger("screener.news")

USER_AGENT = "intraday-screener-news/1.0 (personal RSS reader)"   # nothing about you in it
MAX_BYTES = 3_000_000           # a feed larger than this is refused
SUMMARY_MAX = 300
TICK_SECONDS = 30
STALE_AT_START_HOURS = 2
MAX_WAIT_MIN = 120              # a feed that keeps failing is still tried this often
SAME_SITE_GAP = 1.0             # seconds between two requests to one site
GROUPS = ("World", "India", "India markets")
ATOM = "{http://www.w3.org/2005/Atom}"

THEMES = [
    ("Trade & tariffs", r"tariff|trade deal|trade war|exporter|export|import duty|customs duty"),
    ("Inflation & rates", r"inflation|\bcpi\b|\bpce\b|\bwpi\b|interest rate|raises rates|rate cut|rates? hike|\brepo\b|"
                          r"\bfed\b|\brbi\b|\becb\b|central bank|monetary policy|costs rise|price of"),
    ("Growth & GDP", r"\bgdp\b|growth|recession|\bimf\b|world bank|\bpmi\b|slowdown"),
    ("Energy & commodities", r"\boil\b|crude|brent|copper|\bgold\b|silver|energy|opec|commodit|foodgrain|kharif|rabi|mines?\b"),
    ("Currency & bonds", r"rupee|dollar index|\bforex\b|\bbonds?\b|yields?\b|forward premium|treasur"),
    ("Geopolitics", r"russia|ukraine|nato|sanction|houthi|israel|iran|middle east|summit"),
    ("Companies & markets", r"shares|stocks?\b|bankrupt|\bipo\b|earnings|results|share price|nifty|sensex|exchange|listing"),
]
REGIONS = [
    ("India", r"\bindia|indian|modi|\brbi\b|rupee|nifty|sensex|\bnse\b|\bbse\b|sebi|kharif|rabi"),
    ("US", r"\bus\b|u\.s\.|\busa\b|trump|\bfed\b|american|washington|wall street|nasdaq|nyse|warsh"),
    ("Europe", r"\buk\b|\beu\b|europe|euro\b|\becb\b|nato|britain|germany|france|london"),
    ("China", r"china|chinese|beijing"),
    ("Asia", r"japan|korea|singapore|asia|vietnam|indonesia|qatar|uae|saudi|gulf"),
    ("Latin America", r"latin america|brazil|mexico|argentina|chile"),
]
_THEME_RE = [(n, re.compile(p, re.I)) for n, p in THEMES]
_REGION_RE = [(n, re.compile(p, re.I)) for n, p in REGIONS]


class FeedError(RuntimeError):
    retry_after: float | None = None      # minutes, when the site said how long to wait


class NotModified(Exception):
    """The site answered 304: nothing new since the last visit."""


def utc_text(ist: datetime) -> str:
    """Naive IST -> '2026-12-24T07:15:00Z'."""
    return (ist - timedelta(hours=5, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


def content_hash(title: str, summary: str) -> str:
    return hashlib.sha1(f"{title}\n{summary}".encode()).hexdigest()[:16]


def user_feeds(path) -> tuple[list[dict], str | None]:
    """(your own feeds from news_sources.json, what is wrong with the file or None)."""
    path = Path(path) if path else None
    if path is None or not path.exists():
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        out, bad = [], []
        for f in data.get("feeds", []):
            if (isinstance(f, dict) and str(f.get("name") or "").strip() and re.match(r"https?://", str(f.get("url") or ""))
                    and f.get("group", "India") in GROUPS):
                out.append({"group": "India", **f, "name": str(f["name"]).strip()})
            else:
                bad.append(str(f.get("name") if isinstance(f, dict) else f)[:40])
        return out, (f"skipped {', '.join(bad)}: each feed needs a name, an http(s) url and group {' / '.join(GROUPS)}" if bad else None)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        return [], f"{path.name} can't be read: {exc}"


# --------------------------------------------------------------------------- parsing
def clean(text: str | None) -> str:
    """Plain text: no HTML tags or entities, single spaces."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _when(raw: str | None) -> datetime | None:
    """RFC 822 (RSS) or ISO 8601 (Atom) -> naive IST."""
    if not raw:
        return None
    raw = raw.strip()
    try:
        d = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(clock.IST).replace(tzinfo=None)


def tags(text: str, table) -> list[str]:
    return [name for name, rx in table if rx.search(text)]


def title_key(title: str) -> str:
    return re.sub(r"\W+", " ", title.lower()).strip()[:90]


def _entries(root):
    """(title, link, summary, published, publisher) for RSS 2.0 items and Atom entries."""
    for it in root.iter("item"):
        yield (it.findtext("title"), it.findtext("link"), it.findtext("description"),
               it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date"), it.findtext("source"))
    for it in root.iter(ATOM + "entry"):
        link = None
        for ln in it.findall(ATOM + "link"):
            if ln.get("rel", "alternate") == "alternate" and ln.get("href"):
                link = ln.get("href")
                break
        yield (it.findtext(ATOM + "title"), link, it.findtext(ATOM + "summary") or it.findtext(ATOM + "content"),
               it.findtext(ATOM + "published") or it.findtext(ATOM + "updated"), None)


def parse_feed(raw: bytes, feed: dict, now: datetime | None = None) -> list[dict]:
    """Stories from one feed's XML. Untrusted input: size-limited, no DTD entities, text only."""
    now = now or clock.now_ist()
    if len(raw) > MAX_BYTES:
        raise FeedError(f"feed is larger than {MAX_BYTES // 1_000_000} MB")
    if b"<!ENTITY" in raw[:20_000].upper():
        raise FeedError("feed declares XML entities (refused)")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FeedError(f"not a valid RSS/Atom feed ({exc})") from None
    link_contains = feed.get("link_contains")
    exclude = re.compile(feed["title_excludes"], re.I) if feed.get("title_excludes") else None
    group = feed.get("group", "World")
    out = []
    for title, link, summary, published, publisher in _entries(root):
        title, link, summary, publisher = clean(title), (link or "").strip(), clean(summary), clean(publisher)
        if not title or not re.match(r"https?://", link):
            continue
        if link_contains and link_contains not in link:
            continue
        if exclude and exclude.search(title):
            continue
        source = feed["name"]
        if feed.get("google"):
            if publisher and title.endswith(" - " + publisher):
                title = title[: -len(" - " + publisher)].strip()
            if publisher.startswith("http"):
                publisher = re.sub(r"^https?://(www\.)?", "", publisher).split("/")[0]
            if not feed.get("publisher_is_feed"):
                source = f"{publisher or 'Google News'} · via Google News"
            summary = ""                                  # Google's "summary" repeats the headline
        if summary and summary.lower().startswith(title.lower()[:40]):
            summary = summary[len(title):].strip(" -–—:|") if len(summary) > len(title) + 20 else ""
        if len(summary) > SUMMARY_MAX:
            summary = summary[: SUMMARY_MAX - 1].rsplit(" ", 1)[0] + "…"
        when = _when(published)
        dated = when is not None and when <= now + timedelta(minutes=10)
        if not dated:
            when = now                                    # undated (or dated in the future): first seen now
        text = f"{title} {summary}"
        regions = tags(text, _REGION_RE) or (["India"] if group.startswith("India") else ["Global"])
        out.append({"link": link, "title": title, "summary": summary, "source": source, "feed": feed["name"],
                    "group": group, "published": when.strftime("%Y-%m-%d %H:%M:%S"),
                    "published_utc": utc_text(when), "dated": dated, "hash": content_hash(title, summary),
                    "themes": tags(text, _THEME_RE), "regions": regions, "official": bool(feed.get("official"))})
    return out


def fetch_feed(feed: dict, http=None, timeout: float = 15, now: datetime | None = None, state: dict | None = None) -> list[dict]:
    """`state` {"etag", "last_modified"} from the last visit is sent, and updated with the answer's."""
    from .dhan_client import Deadline, call_with_deadline
    http = http or requests
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"}
    for key, name in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
        if state and state.get(key):
            headers[name] = state[key]
    try:
        resp = call_with_deadline(lambda: http.get(feed["url"], headers=headers, timeout=timeout), timeout + 10)
    except Deadline as exc:
        raise FeedError(f"no answer ({exc})") from None
    except requests.RequestException as exc:
        raise FeedError(f"network error ({type(exc).__name__})") from None
    if resp.status_code == 304:
        raise NotModified
    got = getattr(resp, "headers", None) or {}
    if resp.status_code != 200:
        err = FeedError(f"HTTP {resp.status_code}" + (" (too many requests)" if resp.status_code == 429 else ""))
        try:
            err.retry_after = float(got.get("Retry-After")) / 60
        except (TypeError, ValueError):
            pass
        raise err
    stories = parse_feed(resp.content, feed, now)
    if state is not None:                                 # only after it was read well: a broken page is asked for again
        state.update(etag=got.get("ETag"), last_modified=got.get("Last-Modified"))
    return stories


# --------------------------------------------------------------------------- the schedule and the store
def _parse_hhmm(v: str) -> dtime:
    h, m = str(v).split(":")
    return dtime(int(h), int(m))


class NewsManager:
    def __init__(self, cfg, store=None, http=None, now_fn=clock.now_ist, workers: int = 4):
        self.cfg = cfg
        self.store = store
        self.http = http
        self.now = now_fn
        self.workers = workers
        self._lock = threading.Lock()                 # one fetch at a time
        self._data = threading.Lock()                 # the stories
        self.items: dict[str, dict] = {}
        self._keys: dict[str, str] = {}               # headline -> the link that had it first
        self.status: dict[str, dict] = {}
        self.last_fetch: datetime | None = None
        self.last_reason: str | None = None
        self._last_tick: datetime | None = None
        self.sources: dict[str, dict] = {}            # feed name -> last_checked, last_success, failures, wait_until, etag ...
        self.sources_file = getattr(cfg, "NEWS_SOURCES_FILE", None)
        self.file_error: str | None = None
        self._user: tuple = (None, [])
        self.on_new = None                            # called with {"new": [...], "updated": [...]} after a fetch
        self._load()

    # ------------------------------------------------------------ configuration
    def all_feeds(self) -> list[dict]:
        """config.NEWS_FEEDS and the feeds of news_sources.json (read again when the file changes)."""
        try:
            stamp = Path(self.sources_file).stat().st_mtime_ns if self.sources_file else None
        except OSError:
            stamp = None
        if stamp != self._user[0] or (stamp is None and self._user[1]):
            mine, self.file_error = user_feeds(self.sources_file) if stamp else ([], None)
            self._user = (stamp, mine)
        base = list(getattr(self.cfg, "NEWS_FEEDS", []))
        names = {f["name"] for f in base}
        return base + [f for f in self._user[1] if f["name"] not in names]

    def is_on(self, feed: dict) -> bool:
        """A feed of your own file is on unless it says "enabled": false; the others by NEWS_SOURCES."""
        if any(feed is f for f in self._user[1]):
            return feed.get("enabled", True) is not False
        return feed["name"] in set(getattr(self.cfg, "NEWS_SOURCES", ()) or ())

    def feeds(self) -> list[dict]:
        return [f for f in self.all_feeds() if self.is_on(f)]

    def poll_minutes(self) -> float:
        return float(getattr(self.cfg, "NEWS_POLL_MINUTES", 0) or 0)

    def _due(self, feed: dict, now: datetime) -> bool:
        s = self.sources.get(feed["name"]) or {}
        if s.get("wait_until") and now < s["wait_until"]:
            return False                                  # it failed: give it time
        last, every = s.get("last_checked"), max(self.poll_minutes(), float(feed.get("interval_min") or 0))
        return last is None or now - last >= timedelta(minutes=every) - timedelta(seconds=TICK_SECONDS) or last > now

    def _times(self) -> list[dtime]:
        out = []
        for t in getattr(self.cfg, "NEWS_FETCH_TIMES", ()) or ():
            try:
                out.append(_parse_hhmm(t))
            except (ValueError, TypeError):
                log.warning("Ignoring news fetch time %r (use HH:MM)", t)
        return sorted(out)

    def next_slot(self, now: datetime) -> datetime | None:
        if self.poll_minutes() > 0:
            return max(now, (self.last_fetch or now) + timedelta(minutes=self.poll_minutes()))
        for add in (0, 1):
            for t in self._times():
                s = datetime.combine(now.date() + timedelta(days=add), t)
                if s > now:
                    return s
        return None

    def _slot_between(self, a: datetime, b: datetime) -> datetime | None:
        best, day = None, a.date()
        while day <= b.date():
            for t in self._times():
                s = datetime.combine(day, t)
                if a < s <= b:
                    best = s
            day += timedelta(days=1)
        return best

    # ------------------------------------------------------------ store
    def _load(self) -> None:
        if self.store is None:
            return
        try:
            since = (self.now() - timedelta(days=getattr(self.cfg, "NEWS_KEEP_DAYS", 3))).strftime("%Y-%m-%d %H:%M:%S")
            rows = self.store.load_news(since)
            last = self.store.news_last_fetched()
            for name, r in self.store.load_news_sources().items():
                self.sources[name] = {"etag": r["etag"], "last_modified": r["last_modified"], "failures": 0,
                                      "last_success_at": r["last_success_at"], "last_checked_at": r["last_checked_at"]}
        except Exception as exc:
            log.warning("Couldn't load saved news: %s", exc)
            return
        with self._data:
            for r in reversed(rows):                          # oldest first: a copy points to the first one
                self.items[r["link"]] = r
                self._keys.setdefault(title_key(r["title"]), r["link"])
        self.last_fetch = datetime.fromisoformat(last) if last else None

    def _prune(self, now: datetime) -> None:
        cutoff = (now - timedelta(days=getattr(self.cfg, "NEWS_KEEP_DAYS", 3))).strftime("%Y-%m-%d %H:%M:%S")
        with self._data:
            for link in [k for k, v in self.items.items() if v["published"] < cutoff]:
                self.items.pop(link)
            self._keys = {k: v for k, v in self._keys.items() if v in self.items}
        if self.store is not None:
            try:
                self.store.prune_news(cutoff)
            except Exception as exc:
                log.warning("Couldn't prune old news: %s", exc)

    # ------------------------------------------------------------ fetching
    def fetch_all(self, reason: str = "manual", due_only: bool = False) -> dict:
        """Fetch the enabled feeds (sites side by side), add the new stories, note the changed ones. `due_only`: the
        scheduled run, which skips feeds that aren't due or are waiting after a failure. Returns a short summary."""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "message": "a fetch is already running"}
        try:
            now = self.now()
            feeds = [f for f in self.feeds() if not due_only or self._due(f, now)]

            def one(feed):
                state = self.sources.setdefault(feed["name"], {})
                try:
                    stories, err = fetch_feed(feed, self.http, now=now, state=state), None
                except NotModified:
                    stories, err = None, None
                except Exception as exc:                  # one bad feed never stops the others
                    stories, err = [], str(exc) or type(exc).__name__
                    asked = getattr(exc, "retry_after", None)
                self._note(feed, state, now, err, asked if err else None, stories is None)
                return feed, stories, err

            def site(group):
                out = []
                for i, f in enumerate(group):
                    if i and self.http is None:
                        _time.sleep(SAME_SITE_GAP)        # be polite: one request at a time per site
                    out.append(one(f))
                return out
            by_site: dict[str, list] = {}
            for f in feeds:
                by_site.setdefault(urlsplit(f["url"]).netloc, []).append(f)
            with ThreadPoolExecutor(max_workers=max(1, self.workers), thread_name_prefix="news") as pool:
                results = [r for group in pool.map(site, by_site.values()) for r in group]
            new, changed, fetched_at = [], [], now.strftime("%Y-%m-%d %H:%M:%S")
            # Feeds often still list stories older than the keep window: skip them, or they'd be added,
            # pruned and counted as "new" again on every fetch.
            cutoff = (now - timedelta(days=getattr(self.cfg, "NEWS_KEEP_DAYS", 3))).strftime("%Y-%m-%d %H:%M:%S")
            with self._data:
                for feed, stories, err in results:
                    if stories is None:                   # nothing changed since the last visit
                        self.status[feed["name"]] = {**self.status.get(feed["name"], {"items": 0}), "ok": True, "error": None,
                                                     "new": 0, "at": now.strftime("%H:%M")}
                        continue
                    added = 0
                    for s in stories:
                        old = self.items.get(s["link"])
                        if old is not None:
                            if old.get("hash") and s["hash"] != old["hash"] and old["feed"] == s["feed"]:
                                old.update(title=s["title"], summary=s["summary"], hash=s["hash"], themes=s["themes"],
                                           regions=s["regions"], updated_at=utc_text(now))
                                changed.append(old)       # the publisher rewrote it; its first time stays
                            continue
                        if s["published"] < cutoff:
                            continue
                        key = title_key(s["title"])
                        s["fetched_at"] = fetched_at
                        s["dup_of"] = self._keys.get(key)
                        self.items[s["link"]] = s
                        self._keys.setdefault(key, s["link"])
                        new.append(s)
                        added += s["dup_of"] is None
                    self.status[feed["name"]] = {"ok": err is None, "error": err, "items": len(stories), "new": added,
                                                 "group": feed.get("group", "World"), "at": now.strftime("%H:%M")}
                    if err:
                        log.warning("News feed %s failed: %s", feed["name"], err)
            if self.store is not None:
                try:
                    if new or changed:
                        self.store.save_news(new + changed)
                    self._save_sources(feeds)
                except Exception as exc:
                    log.warning("Couldn't save news: %s", exc)
            self.last_fetch, self.last_reason = now, reason
            self._prune(now)
            failed = [f["name"] for f, _, e in results if e]
            if (new or changed) and self.on_new is not None:
                self.on_new({"new": new, "updated": changed})
            fresh = sum(1 for s in new if s["dup_of"] is None)
            log.log(logging.INFO if fresh or failed or not due_only else logging.DEBUG, "News fetched (%s): %d new stories from %d feeds%s",
                    reason, fresh, len(feeds), f"; failed: {', '.join(failed)}" if failed else "")
            return {"ok": True, "new": fresh, "updated": len(changed), "feeds": len(feeds), "failed": failed, "time": now.strftime("%H:%M:%S")}
        finally:
            self._lock.release()

    def _note(self, feed: dict, state: dict, now: datetime, err: str | None, asked: float | None, unchanged: bool) -> None:
        state["last_checked"], state["last_checked_at"] = now, utc_text(now)
        if err is None:
            state.update(failures=0, wait_until=None, last_success_at=utc_text(now), status="unchanged" if unchanged else "ok")
            return
        n = state["failures"] = (state.get("failures") or 0) + 1
        base = max(self.poll_minutes(), float(feed.get("interval_min") or 0), 5)
        wait = min(MAX_WAIT_MIN, max(base * 2 ** (n - 1), asked or 0))
        state.update(status=err, wait_until=now + timedelta(minutes=wait))

    def _save_sources(self, feeds: list[dict]) -> None:
        self.store.save_news_sources([{
            "name": f["name"], "base_url": f"https://{urlsplit(f['url']).netloc}", "feed_url": f["url"],
            "source_type": "google_news" if f.get("google") else "official" if f.get("official") else "rss", "enabled": 1,
            **{k: (self.sources.get(f["name"]) or {}).get(k) for k in ("last_checked_at", "last_success_at", "status", "etag", "last_modified")},
            "failures": (self.sources.get(f["name"]) or {}).get("failures") or 0} for f in feeds])

    def on_start(self, now: datetime | None = None) -> dict | None:
        now = now or self.now()
        self._last_tick = now
        if not getattr(self.cfg, "NEWS_ENABLED", True):
            return None
        poll = self.poll_minutes()
        if self.last_fetch is None or now - self.last_fetch > (timedelta(minutes=poll) if poll else timedelta(hours=STALE_AT_START_HOURS)):
            return self.fetch_all("startup", due_only=bool(poll))
        return None

    def tick(self, now: datetime | None = None) -> dict | None:
        now = now or self.now()
        prev, self._last_tick = self._last_tick, now
        if not getattr(self.cfg, "NEWS_ENABLED", True) or prev is None:
            return None
        poll = self.poll_minutes()
        if poll:
            if self.last_fetch is None or now - self.last_fetch >= timedelta(minutes=poll) or self.last_fetch > now:
                return self.fetch_all(f"every {poll:g} min", due_only=True)
            return None
        slot = self._slot_between(prev, now)
        return self.fetch_all(f"scheduled {slot:%H:%M}") if slot else None

    def run(self, stop: threading.Event) -> None:
        try:
            self.on_start()
        except Exception:
            log.exception("news fetch at startup failed")
        while not stop.wait(min(TICK_SECONDS, max(5.0, self.poll_minutes() * 6 or TICK_SECONDS))):
            try:
                self.tick()
            except Exception:
                log.exception("news check failed")

    def start(self, stop: threading.Event) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(stop,), daemon=True, name="news")
        t.start()
        return t

    # ------------------------------------------------------------ for the dashboard
    def view(self, hours: float = 24) -> dict:
        now = self.now()
        since = (now - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
        with self._data:
            also: dict[str, list] = {}
            for v in self.items.values():
                if v.get("dup_of"):
                    also.setdefault(v["dup_of"], []).append({"source": v["source"], "link": v["link"]})
            items = sorted(({**v, "also": also.get(v["link"], [])} for v in self.items.values()
                            if v["published"] >= since and not v.get("dup_of")), key=lambda v: v["published"], reverse=True)
        themes = {g: Counter(t for i in items if i["group"] == g for t in i["themes"]).most_common() for g in GROUPS}
        nxt = self.next_slot(now)
        return {"available": True, "now": now.strftime("%Y-%m-%d %H:%M:%S"), "hours": hours, "items": items,
                "counts": dict(Counter(i["group"] for i in items)), "themes": themes,
                "updated": self.last_fetch.strftime("%Y-%m-%d %H:%M:%S") if self.last_fetch else None,
                "reason": self.last_reason, "next": nxt.strftime("%a %H:%M") if nxt else None,
                "times": list(getattr(self.cfg, "NEWS_FETCH_TIMES", ()) or ()), "poll_minutes": self.poll_minutes(),
                "file_error": self.file_error, "busy": self._lock.locked(),
                "enabled": bool(getattr(self.cfg, "NEWS_ENABLED", True)),
                "sources": [{"name": f["name"], "group": f.get("group", "World"), "site": re.sub(r"^https?://(www\.)?", "", f["url"]).split("/")[0],
                             "on": self.is_on(f), "mine": any(f is x for x in self._user[1]),
                             "every": max(self.poll_minutes(), float(f.get("interval_min") or 0)),
                             "failures": (self.sources.get(f["name"]) or {}).get("failures") or 0,
                             **self.status.get(f["name"], {})} for f in self.all_feeds()]}

    def brief(self) -> dict:
        """For the dashboard snapshot: the tab's count and when it last updated."""
        now = self.now()
        since = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        with self._data:
            n = sum(1 for v in self.items.values() if v["published"] >= since and not v.get("dup_of"))
        return {"count": n, "updated": self.last_fetch.strftime("%H:%M") if self.last_fetch else None}


def news_json(items: list[dict]) -> str:
    return json.dumps(items, ensure_ascii=False)
