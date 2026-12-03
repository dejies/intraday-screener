"""NSE corporate announcements -> bullish / bearish alerts in the dashboard's floating Announcements window.

Source: NSE's public RSS feed of corporate filings (config.ANNOUNCE_URL, the file nseindia.com links as its
"Corporate announcements" RSS). A plain download with an honest user agent, size-limited, no XML entities;
nothing is scraped from the website. The feed holds the current day only (it restarts at midnight): about
700 items a day, most of them mutual-fund NAVs.

Each check:
  1. reads the feed and keeps the filings of listed stocks: the company name matched to watchlist.csv, or
     the NSE symbol at the start of the attachment's file name (mutual funds, debt issuers, REITs are skipped)
  2. labels each with the rules in announcement_rules.json (RuleSet below): bullish, bearish, watch
     (important, direction unknown: results, fund raising, mergers), ignore (routine) or other (no rule)
  3. skips filings it already has (same link) and folds duplicates (fold()): the same text filed twice, and
     the XBRL copy NSE asks for next to most PDF filings, whose text is generic (the PDF's text is kept)
  4. groups them per stock and session: every filing between one session's open and the next open is one
     card, so two filings for a stock arrive as one alert
Schedule: every ANNOUNCE_INTERVAL_MIN minutes inside ANNOUNCE_WINDOWS (IST, every day; default 05:00-09:15
and 15:30-23:00), a check at startup when inside a window, and the window's "Check now". Nothing runs
outside the windows; a check missed while the computer slept is made on waking if still inside a window.
A card alerts when it has a filing whose sentiment is in ANNOUNCE_ALERT_ON with a score of at least
ANNOUNCE_MIN_WEIGHT, and (ANNOUNCE_PRICE_BAND) the stock is inside MIN_PRICE / MAX_PRICE.

Keyword rules: they say what kind of news a filing is, not how big it is. Informational only, not buy or
sell instructions.
"""
from __future__ import annotations

import csv
import json
import logging
import re
import threading
import time as _time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import requests

from . import clock
from .market_calendar import get_calendar
from .news import _when as rfc822_time, clean

log = logging.getLogger("screener.announcements")

USER_AGENT = "intraday-screener-announcements/1.0 (personal RSS reader)"   # nothing about you in it
MAX_BYTES = 8_000_000           # the feed is ~300 KB; anything larger is refused
TEXT_MAX = 600
TICK_SECONDS = 20
LATE_GRACE = timedelta(minutes=5)   # a check still runs this long after its time (outside a window too)
SENTIMENTS = ("bullish", "bearish", "watch", "ignore")
RULE_FIELDS = {"id", "label", "sentiment", "weight", "subject", "text", "unless", "stop", "note"}
WORD_GAP = 10                   # '~' in a phrase: up to this many words in between
TS = "%Y-%m-%d %H:%M:%S"


class FeedError(RuntimeError):
    pass


# --------------------------------------------------------------------------- the rule engine
def _norm(text: str | None) -> str:
    """'(s)' -> 's' (NSE writes 'Action(s) taken'), single spaces."""
    return re.sub(r"\s+", " ", re.sub(r"\(s\)", "s", text or "", flags=re.I)).strip()


def phrase_regex(phrase: str) -> str:
    """A rule phrase as a regular expression: whole words, '*' = any ending, a space also matches a hyphen or
    nothing, '~' = up to WORD_GAP words between ('~3' = up to 3), 're:' = a regular expression as written."""
    p = str(phrase).strip()
    if not p:
        raise ValueError("an empty phrase")
    if p.lower().startswith("re:"):
        try:
            re.compile(p[3:])
        except re.error as exc:
            raise ValueError(f"'{p}' isn't a valid regular expression ({exc})") from None
        return f"(?:{p[3:]})"
    bits = re.split(r"~(\d*)", p)               # text, gap, text, gap, ... ('~' or '~4')
    out = ""
    for i in range(0, len(bits), 2):
        words = bits[i].split()
        if not words:
            raise ValueError(f"'{p}' has nothing on one side of ~")
        if i:
            n = int(bits[i - 1]) if bits[i - 1] else WORD_GAP
            out += rf"(?:\W+\w+){{0,{n}}}?\W+"
        out += r"[\s\-]*".join(re.escape(w).replace(r"\*", r"\w*") for w in words)
    return r"(?<!\w)" + out + r"(?!\w)"


def _compile(phrases, where: str):
    if phrases is None:
        return None
    if isinstance(phrases, str):
        phrases = [phrases]
    if not isinstance(phrases, list) or not phrases or not all(isinstance(x, str) for x in phrases):
        raise ValueError(f"{where} must be a list of phrases")
    return re.compile("|".join(phrase_regex(x) for x in phrases), re.I)


