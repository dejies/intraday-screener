"""Nightly history backfill (screener/backfill.py), refused requests queued again in the screener, and
index candles only while the market is open (~15,000 requests a day saved at night and on weekends)."""
from __future__ import annotations

import copy
import threading
import time as _time
from datetime import datetime, time as dtime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
from screener import market_calendar
from screener import settings as st
from screener.backfill import REFUSED_PASSES, RETRIES, BackfillScheduler, run_backfill
from screener.dhan_client import DhanError
from screener.engine import RATE_LIMIT_MSG, ScreenerEngine

WED = datetime(2026, 12, 16)          # a Wednesday (the test calendar trades every weekday)


@pytest.fixture
def cfg():
    return SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})


def at(day: datetime, hhmm: str, plus_days: int = 0) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(day.date() + timedelta(days=plus_days), dtime(h, m))


def refused():
    return DhanError("/charts/intraday: HTTP 429 Too many requests", "DH-904", 429)


# ----------------------------------------------------------------------------- the screener
def test_index_candles_only_while_the_market_is_open(cfg):
    e = SimpleNamespace(cfg=cfg, _index_bars_at=None)
    due = lambda now: ScreenerEngine.index_bars_due(e, now)                # noqa: E731
    assert due(at(WED, "22:00"))                                           # once at start: the last session's lines
    e._index_bars_at = at(WED, "10:00")
    assert not due(at(WED, "10:00") + timedelta(seconds=30))               # not before the refresh interval
    assert due(at(WED, "10:01"))                                           # open: every minute
    e._index_bars_at = at(WED, "15:29") + timedelta(seconds=30)
    assert due(at(WED, "15:30") + timedelta(seconds=30))                   # once after the close: the final candles
    e._index_bars_at = at(WED, "15:30") + timedelta(seconds=30)
    assert not due(at(WED, "15:32")) and not due(at(WED, "22:00"))         # then nothing in the evening ...
    assert not due(at(WED, "09:05", 1))                                    # ... or in the pre-open
    e._index_bars_at = at(WED, "15:30", 2) + timedelta(seconds=30)         # Friday's close
    assert not due(at(WED, "10:00", 3))                                    # Saturday
    assert due(at(WED, "09:16", 5))                                        # Monday, open


def live(cfg):
    from tests.test_parallel import live_engine
    eng, clock = live_engine(cfg, n_extra=10)
    eng.history_step(8)                                                    # queues the daily load
    return eng, clock


def test_refused_daily_load_goes_back_in_the_queue(cfg):
    eng, clock = live(cfg)
    sym = eng.daily_pending[0]
    real = eng.client.daily_candles
    eng.client.daily_candles = lambda *a, **k: (_ for _ in ()).throw(refused())
    assert eng._load_daily(sym, WED.date(), WED.date(), clock["t"]) == "rate_limit"
    eng.client.daily_candles = real
    assert eng.daily_pending[0] == sym and sym not in eng.daily
    assert not eng.auth_error


def test_refused_full_scan_stock_is_due_again_at_once(cfg):
    eng, clock = live(cfg)
    while eng.daily_pending:
        eng.history_step(8)
    now = clock["t"]
    sym = next(iter(eng._deep_candidates()))
    eng.deep_at[sym] = now
    eng.client.intraday_candles = lambda *a, **k: (_ for _ in ()).throw(refused())
    assert eng._load_deep(sym, now - timedelta(days=5), now, now.date()) == "rate_limit"
    assert sym not in eng.deep_at                                          # not marked done: fetched next step
    with eng.lock:
        assert sym in eng.deep_due(now)


def test_rate_limit_errors_fold_into_one_line_and_one_alert(cfg, caplog):
    eng, clock = live(cfg)
    eng.errors.clear()
    for i in range(30):
        eng._error(f"STOCK{i}: intraday candles failed: 429", refused())
    errs = [e for e in eng.errors if e.get("kind") == "rate_limit"]
    assert len(errs) == 1 and errs[0]["count"] == 30 and errs[0]["message"] == RATE_LIMIT_MSG
    assert len([e for e in eng.errors]) == 1                               # not 30 lines
    data_errors = [a for a in eng.alerts.latest(50) if a["kind"] == "data_error"]
    assert len(data_errors) == 1 and "Dhan request limit" in data_errors[0]["text"]
    assert sum("Dhan request limit" in r.getMessage() for r in caplog.records) == 1   # one log line a minute


