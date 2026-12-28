"""History backfill: download missing Dhan candles into data/market.sqlite, by hand or every night.

`run_backfill` does the work for `python history.py backfill` and for the nightly run inside the app.
It is incremental (only what the coverage table doesn't have yet) and every request goes through the
shared Dhan request budget (screener/dhan_budget.py), as "background" work: it uses a smaller share of
Dhan's limits than the screener, so it never takes the room the live scan needs.

BackfillScheduler (started by app.py in live mode):

* runs once in each BACKFILL_START-BACKFILL_STOP window (default 21:00-08:00 IST) after a trading day:
  a weekend or holiday night with nothing new is skipped;
* a start missed while the app was off runs as soon as the app is up, if still inside the window;
* a run still going at BACKFILL_STOP stops (what it fetched is saved) and continues the next night;
* series Dhan refused for its rate limit are tried again at the end of the run; if some are still
  missing, the run is retried every RETRY_MINUTES, up to RETRIES times a night.

Nothing here places orders or touches the access token (it only reads the current one from the config).
"""
from __future__ import annotations

import json
import logging
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Callable

from . import clock

log = logging.getLogger(__name__)

TS = "%Y-%m-%d %H:%M:%S"
TICK_SECONDS = 30
RETRY_MINUTES = 15
RETRIES = 3                      # runs per night (the first + 2 retries) while series are still missing
REFUSED_PASSES = 2               # extra passes, within one run, over series Dhan refused for its rate limit
MAX_INTRADAY_DAYS = 5 * 365      # Dhan serves about 5 years of intraday history
DAILY_FINAL_AFTER = timedelta(hours=2, minutes=30)   # after the close, the day's daily candle is final


# ----------------------------------------------------------------------------- what to download
def stock_series(ids: dict[str, str]) -> list[tuple]:
    return [(s, "NSE_EQ", "EQUITY", str(sid)) for s, sid in ids.items()]


def index_series(cfg, store, benchmark: bool = True, sector_indices: bool = True) -> list[tuple]:
    """NIFTY 50 and the NSE sector indices in sector_indices.csv (sector RS in the dashboard and backtests)."""
    out = []
    if benchmark:
        b = cfg.BENCHMARK
        store.upsert_instruments({b["name"]: str(b["security_id"])}, segment=b["segment"])
        out.append((b["name"], b["segment"], b["instrument"], str(b["security_id"])))
    path = Path(getattr(cfg, "SECTOR_INDEX_FILE", ""))
    if sector_indices and path.is_file():
        from .relative_strength import load_sector_map
        idx = {bm.name: bm.security_id for bm in load_sector_map(path).values() if bm.kind == "index"}
        store.upsert_instruments(idx, segment="IDX_I")
        out += [(name, "IDX_I", "INDEX", str(sid)) for name, sid in idx.items()]
    return out


