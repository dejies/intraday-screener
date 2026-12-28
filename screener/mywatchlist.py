"""My watchlist: your own list of stocks to follow, separate from watchlist.csv (the stocks the screener scans).

Stocks are added and removed from the dashboard (the ☆ on a stock's chart panel, on an Announcements card, or
the box in the My watchlist window) and saved in data/my_watchlist.json, so every browser and the app window
see the same list. Any listed NSE stock can be on it, also one the screener doesn't scan.

The violet "My watchlist" window collects the news about these stocks from what the app already reads, so
nothing extra is downloaded:

- NSE filings (screener/announcements.py): every one that isn't routine, bullish or bearish of any strength,
  "watch" and "other" too, inside or outside your price band;
- headlines from the news feeds (screener/news.py) that name the company: the company name without
  "Limited", the symbol in capitals (TATAMOTORS), or the words you set for the stock (e.g. "TCS", "L&T").

An item is new when the app first saw it after you added the stock and after you last marked the window read;
a new one flashes the window, opens it and plays its own chime (static/js/mywatchlist.js).
Nothing here places orders or calls Dhan.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time as _time
from datetime import datetime, timedelta
from pathlib import Path

from . import clock

log = logging.getLogger("screener.mywatchlist")

TS = "%Y-%m-%d %H:%M:%S"
MAX_WORDS = 8                    # news words per stock
WORD_MAX_LEN = 40
_SUFFIX = re.compile(r"[\s,.]*\b(limited|ltd\.?|pvt\.?|private)\s*$", re.I)
_SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")


def default_words(company: str | None) -> list[str]:
    """The company name as headlines write it: "Tata Motors Limited" -> ["Tata Motors"]; "Maruti Suzuki India
    Limited" -> also "Maruti Suzuki" (but "Bank of India" stays whole)."""
    name = re.sub(r"^the\s+(?=\S+\s)", "", (company or "").strip(), flags=re.I)      # headlines write "Federal Bank"
    while True:
        short = _SUFFIX.sub("", name).strip(" ,.")
        if short == name:
            break
        name = short
    if not name:
        return []
    out = [name]
    words = name.split()
    if len(words) >= 3 and words[-1].lower() in ("india", "(india)") and words[-2].lower() not in ("of", "for", "in", "and", "&"):
        out.append(" ".join(words[:-1]))
    return out


def clean_words(words) -> list[str]:
    """User-entered news words: a list or a comma-separated string; trimmed, de-duplicated, length-limited."""
    if isinstance(words, str):
        words = words.split(",")
    out, seen = [], set()
    for w in words or []:
        w = re.sub(r"\s+", " ", str(w)).strip()[:WORD_MAX_LEN]
        if len(w) >= 2 and w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return out[:MAX_WORDS]


def _term(word: str, case: bool) -> str:
    return r"(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])" if case else \
        r"(?i:(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9]))"


def news_matcher(symbol: str, words: list[str]):
    """A regex for headlines about the stock: the symbol in capitals as a whole word (3+ characters, so "LT"
    or "IT" never match ordinary text) and each word or name, any case, as whole words."""
    parts = [_term(w, False) for w in words if w]
    if len(symbol) >= 3:
        parts.append(_term(symbol, True))
    return re.compile("|".join(parts)) if parts else None


