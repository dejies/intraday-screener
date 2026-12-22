"""What the chart panel's "Stop loss & target" strip needs from the candles: the 5-min ATR, the chart levels near
which a stop can sit, and the rule's numbers (config.STOP_PLAN). The arithmetic with the user's entry and ratio is
in static/js/plan.js. Always on 5-min candles, so the stop doesn't move when the chart switches between 1, 5 and
15 min. A calculator for learning: it never places an order.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from . import indicators as ind

INTERVAL = 5
MIN_SWING_BARS = 3


def _finite(v) -> bool:
    return v is not None and pd.notna(v)


def measurements(df5: pd.DataFrame, now: datetime, cfg, row: dict | None = None) -> dict | None:
    """{"atr", "levels": [{"name", "price"}], "params"} from 5-min candles (several sessions, the last one maybe
    still trading). `row`: the stock's table row, for the official previous-day levels when it is about the same day."""
    if df5 is None or df5.empty:
        return None
    p = cfg.STOP_PLAN
    done = ind.completed(df5, now, INTERVAL)
    atr = ind.atr(done["high"], done["low"], done["close"], cfg.INTRADAY_ATR_PERIOD).iloc[-1] if len(done) else None
    days = sorted(set(df5.index.date))
    day = days[-1]
    today, today_done = df5[df5.index.date == day], done[done.index.date == day]
    levels: list[tuple[str, float | None]] = []
    swing = today_done.tail(int(p["swing_bars"]))
    if len(swing) >= MIN_SWING_BARS:
        levels += [("swing low", swing["low"].min()), ("swing high", swing["high"].max())]
    if len(today_done):
        levels.append(("VWAP", ind.session_vwap(today_done).iloc[-1]))
    levels += [("day low", today["low"].min()), ("day high", today["high"].max())]
    hi, lo, complete = ind.opening_range(today, cfg.OPENING_RANGE_MIN, now)
    if complete:
        levels += [("opening range low", lo), ("opening range high", hi)]
    if len(days) > 1:
        prev = df5[df5.index.date == days[-2]]
        h, l, c = float(prev["high"].max()), float(prev["low"].min()), float(prev["close"].iloc[-1])
        d = {"pdh": h, "pdl": l, **ind.cpr_pivots(h, l, c)}
        if row and row.get("prev_date") == str(days[-2]):          # from the daily candle: the table's own values
            d.update({k: row[k] for k in ("pdh", "pdl", "pivot", "r1", "s1") if _finite(row.get(k))})
        levels += [("previous day low", d["pdl"]), ("previous day high", d["pdh"]), ("pivot", d["pivot"]),
                   ("pivot S1", d["s1"]), ("pivot R1", d["r1"])]
    return {"atr": float(atr) if _finite(atr) and atr > 0 else None, "interval": INTERVAL,
            "levels": [{"name": n, "price": float(v)} for n, v in levels if _finite(v)],
            "params": {k: p[k] for k in ("min_atr", "max_atr", "cushion_atr", "fallback_atr")}}
