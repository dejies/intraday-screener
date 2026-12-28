"""5-min candles and the 15-min candles made from them, with their indicators, as arrays aligned to the 5-min index.

`Table` is built once per stock from completed 5-min candles. Every value at index i uses candles up to i only (all the
indicator functions are causal), so the live scan (the last index) and the backtest (every index) read the same numbers.
A 15-min candle counts from the 5-min candle that ends together with it, never earlier. Formulas: screener/indicators.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .. import indicators as ind

FIVE, FIFTEEN = np.timedelta64(5, "m"), np.timedelta64(15, "m")
EMAS = (9, 20, 50, 200)


@dataclass
class Table:
    ts: np.ndarray                # candle starts
    end: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray                 # noqa: E741
    c: np.ndarray
    v: np.ndarray
    first: np.ndarray             # index of the day's first candle, per candle
    x: dict                       # indicator name -> array
    k15: np.ndarray               # the last 15-min candle complete at this 5-min candle's end (-1: none)
    x15: dict
    or_bars: int
    neg: tuple = field(init=False)

    def __post_init__(self):
        self.neg = (-self.o, -self.l, -self.h, -self.c)      # the mirrored candles, for the SHORT side

    def __len__(self) -> int:
        return len(self.c)

    def frame(self, a: int, b: int) -> pd.DataFrame:
        return pd.DataFrame({"open": self.o[a:b], "high": self.h[a:b], "low": self.l[a:b], "close": self.c[a:b]}, index=pd.DatetimeIndex(self.ts[a:b]))


def _warm(a, n: int) -> np.ndarray:
    a = np.array(a, dtype=float)
    a[: max(0, n)] = np.nan
    return a


def _momentum(df: pd.DataFrame, cfg) -> dict:
    c = df["close"]
    m, d = ind.macd(c, cfg.MACD_FAST, cfg.MACD_SLOW, cfg.MACD_SIGNAL), ind.dmi(df["high"], df["low"], c, cfg.DMI_PERIOD)
    out = {f"ema{p}": _warm(ind.ema(c, p), p - 1) for p in EMAS}
    n = cfg.MACD_SLOW + cfg.MACD_SIGNAL - 1
    out.update(macd=_warm(m["macd"], n), signal=_warm(m["signal"], n), hist=_warm(m["hist"], n))
    n = 2 * cfg.DMI_PERIOD - 1
    out.update(adx=_warm(d["adx"], n), plus_di=_warm(d["plus_di"], n), minus_di=_warm(d["minus_di"], n))
    return out


def build_table(df: pd.DataFrame, cfg, rvol_days, lookback: int = 20, min_sessions: int = 10, or_minutes: int = 15) -> Table:
    """`df`: completed 5-min candles (open, high, low, close, volume), several sessions. `rvol_days`: days that need RVOL."""
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    ts = df.index.to_numpy(dtype="datetime64[ns]")
    days = ts.astype("datetime64[D]")
    starts = np.r_[0, np.flatnonzero(np.diff(days)) + 1] if len(ts) else np.array([], int)
    first = np.repeat(starts, np.diff(np.r_[starts, len(ts)])) if len(ts) else starts
    x = _momentum(df, cfg)
    x["rsi"] = ind.rsi(df["close"], cfg.RSI_PERIOD).to_numpy(float)
    x["atr"] = ind.atr(df["high"], df["low"], df["close"], cfg.INTRADAY_ATR_PERIOD).to_numpy(float)
    x["vwap"] = pd.concat([ind.session_vwap(g) for _, g in df.groupby(first)]).to_numpy(float) if len(df) else np.array([])
    usual, _ = ind.slot_baseline(df, rvol_days, lookback, min_sessions)
    with np.errstate(divide="ignore", invalid="ignore"):
        u = usual.to_numpy(float)
        x["rvol"] = np.where(u > 0, df["volume"].to_numpy(float) / u, np.nan)
    f15 = ind.resample_candles(df, 15)
    x15 = {**_momentum(f15, cfg), "close": f15["close"].to_numpy(float)}
    end15 = f15.index.to_numpy(dtype="datetime64[ns]") + FIFTEEN
    k15 = np.searchsorted(end15, ts + FIVE, side="right") - 1
    return Table(ts, ts + FIVE, *(df[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume")), first, x, k15, x15, max(1, or_minutes // 5))


class View:
    """The table at candle i, seen from one side: for a SHORT every price is mirrored (x -1), so a strategy is written once,
    for "up". `real()` turns a mirrored price back."""

    def __init__(self, t: Table, i: int, long: bool, rs=None):
        self.t, self.i, self.long, self.g = t, i, long, 1 if long else -1
        self._rs = rs                                # a dict, or a function giving it (asked only when needed)
        self.o, self.h, self.l, self.c = (x[: i + 1] for x in ((t.o, t.h, t.l, t.c) if long else t.neg))
        self.day = int(t.first[i])
        self.k = int(t.k15[i])

    @property
    def rs(self) -> dict:
        if callable(self._rs):
            self._rs = self._rs()
        return self._rs or {}

    def real(self, p: float) -> float:
        return float(p * self.g)

    def raw(self, name: str, back: int = 0) -> float | None:
        j = self.i - back
        v = self.t.x[name][j] if j >= 0 else np.nan
        return float(v) if np.isfinite(v) else None

    def price(self, name: str, back: int = 0) -> float | None:
        """An EMA or VWAP, mirrored like the prices."""
        v = self.raw(name, back)
        return None if v is None else v * self.g

    def raw15(self, name: str, back: int = 0) -> float | None:
        j = self.k - back
        v = self.t.x15[name][j] if j >= 0 else np.nan
        return float(v) if np.isfinite(v) else None

    # ---- readings with a direction: True = for this side, None = not measured
    @property
    def atr(self) -> float | None:
        return self.raw("atr")

    def di(self) -> tuple[float | None, float | None]:
        p, m = self.raw("plus_di"), self.raw("minus_di")
        return (p, m) if self.long else (m, p)

    def di_ok(self) -> bool | None:
        a, b = self.di()
        return None if a is None or b is None else a > b

    def adx_change(self, bars: int = 3) -> float | None:
        a, b = self.raw("adx"), self.raw("adx", bars)
        return None if a is None or b is None else a - b

    def above(self, a: str, b: str) -> bool | None:
        x, y = self.price(a), self.price(b)
        return None if x is None or y is None else x > y

    def over(self, name: str) -> bool | None:
        x = self.price(name)
        return None if x is None else self.c[-1] > x

    def macd(self) -> dict | None:
        m, s, h, p = self.raw("macd"), self.raw("signal"), self.raw("hist"), self.raw("hist", 1)
        if None in (m, s, h):
            return None
        return {"over_signal": h * self.g > 0, "positive": m * self.g > 0, "expanding": None if p is None else (h - p) * self.g > 0}

    def trend15(self) -> bool | None:
        """The 15-min trend: close beyond EMA 20, EMA 20 beyond EMA 50, DI on this side. None = not measured."""
        c, e20, e50, p, m = (self.raw15(k) for k in ("close", "ema20", "ema50", "plus_di", "minus_di"))
        if None in (c, e20, e50, p, m):
            return None
        return (c - e20) * self.g > 0 and (e20 - e50) * self.g > 0 and (p - m) * self.g > 0

    def strength(self, against: str, window: str) -> float | None:
        v = (self.rs.get(against) or {}).get(window)
        return None if v is None else v * self.g