class MyWatchlist:
    def __init__(self, cfg, path: Path, listing=None, announce=None, news=None, price_fn=None, now_fn=clock.now_ist):
        self.cfg, self.path = cfg, Path(path)
        self.listing, self.announce, self.news, self.price_fn, self.now = listing, announce, news, price_fn, now_fn
        self._lock = threading.RLock()
        self.stocks: dict[str, dict] = {}            # symbol -> {"added": ts, "words": [..] or None (= default)}
        self.read_at: str | None = None
        self.version = 0
        self._cache: tuple | None = None
        self._load()

    # ------------------------------------------------------------ the list
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("Ignoring %s: %s", self.path, exc)
            return
        for s in (data or {}).get("stocks") or []:
            sym = str((s or {}).get("symbol") or "").upper()
            if _SYMBOL.match(sym):
                words = s.get("words")
                self.stocks[sym] = {"added": str(s.get("added") or ""), "words": clean_words(words) if words is not None else None,
                                    "read_at": s.get("read_at") if isinstance(s.get("read_at"), str) else None,
                                    **{k: s[k] for k, t in (("notes", str), ("tags", list), ("alerts", dict)) if isinstance(s.get(k), t)}}
        self.read_at = (data or {}).get("read_at")

    def _save(self) -> None:
        data = {"version": 1, "read_at": self.read_at,
                "stocks": [{"symbol": s, **v} for s, v in self.stocks.items()]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)                   # atomic: never a half-written file
        self.version += 1

    def symbols(self) -> list[str]:
        with self._lock:
            return list(self.stocks)

    def company(self, sym: str) -> str | None:
        rows = getattr(self.listing, "rows", None) or {}
        return (rows.get(sym) or {}).get("company")

    def words(self, sym: str) -> list[str]:
        w = self.stocks.get(sym, {}).get("words")
        return list(w) if w is not None else default_words(self.company(sym))

    def add(self, symbol: str) -> dict:
        sym = str(symbol or "").strip().upper()
        rows = getattr(self.listing, "rows", None) or {}
        if not _SYMBOL.match(sym) or (rows and sym not in rows):
            raise ValueError(f"{sym or 'that'} is not a listed NSE stock (watchlist.csv)")
        with self._lock:
            if sym not in self.stocks:
                if len(self.stocks) >= int(getattr(self.cfg, "MY_WATCHLIST_MAX", 100) or 100):
                    raise ValueError("My watchlist is full: remove a stock first")
                self.stocks[sym] = {"added": self.now().strftime(TS), "words": None, "read_at": None}
                self._save()
                log.info("My watchlist: added %s", sym)
        return self.view()

    def remove(self, symbol: str) -> dict:
        sym = str(symbol or "").strip().upper()
        with self._lock:
            if self.stocks.pop(sym, None) is not None:
                self._save()
                log.info("My watchlist: removed %s", sym)
        return self.view()

    def set_words(self, symbol: str, words) -> dict:
        sym = str(symbol or "").strip().upper()
        with self._lock:
            if sym not in self.stocks:
                raise ValueError(f"{sym} is not on My watchlist")
            w = clean_words(words)
            self.stocks[sym]["words"] = w if w else None          # empty = back to the company name
            self._save()
        return self.view()

    # ------------------------------------------------------------ notes, tags and alerts (Stock Discovery)
    def extras(self, symbol: str) -> dict:
        from .discovery.watch_alerts import DEFAULTS
        with self._lock:
            v = self.stocks.get(symbol) or {}
            return {"on_list": bool(v), "added": v.get("added"), "notes": v.get("notes") or "", "tags": list(v.get("tags") or []), "alerts": {**DEFAULTS, **(v.get("alerts") or {})}}

    def alerts_of(self, symbol: str) -> dict:
        with self._lock:
            return dict((self.stocks.get(symbol) or {}).get("alerts") or {})

    def set_extras(self, symbol: str, changes: dict) -> dict:
        """{"notes": text, "tags": [..] or "a, b", "alerts": {rule: on / threshold}}: only what is given changes."""
        from .discovery.watch_alerts import clean
        sym, new = str(symbol or "").strip().upper(), {}
        if "notes" in changes:
            new["notes"] = str(changes["notes"] or "").strip()[:2000]
        if "tags" in changes:
            new["tags"] = clean_words(changes["tags"])
        if "alerts" in changes:
            if not isinstance(changes["alerts"], dict):
                raise ValueError("alerts must be a list of conditions")
            new["alerts"] = clean(changes["alerts"])
        with self._lock:
            if sym not in self.stocks:
                raise ValueError(f"{sym or 'that'} is not on My watchlist")
            if "alerts" in new:
                new["alerts"] = {**(self.stocks[sym].get("alerts") or {}), **new["alerts"]}
            self.stocks[sym].update(new)
            self._save()
        return self.extras(sym)

    def mark_read(self, symbol: str | None = None) -> dict:
        """Everything read, or one stock's news (its news window closed)."""
        sym = str(symbol or "").strip().upper()
        with self._lock:
            if sym:
                if sym not in self.stocks:
                    raise ValueError(f"{sym} is not on My watchlist")
                self.stocks[sym]["read_at"] = self.now().strftime(TS)
            else:
                self.read_at = self.now().strftime(TS)
            self._save()
        return self.brief()

    def find(self, q: str, limit: int = 8) -> list[dict]:
        """Listed stocks for the add box: symbol prefix first, then company words."""
        q = re.sub(r"\s+", " ", str(q or "")).strip().lower()
        rows = getattr(self.listing, "rows", None) or {}
        if not q:
            return []
        starts, contains = [], []
        for sym, r in rows.items():
            name = (r.get("company") or "").lower()
            if sym.lower().startswith(q):
                starts.append((len(sym), sym))
            elif q in name or q in sym.lower():
                contains.append((name.find(q), sym))
        hits = [s for _, s in sorted(starts)] + [s for _, s in sorted(contains)]
        return [{"symbol": s, "company": rows[s].get("company"), "watched": s in self.stocks} for s in hits[:limit]]

    # ------------------------------------------------------------ the news about them
    def _filings(self, syms: set[str], since_day: str) -> list[dict]:
        a = self.announce
        if a is None or not syms:
            return []
        from .announcements import display_subject, fold
        rules = a.rules.by_id()
        with a._data:
            groups = [(sym, d, [a.items[i] for i in ids]) for (sym, d), ids in a._cards.items() if sym in syms and d >= since_day]
        out = []
        for sym, day, items in groups:
            for e in fold(items):
                if e["sentiment"] == "ignore":
                    continue
                members = [a.items[i] for i in e["members"] if i in a.items]
                first = min((m.get("fetched_at") or m["published"] for m in members), default=e["published"])
                labels = [rules[r].label for r in e.get("rules") or [] if r in rules and rules[r].sentiment != "ignore"]
                out.append({"id": f"f{e['first']}", "kind": "filing", "symbol": sym, "session_day": day,
                            "published": e["published"], "first_seen": first, "title": display_subject(e["subject"]), "text": e["text"],
                            "link": e["link"], "sentiment": e["sentiment"], "score": e.get("score", 0), "rules": labels,
                            "copies": len(e.get("copies") or []), "source": "NSE filing"})
        return out

    def _headlines(self, syms: list[str], since: str) -> list[dict]:
        n = self.news
        if n is None or not syms:
            return []
        matchers = [(s, news_matcher(s, self.words(s))) for s in syms]
        matchers = [(s, m) for s, m in matchers if m is not None]
        with n._data:
            stories = [dict(v) for v in n.items.values() if v["published"] >= since and not v.get("dup_of")]
        out = []
        for st in stories:
            text = f"{st.get('title', '')} {st.get('summary', '')}"
            for sym, m in matchers:
                hit = m.search(text)
                if hit:
                    nid = hashlib.sha1(f"{st['link']}|{sym}".encode("utf-8")).hexdigest()[:12]
                    out.append({"id": f"n{nid}", "kind": "news", "symbol": sym,
                                "published": st["published"], "first_seen": st.get("fetched_at") or st["published"],
                                "title": st.get("title", ""), "text": st.get("summary", ""), "link": st["link"],
                                "sentiment": "", "source": st.get("source", ""), "matched": hit.group(0)})
        return out

    def items(self, now: datetime | None = None) -> list[dict]:
        """Filings and headlines about the stocks of the last MY_WATCHLIST_DAYS days, newest first; cached until
        the list, the filings or the news change (or 15 s)."""
        now = now or self.now()
        days = max(1, int(getattr(self.cfg, "MY_WATCHLIST_DAYS", 3) or 3))
        n = self.news
        key = (self.version, getattr(self.announce, "version", None), len(getattr(n, "items", {}) or {}),
               getattr(n, "last_fetch", None), now.date(), days)
        if self._cache and self._cache[0] == key and _time.monotonic() - self._cache[1] < 15:
            return self._cache[2]
        with self._lock:
            syms = list(self.stocks)
            added = {s: v["added"] for s, v in self.stocks.items()}
            read = {s: max(self.read_at or "", v.get("read_at") or "") for s, v in self.stocks.items()}
        since = (now - timedelta(days=days)).strftime(TS)
        out = self._filings(set(syms), since[:10]) + self._headlines(syms, since)
        for it in out:
            fresh = it["first_seen"] > (added.get(it["symbol"]) or "")       # not what was there when you added it
            it["fresh"] = fresh
            it["unread"] = fresh and it["first_seen"] > read.get(it["symbol"], "")
            d = datetime.strptime(it["published"], TS)
            it["time"] = d.strftime("%H:%M") if d.date() == now.date() else d.strftime("%a %d %b %H:%M")
        out.sort(key=lambda x: (x["published"], x["id"]), reverse=True)
        self._cache = (key, _time.monotonic(), out)
        return out

    # ------------------------------------------------------------ for the dashboard
    def _stock(self, sym: str) -> dict:
        rows = getattr(self.listing, "rows", None) or {}
        price = None
        if self.price_fn is not None:
            try:
                price = self.price_fn(sym)
            except Exception as exc:
                log.debug("price for %s failed: %s", sym, exc)
        v = self.stocks.get(sym, {})
        return {"symbol": sym, "company": (rows.get(sym) or {}).get("company"), "sector": (rows.get(sym) or {}).get("sector"),
                "added": v.get("added"), "words": self.words(sym), "custom_words": v.get("words") is not None,
                "price": price, "in_scan": bool((price or {}).get("in_scan"))}

    def view(self) -> dict:
        items = self.items()
        with self._lock:
            stocks = [self._stock(s) for s in self.stocks]
        count, unread = {}, {}
        for it in items:
            count[it["symbol"]] = count.get(it["symbol"], 0) + 1
            unread[it["symbol"]] = unread.get(it["symbol"], 0) + bool(it["unread"])
        for s in stocks:
            s["items"], s["unread"] = count.get(s["symbol"], 0), unread.get(s["symbol"], 0)
        return {"stocks": stocks, "items": items, "unread": sum(1 for i in items if i["unread"]), "read_at": self.read_at,
                "days": max(1, int(getattr(self.cfg, "MY_WATCHLIST_DAYS", 3) or 3)),
                "max": int(getattr(self.cfg, "MY_WATCHLIST_MAX", 100) or 100),
                "sources": {"filings": self.announce is not None, "news": self.news is not None}}

    def brief(self) -> dict:
        """For the dashboard push: the symbols (for the ☆ buttons), the unread count, and the newest item's
        first-seen time (a later one means news arrived: the window flashes and chimes)."""
        items = self.items()
        fresh = [i for i in items if i["fresh"]]
        return {"symbols": self.symbols(), "unread": sum(1 for i in items if i["unread"]),
                "latest": max((i["first_seen"] for i in fresh), default=""), "items": len(items)}
