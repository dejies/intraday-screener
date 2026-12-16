"""The shared Dhan request budget (screener/dhan_budget.py) and how the Dhan client uses it.

Dec 2026: Dhan refused hundreds of requests a day with HTTP 429 / DH-904. Dhan's limits are per account
(5/s, 1,000/min, 10,000/hour, 1,00,000/day); the app alone at 800 stocks needed ~10,300 an hour, and a
backfill running alongside added ~4 a second. Requests now wait for room in a budget shared by every
process, pause together after a refusal, and a refused request is queued again instead of lost."""
from __future__ import annotations

import random
import threading
from datetime import datetime

import pytest

from screener import clock
from screener.dhan_budget import BudgetWait, RequestBudget
from screener.dhan_client import RATE_LIMIT_RETRIES, DhanClient, DhanError

BIG = {"second": 1000, "minute": 100000, "hour": 1000000, "day": 10000000}


class FakeTime:
    """time.time() and time.sleep() for the budget: sleeping moves the clock."""

    def __init__(self, t: float):
        self.t = t
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def ist(y, mo, d, h, mi, s=0.0) -> float:
    return datetime(y, mo, d, h, mi, int(s), tzinfo=clock.IST).timestamp() + (s - int(s))


def budget(tmp_path, ft, name="usage.sqlite", **kw):
    limits = {**BIG, **kw.pop("limits", {})}
    return RequestBudget(tmp_path / name, limits=limits, fraction=kw.pop("fraction", 1.0), now_fn=ft.now,
                         sleep_fn=ft.sleep, rng=random.Random(1), **kw)


# ----------------------------------------------------------------------------- windows
def test_per_second_cap_makes_the_next_request_wait(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft, limits={"second": 5}, fraction=0.9)          # 90% of 5 -> 4 a second
    assert b.caps()["second"] == 4
    for _ in range(4):
        assert b.acquire() == 0
    waited = b.acquire()
    assert waited == pytest.approx(1.0, abs=0.01)                          # until the first leaves the second
    assert b.status()["used"]["minute"] == 5


def test_minute_cap_slides(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft, limits={"minute": 10})
    for i in range(10):
        b.acquire()
        ft.t += 3                                                          # spread over 30 s
    waited = b.acquire()                                                   # at +30 s: the first leaves at +60 s
    assert waited == pytest.approx(30.0, abs=0.05)


def test_hour_cap_counts_the_last_61_minutes(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 10.0))
    b = budget(tmp_path, ft, limits={"hour": 20})
    for _ in range(10):
        b.acquire()                                                        # minute 10:00
    ft.t += 600
    for _ in range(10):
        b.acquire()                                                        # minute 10:10
    st = b.status()
    assert st["used"]["hour"] == 20 and st["holding"] == "hour"
    assert st["resume_at"] == "11:01:00"                                   # 10:00's bucket leaves at 11:01
    t0 = ft.t
    b.acquire()
    assert ft.t == pytest.approx(ist(2026, 12, 16, 11, 1, 0.0)) and ft.t > t0


def test_day_cap_is_the_ist_calendar_day_and_max_wait_fails_fast(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 23, 59, 0.0))
    b = budget(tmp_path, ft, limits={"day": 3})
    for _ in range(3):
        b.acquire()
    with pytest.raises(BudgetWait) as e:
        b.acquire(max_wait=10)                                             # a chart: don't wait 60 s
    assert e.value.reason == "day" and e.value.wait == pytest.approx(60.0)
    assert ft.slept == []
    b.acquire()                                                            # waits until IST midnight
    assert ft.t == pytest.approx(ist(2026, 12, 17, 0, 0, 0.0))
    assert [d["requests"] for d in b.status()["days"]] == [1, 3]


def test_background_work_keeps_out_of_the_screeners_share(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 22, 0, 0.0))
    b = budget(tmp_path, ft, limits={"minute": 10}, background_fraction=0.5)
    for _ in range(5):
        b.acquire(background=True)
    with pytest.raises(BudgetWait) as e:
        b.acquire(background=True, max_wait=1)                             # background: 5 of 10 a minute
    assert e.value.reason == "minute"
    for _ in range(5):
        assert b.acquire() == 0                                            # the screener still has its room
    assert b.status()["background_today"] == 5