# ----------------------------------------------------------------------------- run_backfill
class FakeClient:
    """A CachedClient stand-in: `plan[name]` lists what each sync call does (an int = candles, or an error)."""

    def __init__(self, plan=None):
        self.plan = plan or {}
        self.fetches = 0
        self.inner = SimpleNamespace(session=SimpleNamespace(headers={"access-token": "old"}),
                                     set_token=lambda t: self.inner.session.headers.update({"access-token": t}),
                                     daily_candles=None, intraday_candles=None)
        self.lock = threading.Lock()

    def now(self):
        return at(WED, "21:00")

    def sync(self, seg, sid, interval, start, end, fetch, chunk):
        with self.lock:
            self.fetches += 1
            todo = self.plan.get(sid)
            r = todo.pop(0) if todo else 2
        if isinstance(r, Exception):
            raise r
        return r


def series(n):
    return [(f"S{i}", "NSE_EQ", "EQUITY", f"S{i}") for i in range(n)]


def go(client, items, **kw):
    events = []
    res = run_backfill(client, items, days=365, daily_days=1825, intervals=(5,), workers=kw.pop("workers", 2),
                       progress=events.append, **kw)
    return res, events


def test_backfill_downloads_every_series():
    c = FakeClient()
    res, events = go(c, series(5), token_fn=lambda: "new")
    assert res["done"] == 5 and res["bars"] == 20 and not res["failed"] and not res["stopped"]
    assert res["calls"] == 10 and len([e for e in events if "parts" in e]) == 5
    assert c.inner.session.headers["access-token"] == "new"              # picked up a renewed token


def test_refused_series_are_tried_again_at_the_end():
    c = FakeClient({"S1": [refused()], "S3": [5, refused()]})
    res, events = go(c, series(4))
    assert res["done"] == 4 and not res["failed"] and not res["refused"]
    assert any("trying again 2 series" in e.get("note", "") for e in events)


def test_series_refused_every_time_is_reported():
    c = FakeClient({"S0": [refused() for _ in range(10)]})
    res, _ = go(c, series(3))
    assert res["refused"] == ["S0"] and "S0" in res["failed"] and res["done"] == 2
    assert c.plan["S0"] and len(c.plan["S0"]) == 10 - (1 + REFUSED_PASSES)


def test_rejected_credentials_stop_the_backfill():
    c = FakeClient({"S1": [DhanError("HTTP 401 Invalid Token", "DH-901", 401)]})
    res, _ = go(c, series(5), workers=1)
    assert res["auth"] and res["done"] == 2 and list(res["failed"]) == ["S1"]   # S2..S4 never started


def test_stop_keeps_what_was_fetched():
    stop = threading.Event()
    c = FakeClient()
    real = c.sync

    def sync(*a):
        if c.fetches >= 4:
            stop.set()
        return real(*a)
    c.sync = sync
    res, _ = go(c, series(10), workers=1, stop=stop)
    assert res["stopped"] and 2 <= res["done"] < 10 and not res["failed"]


# ----------------------------------------------------------------------------- the schedule
class Alerts:
    session_day = "2026-12-16"

    def __init__(self):
        self.got = []

    def emit(self, a, now):
        self.got.append(a)


def scheduler(tmp_path, cfg, results=None, now=None, **kw):
    clock = {"t": now or at(WED, "20:00")}
    runs = []

    def run_fn(cancel, progress):
        runs.append(clock["t"])
        r = (results or []).pop(0) if results else {"series": 3, "done": 3, "bars": 6, "calls": 6, "seconds": 60}
        if callable(r):
            return r(cancel, progress)
        return r
    cfg.DATA_DIR = tmp_path
    eng = SimpleNamespace(alerts=Alerts())
    s = BackfillScheduler(cfg, run_fn=run_fn, engine=eng, now_fn=lambda: clock["t"],
                          calendar=market_calendar.Calendar(), **kw)
    return s, clock, runs, eng.alerts.got


