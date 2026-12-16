"""A shared budget for Dhan's Data API, so requests wait their turn instead of being refused.

Dhan's limits for the Data API (per account, from Dhan support, Dec 2026): 5 a second, 1,000 a minute,
10,000 an hour and 1,00,000 a day. Over any of them Dhan answers HTTP 429 / DH-904 and the request is lost.
The app, `history.py backfill`, `universe.py` and `backtest.py --fetch` all use the same account, so they
count their requests in one small SQLite file (data/dhan_usage.sqlite). Before each request:

* a window at its cap (REQUEST_BUDGET_FRACTION, 90% of Dhan's limit by default) makes the request wait until
  the window has room again, instead of sending it to be refused;
* "background" work (the nightly backfill) only uses REQUEST_BACKGROUND_FRACTION of each window and at most
  REQUEST_BACKGROUND_DAY_MAX requests a day, so it never takes the room the screener needs;
* "interactive" requests (a chart someone opened) may go up to INTERACTIVE_FRACTION, so the screener's own
  work filling its share never keeps them waiting; they are a handful a minute;
* after a refusal every process pauses together (2 s; each further refusal with no request getting through
  in between doubles it, up to REQUEST_PAUSE_MAX_SECONDS; back to 2 s as soon as a request goes through, or
  after two quiet minutes), honouring Dhan's Retry-After when it sends one.

The second and minute windows slide (exact request times); the hour counts the last 61 whole minutes (a
little over an hour, so never under-counted); the day is the IST calendar day (Dhan doesn't say when its
day starts). The file holds counts and times only: no token, no symbols, nothing about orders.
"""
from __future__ import annotations

import logging
import random
import sqlite3
import threading
import time as _time
from contextlib import contextmanager
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from . import clock

log = logging.getLogger(__name__)

