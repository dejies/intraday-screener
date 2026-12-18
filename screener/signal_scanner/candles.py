"""Candles for the scanner's timeframes, from the screener's shared candle services only.

History (sessions before today): 5-min candles in the database (data/market.sqlite: the nightly backfill and the
screener's own candle refreshes). With SIGNAL_SCANNER_FETCH_HISTORY a missing history is filled once per stock
through the cached Dhan client (background share of the request budget); otherwise nothing is requested.

Today: the 5-min candles the screener's full scan already stores, plus the 1-min bars of the live feed (the
screener's `_watch_bars`, the same bars Breakout watch reads). Both are *coverage-checked*:

* the database covers today from the open up to its last fetch (the coverage table) minus the settle time, so a
  candle that was still forming when it was fetched is never taken as final;
* the feed covers from its first bar to its latest bar (the forming one excluded).

A timeframe candle of today counts only when it has ended and its whole span lies inside that coverage; anything
else is a gap, never a guess (a candle built from half its minutes would fake its open, high or low). Completed
candles of today are kept once built (the feed holds only the last ~2 hours of 1-min bars).

Candles are anchored at each session's open (09:15, or a special session's own times from nse_holidays.csv) and
the last one is cut at the close: 60 min = 09:15, 10:15 ... 14:15 and 15:15-15:30.
"""
from __future__ import annotations

import logging
import math
import threading
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from ..market_calendar import get_calendar

log = logging.getLogger(__name__)

COLS = ["open", "high", "low", "close", "volume"]
DEFAULT_TIMES = (time(9, 15), time(15, 30))
STORE_IV = 5                                     # minutes per stored candle
WARM_CANDLES = 260                               # EMA 200 + a margin


def session_bounds(day: date) -> tuple[datetime, datetime]:
    times = get_calendar().session_times(day) or DEFAULT_TIMES
    return datetime.combine(day, times[0]), datetime.combine(day, times[1])


def sessions_needed(tf: int, lookback_sessions: int = 20) -> int:
    """Sessions of history: enough for EMA 200 on this candle size, and the RVOL baseline (+2)."""
    per = math.ceil(375 / tf)
    return max(lookback_sessions + 2, math.ceil(WARM_CANDLES / per) + 1)


def calendar_days(sessions: int) -> int:
    return math.ceil(sessions * 7 / 5) + 10                 # weekends + a few holidays


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=COLS + ["end"], index=pd.DatetimeIndex([], name="ts"), dtype=float)


def aggregate(sub: pd.DataFrame, tf: int) -> pd.DataFrame:
    """Candles of `tf` minutes from finer candles (open/high/low/close/volume and `iv`, each row's size in
    minutes), anchored at each session's open and cut at its close. Rows outside the session are dropped.
    Columns: open, high, low, close, volume, end (the candle's end), first (its first sub-candle's start),
    last_end (its last sub-candle's end), n (sub-candles)."""
    if sub is None or sub.empty:
        return _empty()
    ts = pd.DatetimeIndex(sub.index)
    days = ts.normalize()
    opens, closes = {}, {}
    for d in days.unique():
        a, b = session_bounds(d.date())
        opens[d], closes[d] = pd.Timestamp(a), pd.Timestamp(b)
    o = pd.DatetimeIndex(days.map(opens))
    cl = pd.DatetimeIndex(days.map(closes))
    keep = (ts >= o) & (ts < cl)
    if not keep.any():
        return _empty()
    ts, o, cl = ts[keep], o[keep], cl[keep]
    df = sub.loc[keep].copy()
    step = pd.Timedelta(minutes=tf)
    bucket = o + ((ts - o) // step) * step
    iv = df["iv"].to_numpy(dtype=float) if "iv" in df else np.full(len(df), float(STORE_IV))
    df["_b"] = bucket
    df["_ts"] = ts
    df["_end"] = ts + pd.to_timedelta(iv, unit="m")
    df["_close"] = cl
    g = df.groupby("_b", sort=True)
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(), "close": g["close"].last(),
        "volume": g["volume"].sum(), "first": g["_ts"].min(), "last_end": g["_end"].max(), "n": g["open"].size(),
    })
    out["end"] = np.minimum(out.index + step, g["_close"].first())
    out.index.name = "ts"
    return out