def test_window_runs_once_after_each_trading_day(tmp_path, cfg):
    s, clock, runs, alerts = scheduler(tmp_path, cfg)
    assert s.decide(at(WED, "20:59")) is None
    assert s.decide(at(WED, "21:00")) == "scheduled 21:00"
    assert s.decide(at(WED, "23:30")) == "catch-up (window from 21:00)"
    assert s.decide(at(WED, "07:59", 1)) == "catch-up (window from 21:00)"   # the window crosses midnight
    assert s.decide(at(WED, "08:00", 1)) is None
    clock["t"] = at(WED, "21:00")
    out = s.run_now("scheduled 21:00", at(WED, "21:00"))
    assert out["ok"] and s.state["last_ok"] == "2026-12-16 21:00:00"
    assert alerts[-1]["kind"] == "backfill" and alerts[-1]["severity"] == "LOW"
    assert s.decide(at(WED, "23:30")) is None and s.decide(at(WED, "07:00", 1)) is None   # done for the night
    assert s.decide(at(WED, "21:00", 1)) == "scheduled 21:00"               # Thursday's session is new
    s.state["last_ok"] = "2026-12-18 21:40:00"                              # Friday night's run
    assert s.decide(at(WED, "21:00", 3)) is None                            # Saturday: nothing new
    assert s.decide(at(WED, "21:00", 4)) is None                            # Sunday
    assert s.decide(at(WED, "21:00", 5)) == "scheduled 21:00"               # Monday


def test_state_survives_a_restart(tmp_path, cfg):
    s, *_ = scheduler(tmp_path, cfg)
    s.run_now("scheduled 21:00", at(WED, "21:00"))
    again, *_ = scheduler(tmp_path, cfg)
    assert again.decide(at(WED, "23:00")) is None


def test_incomplete_run_retries_every_15_minutes_up_to_3_times(tmp_path, cfg):
    bad = {"series": 3, "done": 2, "refused": ["S0"], "failed": {"S0": "refused"}, "bars": 4, "calls": 9}
    s, clock, runs, alerts = scheduler(tmp_path, cfg, results=[dict(bad) for _ in range(5)])
    out = s.run_now("scheduled 21:00", at(WED, "21:00"))
    assert not out["ok"] and "still refused" in out["message"] and alerts[-1]["severity"] == "MEDIUM"
    assert s.decide(at(WED, "21:10")) is None
    assert s.decide(at(WED, "21:15")) == f"retry 2 of {RETRIES} (21:00)"
    s.run_now("retry", at(WED, "21:15"))
    s.run_now("retry", at(WED, "21:30"))
    assert s.decide(at(WED, "23:00")) is None                               # 3 tries: wait for tomorrow
    assert s.decide(at(WED, "21:00", 1)) == "scheduled 21:00"


def test_a_run_still_going_at_the_stop_time_stops_and_continues_next_night(tmp_path, cfg):
    def slow(cancel, progress):
        progress({"done": 1, "total": 3, "name": "S0", "parts": []})
        assert cancel.wait(5)
        return {"series": 3, "done": 1, "stopped": True, "bars": 2, "calls": 2}
    s, clock, runs, alerts = scheduler(tmp_path, cfg, results=[slow], now=at(WED, "07:30", 1))
    s.state["last_ok"] = "2026-12-15 21:30:00"
    assert s.tick() == "catch-up (window from 21:00)"
    deadline = _time.monotonic() + 3
    while not (s.progress and s.progress.get("done")) and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert s.busy and s.status()["progress"]["done"] == 1 and s.status()["stop_at"] == "17 Dec 08:00"
    clock["t"] = at(WED, "08:00", 1)
    s.tick()                                                                # the stop time: cancel
    deadline = _time.monotonic() + 3
    while s.busy and _time.monotonic() < deadline:
        _time.sleep(0.01)
    last = s.state["last"]
    assert not s.busy and last["stopped"] and "continues the next night" in last["message"]
    assert s.state["last_ok"] == "2026-12-15 21:30:00"                      # not complete
    assert alerts[-1]["severity"] == "LOW" and alerts[-1]["level_name"] == "History backfill paused"
    assert s.decide(at(WED, "21:00", 1)) == "scheduled 21:00"


def test_waits_for_the_screener_and_can_be_switched_off(tmp_path, cfg):
    ready = [False]
    s, clock, runs, _ = scheduler(tmp_path, cfg, now=at(WED, "21:00"), ready_fn=lambda: ready[0])
    assert s.tick() is None and not runs
    cfg.BACKFILL_ENABLED = False
    ready[0] = True
    assert s.tick() is None and s.status()["next"] is None
    cfg.BACKFILL_ENABLED = True
    assert s.status()["next"] == "now"


