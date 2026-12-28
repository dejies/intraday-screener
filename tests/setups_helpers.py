"""Scripted candles for the trade-setup tests: quiet past sessions, then a day written candle by candle."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

import config
from screener.trade_setups.config import SetupsConfig
from screener.trade_setups.execution import Bar, TradeEngine
from screener.trade_setups.finder import SetupFinder
from screener.trade_setups.timeframes import build_table

DAY = date(2026, 12, 22)
PAST = [d for d in (DAY - timedelta(days=n) for n in range(24, 0, -1)) if d.weekday() < 5]
RS_UP = {"nifty": {"5m": .2, "15m": .5, "day": 1.0}, "sector": {"5m": .2, "15m": .4, "day": .8}}
NO_COST = None


def past(base=100.0, vol=1000, slope=0.004) -> list:
    rows, p = [], base - slope * 75 * len(PAST)
    for d in PAST:
        t0 = datetime.combine(d, time(9, 15))
        for i in range(75):
            o, c = p, p + slope + 0.05 * np.sin(i)
            rows.append((t0 + timedelta(minutes=5 * i), o, max(o, c) + .12, min(o, c) - .12, c, vol))
            p += slope
    return rows


def breakout_day(sign=1, vol=4000, extra=()) -> list:
    """Opening range to 100.6, a tight pause under it, then the 09:50 candle closes at 101.1 on heavy volume.
    `sign` -1 mirrors it around 100. `extra`: more (o, h, l, c, v) candles after it."""
    day = [(100.0, 100.4, 99.9, 100.3, 1500), (100.3, 100.6, 100.2, 100.5, 1300), (100.5, 100.55, 100.25, 100.4, 1200), (100.4, 100.5, 100.25, 100.45, 1000),
           (100.45, 100.55, 100.3, 100.4, 1000), (100.4, 100.55, 100.3, 100.5, 1000), (100.5, 100.58, 100.35, 100.5, 1000), (100.5, 101.15, 100.45, 101.1, vol), *extra]
    t0 = datetime.combine(DAY, time(9, 15))
    out = []
    for i, (o, h, lo, c, v) in enumerate(day):
        if sign < 0:
            o, h, lo, c = 200 - o, 200 - lo, 200 - h, 200 - c
        out.append((t0 + timedelta(minutes=5 * i), o, h, lo, c, v))
    return out


def frame(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]).set_index("ts").astype(float)


def table(rows, **kw):
    return build_table(frame(rows), config, [DAY], **kw)


def cfg(**changes) -> SetupsConfig:
    """The shipped settings; `morning_breakout={"retest": False}` changes one strategy, other names the general ones."""
    from dataclasses import replace
    c = SetupsConfig.from_cfg(config)
    st = {k: replace(v, **changes.pop(k)) if k in changes else v for k, v in c.strategies.items()}
    return replace(c, strategies=st, **changes)


def only(name: str, **kw) -> SetupsConfig:
    others = {k: {"enabled": False} for k in ("morning_breakout", "pullback", "volume_breakout") if k != name}
    return cfg(**others, **{name: kw})


def finder(c: SetupsConfig, costs=NO_COST) -> SetupFinder:
    return SetupFinder(c, TradeEngine(c, costs))


def at(hhmm: str) -> datetime:
    return datetime.combine(DAY, time(*map(int, hhmm.split(":"))))


def signal(c=None, sign=1, rs=RS_UP, **kw):
    """(engine, the pending setup) from the breakout day."""
    c = c or only("morning_breakout", **kw)
    f = finder(c, config.BACKTEST["costs"])
    t = table(past(slope=.004 * sign) + breakout_day(sign))
    if sign < 0:
        rs = {k: {w: -x for w, x in v.items()} for k, v in rs.items()}
    found, no = f.candle("AAA", "1", t, len(t) - 1, rs, .05, [], at("09:55"))
    assert found, no
    return f.engine, found[0]


def feed(engine, s, bars, start="09:55", last="14:45", out="15:15", step=1):
    """1-min bars [(o, h, l, c), ...] one after the other."""
    t = at(start)
    for o, h, lo, c in bars:
        engine.step(s, Bar(t, t + timedelta(minutes=step), o, h, lo, c), at(last), at(out))
        t += timedelta(minutes=step)
    return s