def follows(index: pd.DatetimeIndex, tf: int) -> np.ndarray:
    """follows[i]: candle i is the session slot right after candle i-1 (the next slot the same day, or the
    first slot of the next trading day after the previous session's last slot)."""
    n = len(index)
    out = np.zeros(n, dtype=bool)
    if n < 2:
        return out
    cal = get_calendar()
    step = timedelta(minutes=tf)
    info = {}
    for d in pd.DatetimeIndex(index).normalize().unique():
        a, b = session_bounds(d.date())
        info[d.date()] = (a, math.ceil((b - a) / step) - 1)
    prev_slot = prev_day = None
    for i, t in enumerate(pd.DatetimeIndex(index)):
        day = t.date()
        a, last = info[day]
        slot = int((t.to_pydatetime() - a) // step)
        if i:
            if day == prev_day:
                out[i] = slot == prev_slot + 1
            else:
                out[i] = slot == 0 and prev_slot == info[prev_day][1] and cal.previous_trading_day(day) == prev_day
        prev_slot, prev_day = slot, day
    return out


def _merge(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    out: list[list] = []
    for a, b in sorted(i for i in intervals if i and i[0] < i[1]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _covered(intervals, a: datetime, b: datetime) -> bool:
    return any(x <= a and b <= y for x, y in intervals)


class CandleSource:
    """Completed candles of a timeframe for one stock: history + today, with `follows` flags.

    store        MarketStore (shared, read here; written only by the cached client when fetching is on)
    bars_fn      sym -> today's 1-min bars (start times, open, high, low, close, volume), the forming bar last
    history_client  a CachedClient on the background request share, or None (no Dhan requests)
    """

    def __init__(self, store, bars_fn=None, history_client=None, segment: str = "NSE_EQ"):
        self.store = store
        self.bars_fn = bars_fn
        self.history_client = history_client
        self.segment = segment
        self._lock = threading.Lock()
        self._history: dict[tuple, pd.DataFrame] = {}      # (sid, tf, day) -> completed candles before `day`
        self._today: dict[tuple, pd.DataFrame] = {}        # (sid, tf, day) -> completed candles of `day` kept
        self._fetched: set[tuple] = set()                  # (sid, day): history fetch attempted
        self.fetch_errors = 0
        self.history_short: set[str] = set()               # stocks with less history than wanted (today)

    def clear(self) -> None:
        with self._lock:
            self._history.clear()
            self._today.clear()
            self._fetched.clear()
            self.history_short.clear()

    def drop_day(self, keep: date) -> None:
        with self._lock:
            for d in (self._history, self._today):
                for k in [k for k in d if k[2] != keep]:
                    d.pop(k, None)

    # ------------------------------------------------------------------ history
    def history(self, sid: str, tf: int, day: date, lookback_sessions: int = 20) -> pd.DataFrame:
        key = (str(sid), tf, day)
        with self._lock:
            hit = self._history.get(key)
        if hit is not None:
            return hit
        need = sessions_needed(tf, lookback_sessions)
        start = datetime.combine(day - timedelta(days=calendar_days(need)), time(0))
        end = datetime.combine(day, time(0)) - timedelta(seconds=1)
        df = self._load_history(str(sid), start, end, day)
        out = aggregate(df, tf) if df is not None and not df.empty else _empty()
        if len(out):
            sessions = out.index.normalize().nunique()
            if sessions < need:
                self.history_short.add(str(sid))
        else:
            self.history_short.add(str(sid))
        out = out[COLS + ["end"]]
        with self._lock:
            self._history[key] = out
        return out

    def _load_history(self, sid: str, start: datetime, end: datetime, day: date) -> pd.DataFrame | None:
        cov = self.store.coverage(self.segment, sid, str(STORE_IV))
        short = cov is None or cov[0] > start + timedelta(days=3) or cov[1] < end - timedelta(days=4)
        if short and self.history_client is not None and (sid, day) not in self._fetched:
            self._fetched.add((sid, day))
            try:
                # the cached client asks Dhan only for the part the coverage table doesn't have
                self.history_client.intraday_candles(sid, start, end, STORE_IV, self.segment, "EQUITY")
            except Exception as exc:                       # a refusal or an outage: carry on with what is stored
                self.fetch_errors += 1
                log.warning("Signal scanner: history for %s not fetched: %s", sid, exc)
        return self.store.load_candles(self.segment, sid, str(STORE_IV), start, end)

    # ------------------------------------------------------------------ today
    def today(self, sym: str, sid: str, tf: int, day: date, now: datetime, settle: float = 5.0) -> tuple[pd.DataFrame, dict]:
        """Today's completed candles of `tf` (kept + newly complete) and coverage notes. A candle is complete once
        it ended `settle` seconds ago (late ticks), the same rule as `last_complete_start`, so the candle found
        here and the candle the scanner is waiting for always agree."""
        key = (str(sid), tf, day)
        open_, close = session_bounds(day)
        ref = now - timedelta(seconds=settle)
        rows, intervals = [], []
        # the database: from the open (or its coverage start) to its last fetch, minus the settle time
        cov = self.store.coverage(self.segment, str(sid), str(STORE_IV))
        store_end = None
        if cov is not None and cov[1] > open_:
            store_from = max(cov[0], open_)
            store_end = min(cov[1], now) - timedelta(seconds=settle)
            store_end = store_end.replace(second=0, microsecond=0)
            store_end -= timedelta(minutes=store_end.minute % STORE_IV)     # whole 5-min candles
            if store_end > store_from:
                st = self.store.load_candles(self.segment, str(sid), str(STORE_IV), open_, store_end)
                if st is not None and not st.empty:
                    st = st[st.index + pd.Timedelta(minutes=STORE_IV) <= pd.Timestamp(store_end)][COLS].copy()
                    st["iv"] = STORE_IV
                    rows.append(st)
                intervals.append((store_from, store_end))
            else:
                store_end = None
        # the live feed (or the watchlist mode's 1-min candles): completed bars, after the database's part
        bars = self.bars_fn(sym) if self.bars_fn else None
        if bars is not None and len(bars[0]):
            ts = pd.DatetimeIndex(bars[0])
            fb = pd.DataFrame({"open": bars[1], "high": bars[2], "low": bars[3], "close": bars[4], "volume": bars[5]},
                              index=ts)
            fb = fb[(fb.index >= pd.Timestamp(open_)) & (fb.index.normalize() == pd.Timestamp(day))]
            if len(fb):
                done = fb[fb.index + pd.Timedelta(minutes=1) <= pd.Timestamp(ref)]   # the forming bar (and one
                feed_from = fb.index[0].to_pydatetime()                             # that just ended) excluded
                feed_end = (done.index[-1] + pd.Timedelta(minutes=1)).to_pydatetime() if len(done) else feed_from
                if store_end is not None:
                    done = done[done.index >= pd.Timestamp(store_end)]
                if len(done):
                    d = done[COLS].copy()
                    d["iv"] = 1
                    rows.append(d)
                intervals.append((feed_from, min(feed_end, ref)))
        cover = _merge(intervals)
        with self._lock:
            kept = self._today.get(key)
        if rows:
            sub = pd.concat(rows).sort_index()
            sub = sub[~sub.index.duplicated(keep="first")]
            agg = aggregate(sub, tf)
            ok = [(t.to_pydatetime(), e.to_pydatetime()) for t, e in zip(agg.index, agg["end"])]
            mask = np.array([e <= ref and _covered(cover, t, e) for t, e in ok], dtype=bool)
            fresh = agg.loc[mask, COLS + ["end"]]
            if kept is not None and len(kept):
                fresh = fresh[~fresh.index.isin(kept.index)]
                kept = pd.concat([kept, fresh]).sort_index() if len(fresh) else kept
            else:
                kept = fresh
        if kept is None:
            kept = _empty()
        with self._lock:
            self._today[key] = kept
        info = {"coverage": [(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in cover],
                "from_open": bool(cover) and cover[0][0] <= open_}
        return kept, info

    # ------------------------------------------------------------------ both
    def candles(self, sym: str, sid: str, tf: int, day: date, now: datetime, settle: float = 5.0,
                lookback_sessions: int = 20) -> tuple[pd.DataFrame, np.ndarray, dict]:
        hist = self.history(sid, tf, day, lookback_sessions)
        today, info = self.today(sym, sid, tf, day, now, settle)
        parts = [x for x in (hist, today) if x is not None and len(x)]
        df = pd.concat(parts).sort_index() if parts else _empty()
        df = df[~df.index.duplicated(keep="last")]
        info["history_sessions"] = int(hist.index.normalize().nunique()) if len(hist) else 0
        info["today_candles"] = int(len(today))
        return df, follows(df.index, tf), info


def last_complete_start(now: datetime, tf: int, settle: float = 0.0) -> datetime | None:
    """Start of the latest `tf` candle of today's session that has ended by now - settle; None before the first
    one ends or on a day without a session."""
    if get_calendar().session_times(now.date()) is None:
        return None
    open_, close = session_bounds(now.date())
    ref = now - timedelta(seconds=settle)
    step = timedelta(minutes=tf)
    if ref < min(open_ + step, close):
        return None
    if ref >= close:
        k = math.ceil((close - open_) / step) - 1
    else:
        k = int((ref - open_) // step) - 1
    return open_ + k * step
