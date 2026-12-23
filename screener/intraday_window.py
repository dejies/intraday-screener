"""When a new intraday trade still makes sense: the last entry time and the square-off time of a session.

RISK_LAST_ENTRY and RISK_EXIT_TIME are meant for a normal session (close 15:30). On a day with other hours (e.g. the
Diwali session, nse_holidays.csv) they keep their distance from that day's close.
"""
from __future__ import annotations

import math
from datetime import datetime, time, timedelta

from .market_calendar import get_calendar

CLOSE = time(15, 30)


def window(now: datetime, last_entry: str = "14:45", exit_time: str = "15:15") -> tuple[datetime, datetime] | None:
    """(last entry, square-off) of today's session; None on a day without one."""
    times = get_calendar().session_times(now.date())
    if times is None:
        return None
    day = now.date()
    shift = datetime.combine(day, times[1]) - datetime.combine(day, CLOSE)
    return tuple(datetime.combine(day, time(*map(int, t.split(":")))) + shift for t in (last_entry, exit_time))


def reach_atr(now: datetime, exit_at: datetime, candle_min: int, cap: float) -> float:
    """How far (x the candle ATR) a target may be with the time left until the square-off: 2 x the square root of the
    candles left (price wanders with the square root of time), at most `cap`."""
    bars = max(1.0, (exit_at - now) / timedelta(minutes=candle_min))
    return min(cap, 2 * math.sqrt(bars))