@dataclass
class Rule:
    id: str
    label: str
    sentiment: str
    weight: int
    subject: re.Pattern | None
    text: re.Pattern | None
    unless: re.Pattern | None
    stop: bool = False

    def public(self) -> dict:
        return {"id": self.id, "label": self.label, "sentiment": self.sentiment, "weight": self.weight, "stop": self.stop}


@dataclass
class RuleSet:
    rules: list[Rule] = field(default_factory=list)
    source: str = ""

    @classmethod
    def parse(cls, data, source: str = "") -> tuple[RuleSet | None, list[str]]:
        """The rules in a parsed announcement_rules.json, or (None, every problem found)."""
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            return None, ['the file needs a "rules" list']
        rules, problems, seen = [], [], set()
        for n, r in enumerate(data["rules"], 1):
            where = f"rule {n}" + (f" ({r.get('id')})" if isinstance(r, dict) and r.get("id") else "")
            try:
                if not isinstance(r, dict):
                    raise ValueError("must be an object")
                unknown = sorted(set(r) - RULE_FIELDS)
                if unknown:
                    raise ValueError(f"unknown field(s) {', '.join(unknown)}")
                rid = str(r.get("id") or "").strip()
                if not re.fullmatch(r"[A-Za-z0-9_]+", rid):
                    raise ValueError("id must be letters, digits or _")
                if rid in seen:
                    raise ValueError(f"id '{rid}' is used twice")
                s = r.get("sentiment")
                if s not in SENTIMENTS:
                    raise ValueError(f"sentiment must be one of {', '.join(SENTIMENTS)}")
                w = r.get("weight", 1)
                if s in ("bullish", "bearish"):
                    if isinstance(w, bool) or not isinstance(w, int) or not 1 <= w <= 5:
                        raise ValueError("weight must be a whole number from 1 to 5")
                else:
                    w = 0
                subject, text = _compile(r.get("subject"), "subject"), _compile(r.get("text"), "text")
                if subject is None and text is None:
                    raise ValueError("needs subject or text phrases")
                rules.append(Rule(rid, str(r.get("label") or rid), s, w, subject, text, _compile(r.get("unless"), "unless"),
                                  bool(r.get("stop"))))
                seen.add(rid)
            except ValueError as exc:
                problems.append(f"{where}: {exc}")
        return (None, problems) if problems else (cls(rules, source), [])

    @classmethod
    def load(cls, path: Path) -> tuple[RuleSet | None, list[str]]:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None, [f"{Path(path).name} not found"]
        except (OSError, ValueError) as exc:
            return None, [f"{Path(path).name} isn't valid JSON ({exc})"]
        return cls.parse(data, Path(path).name)

    def by_id(self) -> dict[str, Rule]:
        return {r.id: r for r in self.rules}

    def classify(self, subject: str, text: str) -> dict:
        """{'sentiment', 'score', 'rules'}: every matching rule in order (until one with stop); score = bullish
        weights - bearish weights; both kinds cancelling out, or only 'watch' rules = watch."""
        subj, body = _norm(subject), _norm(text)
        full = f"{subj} {body}"
        # 'unless' reads the company's own words: NSE's category name removed (XBRL copies repeat it)
        own = re.sub(re.escape(subj), " ", body, flags=re.I) if subj else body
        hits = []
        for r in self.rules:
            if r.subject is not None and not r.subject.search(subj):
                continue
            if r.text is not None and not r.text.search(full):
                continue
            if r.unless is not None and r.unless.search(own):
                continue
            hits.append(r)
            if r.stop:
                break
        bull = sum(r.weight for r in hits if r.sentiment == "bullish")
        bear = sum(r.weight for r in hits if r.sentiment == "bearish")
        score = bull - bear
        if score:
            sentiment = "bullish" if score > 0 else "bearish"
        elif bull or bear or any(r.sentiment == "watch" for r in hits):
            sentiment = "watch"
        else:
            sentiment = "ignore" if hits else "other"
        return {"sentiment": sentiment, "score": score, "rules": [r.id for r in hits],
                "kind": [r.id for r in hits if r.sentiment != "ignore"]}


# --------------------------------------------------------------------------- the feed
def _published(raw: str | None) -> datetime | None:
    """NSE writes '03-Dec-2026 16:35:21' (IST); RFC 822 as a fallback."""
    raw = (raw or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            pass
    return rfc822_time(raw)


def split_description(desc: str) -> tuple[str, str]:
    """'X has informed the Exchange about ... |SUBJECT: Updates' -> (text, subject)."""
    m = re.search(r"\|\s*SUBJECT\s*:\s*(.*)$", desc, re.I | re.S)
    if m:
        return desc[: m.start()].strip(" |"), m.group(1).strip()
    return desc.strip(), ""


def is_xbrl(link: str, subject: str) -> bool:
    return "/xbrl/" in link.lower() or "xbrl" in subject.lower()


def display_subject(subject: str) -> str:
    """NSE's category without the XBRL / sub-para markers."""
    s = re.sub(r"\s*-?\s*\(?Sub-para[^)]*\)?", "", subject, flags=re.I)
    s = re.sub(r"\s*(Para [AB]\s*)?-?\s*XBRL\b", "", s, flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"^Update-", "", s)).strip(" -") or subject