def test_manual_run_and_stop(tmp_path, cfg):
    started = threading.Event()

    def slow(cancel, progress):
        started.set()
        cancel.wait(5)
        return {"series": 3, "done": 3, "bars": 6, "calls": 6}
    s, clock, runs, _ = scheduler(tmp_path, cfg, results=[slow], now=at(WED, "13:00"))
    assert s.start_now() and started.wait(3)
    assert not s.start_now()                                                # one at a time
    assert s.stop_now()
    deadline = _time.monotonic() + 3
    while s.busy and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert s.state["last"]["reason"] == "manual" and "slot" not in s.state  # manual runs don't use up a try


def test_failure_is_reported_not_raised(tmp_path, cfg):
    def boom(cancel, progress):
        raise RuntimeError("no Dhan client or database")
    s, clock, runs, alerts = scheduler(tmp_path, cfg, results=[boom])
    out = s.run_now("scheduled 21:00", at(WED, "21:00"))
    assert not out["ok"] and "no Dhan client" in out["message"] and alerts[-1]["severity"] == "MEDIUM"


# ----------------------------------------------------------------------------- settings and API
def test_backfill_settings_are_checked(cfg):
    d = st.capture_defaults(cfg)
    assert st.coerce(st.BY_KEY["BACKFILL_START"], "9:30") == "09:30"
    with pytest.raises(ValueError):
        st.coerce(st.BY_KEY["BACKFILL_START"], "25:00")
    assert st.apply(cfg, {"BACKFILL_STOP": "21:00"}, d)["errors"] == {"BACKFILL_STOP": "must differ from the start time"}
    bad = st.apply(cfg, {"REQUEST_BACKGROUND_FRACTION": 0.95}, d)
    assert "REQUEST_BACKGROUND_FRACTION" in bad["errors"]
    ok = st.apply(cfg, {"BACKFILL_START": "22:30", "REQUEST_BUDGET_FRACTION": 0.8}, d)
    assert not ok["errors"] and cfg.BACKFILL_START == "22:30" and cfg.REQUEST_BUDGET_FRACTION == 0.8


def test_backfill_api(cfg, tmp_path):
    from app import create_app
    from screener.demo_client import DemoClient
    from screener.dhan_budget import RequestBudget
    from screener.engine import load_watchlist
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="11:00", benchmark=cfg.BENCHMARK), syms, cfg)
    cl = TestClient(create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg)))
    r = cl.get("/api/backfill").json()
    assert r["available"] is False and r["budget"] is None
    assert cl.post("/api/backfill/run", json={}).status_code == 409
    s, *_ = scheduler(tmp_path, cfg, now=at(WED, "13:00"),
                      budget=RequestBudget(tmp_path / "u.sqlite"))
    b = s.budget
    eng.usage_status = b.status
    cl = TestClient(create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg), backfill=s, budget=b))
    r = cl.get("/api/backfill").json()
    assert r["available"] and r["start"] == "21:00" and r["stop"] == "08:00" and r["budget"]["caps"]["hour"] == 9000
    assert cl.post("/api/backfill/run", data="x").status_code == 415           # JSON only (no cross-site forms)
    assert cl.post("/api/backfill/stop", json={}).status_code == 409           # nothing running
    assert cl.get("/api/state").json()["dhan_usage"]["caps"]["minute"] == 900
    cl.post("/api/settings", json={"changes": {"REQUEST_BUDGET_FRACTION": 0.8}})
    assert b.caps()["hour"] == 8000                                            # applied to the budget at once


def test_one_refused_index_request_stops_the_rest_of_the_batch(cfg):
    eng, clock = live(cfg)
    calls = []

    def refuse(*a, **k):
        calls.append(a[0])
        raise refused()
    eng.client.intraday_candles = refuse
    eng._workers = lambda: 1
    eng.refresh_index_bars(clock["t"])
    assert len(calls) == 1 and len(eng.indices) > 1                        # not 11 refusals in a row
    assert (clock["t"] - eng._index_bars_at).total_seconds() >= cfg.INDEX_BARS_REFRESH_SECONDS - 15 - 1
    eng.client.daily_candles = refuse
    calls.clear()
    eng.load_index_prev_closes(clock["t"].date())
    assert len(calls) == 1 and eng._index_prev_retry == set(eng.indices)   # all of them tried again later