def estimate_requests(n_series: int, days: int, intervals) -> int:
    """Requests for a first run (re-runs only fetch what is missing: ~1 per series and candle size)."""
    return n_series * (1 + sum(-(-days // 89) for _ in intervals))


# ----------------------------------------------------------------------------- the work
def daily_final(now: datetime, calendar=None) -> tuple:
    """(the last session whose daily candle is final by `now`, i.e. DAILY_FINAL_AFTER past its close;
    00:00 of the trading day after it). Nothing trades in between, so daily candles stored up to that
    00:00 are everything the next 09:00 daily-history load asks for."""
    if calendar is None:
        from .market_calendar import get_calendar
        calendar = get_calendar()
    today = now.date()
    times = calendar.session_times(today)
    if times is not None and now >= datetime.combine(today, times[1]) + DAILY_FINAL_AFTER:
        last = today
    else:
        last = calendar.previous_trading_day(today)
    return last, datetime.combine(calendar.next_trading_day(last), dtime())


def run_backfill(client, series: list[tuple], *, days: int, daily_days: int, intervals=(5,), workers: int = 2,
                 now: datetime | None = None, progress: Callable[[dict], None] | None = None,
                 stop: threading.Event | None = None, token_fn: Callable[[], str] | None = None,
                 refused_passes: int = REFUSED_PASSES, calendar=None) -> dict:
    """Download what is missing for every series: daily candles for `daily_days`, and `intervals`-minute
    candles for `days`. `client` is a CachedClient over a DhanClient. `progress(event)` gets one event per
    series ({done, total, name, parts | error, refused}). Stops early (keeping what it fetched) when `stop`
    is set or Dhan rejects the credentials. Never raises for one series' error.

    Once the last session's daily candle is final (see daily_final), daily candles are fetched up to the
    next trading day, so the screener's 09:00 daily-history load finds them all in the database."""
    from .cache import DAILY_CHUNK, INTRADAY_CHUNK
    from .dhan_client import DhanError
    from .store import DAILY

    stop = stop or threading.Event()
    days = min(int(days), MAX_INTRADAY_DAYS)
    now = now or client.now()
    intraday_from = datetime.combine((now - timedelta(days=days)).date(), dtime(9, 0))
    daily_from = datetime.combine((now - timedelta(days=int(daily_days))).date(), dtime())
    daily_to = datetime.combine(now.date(), dtime())
    expect = None
    if hasattr(client, "daily_sync"):
        expect, upto = daily_final(now, calendar)
        daily_to = max(daily_to, upto)               # e.g. at 21:00: up to the next trading day's 00:00
    client.repair = True                             # candles stored before 28-Dec-2026: once per series (see cache.REPAIR_FROM)
    inner = getattr(client, "inner", client)
    t0, fetches0 = _time.monotonic(), getattr(client, "fetches", 0)
    lock = threading.Lock()
    out = {"series": len(series), "done": 0, "bars": 0, "failed": {}, "refused": [], "auth": None}
    auth_failed = threading.Event()

    def one(item):
        name, seg, inst, sid = item
        if stop.is_set() or auth_failed.is_set():
            return
        if token_fn is not None and hasattr(inner, "set_token"):
            tok = token_fn()
            if tok and getattr(inner, "session", None) is not None and inner.session.headers.get("access-token") != tok:
                inner.set_token(tok)                    # renewed by the app's token manager meanwhile
        parts, got = [], 0
        try:
            if hasattr(client, "daily_sync"):
                n = client.daily_sync(sid, daily_from.date(), daily_to.date(), seg, inst, expect=expect)
            else:
                n = client.sync(seg, sid, DAILY, daily_from, daily_to,
                                lambda a, b: inner.daily_candles(sid, a.date(), b.date(), seg, inst), DAILY_CHUNK)
            parts.append(f"daily +{n}")
            got += n
            for iv in intervals:
                n = client.sync(seg, sid, str(iv), intraday_from, now,
                                lambda a, b, iv=iv: inner.intraday_candles(sid, a, b, iv, seg, inst), INTRADAY_CHUNK)
                parts.append(f"{iv}m +{n}")
                got += n
        except DhanError as exc:
            if exc.is_rate_limit and stop.is_set():
                return                                   # stopped while waiting for room: not a failure
            with lock:
                if exc.is_rate_limit:
                    out["refused"].append(item)          # tried again at the end of the run
                else:
                    out["failed"][name] = str(exc)
                    out["done"] += 1
                event = {"done": out["done"], "total": len(series), "name": name, "error": str(exc),
                         "refused": exc.is_rate_limit}
            if exc.is_auth:
                out["auth"] = str(exc)
                auth_failed.set()
            if progress:
                progress(event)
            return
        with lock:
            out["done"] += 1
            out["bars"] += got
            event = {"done": out["done"], "total": len(series), "name": name, "parts": parts}
        if progress:
            progress(event)

    todo = list(series)
    for p in range(1 + max(0, refused_passes)):
        if p:
            if progress:
                progress({"note": f"trying again {len(todo)} series Dhan refused for its rate limit"})
            out["refused"] = []
        if max(1, workers) == 1:
            for item in todo:
                one(item)
        else:
            with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="backfill") as pool:
                list(pool.map(one, todo))
        todo = list(out["refused"])
        if not todo or stop.is_set() or auth_failed.is_set():
            break
    for name, *_ in out["refused"]:
        out["failed"][name] = "refused for Dhan's rate limit (tried again; re-run to fetch it)"
    out["refused"] = [x[0] for x in out["refused"]]
    out["stopped"] = stop.is_set()
    out["calls"] = getattr(client, "fetches", 0) - fetches0
    out["seconds"] = round(_time.monotonic() - t0, 1)
    return out


# ----------------------------------------------------------------------------- the nightly schedule
def _parse_hhmm(value) -> dtime | None:
    try:
        h, m = str(value).split(":")
        return dtime(int(h), int(m))
    except (ValueError, TypeError):
        return None


def _dt(text) -> datetime | None:
    try:
        return datetime.strptime(str(text), TS)
    except (TypeError, ValueError):
        return None


def _minutes(seconds) -> str:
    s = float(seconds or 0)
    return f"{s / 60:,.0f} min" if s >= 90 else f"{s:,.0f} s"


class BackfillScheduler:
    """Runs run_backfill once a night for the stocks the screener follows, and reports its status.

    `client_factory() -> CachedClient` builds a background Dhan client sharing the app's store and request
    budget; `ids_fn() -> {symbol: security id}` is the screener's current list; `ready_fn()` is False until
    the screener has its list."""

    def __init__(self, cfg, *, store=None, client_factory: Callable | None = None, ids_fn: Callable | None = None,
                 engine=None, ready_fn: Callable[[], bool] | None = None, run_fn: Callable | None = None,
                 budget=None, now_fn=clock.now_ist, state_path: Path | None = None, calendar=None):
        self.cfg = cfg
        self.store = store
        self.client_factory = client_factory
        self.ids_fn = ids_fn or (lambda: {})
        self.engine = engine
        self.ready_fn = ready_fn or (lambda: True)
        self.budget = budget
        self.now = now_fn
        self._run_fn = run_fn or self._default_run
        self._calendar = calendar
        self.state_path = Path(state_path or Path(getattr(cfg, "DATA_DIR", "data")) / "backfill.json")
        self.state = self._load_state()          # last_ok, last_try, slot, tries, last (summary)
        self.busy = False
        self.progress: dict | None = None
        self._cancel = threading.Event()
        self._stop_at: datetime | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ settings
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "BACKFILL_ENABLED", False))

    def times(self) -> tuple[dtime, dtime] | None:
        a = _parse_hhmm(getattr(self.cfg, "BACKFILL_START", "21:00"))
        b = _parse_hhmm(getattr(self.cfg, "BACKFILL_STOP", "08:00"))
        if a is None or b is None or a == b:
            return None
        return a, b

    def _cal(self):
        if self._calendar is None:
            from .market_calendar import get_calendar
            return get_calendar()
        return self._calendar

    def window(self, now: datetime) -> tuple[datetime, datetime] | None:
        """The start-stop window `now` is in (it may cross midnight), or None."""
        t = self.times()
        if t is None:
            return None
        a, b = t
        for back in (0, 1):
            day = now.date() - timedelta(days=back)
            start = datetime.combine(day, a)
            stop = datetime.combine(day if b > a else day + timedelta(days=1), b)
            if start <= now < stop:
                return start, stop
        return None

    def next_start(self, now: datetime) -> datetime | None:
        t = self.times()
        if t is None:
            return None
        s = datetime.combine(now.date(), t[0])
        return s if s > now else s + timedelta(days=1)

    def next_stop(self, now: datetime) -> datetime | None:
        t = self.times()
        if t is None:
            return None
        s = datetime.combine(now.date(), t[1])
        return s if s > now else s + timedelta(days=1)

    def last_session_close(self, now: datetime) -> datetime | None:
        """End of the latest NSE session that has closed by `now`."""
        cal = self._cal()
        for back in range(0, 15):
            d = now.date() - timedelta(days=back)
            times = cal.session_times(d)
            if times is not None:
                close = datetime.combine(d, times[1])
                if close <= now:
                    return close
        return None

    # ------------------------------------------------------------------ state
    def _load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=2, default=str), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as exc:
            log.warning("Could not save the backfill status: %s", exc)

    # ------------------------------------------------------------------ decisions
    def decide(self, now: datetime) -> str | None:
        """Why a run should start now, or None. Doesn't change any state."""
        if not self.enabled():
            return None
        w = self.window(now)
        if w is None:
            return None
        start, _stop = w
        close = self.last_session_close(now)
        last_ok = _dt(self.state.get("last_ok"))
        if last_ok is not None and close is not None and last_ok >= close:
            return None                                   # nothing new since the last complete run
        slot = start.strftime(TS)
        tries = int(self.state.get("tries") or 0) if self.state.get("slot") == slot else 0
        if tries >= RETRIES:
            return None
        last_try = _dt(self.state.get("last_try"))
        if tries and last_try is not None and now - last_try < timedelta(minutes=RETRY_MINUTES):
            return None
        if tries:
            return f"retry {tries + 1} of {RETRIES} ({start:%H:%M})"
        if now - start <= timedelta(minutes=15):
            return f"scheduled {start:%H:%M}"
        return f"catch-up (window from {start:%H:%M})"

    # ------------------------------------------------------------------ run
    def tick(self, now: datetime | None = None) -> str | None:
        now = now or self.now()
        if self.busy:
            if self._stop_at is not None and now >= self._stop_at and not self._cancel.is_set():
                log.info("History backfill: %s reached, stopping (continues the next night)", f"{self._stop_at:%H:%M}")
                self._cancel.set()
            return None
        if not self.ready_fn():
            return None
        reason = self.decide(now)
        if reason:
            with self._lock:
                if self.busy:
                    return None
                self._start(reason, now)
        return reason

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception:                         # never let the thread die
                log.exception("backfill schedule check failed")
            stop.wait(TICK_SECONDS)
        self._cancel.set()                            # the app is stopping: a running backfill stops too

    def start(self, stop: threading.Event) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(stop,), daemon=True, name="backfill-schedule")
        t.start()
        return t

    def start_now(self, reason: str = "manual") -> bool:
        """Settings → History backfill → Run now. False if one is already running."""
        with self._lock:
            if self.busy:
                return False
            self._start(reason, self.now())
        return True

    def stop_now(self) -> bool:
        """Settings → History backfill → Stop: the run stops after the requests in flight."""
        if not self.busy:
            return False
        self._cancel.set()
        return True

    def _start(self, reason: str, now: datetime) -> None:
        self.busy = True                              # at once, so a second click or tick is refused
        self._cancel.clear()
        w = self.window(now)
        self._stop_at = w[1] if w else self.next_stop(now)
        threading.Thread(target=self.run_now, args=(reason, now), daemon=True, name="backfill").start()

    def run_now(self, reason: str = "manual", now: datetime | None = None) -> dict:
        """One backfill run, in the calling thread. Never raises."""
        now = now or self.now()
        self.busy = True
        scheduled = not reason.startswith("manual")
        w = self.window(now)
        if scheduled and w is not None:
            slot = w[0].strftime(TS)
            tries = int(self.state.get("tries") or 0) if self.state.get("slot") == slot else 0
            self.state.update(slot=slot, tries=tries + 1)
        self.state["last_try"] = now.strftime(TS)
        self._save_state()
        self.progress = {"done": 0, "total": None, "current": None, "started": now.strftime(TS), "refused": 0}
        log.info("History backfill starting (%s)", reason)
        try:
            res = self._run_fn(self._cancel, self._on_progress)
        except Exception as exc:                      # e.g. no credentials, a broken store
            log.exception("History backfill failed")
            res = {"error": str(exc) or type(exc).__name__}
        end = self.now()
        summary = self._summary(res, reason, now, end)
        if summary["ok"]:
            self.state.update(last_ok=end.strftime(TS), tries=0)
        self.state["last"] = summary
        self._save_state()
        self.progress = None
        self.busy = False
        self._stop_at = None
        log.info("History backfill (%s): %s", reason, summary["message"])
        self._alert(summary, end)
        return summary

    def _on_progress(self, event: dict) -> None:
        p = self.progress
        if p is None:
            return
        if "total" in event:
            p["total"] = event["total"]
            p["done"] = event["done"]
            p["current"] = event.get("name")
            if event.get("refused"):
                p["refused"] = p.get("refused", 0) + 1

    def _default_run(self, cancel: threading.Event, progress: Callable) -> dict:
        if self.client_factory is None or self.store is None:
            raise RuntimeError("no Dhan client or database")
        client = self.client_factory()
        inner = getattr(client, "inner", client)
        if hasattr(inner, "cancel"):
            inner.cancel = cancel                     # a request waiting for room gives up at the stop time
        ids = dict(self.ids_fn() or {})
        series = stock_series(ids) + index_series(self.cfg, self.store)
        if not series:
            raise RuntimeError("the screener has no stocks yet")
        cfg = self.cfg
        return run_backfill(client, series, days=int(getattr(cfg, "BACKFILL_INTRADAY_DAYS", 365)),
                            daily_days=int(getattr(cfg, "BACKFILL_DAILY_DAYS", 1825)),
                            intervals=tuple(getattr(cfg, "BACKFILL_INTERVALS", (5,)) or ()),
                            workers=int(getattr(cfg, "BACKFILL_WORKERS", 2)), stop=cancel, progress=progress,
                            token_fn=lambda: getattr(cfg, "DHAN_ACCESS_TOKEN", None), calendar=self._calendar)

    def _summary(self, res: dict, reason: str, start: datetime, end: datetime) -> dict:
        failed = res.get("failed") or {}
        base = {"time": end.strftime(TS), "started": start.strftime(TS), "reason": reason}
        if res.get("error"):
            return {**base, "ok": False, "stopped": False, "message": f"failed: {res['error']}"}
        n, done = res.get("series", 0), res.get("done", 0)
        refused = res.get("refused") or []
        stopped = bool(res.get("stopped")) and done < n
        what = (f"{done:,} of {n:,} series, +{res.get('bars', 0):,} candles, {res.get('calls', 0):,} requests "
                f"in {_minutes(res.get('seconds'))}")
        if res.get("auth"):
            msg, ok = f"stopped: Dhan rejected the credentials ({res['auth']}); {what}", False
        elif stopped:
            msg, ok = f"stopped at {end:%H:%M} with {what}; continues the next night", False
        elif refused:
            msg, ok = f"{len(refused)} series still refused for Dhan's rate limit; {what}", False
        else:
            other = f"; {len(failed)} failed (see the log)" if failed else ""
            msg, ok = f"done: {what}{other}", True
        return {**base, "ok": ok, "stopped": stopped, "message": msg, "series": n, "done": done,
                "bars": res.get("bars", 0), "calls": res.get("calls", 0), "seconds": res.get("seconds"),
                "failed": sorted(failed)[:20], "failed_count": len(failed), "refused": len(refused),
                "auth": bool(res.get("auth"))}

    # ------------------------------------------------------------------ alerts
    def _alert(self, s: dict, now: datetime) -> None:
        alerts = getattr(self.engine, "alerts", None)
        rule = getattr(self.cfg, "ALERT_RULES", {}).get("backfill", {})
        if alerts is None or not rule.get("enabled", True):
            return
        if s["ok"] or s.get("stopped"):
            sev, label = "LOW", "History backfill done" if s["ok"] else "History backfill paused"
        else:
            sev, label = "MEDIUM", "History backfill incomplete"
        try:
            alerts.emit({"kind": "backfill", "severity": sev, "symbol": "", "direction": "", "level_name": label,
                         "alert_key": f"{alerts.session_day}|backfill|{now:%Y%m%d%H%M%S}",
                         "text": f"History backfill ({s['reason']}): {s['message']}."}, now)
        except Exception as exc:                      # an alert must never break the backfill
            log.warning("Could not raise a backfill alert: %s", exc)

    # ------------------------------------------------------------------ status (Settings page)
    def status(self, now: datetime | None = None) -> dict:
        now = now or self.now()
        t = self.times()
        w = self.window(now)
        nxt = due = None
        if self.enabled() and t is not None:
            due = None if self.busy else self.decide(now)
            nxt = "now" if due else f"{self.next_start(now):%d %b %H:%M}"
        close = self.last_session_close(now)
        last_ok = _dt(self.state.get("last_ok"))
        cfg = self.cfg
        return {
            "enabled": self.enabled(), "start": getattr(cfg, "BACKFILL_START", None), "stop": getattr(cfg, "BACKFILL_STOP", None),
            "valid": t is not None, "in_window": w is not None, "next": nxt, "due": due, "busy": self.busy,
            "up_to_date": bool(last_ok and close and last_ok >= close),
            "last_session_close": close.strftime("%d %b %H:%M") if close else None,
            "progress": dict(self.progress) if self.progress else None,
            "stop_at": self._stop_at.strftime("%d %b %H:%M") if self.busy and self._stop_at else None,
            "last_ok": self.state.get("last_ok"), "last": self.state.get("last"),
            "workers": int(getattr(cfg, "BACKFILL_WORKERS", 2)),
            "intraday_days": int(getattr(cfg, "BACKFILL_INTRADAY_DAYS", 365)),
            "daily_days": int(getattr(cfg, "BACKFILL_DAILY_DAYS", 1825)),
            "intervals": list(getattr(cfg, "BACKFILL_INTERVALS", (5,)) or ()),
            "retry": {"minutes": RETRY_MINUTES, "tries": RETRIES},
            "budget": self.budget.status() if self.budget is not None else None,
        }