def parse_feed(raw: bytes, now: datetime | None = None) -> list[dict]:
    """The feed's items. Untrusted input: size-limited, no DTD entities, text only, http(s) links only."""
    now = now or clock.now_ist()
    if len(raw) > MAX_BYTES:
        raise FeedError(f"feed is larger than {MAX_BYTES // 1_000_000} MB")
    if b"<!ENTITY" in raw[:20_000].upper():
        raise FeedError("feed declares XML entities (refused)")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FeedError(f"not a valid RSS feed ({exc})") from None
    out = []
    for it in root.iter("item"):
        company, link = clean(it.findtext("title")), (it.findtext("link") or "").strip()
        if not company or not re.match(r"https?://", link):
            continue
        text, subject = split_description(clean(it.findtext("description")))
        if len(text) > TEXT_MAX:
            text = text[: TEXT_MAX - 1].rsplit(" ", 1)[0] + "…"
        when = _published(it.findtext("pubDate"))
        if when is None or when > now + timedelta(minutes=10):
            when = now                                    # undated (or in the future): first seen now
        out.append({"company": company, "link": link, "subject": subject, "text": text, "published": when.strftime(TS),
                    "xbrl": is_xbrl(link, subject)})
    return out


def fetch_feed(url: str, http=None, timeout: float = 20) -> bytes:
    from .dhan_client import Deadline, call_with_deadline
    http = http or requests
    try:
        resp = call_with_deadline(lambda: http.get(url, headers={"User-Agent": USER_AGENT,
                                                                 "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"},
                                                   timeout=timeout), timeout + 10)
    except Deadline as exc:
        raise FeedError(f"no answer ({exc})") from None
    except requests.RequestException as exc:
        raise FeedError(f"network error ({type(exc).__name__})") from None
    if resp.status_code != 200:
        raise FeedError(f"HTTP {resp.status_code}")
    return resp.content


# --------------------------------------------------------------------------- filing -> stock
_LOOSE = re.compile(r"\b(limited|the|company|corporation|corp|private|pvt|india|of|and)\b")
_LINK_SYMBOL = re.compile(r"/([A-Z0-9][A-Z0-9&\-]*)_\d{8}")    # NSE names attachments SYMBOL_DDMMYYYY...


def name_key(name: str, loose: bool = False) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"\bltd\b\.?", "limited", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    if loose:
        s = _LOOSE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