DHAN_LIMITS = {"second": 5, "minute": 1000, "hour": 10000, "day": 100000}
WINDOWS = ("second", "minute", "hour", "day")
PAUSE_START_SECONDS = 2.0
CALM_SECONDS = 120               # no refusal for this long: the next pause starts again from PAUSE_START_SECONDS
SLEEP_CHUNK = 5.0                # a waiting request rechecks at least this often (a stop, a pause ended early)
INTERACTIVE_FRACTION = 0.98      # a chart someone is waiting for may use Dhan's limits up to here
FILE_NAME = "dhan_usage.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS recent (t REAL NOT NULL);
CREATE INDEX IF NOT EXISTS recent_t ON recent (t);
CREATE TABLE IF NOT EXISTS minutes (m INTEGER PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0, bg INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS days (d TEXT PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0, bg INTEGER NOT NULL DEFAULT 0,
                                 refused INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS refusals (t REAL NOT NULL);
CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v REAL);
"""


class BudgetWait(RuntimeError):
    """A request was not sent: the wait for room would pass `max_wait`, or the caller stopped."""

    is_auth = False
    is_rate_limit = True

    def __init__(self, message: str, wait: float = 0.0, reason: str | None = None):
        super().__init__(message)
        self.wait = wait
        self.reason = reason


def _clock_text(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=clock.IST).strftime("%H:%M:%S")


class RequestBudget:
    """Counts Dhan Data API requests in a file shared by every process on this computer, and paces them.

    acquire() before each request (waits until every window has room, then counts it);
    refused() after a 429 (starts the shared pause); status() for the dashboard."""

    def __init__(self, path: Path | str, limits: dict | None = None, fraction: float = 0.9,
                 background_fraction: float = 0.7, background_day_max: int = 35000, pause_max: float = 60.0,
                 now_fn=_time.time, sleep_fn=_time.sleep, rng: random.Random | None = None):
        self.path = Path(path) if str(path) != ":memory:" else path
        self._now = now_fn
        self._sleep = sleep_fn
        self._rng = rng or random.Random()
        self._lock = threading.Lock()
        self._last_prune = 0.0
        self._last_wait_log = 0.0
        self.waited_s = 0.0                     # this process: total time requests waited for room
        self.waits = 0                          # this process: requests that had to wait
        self._backoff_seen = 0.0                # the shared backoff as last read (succeeded() resets it)
        self.configure(limits=limits or DHAN_LIMITS, fraction=fraction, background_fraction=background_fraction,
                       background_day_max=background_day_max, pause_max=pause_max)
        self.db = self._open()

    # ------------------------------------------------------------------ setup
    def configure(self, limits: dict | None = None, fraction: float | None = None,
                  background_fraction: float | None = None, background_day_max: int | None = None,
                  pause_max: float | None = None) -> None:
        if limits is not None:
            self.limits = {w: max(1, int(limits.get(w, DHAN_LIMITS[w]))) for w in WINDOWS}
        if fraction is not None:
            self.fraction = min(1.0, max(0.1, float(fraction)))
        if background_fraction is not None:
            self.background_fraction = min(1.0, max(0.05, float(background_fraction)))
        if background_day_max is not None:
            self.background_day_max = max(0, int(background_day_max))
        if pause_max is not None:
            self.pause_max = max(PAUSE_START_SECONDS, float(pause_max))

    @classmethod
    def from_config(cls, cfg, path: Path | str | None = None, **kw) -> "RequestBudget":
        return cls(path or Path(getattr(cfg, "DATA_DIR", "data")) / FILE_NAME, **settings_from(cfg), **kw)

    def _open(self) -> sqlite3.Connection:
        target = self.path
        try:
            if target != ":memory:":
                Path(target).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(str(target), timeout=10, isolation_level=None, check_same_thread=False)
            db.execute("PRAGMA busy_timeout = 10000")
            if target != ":memory:":
                db.execute("PRAGMA journal_mode = WAL")
                db.execute("PRAGMA synchronous = NORMAL")   # counts only: no disk flush per request needed
            db.executescript(SCHEMA)
            return db
        except (sqlite3.Error, OSError) as exc:  # never stop the app over its bookkeeping
            log.warning("Dhan request budget: can't use %s (%s); counting in memory, for this process only",
                        target, exc)
            self.path = ":memory:"
            db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            db.executescript(SCHEMA)
            return db

    def close(self) -> None:
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------------ caps
    def caps(self, background: bool = False, interactive: bool = False) -> dict[str, int]:
        if background:
            f = min(self.background_fraction, self.fraction)
        elif interactive:
            f = max(self.fraction, INTERACTIVE_FRACTION)
        else:
            f = self.fraction
        return {w: max(1, int(self.limits[w] * f)) for w in WINDOWS}

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _day(epoch: float) -> str:
        return datetime.fromtimestamp(epoch, tz=clock.IST).date().isoformat()

    @staticmethod
    def _next_midnight(epoch: float) -> float:
        d = datetime.fromtimestamp(epoch, tz=clock.IST).date() + timedelta(days=1)
        return datetime.combine(d, dtime(), tzinfo=clock.IST).timestamp()

    def _state(self, db, key: str) -> float:
        row = db.execute("SELECT v FROM state WHERE k = ?", (key,)).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    @staticmethod
    def _set_state(db, key: str, value: float) -> None:
        db.execute("INSERT INTO state (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))

    def _counts(self, db, now: float) -> dict:
        second = db.execute("SELECT COUNT(*) FROM recent WHERE t > ?", (now - 1.0,)).fetchone()[0]
        minute = db.execute("SELECT COUNT(*) FROM recent WHERE t > ?", (now - 60.0,)).fetchone()[0]
        cur = int(now // 60)
        hour = db.execute("SELECT COALESCE(SUM(n), 0) FROM minutes WHERE m >= ?", (cur - 60,)).fetchone()[0]
        row = db.execute("SELECT n, bg, refused FROM days WHERE d = ?", (self._day(now),)).fetchone() or (0, 0, 0)
        return {"second": int(second), "minute": int(minute), "hour": int(hour), "day": int(row[0]),
                "day_bg": int(row[1]), "day_refused": int(row[2])}

    def _wait_needed(self, db, now: float, background: bool,
                     interactive: bool = False) -> tuple[float, str | None, dict]:
        """(seconds until this request may go, which window holds it, the counts)."""
        counts = self._counts(db, now)
        caps = self.caps(background, interactive)
        wait, why = 0.0, None

        def hold(w: float, reason: str):
            nonlocal wait, why
            if w > wait:
                wait, why = w, reason
        paused = self._state(db, "paused_until") - now
        self._backoff_seen = self._state(db, "backoff")
        if paused > 0:
            hold(paused, "pause")
        for name, span in (("second", 1.0), ("minute", 60.0)):
            n = counts[name]
            if n >= caps[name]:
                # the request that has to leave the window before there's room for one more
                row = db.execute("SELECT t FROM recent WHERE t > ? ORDER BY t LIMIT 1 OFFSET ?",
                                 (now - span, n - caps[name])).fetchone()
                hold((row[0] + span - now) if row else span, name)
        if counts["hour"] >= caps["hour"]:
            cur = int(now // 60)
            over = counts["hour"] - caps["hour"] + 1
            for m, n in db.execute("SELECT m, n FROM minutes WHERE m >= ? ORDER BY m", (cur - 60,)):
                over -= n
                if over <= 0:
                    hold((m + 61) * 60 - now, "hour")
                    break
        if counts["day"] >= caps["day"] or (background and counts["day_bg"] >= self.background_day_max):
            hold(self._next_midnight(now) - now, "day")
        return wait, why, counts

    def _record(self, db, now: float, background: bool) -> None:
        bg = 1 if background else 0
        db.execute("INSERT INTO recent (t) VALUES (?)", (now,))
        db.execute("INSERT INTO minutes (m, n, bg) VALUES (?, 1, ?) "
                   "ON CONFLICT(m) DO UPDATE SET n = n + 1, bg = bg + excluded.bg", (int(now // 60), bg))
        db.execute("INSERT INTO days (d, n, bg) VALUES (?, 1, ?) "
                   "ON CONFLICT(d) DO UPDATE SET n = n + 1, bg = bg + excluded.bg", (self._day(now), bg))
        db.execute("DELETE FROM recent WHERE t < ?", (now - 61.0,))
        if now - self._last_prune > 600:
            self._last_prune = now
            db.execute("DELETE FROM minutes WHERE m < ?", (int(now // 60) - 2 * 1440,))
            db.execute("DELETE FROM refusals WHERE t < ?", (now - 86400.0,))
            db.execute("DELETE FROM days WHERE d < ?", (self._day(now - 60 * 86400),))

    @contextmanager
    def _tx(self):
        db = self.db
        db.execute("BEGIN IMMEDIATE")              # one writer at a time, across processes too
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    # ------------------------------------------------------------------ the API
    def acquire(self, background: bool = False, max_wait: float | None = None,
                cancel: threading.Event | None = None, interactive: bool = False) -> float:
        """Wait until a request fits in every window (and no shared pause is on), then count it.
        Returns the seconds waited. Raises BudgetWait when the wait would pass `max_wait` or `cancel` is set.
        `interactive`: someone is waiting for it (a chart): may use the reserve above the screener's share."""
        start = self._now()
        while True:
            if cancel is not None and cancel.is_set():
                raise BudgetWait("stopped while waiting for Dhan's request limit", 0.0, "stopped")
            try:
                with self._lock, self._tx() as db:
                    now = self._now()
                    wait, why, counts = self._wait_needed(db, now, background, interactive)
                    if wait <= 0:
                        self._record(db, now, background)
                        waited = now - start
                        if waited > 0.05:
                            self.waits += 1
                            self.waited_s += waited
                        return waited
            except sqlite3.Error as exc:        # a locked or broken file: send the request, don't block the app
                log.warning("Dhan request budget unavailable (%s); request sent uncounted", exc)
                return 0.0
            waited = self._now() - start
            if max_wait is not None and waited + wait > max_wait:
                raise BudgetWait(f"Dhan's request limit is busy ({self._why_text(why, counts, background, interactive)}; "
                                 f"room again in {wait:,.0f} s)", wait, why)
            self._log_wait(why, wait, counts, background)
            step = min(wait, SLEEP_CHUNK)
            if cancel is not None:
                if cancel.wait(step):
                    continue
            else:
                self._sleep(step)

    def succeeded(self) -> None:
        """A request went through: the next refusal pauses 2 s again, not the grown pause (Dhan refusing only
        some requests shouldn't stall everything for a minute each time)."""
        if self._backoff_seen <= 0:
            return
        self._backoff_seen = 0.0
        try:
            with self._lock, self._tx() as db:
                db.execute("UPDATE state SET v = 0 WHERE k = 'backoff' AND v > 0")
        except sqlite3.Error as exc:
            log.debug("Dhan request budget: could not reset the pause: %s", exc)

    def refused(self, retry_after: float | None = None) -> float:
        """Dhan refused a request for its rate limit: pause every process. Returns the pause in seconds.
        A refusal while a pause is already on (a request sent before it started) doesn't lengthen it."""
        try:
            with self._lock, self._tx() as db:
                now = self._now()
                db.execute("INSERT INTO refusals (t) VALUES (?)", (now,))
                db.execute("INSERT INTO days (d, refused) VALUES (?, 1) "
                           "ON CONFLICT(d) DO UPDATE SET refused = refused + 1", (self._day(now),))
                paused_until = self._state(db, "paused_until")
                self._set_state(db, "last_refusal", now)
                if now < paused_until:
                    return paused_until - now
                backoff = self._state(db, "backoff")
                if now - paused_until > CALM_SECONDS:  # calm since the last pause ended: start small again
                    backoff = 0.0
                backoff = min(self.pause_max, max(PAUSE_START_SECONDS, backoff * 2))
                pause = backoff * self._rng.uniform(0.8, 1.2)
                if retry_after:
                    pause = max(pause, min(float(retry_after), 3600.0))
                self._set_state(db, "backoff", backoff)
                self._set_state(db, "paused_until", now + pause)
        except sqlite3.Error as exc:
            log.warning("Dhan request budget unavailable (%s); pausing this request only", exc)
            return PAUSE_START_SECONDS
        log.warning("Dhan refused a request (rate limit): every Dhan data request pauses %.0f s", pause)
        return pause

    # ------------------------------------------------------------------ status
    def _why_text(self, why: str | None, counts: dict, background: bool, interactive: bool = False) -> str:
        caps = self.caps(background, interactive)
        if why == "pause":
            return "paused after Dhan refused a request"
        if why == "day" and background and counts.get("day_bg", 0) >= self.background_day_max:
            return f"background share of today used: {counts['day_bg']:,} of {self.background_day_max:,}"
        if why in caps:
            return f"{counts[why]:,} of {caps[why]:,} this {why}"
        return "waiting"

    def _log_wait(self, why, wait: float, counts: dict, background: bool) -> None:
        if why in (None, "second") or wait < 2:
            return
        now = self._now()
        if now - self._last_wait_log < 60:
            return
        self._last_wait_log = now
        log.info("Dhan request budget: %s%s; requests wait until about %s", "background " if background else "",
                 self._why_text(why, counts, background), _clock_text(now + wait))

    def status(self) -> dict:
        try:
            with self._lock:
                now = self._now()
                db = self.db
                fg_wait, fg_why, counts = self._wait_needed(db, now, False)
                bg_wait, bg_why, _ = self._wait_needed(db, now, True)
                paused = max(0.0, self._state(db, "paused_until") - now)
                last_ref = self._state(db, "last_refusal")
                refused_hour = db.execute("SELECT COUNT(*) FROM refusals WHERE t > ?", (now - 3600,)).fetchone()[0]
                refused_10m = db.execute("SELECT COUNT(*) FROM refusals WHERE t > ?", (now - 600,)).fetchone()[0]
                sent_10m = db.execute("SELECT COALESCE(SUM(n), 0) FROM minutes WHERE m >= ?",
                                      (int(now // 60) - 9,)).fetchone()[0]
                days = [{"day": d, "requests": n, "background": bg, "refused": r} for d, n, bg, r in db.execute(
                    "SELECT d, n, bg, refused FROM days ORDER BY d DESC LIMIT 7")]
        except sqlite3.Error as exc:
            return {"available": False, "reason": str(exc)}
        caps = self.caps(False)
        used = {w: counts[w] for w in WINDOWS}
        pct = max(used[w] / caps[w] for w in ("minute", "hour", "day"))
        return {
            "available": True, "limits": dict(self.limits), "caps": caps, "background_caps": self.caps(True),
            "fraction": self.fraction, "background_fraction": self.background_fraction,
            "background_day_max": self.background_day_max, "used": used, "background_today": counts["day_bg"],
            "pct": round(100 * pct, 1),
            "holding": fg_why if fg_wait > 0 else None,
            "resume_at": _clock_text(now + fg_wait) if fg_wait > 0 else None,
            "wait_s": round(fg_wait, 1) if fg_wait > 0 else 0,
            "background_holding": bg_why if bg_wait > 0 else None,
            "background_resume_at": _clock_text(now + bg_wait) if bg_wait > 0 else None,
            "paused_s": round(paused, 1),
            "refused_today": counts["day_refused"], "refused_hour": int(refused_hour),
            "sent_10m": int(sent_10m), "refused_10m": min(int(refused_10m), int(sent_10m)),
            "last_refusal": _clock_text(last_ref) if last_ref else None,
            "waits": self.waits, "waited_s": round(self.waited_s, 1),
            "days": days, "file": FILE_NAME if self.path != ":memory:" else "memory (file unavailable)",
        }


def settings_from(cfg) -> dict:
    """The budget's settings from the app config (config.py + data/settings.json)."""
    return {"limits": dict(getattr(cfg, "DATA_API_LIMITS", DHAN_LIMITS)),
            "fraction": float(getattr(cfg, "REQUEST_BUDGET_FRACTION", 0.9)),
            "background_fraction": float(getattr(cfg, "REQUEST_BACKGROUND_FRACTION", 0.7)),
            "background_day_max": int(getattr(cfg, "REQUEST_BACKGROUND_DAY_MAX", 35000)),
            "pause_max": float(getattr(cfg, "REQUEST_PAUSE_MAX_SECONDS", 60))}


_shared: dict[str, RequestBudget] = {}
_shared_lock = threading.Lock()


def shared(cfg, path: Path | str | None = None) -> RequestBudget:
    """One budget per file per process (every Dhan client in the process shares its lock), with the
    settings from `cfg` applied."""
    p = str(path or Path(getattr(cfg, "DATA_DIR", "data")) / FILE_NAME)
    with _shared_lock:
        b = _shared.get(p)
        if b is None:
            b = _shared[p] = RequestBudget(p, **settings_from(cfg))
        else:
            b.configure(**settings_from(cfg))
        return b