def test_background_day_maximum(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 22, 0, 0.0))
    b = budget(tmp_path, ft, background_day_max=3)
    for _ in range(3):
        b.acquire(background=True)
        ft.t += 1
    with pytest.raises(BudgetWait) as e:
        b.acquire(background=True, max_wait=5)
    assert e.value.reason == "day"
    assert b.acquire() == 0                                                # not the screener's requests


def test_two_processes_share_one_file(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    app = budget(tmp_path, ft, limits={"minute": 6})
    backfill = budget(tmp_path, ft, limits={"minute": 6})                  # another process, same file
    for _ in range(3):
        app.acquire()
        backfill.acquire()
    with pytest.raises(BudgetWait):
        app.acquire(max_wait=1)
    assert backfill.status()["used"]["minute"] == 6


def test_cancel_stops_a_waiting_request(tmp_path):
    b = RequestBudget(tmp_path / "u.sqlite", limits={**BIG, "day": 1}, fraction=1.0)
    b.acquire()
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    with pytest.raises(BudgetWait, match="stopped"):
        b.acquire(cancel=stop)                                             # the backfill's stop time


def test_unusable_file_falls_back_to_memory(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    b = RequestBudget(blocker / "u.sqlite", limits=BIG)
    assert b.acquire() < 0.05 and b.status()["file"].startswith("memory")


# ----------------------------------------------------------------------------- the shared pause
def test_refusals_pause_everyone_and_back_off(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft, pause_max=10)
    other = budget(tmp_path, ft)                                           # another process
    p1 = b.refused()
    assert 1.6 <= p1 <= 2.4                                                # 2 s +-20%
    assert b.refused() == pytest.approx(p1)                                # in flight before the pause: no escalation
    t0 = ft.t
    other.acquire()                                                        # the other process waits too
    assert ft.t - t0 == pytest.approx(p1)
    p2 = b.refused()
    assert 3.2 <= p2 <= 4.8                                                # straight after the pause: doubles
    ft.t += p2
    p3 = b.refused()
    ft.t += p3
    p4 = b.refused()
    assert p4 <= 12                                                        # capped at pause_max (+20%)
    ft.t += p4 + 121                                                       # two quiet minutes
    assert 1.6 <= b.refused() <= 2.4                                       # starts small again
    st = b.status()
    assert st["refused_today"] == 6 and st["refused_hour"] == 6 and st["last_refusal"] == clock_text(ft.t)


def clock_text(t):
    return datetime.fromtimestamp(t, tz=clock.IST).strftime("%H:%M:%S")


def test_retry_after_is_honoured(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    assert b.refused(retry_after=30) == pytest.approx(30)
    assert b.status()["holding"] == "pause" and b.status()["paused_s"] == pytest.approx(30)


# ----------------------------------------------------------------------------- the Dhan client
class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.ok = status < 400
        self.text = str(body)

    def json(self):
        return self._body


REFUSED = {"errorType": "Rate_Limit", "errorCode": "DH-904",
           "errorMessage": "Too many requests on server from single user breaching rate limits. Try throttling API calls."}


def client_with(budget_, answers, background=False):
    c = DhanClient("1000000001", "tok.en.x", data_per_second=1000, budget=budget_, background=background)
    sent = []

    def post(url, json=None, timeout=None):
        sent.append(url)
        a = answers.pop(0) if answers else Resp(200, {"ok": True})
        return a
    c.session.post = post
    return c, sent


def test_refused_request_waits_for_the_shared_pause_and_succeeds(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    c, sent = client_with(b, [Resp(429, REFUSED), Resp(200, {"ok": True})])
    assert c._post("/charts/intraday", {}, c._data_limiter) == {"ok": True}
    assert len(sent) == 2 and sum(ft.slept) >= 1.6                       # waited out the pause, then resent
    st = b.status()
    assert st["used"]["minute"] == 2 and st["refused_today"] == 1


def test_request_refused_every_time_gives_up_as_a_rate_limit_error(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    c, sent = client_with(b, [Resp(429, REFUSED) for _ in range(20)])
    with pytest.raises(DhanError) as e:
        c._post("/charts/historical", {}, c._data_limiter)
    assert e.value.is_rate_limit and not e.value.is_auth and e.value.code == "DH-904"
    assert len(sent) == RATE_LIMIT_RETRIES + 1


def test_rate_limit_without_a_code_is_recognised():
    assert DhanError("x", DhanClient._error_code({"errorType": "Rate_Limit", "errorMessage": "slow down"})).is_rate_limit
    assert DhanError("x", status=429).is_rate_limit and DhanError("x", "BUDGET_WAIT").is_rate_limit


def test_wait_limit_fails_fast_instead_of_waiting(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    b.refused(retry_after=60)
    c, sent = client_with(b, [])
    with c.wait_limit(10):
        with pytest.raises(DhanError) as e:
            c._post("/charts/intraday", {}, c._data_limiter)
    assert e.value.code == "BUDGET_WAIT" and e.value.is_rate_limit and sent == []
    assert getattr(c._local, "max_wait", None) is None                    # only inside the block


def test_live_prices_are_not_counted_and_dont_pause_candles(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    c, sent = client_with(b, [Resp(429, REFUSED), Resp(200, {"data": {}})])
    c.ltp({"NSE_EQ": ["2885"]})                                            # the quote API has its own 1/s limit
    st = b.status()
    assert st["used"]["minute"] == 0 and st["refused_today"] == 0 and len(sent) == 2


def test_background_client_uses_the_background_share(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 22, 0, 0.0))
    b = budget(tmp_path, ft, background_day_max=1)
    c, _ = client_with(b, [], background=True)
    c._post("/charts/historical", {}, c._data_limiter)
    with c.wait_limit(1):
        with pytest.raises(DhanError, match="background share"):
            c._post("/charts/historical", {}, c._data_limiter)


def test_a_request_that_goes_through_shrinks_the_pause_again(tmp_path):
    """16-Dec-2026: Dhan refused some requests; the pause grew to 48 s and stayed there, so the daily load
    (0 of 3,237) never got going. A success between refusals now brings it back to 2 s."""
    ft = FakeTime(ist(2026, 12, 16, 13, 30, 0.0))
    b = budget(tmp_path, ft)
    for _ in range(4):                                                     # nothing gets through: it grows
        b.acquire()
        b.refused()
    assert b._state(b.db, "backoff") == 16
    b.acquire()                                                            # one goes through ...
    b.succeeded()
    b.acquire()
    assert 1.6 <= b.refused() <= 2.4                                       # ... so the next pause is short
    st = b.status()
    assert st["refused_10m"] == 5 and st["sent_10m"] == 6


def test_the_apps_client_gives_up_after_one_refusal(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 13, 30, 0.0))
    b = budget(tmp_path, ft)
    c, sent = client_with(b, [Resp(429, REFUSED) for _ in range(5)])
    c.rate_retries = 0                                                     # app.py: its callers queue it again
    with pytest.raises(DhanError) as e:
        c._post("/charts/historical", {}, c._data_limiter)
    assert e.value.is_rate_limit and len(sent) == 1 and ft.slept == []    # no minutes-long wait in the worker
    c2, sent2 = client_with(b, [Resp(200, {"ok": True})])
    c2._post("/charts/historical", {}, c2._data_limiter)                   # waits out the pause, then sends
    assert b._state(b.db, "backoff") == 0


# ----------------------------------------------------------------------------- a chart someone is waiting for
def test_a_chart_uses_the_reserve_above_the_screeners_share(tmp_path):
    """16-Dec-2026: clicking a stock said "Waiting for room in Dhan's request limit": the chart queued behind
    the screener's own requests. It may now use the reserve between the screener's 90% and 98%."""
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft, limits={"minute": 100}, fraction=0.9)        # the screener: 90 a minute
    for _ in range(90):
        b.acquire()
        ft.t += 0.3
    with pytest.raises(BudgetWait):
        b.acquire(max_wait=1)                                              # the screener's share is used
    assert b.acquire(max_wait=1, interactive=True) == 0                    # the chart goes at once
    b.refused()
    with pytest.raises(BudgetWait, match="paused after Dhan refused"):
        b.acquire(max_wait=1, interactive=True)                            # but never through a pause


def test_the_chart_wait_marks_its_requests_interactive(tmp_path):
    ft = FakeTime(ist(2026, 12, 16, 10, 0, 0.0))
    b = budget(tmp_path, ft)
    seen, real = [], b.acquire
    b.acquire = lambda **kw: seen.append(kw.get("interactive")) or real(**kw)
    c, _ = client_with(b, [])
    c._post("/charts/intraday", {}, c._data_limiter)
    with c.wait_limit(10):
        c._post("/charts/intraday", {}, c._data_limiter)
    c._post("/charts/intraday", {}, c._data_limiter)
    assert seen == [False, True, False]