class Listing:
    """Listed NSE stocks (watchlist.csv): symbol -> company, series, sector; and company name -> symbol."""

    def __init__(self, rows: dict[str, dict]):
        self.rows = rows
        self.exact: dict[str, set] = {}
        self.loose: dict[str, set] = {}
        for sym, r in rows.items():
            name = r.get("company") or ""
            for table, key in ((self.exact, name_key(name)), (self.loose, name_key(name, True))):
                if key:
                    table.setdefault(key, set()).add(sym)

    @classmethod
    def from_csv(cls, path) -> Listing:
        rows = {}
        try:
            with open(path, newline="", encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    sym = (r.get("symbol") or "").strip().upper()
                    if sym:
                        rows[sym] = {"company": (r.get("company") or "").strip(), "series": (r.get("series") or "").strip(),
                                     "sector": (r.get("sector") or "").strip()}
        except OSError as exc:
            log.warning("Couldn't read the stock list %s: %s", path, exc)
        return cls(rows)

    def resolve(self, company: str, link: str) -> str | None:
        m = _LINK_SYMBOL.search(link)
        from_link = m.group(1) if m and m.group(1) in self.rows else None
        for table, key in ((self.exact, name_key(company)), (self.loose, name_key(company, True))):
            hit = table.get(key)
            if hit and len(hit) == 1:
                return next(iter(hit))
            if hit and from_link in hit:
                return from_link
        return from_link


# --------------------------------------------------------------------------- sessions and duplicates
def session_for(ts: datetime) -> date:
    """The session a filing is for: the next market open at or after it (so filings made during a session,
    after its open, belong to the next one)."""
    cal, d = get_calendar(), ts.date()
    st = cal.session_times(d)
    if st and ts.time() < st[0]:
        return d
    return cal.next_trading_day(d)


def view_day(now: datetime) -> date:
    """The session whose filings matter now: today's until today's close, then the next one."""
    cal, d = get_calendar(), now.date()
    st = cal.session_times(d)
    if st and now.time() < st[1]:
        return d
    return cal.next_trading_day(d)


def _text_key(item: dict) -> str:
    t = item["text"].lower().replace(item.get("company", "").lower(), " ")
    return re.sub(r"\W+", " ", t).strip()[:200]


def _copy(item: dict) -> dict:
    return {"id": item["id"], "published": item["published"], "link": item["link"], "xbrl": item["xbrl"],
            "subject": item["subject"], "new_event": item.get("new_event", False)}


def _news_kind(item: dict) -> frozenset:
    """The non-routine rules a filing matched: two filings with the same ones are the same kind of news."""
    return frozenset(item.get("kind") or ())


def _same_news(a: dict, b: dict) -> bool:
    """An XBRL filing is the machine-readable copy of a PDF filing when both read as the same kind of news
    (its generic text often matches fewer rules)."""
    if a["sentiment"] != b["sentiment"]:
        return False
    x, y = _news_kind(a), _news_kind(b)
    return bool(x & y) or not (x or y)


def _informative(item: dict) -> tuple:
    """Which filing of a group to show: a PDF before its XBRL copy, then the most specific text."""
    own = item["text"].lower().replace(item.get("company", "").lower(), "").replace(item["subject"].lower(), "")
    return (not item["xbrl"], len(re.sub(r"\W+", "", own)), -item["id"])


def fold(items: list[dict]) -> list[dict]:
    """One stock's filings for one session -> the distinct news (oldest first). Filings are one piece of news
    when they have the same text, or read as the same kind of news (the same rules: a resignation filed as
    'Resignation', 'Change in Management' and its XBRL copy), or one is the XBRL copy of the other. Each event
    is the most informative filing of its group, with the others in 'copies'; 'first' is the filing that
    started it (the one that alerted)."""
    groups: list[dict] = []
    for it in sorted(items, key=lambda x: (x["published"], x["id"])):
        key, kind = _text_key(it), _news_kind(it)
        g = next((g for g in groups if key in g["keys"]), None)
        if g is None and kind:
            g = next((g for g in groups if g["sentiment"] == it["sentiment"] and g["kind"] == kind), None)
        if g is None:
            g = next((g for g in groups if (it["xbrl"] or g["all_xbrl"]) and _same_news(it, g["members"][0])), None)
        if g is None:
            groups.append({"keys": {key}, "kind": kind, "sentiment": it["sentiment"], "all_xbrl": it["xbrl"], "members": [it]})
        else:
            g["keys"].add(key)
            g["members"].append(it)
            g["all_xbrl"] = g["all_xbrl"] and it["xbrl"]
    events = []
    for g in groups:
        best = max(g["members"], key=_informative)
        events.append({**best, "copies": [_copy(m) for m in g["members"] if m is not best], "first": g["members"][0]["id"],
                       "members": [m["id"] for m in g["members"]]})
    return events


def _parse_window(w: str) -> tuple[dtime, dtime]:
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*-\s*(\d{1,2})[:.](\d{2})\s*", str(w))
    if not m:
        raise ValueError(f"'{w}' isn't a window like 05:00-09:15")
    a, b = dtime(int(m[1]), int(m[2])), dtime(int(m[3]), int(m[4]))
    if b <= a:
        raise ValueError(f"'{w}' must end after it starts")
    return a, b


# --------------------------------------------------------------------------- the manager
class AnnouncementManager:
    def __init__(self, cfg, store=None, http=None, now_fn=clock.now_ist, listing: Listing | None = None,
                 price_fn=None, rules_path=None):
        self.cfg, self.store, self.http, self.now = cfg, store, http, now_fn
        self.listing = listing if listing is not None else Listing.from_csv(getattr(cfg, "WATCHLIST_FILE", "watchlist.csv"))
        self.price_fn = price_fn
        self.rules_path = Path(rules_path or getattr(cfg, "ANNOUNCE_RULES_FILE", "announcement_rules.json"))
        self._lock = threading.Lock()                 # one check at a time
        self._data = threading.RLock()                # the filings
        self._rules_lock = threading.Lock()
        self.items: dict[int, dict] = {}
        self._cards: dict[tuple[str, str], list[int]] = {}
        self._links: set[str] = set()
        self._skipped: set[str] = set()               # today's filings that aren't a listed stock
        self._skipped_day: date | None = None
        self._next = 1
        self.version = 0
        self.rules = RuleSet()
        self.rule_errors: list[str] = []
        self.rules_loaded: str | None = None
        self._rules_mtime = "unread"
        self.last: dict | None = None                 # the last check
        self.last_ok: datetime | None = None
        self._last_tick: datetime | None = None
        self._brief: tuple | None = None
        self._reload_rules()
        self._load()

    # ------------------------------------------------------------ configuration
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "ANNOUNCE_ENABLED", True))

    def interval(self) -> timedelta:
        return timedelta(minutes=max(1, int(getattr(self.cfg, "ANNOUNCE_INTERVAL_MIN", 15) or 15)))

    def windows(self) -> list[tuple[dtime, dtime]]:
        out = []
        for w in getattr(self.cfg, "ANNOUNCE_WINDOWS", ()) or ():
            try:
                out.append(_parse_window(w))
            except ValueError as exc:
                log.warning("Ignoring announcement window: %s", exc)
        return sorted(out)

    def slots_on(self, day: date) -> list[datetime]:
        """Check times on a day: each window's start, every interval, up to and including its end."""
        step, out = self.interval(), []
        for a, b in self.windows():
            t, end = datetime.combine(day, a), datetime.combine(day, b)
            while t <= end:
                out.append(t)
                t += step
        return sorted(set(out))

    def in_window(self, now: datetime) -> bool:
        return any(a <= now.time() <= b for a, b in self.windows())

    def next_slot(self, now: datetime) -> datetime | None:
        for add in range(0, 3):
            for s in self.slots_on(now.date() + timedelta(days=add)):
                if s > now:
                    return s
        return None

    def _due_slot(self, prev: datetime, now: datetime) -> datetime | None:
        best, day = None, prev.date()
        while day <= now.date():
            for s in self.slots_on(day):
                if prev < s <= now:
                    best = s
            day += timedelta(days=1)
        return best

    def set_listing(self, listing: "Listing") -> None:
        """The daily stock-list update reloaded watchlist.csv: match later filings against the new names."""
        self.listing = listing
        self._brief = None

    def schedule(self, now: datetime | None = None) -> dict:
        now = now or self.now()
        nxt = self.next_slot(now)
        active = self.in_window(now)
        reason, w = None, self.windows()
        if not active:
            st = get_calendar().session_times(now.date())
            if st and st[0] <= now.time() < st[1]:
                reason = "market hours"
            elif w and (now.time() > max(b for _, b in w) or now.time() < min(a for a, _ in w)):
                reason = "night"
            else:
                reason = "outside the check times"
        return {"interval": int(self.interval().total_seconds() // 60),
                "windows": [f"{a:%H:%M}-{b:%H:%M}" for a, b in self.windows()], "active": active, "paused": reason,
                "next": (nxt.strftime("%H:%M") if nxt.date() == now.date() else nxt.strftime("%a %H:%M")) if nxt else None,
                "enabled": self.enabled()}

    # ------------------------------------------------------------ rules
    def _reload_rules(self, force: bool = False) -> bool:
        """Re-read announcement_rules.json when it changed; re-label the filings already held. A broken file
        keeps the last good rules (the window shows the problem)."""
        with self._rules_lock:
            try:
                mtime = self.rules_path.stat().st_mtime_ns
            except OSError:
                mtime = None
            if not force and mtime == self._rules_mtime:
                return False
            self._rules_mtime = mtime
            rs, problems = RuleSet.load(self.rules_path)
            if rs is None:
                keep = f"still using the rules loaded at {self.rules_loaded}" if self.rules_loaded else "no rules are in use"
                self.rule_errors = problems + [keep]
                log.warning("Announcement rules not loaded (%s): %s", keep, "; ".join(problems))
                return False
            self.rules, self.rule_errors = rs, []
            self.rules_loaded = self.now().strftime("%H:%M:%S")
        self._relabel()
        return True

    def _relabel(self) -> None:
        changed = []
        with self._data:
            for it in self.items.values():
                c = self.rules.classify(it["subject"], it["text"])
                if (c["sentiment"], c["score"], c["rules"]) != (it.get("sentiment"), it.get("score"), it.get("rules")):
                    changed.append(it)
                it.update(c)
            if changed:
                self.version += 1
        if changed and self.store is not None:
            try:
                self.store.update_announcement_labels(changed)
            except Exception as exc:
                log.warning("Couldn't save the new announcement labels: %s", exc)
        if changed:
            log.info("Announcement rules changed: %d filing(s) re-labelled", len(changed))

    # ------------------------------------------------------------ store
    def _load(self) -> None:
        if self.store is None:
            return
        keep = int(getattr(self.cfg, "ANNOUNCE_KEEP_DAYS", 30) or 30)
        try:
            rows = self.store.load_announcements((self.now().date() - timedelta(days=keep)).isoformat())
            self._next = self.store.max_announcement_id() + 1
        except Exception as exc:
            log.warning("Couldn't load saved announcements: %s", exc)
            return
        with self._data:
            for it in rows:
                self._add(it)
        self._relabel()                                   # the rules may have changed while the app was off

    def _add(self, it: dict) -> None:
        self.items[it["id"]] = it
        self._links.add(it["link"])
        self._cards.setdefault((it["symbol"], it["session_day"]), []).append(it["id"])
        self._next = max(self._next, it["id"] + 1)

    def _prune(self, now: datetime) -> None:
        cutoff = (now.date() - timedelta(days=int(getattr(self.cfg, "ANNOUNCE_KEEP_DAYS", 30) or 30))).isoformat()
        with self._data:
            old = [i for i, it in self.items.items() if it["session_day"] < cutoff]
            for i in old:
                it = self.items.pop(i)
                self._links.discard(it["link"])
                ids = self._cards.get((it["symbol"], it["session_day"]))
                if ids is not None:
                    ids.remove(i)
                    if not ids:
                        del self._cards[(it["symbol"], it["session_day"])]
        if old and self.store is not None:
            try:
                self.store.prune_announcements(cutoff)
            except Exception as exc:
                log.warning("Couldn't prune old announcements: %s", exc)

    # ------------------------------------------------------------ checking
    def fetch_all(self, reason: str = "manual") -> dict:
        """Read the feed and add the new filings. Returns a short summary."""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "message": "a check is already running"}
        try:
            self._reload_rules()
            now = self.now()
            started = _time.monotonic()
            try:
                feed = parse_feed(fetch_feed(getattr(self.cfg, "ANNOUNCE_URL"), self.http), now)
            except Exception as exc:
                err = str(exc) or type(exc).__name__
                self.last = {"at": now.strftime(TS), "time": now.strftime("%H:%M"), "reason": reason, "ok": False, "error": err}
                log.warning("NSE announcements check (%s) failed: %s", reason, err)
                return {"ok": False, "message": f"couldn't read the NSE feed: {err}", "time": now.strftime("%H:%M:%S")}
            if self._skipped_day != now.date():
                self._skipped, self._skipped_day = set(), now.date()
            new, events, copies, skipped = [], 0, 0, 0
            with self._data:
                for f in sorted(feed, key=lambda x: x["published"]):
                    if f["link"] in self._links or f["link"] in self._skipped:
                        continue
                    sym = self.listing.resolve(f["company"], f["link"])
                    if sym is None:
                        self._skipped.add(f["link"])
                        skipped += 1
                        continue
                    it = {**f, "id": self._next, "symbol": sym, "fetched_at": now.strftime(TS), "seen_at": None,
                          "session_day": session_for(datetime.strptime(f["published"], TS)).isoformat(),
                          **self.rules.classify(f["subject"], f["text"])}
                    card = [self.items[i] for i in self._cards.get((sym, it["session_day"]), [])]
                    it["new_event"] = any(e["first"] == it["id"] for e in fold(card + [it]))
                    events += it["new_event"]
                    copies += not it["new_event"]
                    self._add(it)
                    new.append(it)
                if new:
                    self.version += 1
            if new and self.store is not None:
                try:
                    self.store.save_announcements(new)
                except Exception as exc:
                    log.warning("Couldn't save announcements: %s", exc)
            oldest = min((f["published"] for f in feed), default=None)
            gap = None
            if self.last_ok and oldest and self.last_ok.date() == now.date() and oldest > (self.last_ok + timedelta(minutes=1)).strftime(TS):
                gap = (f"The feed now starts at {oldest[11:16]}, after the last check at {self.last_ok:%H:%M}: "
                       "filings in between may have been missed.")
            self.last = {"at": now.strftime(TS), "time": now.strftime("%H:%M"), "reason": reason, "ok": True, "error": None,
                         "items": len(feed), "new": len(new), "events": events, "copies": copies, "not_listed": skipped,
                         "feed_from": oldest, "gap": gap, "seconds": round(_time.monotonic() - started, 1)}
            self.last_ok = now
            self._prune(now)
            log.info("NSE announcements checked (%s): %d in the feed, %d new for listed stocks (%d new events, %d duplicates), "
                     "%d not listed stocks", reason, len(feed), len(new), events, copies, skipped)
            return {"ok": True, "items": len(feed), "new": len(new), "events": events, "copies": copies,
                    "not_listed": skipped, "time": now.strftime("%H:%M:%S")}
        finally:
            self._lock.release()

    def on_start(self, now: datetime | None = None) -> dict | None:
        now = now or self.now()
        self._last_tick = now
        if self.enabled() and self.in_window(now):
            return self.fetch_all("startup")
        return None

    def tick(self, now: datetime | None = None) -> dict | None:
        now = now or self.now()
        prev, self._last_tick = self._last_tick, now
        if not self.enabled() or prev is None:
            return None
        slot = self._due_slot(prev, now)
        if slot is None or (now - slot > LATE_GRACE and not self.in_window(now)):
            return None                               # missed while asleep, and now outside the windows: skip it
        return self.fetch_all(f"scheduled {slot:%H:%M}")

    def run(self, stop: threading.Event) -> None:
        try:
            self.on_start()
        except Exception:
            log.exception("announcements check at startup failed")
        while not stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception:
                log.exception("announcements check failed")

    def start(self, stop: threading.Event) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(stop,), daemon=True, name="announcements")
        t.start()
        return t

    # ------------------------------------------------------------ alerts and cards
    def qualifies(self, e: dict) -> bool:
        on = set(getattr(self.cfg, "ANNOUNCE_ALERT_ON", ("bullish", "bearish")) or ())
        if e["sentiment"] in ("bullish", "bearish"):
            return e["sentiment"] in on and abs(e["score"]) >= int(getattr(self.cfg, "ANNOUNCE_MIN_WEIGHT", 2) or 1)
        return e["sentiment"] == "watch" and "watch" in on

    def _band(self, price: dict | None) -> tuple[bool | None, str | None]:
        lo, hi = getattr(self.cfg, "MIN_PRICE", 0) or 0, getattr(self.cfg, "MAX_PRICE", 0) or 0
        if not getattr(self.cfg, "ANNOUNCE_PRICE_BAND", True) or not (lo or hi):
            return None, None
        p = (price or {}).get("ltp") or (price or {}).get("pdc")
        if p is None:
            return None, "price not known yet"
        if lo and p < lo:
            return False, f"₹{p:,.2f} is below your price band (₹{lo:g})"
        if hi and p > hi:
            return False, f"₹{p:,.2f} is above your price band (₹{hi:g})"
        return True, None

    def _when(self, ts: str, now: datetime) -> str:
        d = datetime.strptime(ts, TS)
        return d.strftime("%H:%M") if d.date() == now.date() else d.strftime("%a %H:%M")

    def _card(self, sym: str, day: str, items: list[dict], now: datetime, rules: dict[str, Rule]) -> dict | None:
        folded = fold(items)
        events = [e for e in folded if e["sentiment"] != "ignore"]
        if not events:
            return None
        meta = self.listing.rows.get(sym, {})
        price = None
        if self.price_fn is not None:
            try:
                price = self.price_fn(sym)
            except Exception as exc:
                log.debug("price for %s failed: %s", sym, exc)
        in_band, band_note = self._band(price)
        kinds = {e["sentiment"] for e in events}
        sentiment = ("mixed" if {"bullish", "bearish"} <= kinds else "bullish" if "bullish" in kinds
                     else "bearish" if "bearish" in kinds else "watch" if "watch" in kinds else "other")
        q = [e for e in events if self.qualifies(e)]
        q_ids = {e["id"] for e in q}
        alert = bool(q) and in_band is not False
        unread = lambda e: [i for i in e["members"] if self.items[i].get("new_event") and self.items[i].get("seen_at") is None]  # noqa: E731
        notify = [i for e in q for i in e["members"] if self.items[i].get("new_event")]
        out_events = []
        for e in sorted(events, key=lambda x: (x["published"], x["id"]), reverse=True):
            out_events.append({
                "id": e["id"], "time": self._when(e["published"], now), "published": e["published"],
                "subject": display_subject(e["subject"]), "text": e["text"], "link": e["link"], "xbrl": e["xbrl"],
                "sentiment": e["sentiment"], "score": e["score"], "qualifies": e["id"] in q_ids, "unread": bool(unread(e)),
                "rules": [rules[r].public() if r in rules else {"id": r, "label": r, "sentiment": "", "weight": 0}
                          for r in e["rules"] if r not in rules or rules[r].sentiment != "ignore"],
                "copies": [{**c, "time": self._when(c["published"], now), "subject": display_subject(c["subject"])}
                           for c in e["copies"]]})
        newest = max(e["published"] for e in events)
        return {"key": f"{sym}|{day}", "symbol": sym, "company": meta.get("company") or items[0].get("company"),
                "series": meta.get("series"), "sector": meta.get("sector"), "sentiment": sentiment,
                "score": sum(e["score"] for e in events), "strength": max(abs(e["score"]) for e in events),
                "alert": alert, "in_band": in_band, "band_note": band_note, "price": price,
                "in_scan": bool((price or {}).get("in_scan")), "updated": self._when(newest, now), "newest": newest,
                "unseen": alert and any(unread(e) for e in q), "notify_id": max(notify) if alert and notify else None,
                "routine": len(folded) - len(events), "ids": [i["id"] for i in items], "events": out_events}

    def cards(self, day: str, now: datetime | None = None) -> tuple[list[dict], int]:
        now = now or self.now()
        rules = self.rules.by_id()
        with self._data:
            groups = [(sym, [self.items[i] for i in ids]) for (sym, d), ids in self._cards.items() if d == day]
        out, routine = [], 0
        for sym, items in groups:
            c = self._card(sym, day, items, now, rules)
            if c is None:
                routine += len(items)
            else:
                out.append(c)
        out.sort(key=lambda c: c["newest"], reverse=True)
        return out, routine

    def view(self, day: str | None = None) -> dict:
        self._reload_rules()
        now = self.now()
        current = view_day(now).isoformat()
        day = day or current
        cards, routine = self.cards(day, now)
        with self._data:
            days = sorted({it["session_day"] for it in self.items.values()} | {current}, reverse=True)
        lo, hi = getattr(self.cfg, "MIN_PRICE", 0) or 0, getattr(self.cfg, "MAX_PRICE", 0) or 0
        counts = {k: sum(1 for c in cards if c["sentiment"] == k) for k in ("bullish", "bearish", "mixed", "watch", "other")}
        counts.update(alerts=sum(1 for c in cards if c["alert"]), unseen=sum(1 for c in cards if c["unseen"]),
                      outside_band=sum(1 for c in cards if c["in_band"] is False), routine=routine)
        return {"available": True, "now": now.strftime(TS), "day": day, "current": current, "days": days[:40],
                "cards": cards, "counts": counts, "schedule": self.schedule(now), "last": self.last,
                "busy": self._lock.locked(), "source": re.sub(r"^https?://", "", getattr(self.cfg, "ANNOUNCE_URL", "")).split("/")[0],
                "settings": {"alert_on": list(getattr(self.cfg, "ANNOUNCE_ALERT_ON", ()) or ()),
                             "min_weight": int(getattr(self.cfg, "ANNOUNCE_MIN_WEIGHT", 2) or 1),
                             "price_band": bool(getattr(self.cfg, "ANNOUNCE_PRICE_BAND", True)) and bool(lo or hi),
                             "min_price": lo, "max_price": hi},
                "rules": {"file": self.rules_path.name, "count": len(self.rules.rules), "loaded": self.rules_loaded,
                          "errors": list(self.rule_errors), "list": [r.public() for r in self.rules.rules]}}

    def brief(self) -> dict:
        """For the dashboard push (every second): cached, rebuilt when the filings or settings change, or every 15 s."""
        now = self.now()
        key = (self.version, tuple(getattr(self.cfg, "ANNOUNCE_ALERT_ON", ()) or ()), getattr(self.cfg, "ANNOUNCE_MIN_WEIGHT", 2),
               getattr(self.cfg, "ANNOUNCE_PRICE_BAND", True), getattr(self.cfg, "MIN_PRICE", 0), getattr(self.cfg, "MAX_PRICE", 0),
               tuple(getattr(self.cfg, "ANNOUNCE_WINDOWS", ()) or ()), getattr(self.cfg, "ANNOUNCE_INTERVAL_MIN", 15),
               self.last and self.last.get("at"), len(self.rule_errors))
        if self._brief and self._brief[0] == key and _time.monotonic() - self._brief[1] < 15:
            return self._brief[2]
        day = view_day(now).isoformat()
        cards, _ = self.cards(day, now)
        alerting = [c for c in cards if c["alert"]]
        sch = self.schedule(now)
        out = {"day": day, "latest": max((c["notify_id"] or 0 for c in alerting), default=0),
               "unseen": sum(1 for c in alerting if c["unseen"]),
               "bullish": sum(1 for c in alerting if c["sentiment"] in ("bullish", "mixed")),
               "bearish": sum(1 for c in alerting if c["sentiment"] in ("bearish", "mixed")),
               "updated": self.last["time"] if self.last else None, "next": sch["next"], "active": sch["active"],
               "problem": bool(self.rule_errors) or bool(self.last and not self.last.get("ok"))}
        self._brief = (key, _time.monotonic(), out)
        return out

    def mark_seen(self, ids: list[int] | None = None, day: str | None = None) -> int:
        now = self.now().strftime(TS)
        with self._data:
            if ids is None:
                day = day or view_day(self.now()).isoformat()
                ids = [i for (s, d), lst in self._cards.items() if d == day for i in lst]
            chosen = [self.items[i] for i in ids if i in self.items and self.items[i].get("seen_at") is None]
            for it in chosen:
                it["seen_at"] = now
            if chosen:
                self.version += 1
        if chosen and self.store is not None:
            try:
                self.store.mark_announcements_seen([it["id"] for it in chosen], now)
            except Exception as exc:
                log.warning("Couldn't save which announcements were read: %s", exc)
        return len(chosen)
