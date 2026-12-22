"""MarketStructure: everything measured from the completed candles, once per candle and stock (side-independent).

Indicators come from screener.indicators, the same functions the tables and the chart use. TradeContext adds the trade
direction and the current price; the strategies read only that, so they are pure functions of it.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

import numpy as np
import pandas as pd

from ... import indicators as ind
from ..config import RiskManagementConfig
from ..models import Side
from .chart_patterns import ChartPattern, find_patterns
from .levels import Level, build_levels
from .swings import Swing, find_swings

HOLD_BARS = 10
SLOPE_BARS = 5
VIEW_BARS = 160              # candles searched for swings and patterns (about two sessions of 5-min candles)
MIN_VWAP_CANDLES = 3


@dataclass(frozen=True)
class EmaState:
    period: int
    value: float
    slope_atr: float         # change over 5 candles, in ATR
    above: float             # share of the last 10 closes above it


@dataclass(frozen=True)
class MarketStructure:
    as_of: pd.Timestamp
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    atr_series: np.ndarray
    today: int                           # index of today's first candle (== len when there is none)
    atr: float
    atr_ratio: float | None              # ATR now / its median over the view: 1 = normal volatility
    vwap: float | None
    vwap_slope_atr: float | None
    emas: tuple
    swings: tuple
    levels: tuple
    patterns: tuple
    breaks: dict                         # Side -> (candle index, level broken) of the latest breakout candle, or None


def _breakout(st: dict, side: Side, bars: int, max_age: int):
    """The latest *first* candle of today that closed beyond the `bars` candles before it (not more than `max_age` ago)."""
    a = st["today"]
    h, lo, c, atr = (st[k][a:] for k in ("high", "low", "close", "atr_series"))
    if len(c) <= bars:
        return None
    args = (h, lo, c) if side is Side.BUY else (-lo, -h, -c)
    hi, _, brk = ind.consolidation_breaks(*args, atr, bars, np.inf, 0.0)
    first = np.flatnonzero(brk & ~np.r_[False, brk[:-1]])
    if not len(first) or len(c) - 1 - first[-1] > max_age:
        return None
    i = int(first[-1])
    return a + i, float(hi[i] * side.sign)


def build_structure(df: pd.DataFrame, row: dict, cfg: RiskManagementConfig) -> tuple[MarketStructure | None, str]:
    """(structure, "") or (None, why not). `df`: completed candles, several sessions; `row`: the stock's table row."""
    need = cfg.atr_period + cfg.swing_left + cfg.swing_right + 1
    if df is None or len(df) < need:
        return None, f"needs {need} completed candles, has {0 if df is None else len(df)}"
    if not np.isfinite(df[["open", "high", "low", "close"]].to_numpy(dtype=float)).all():
        return None, "a candle has a missing price"
    atr_all = ind.atr(df["high"], df["low"], df["close"], cfg.atr_period)
    atr = float(atr_all.iloc[-1])
    if not np.isfinite(atr) or atr <= 0:
        return None, "the ATR can't be measured (no price movement in the candles)"
    emas = []
    for p in cfg.ema_periods:
        if len(df) < p + SLOPE_BARS:
            continue                                      # too short for this EMA: it is left out, not guessed
        e = ind.ema(df["close"], p)
        emas.append(EmaState(p, float(e.iloc[-1]), float((e.iloc[-1] - e.iloc[-1 - SLOPE_BARS]) / atr),
                             float((df["close"].tail(HOLD_BARS) > e.tail(HOLD_BARS)).mean())))
    v = df.tail(VIEW_BARS)
    day = v.index[-1].normalize()
    first = int(np.searchsorted(v.index.values, day.to_datetime64()))
    session = v.iloc[first:]
    a = {k: v[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume")}
    a["atr_series"], a["today"] = atr_all.tail(VIEW_BARS).to_numpy(dtype=float), first
    vwap = slope = None
    if len(session) >= MIN_VWAP_CANDLES and session["volume"].sum() > 0:
        own = ind.session_vwap(session)
        k = min(SLOPE_BARS, len(own) - 1)
        vwap, slope = float(own.iloc[-1]), float((own.iloc[-1] - own.iloc[-1 - k]) / atr)
        if row.get("vwap"):                               # the table's (the exchange's in live-feed mode)
            vwap = float(row["vwap"])
        if not np.isfinite(vwap):
            vwap = slope = None
    swings = find_swings(a["high"], a["low"], a["atr_series"], cfg.swing_left, cfg.swing_right, cfg.swing_min_atr)
    past = a["atr_series"][np.isfinite(a["atr_series"])]
    med = float(np.median(past)) if len(past) >= 20 else None
    return MarketStructure(
        as_of=v.index[-1], atr=atr, atr_ratio=atr / med if med else None, vwap=vwap, vwap_slope_atr=slope,
        emas=tuple(emas), swings=tuple(swings), levels=build_levels(row, swings, atr),
        patterns=tuple(find_patterns(a["high"], a["low"], a["close"], a["volume"], swings, atr, cfg.breakout_max_age)),
        breaks={s: _breakout(a, s, cfg.breakout_bars, cfg.breakout_max_age) for s in Side}, **a), ""


@dataclass(frozen=True)
class TradeContext:
    symbol: str
    side: Side
    entry: float
    tick: float
    structure: MarketStructure
    cfg: RiskManagementConfig

    @property
    def atr(self) -> float:
        return self.structure.atr

    @property
    def sign(self) -> int:
        return self.side.sign

    @cached_property
    def buffer(self) -> float:
        """Room beyond a level, so that a touch of it isn't a stop-out."""
        return self.cfg.buffer_atr * self.atr if self.cfg.buffer_mode == "atr" else self.entry * self.cfg.buffer_pct / 100

    def behind(self, price: float) -> float:
        """Distance on the stop's side of the entry, in ATR (negative: on the target's side)."""
        return (self.entry - price) * self.sign / self.atr

    def ahead(self, price: float) -> float:
        return -self.behind(price)

    def beyond(self, level: float) -> float:
        """A stop placed behind `level` with the buffer."""
        return level - self.sign * self.buffer

    @cached_property
    def ahead_levels(self) -> list[Level]:
        """Opposing levels in the target's direction, nearest first. One the price is testing right now (within
        0.3 ATR) isn't counted: it is what the trade is breaking."""
        out = [lv for lv in self.structure.levels if self.ahead(lv.price) > 0.3]
        return sorted(out, key=lambda lv: self.ahead(lv.price))

    def obstruction(self, target: float) -> Level | None:
        """The first major opposing level strictly between the entry and `target`."""
        d = self.ahead(target)
        return next((lv for lv in self.ahead_levels if lv.strength >= self.cfg.major_level and self.ahead(lv.price) < d - 1e-6), None)
