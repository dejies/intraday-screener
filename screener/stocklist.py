"""Daily stock-list update: rebuild watchlist.csv every morning and switch the running screener to it.

At each STOCKLIST_UPDATE_TIMES (default 08:00 IST, every day) the updater downloads NSE's two stock lists
(main board + SME) and Dhan's public instrument list, asks Dhan Company Info for the sectors of new stocks
(at most STOCKLIST_INFO_PER_RUN requests), rebuilds watchlist.csv (screener/universe.py: update_watchlist)
and, when anything changed, reloads the running screener in place: new listings are subscribed on the
live feed and get their history in the background, delisted stocks leave the scan, a series change
(EQ -> BE ...) picks up the stock's new Dhan security ID, and the Announcements window learns the new names.

* A time missed while the app was off or the Mac asleep runs as soon as the app is up again (catch-up).
* A failed update keeps the old list and is retried every RETRY_MINUTES, up to RETRIES times per time slot.
* An update that would drop more than STOCKLIST_MAX_REMOVED_PCT % of the list is refused (a bad download).
* A watchlist.csv changed by someone else (e.g. `python universe.py build`) is reloaded within a minute.

Nothing here places orders or touches the access token.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Callable

from . import clock
from . import universe as uv

log = logging.getLogger(__name__)

TICK_SECONDS = 30
RETRY_MINUTES = 10
RETRIES = 3                      # tries per time slot (the first + 2 retries)
TS = "%Y-%m-%d %H:%M:%S"


def _parse_hhmm(value) -> dtime | None:
    try:
        h, m = str(value).split(":")
        return dtime(int(h), int(m))
    except (ValueError, TypeError):
        return None


def _ist(epoch: float) -> datetime:
    """A file time as naive IST, like every other time in the app."""
    return datetime.fromtimestamp(epoch, tz=clock.IST).replace(tzinfo=None)


def _dt(text) -> datetime | None:
    try:
        return datetime.strptime(str(text), TS)
    except (TypeError, ValueError):
        return None


class StockListUpdater:
    """Schedules update_watchlist, applies a changed list to the running app, and reports its status.

    `update_fn(reason) -> summary dict` rebuilds the file (default: update_watchlist with the app's store,
    Dhan client and settings); `apply(summary) -> dict` switches the running screener to the file;
    `ready_fn() -> bool` is False until the screener has started (nothing is applied before that)."""

    def __init__(self, cfg, *, store=None, info_client=None, instruments=None, apply: Callable | None = None,
                 engine=None, ready_fn: Callable[[], bool] | None = None, update_fn: Callable | None = None,
                 now_fn=clock.now_ist, path: Path | None = None, state_path: Path | None = None,
                 src_dir: Path | None = None):
        self.cfg = cfg
        self.store = store
        self.info_client = info_client
        self.instruments = instruments
        self.apply = apply
        self.engine = engine
        self.ready_fn = ready_fn or (lambda: True)
        self.now = now_fn
        data_dir = Path(getattr(cfg, "DATA_DIR", "data"))
        self.path = Path(path or getattr(cfg, "WATCHLIST_FILE", "watchlist.csv"))
        self.state_path = Path(state_path or data_dir / "stocklist_update.json")
        self.src_dir = Path(src_dir or data_dir / "sources")
        self._update = update_fn or self._default_update
        self._lock = threading.Lock()          # one update at a time (schedule, catch-up, "Update now")
        self.busy = False
        self.state = self._load_state()        # last_ok, last_try, slot, tries, last (summary)
        self._mtime = self._file_mtime()        # watchlist.csv as last loaded / written by us

    # ------------------------------------------------------------------ settings
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "STOCKLIST_UPDATE_ENABLED", False))

    def times(self) -> list[dtime]:
        out = []
        for t in getattr(self.cfg, "STOCKLIST_UPDATE_TIMES", ()) or ():
            v = _parse_hhmm(t)
            if v is None:
                log.warning("Ignoring stock-list update time %r (use HH:MM)", t)
            else:
                out.append(v)
        return sorted(set(out))

    def latest_slot(self, now: datetime) -> datetime | None:
        """The most recent update time at or before `now` (today or an earlier day)."""
        times = self.times()
        for back in range(0, 3):
            day = now.date() - timedelta(days=back)
            for t in reversed(times):
                s = datetime.combine(day, t)
                if s <= now:
                    return s
        return None

    def next_slot(self, now: datetime) -> datetime | None:
        times = self.times()
        for add in (0, 1):
            day = now.date() + timedelta(days=add)
            for t in times:
                s = datetime.combine(day, t)
                if s > now:
                    return s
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
            uv.write_text_atomic(self.state_path, json.dumps(self.state, indent=2, default=str))
        except OSError as exc:
            log.warning("Could not save the stock-list update status: %s", exc)

    def _file_mtime(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def last_ok(self) -> datetime | None:
        """Last successful update (None before the first one, so the first start runs one: the file's own
        modified time says nothing, since a git checkout or a copy changes it)."""
        return _dt(self.state.get("last_ok"))

    # ------------------------------------------------------------------ decisions
    def decide(self, now: datetime) -> str | None:
        """Why an update should run now, or None. Doesn't change any state."""
        if not self.enabled():
            return None
        slot = self.latest_slot(now)
        if slot is None:
            return None
        last = self.last_ok()
        if last is not None and last >= slot:
            return None
        if last is None and not self.state.get("slot"):
            slot_txt = "first run"
        else:
            slot_txt = None
        tries = int(self.state.get("tries") or 0) if self.state.get("slot") == slot.strftime(TS) else 0
        if tries >= RETRIES:
            return None
        last_try = _dt(self.state.get("last_try"))
        if tries and last_try is not None and now - last_try < timedelta(minutes=RETRY_MINUTES):
            return None
        if tries:
            return f"retry {tries + 1} of {RETRIES} ({slot:%H:%M})"
        if now - slot <= timedelta(minutes=15):
            return f"scheduled {slot:%H:%M}"
        return slot_txt or f"catch-up (missed {slot:%d %b %H:%M})"

    # ------------------------------------------------------------------ run
    def tick(self, now: datetime | None = None) -> dict | None:
        now = now or self.now()
        if not self.ready_fn():
            return None
        reason = self.decide(now)
        if reason:
            return self.update_now(reason, now)
        return self._check_file(now)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception:                     # never let the thread die
                log.exception("stock-list update check failed")
            stop.wait(TICK_SECONDS)

    def start(self, stop: threading.Event) -> threading.Thread:
        t = threading.Thread(target=self.run, args=(stop,), daemon=True, name="stocklist")
        t.start()
        return t

    def start_now(self, reason: str = "manual") -> bool:
        """'Update now' from the Settings page: runs in the background; False if one is already running."""
        if self.busy:
            return False
        self.busy = True                          # at once, so a second click is refused
        threading.Thread(target=self.update_now, args=(reason,), daemon=True, name="stocklist-now").start()
        return True

    # ------------------------------------------------------------------ the update
    def _default_update(self, reason: str) -> dict:
        cfg = self.cfg
        if self.instruments is None:
            from .dhan_client import DhanInstruments
            self.instruments = DhanInstruments(cache_dir=Path(getattr(cfg, "DATA_DIR", "data")))
        return uv.update_watchlist(
            self.path, self.store, self.instruments, src_dir=self.src_dir, info_client=self.info_client,
            info_limit=int(getattr(cfg, "STOCKLIST_INFO_PER_RUN", 100)),
            info_max_age=int(getattr(cfg, "STOCKLIST_INFO_MAX_AGE_DAYS", 30)),
            max_removed_pct=float(getattr(cfg, "STOCKLIST_MAX_REMOVED_PCT", 2.0)),
            keep_backups=int(getattr(cfg, "STOCKLIST_KEEP_BACKUPS", 14)),
            series=tuple(getattr(cfg, "NSE_STOCK_SERIES", ()) or ()) or None)

    def update_now(self, reason: str = "manual", now: datetime | None = None) -> dict:
        """Rebuild watchlist.csv and, if it changed, switch the running screener to it. Never raises."""
        now = now or self.now()
        with self._lock:
            self.busy = True
            slot = self.latest_slot(now)
            slot_key = slot.strftime(TS) if slot else None
            scheduled = not reason.startswith("manual")
            if scheduled:
                tries = int(self.state.get("tries") or 0) if self.state.get("slot") == slot_key else 0
                self.state.update(slot=slot_key, tries=tries + 1)
            self.state["last_try"] = now.strftime(TS)
            try:
                res = self._update(reason)
            except Exception as exc:              # download / parse failure: keep the old list
                msg = str(exc) or type(exc).__name__
                log.warning("Stock-list update failed (%s): %s", reason, msg)
                res = {"ok": False, "changed": False, "refused": False, "message": f"failed: {msg}"}
            res = {k: v for k, v in res.items()}
            res.update(time=now.strftime(TS), reason=reason)
            applied = None
            if res.get("ok"):
                self.state.update(last_ok=now.strftime(TS), tries=0)
                if res.get("changed") and not res.get("dry_run"):
                    applied = self._apply(res)
                self._mtime = self._file_mtime()
            res["applied"] = applied
            self.state["last"] = self._short(res)
            self._save_state()
            self.busy = False
        self._alert(res, now, slot_key)
        if res.get("ok"):
            log.info("Stock list %s (%s): %s", "updated" if res.get("changed") else "checked", reason, res.get("message"))
        return self.state["last"]

    def _apply(self, res: dict) -> dict | None:
        if self.apply is None:
            return None
        try:
            out = self.apply(res)
            log.info("Running screener switched to the new stock list: %s", out)
            return out
        except Exception as exc:                  # the file is fine; the app keeps the old list until a restart
            log.exception("Could not switch the running screener to the new stock list")
            return {"error": f"{exc}: restart the app to use the new list"}

    def _check_file(self, now: datetime) -> dict | None:
        """watchlist.csv rewritten by someone else (e.g. `python universe.py build`): reload it."""
        m = self._file_mtime()
        if m is None or self._mtime is None or m == self._mtime or self.busy:
            if self._mtime is None:
                self._mtime = m
            return None
        with self._lock:
            self._mtime = m
            res = {"ok": True, "changed": True, "message": "watchlist.csv changed on disk", "time": now.strftime(TS),
                   "reason": "file changed"}
            res["applied"] = self._apply(res)
            self.state["last_reload"] = self._short(res)
            self._save_state()
        self._alert(res, now, None)
        return self.state["last_reload"]

    @staticmethod
    def _short(res: dict) -> dict:
        """What the status keeps: counts and up to 30 names per kind of change."""
        d = res.get("diff") or {}
        def cap(items):
            return list(items)[:30]
        return {k: v for k, v in {
            "time": res.get("time"), "reason": res.get("reason"), "ok": bool(res.get("ok")),
            "changed": bool(res.get("changed")), "refused": bool(res.get("refused")), "message": res.get("message"),
            "count": res.get("count"), "with_id": res.get("with_id"), "seconds": res.get("seconds"),
            "added": cap(d.get("added", [])), "removed": cap(d.get("removed", [])),
            "renamed": [list(x) for x in cap(d.get("renamed", []))],
            "series_changes": len(d.get("series", [])), "id_changes": len(d.get("ids", [])),
            "info": res.get("info"), "backup": res.get("backup"), "applied": res.get("applied"),
        }.items() if v is not None}

    # ------------------------------------------------------------------ alerts
    def _alert(self, res: dict, now: datetime, slot_key: str | None) -> None:
        alerts = getattr(self.engine, "alerts", None)
        rule = getattr(self.cfg, "ALERT_RULES", {}).get("stocklist", {})
        if alerts is None or not rule.get("enabled", True):
            return
        applied = res.get("applied") or {}
        if res.get("ok") and not res.get("changed"):
            return                                # nothing changed: nothing to tell
        if res.get("ok"):
            how = ("The screener switched to it." if applied and not applied.get("error")
                   else f"Not applied to the running screener ({applied.get('error')})." if applied.get("error")
                   else "")
            sev, label, key = "LOW", "Stock list updated", f"ok|{now:%Y%m%d%H%M%S}"
            text = (f"Stock list updated ({res.get('reason')}): {res.get('message')}. {how}" if res.get("reason") != "file changed"
                    else f"watchlist.csv changed on disk and was reloaded. {how}")
        elif res.get("refused"):
            sev, label, key = "MEDIUM", "Stock list kept", f"refused|{slot_key or now.strftime(TS)}"
            text = f"Stock-list update refused: {res.get('message')}. Check NSE's files in data/sources."
        else:
            sev, label, key = "MEDIUM", "Stock list update failed", f"failed|{slot_key or now.strftime(TS)}"
            text = (f"Stock-list update failed ({res.get('reason')}): {res.get('message')}. "
                    f"Still using the list from {self._as_of() or 'before'}; retried every {RETRY_MINUTES} min, "
                    f"{RETRIES} tries per update time.")
        try:
            alerts.emit({"kind": "stocklist", "severity": sev, "symbol": "", "direction": "", "level_name": label,
                         "alert_key": f"{alerts.session_day}|stocklist|{key}", "text": text}, now)
        except Exception as exc:                  # an alert must never break the update
            log.warning("Could not raise a stock-list alert: %s", exc)

    # ------------------------------------------------------------------ status (Settings page)
    def _as_of(self) -> str | None:
        df = uv.read_watchlist_text(self.path) if self.path.exists() else None
        if df is None or "as_of" not in df.columns or df.empty:
            return None
        return max(v for v in df["as_of"] if v) if (df["as_of"] != "").any() else None

    def status(self, now: datetime | None = None) -> dict:
        now = now or self.now()
        nxt = self.next_slot(now) if self.enabled() else None
        due = self.decide(now)
        rows = None
        try:
            with open(self.path, encoding="utf-8") as fh:
                rows = max(0, sum(1 for _ in fh) - 1)
        except OSError:
            pass
        m = self._file_mtime()
        return {
            "enabled": self.enabled(), "times": [t.strftime("%H:%M") for t in self.times()], "busy": self.busy,
            "next": nxt.strftime("%d %b %H:%M") if nxt else None, "due": due,
            "file": {"path": self.path.name, "rows": rows,
                     "written": _ist(m).strftime(TS) if m else None},
            "last_ok": self.state.get("last_ok"), "last": self.state.get("last"),
            "last_reload": self.state.get("last_reload"),
            "info_per_run": int(getattr(self.cfg, "STOCKLIST_INFO_PER_RUN", 100)),
            "retry": {"minutes": RETRY_MINUTES, "tries": RETRIES},
        }
