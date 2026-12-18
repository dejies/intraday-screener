"""IntradayScannerEngine: one stock, one timeframe -> its latest completed candle's patterns and indicators.

Indicators are not computed here: the candles go through the screener's own indicator engine,
`screener.engine.compute_intraday` (MACD, RSI, DMI/ADX, EMAs, VWAP, cumulative and same-slot RVOL from
screener/indicators.py), with the candle size set to the scanner's timeframe. So MACD 12/26/9, RSI 14 and
DMI 14 are the screener's own settings (Settings → Indicators and timeframes) and there is one formula for each.
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from ..engine import compute_intraday
from .candles import CandleSource
from .patterns import CandlestickPatternEngine, Pattern

log = logging.getLogger(__name__)

IND_KEYS = ("macd", "macd_signal", "macd_hist", "macd_cross", "macd_above_zero", "rsi", "adx", "plus_di",
            "minus_di", "ema9", "ema20", "ema50", "ema200", "candle_rvol", "rvol", "vwap", "completed_bars")


@dataclass
class CandleEval:
    symbol: str
    security_id: str
    timeframe: int
    candle: pd.Timestamp                  # start of the evaluated (latest completed) candle
    candle_end: datetime
    close: float
    patterns: list[Pattern]
    ind: dict
    info: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.candle:%H:%M}-{self.candle_end:%H:%M}"


class RelativeVolumeEngine:
    """RVOL from the indicator engine's two volume measures (screener/indicators.py):

        candle: volume of the pattern candle / average volume of the *same candle* (same start time) over the
                previous RVOL_LOOKBACK_SESSIONS sessions (`slot_rvol`; a session without a candle there counts 0)
        day:    today's volume up to the end of that candle / the average volume up to the same time of day
                (`cumulative_rvol`)

    Both compare equal windows of the day (never part of a day with a whole day), so the busy open and close
    don't distort them. Fewer than RVOL_MIN_SESSIONS valid sessions -> unavailable (None), never a pass."""

    def __init__(self, mode: str = "candle", minimum: float = 2.5):
        self.mode, self.minimum = mode, minimum

    def value(self, ind: dict) -> float | None:
        v = ind.get("rvol") if self.mode == "day" else ind.get("candle_rvol")
        return None if v is None else float(v)

    def passes(self, ind: dict) -> bool | None:
        v = self.value(ind)
        return None if v is None else v >= self.minimum


class IntradayScannerEngine:
    def __init__(self, cfg, scfg, source: CandleSource):
        self.cfg, self.scfg, self.source = cfg, scfg, source
        self.patterns = CandlestickPatternEngine(scfg.tolerances, scfg.pattern_trend, scfg.patterns)
        self._icfg: dict[int, object] = {}

    def refresh_cfg(self) -> None:
        """Take the app's indicator settings afresh (called at each check, so Settings changes apply live)."""
        self._icfg = {}

    def indicator_cfg(self, tf: int):
        """The app's config with the candle size set to `tf` (and EMA 9/20/50/200, the scanner's MACD cross window)."""
        hit = self._icfg.get(tf)
        if hit is None:
            c = copy.copy(self.cfg)
            c.CANDLE_INTERVAL_MIN = tf
            c.MACD_CONTEXT_INTERVAL_MIN = tf
            c.MACD_CROSS_LOOKBACK_BARS = self.scfg.macd_cross_bars
            c.EMA_PERIODS = (9, 20, 50, 200)
            c.RVOL_LOOKBACK_SESSIONS = self.scfg.rvol_lookback_sessions
            c.RVOL_MIN_SESSIONS = self.scfg.rvol_min_sessions
            self._icfg[tf] = hit = c
        return hit

    def evaluate(self, sym: str, sid: str, tf: int, day: date, now: datetime) -> CandleEval | None:
        df, fl, info = self.source.candles(sym, sid, tf, day, now, self.scfg.settle_seconds,
                                           self.scfg.rvol_lookback_sessions)
        if df is None or df.empty:
            return None
        return self.evaluate_frame(sym, sid, tf, df, fl, info)

    def evaluate_frame(self, sym: str, sid: str, tf: int, df: pd.DataFrame, fl, info: dict | None = None) -> CandleEval | None:
        """Patterns and indicators on the last candle of `df` (completed candles only, oldest first)."""
        if df is None or df.empty:
            return None
        ohlcv = df[["open", "high", "low", "close", "volume"]].astype(float)
        last = ohlcv.index[-1]
        end = df["end"].iloc[-1] if "end" in df and pd.notna(df["end"].iloc[-1]) else last + pd.Timedelta(minutes=tf)
        end = pd.Timestamp(end).to_pydatetime()
        # every candle given is complete, so "now" for the indicator engine = this candle's nominal end
        now_eval = (last + pd.Timedelta(minutes=tf)).to_pydatetime()
        m = compute_intraday(ohlcv, now_eval, self.indicator_cfg(tf), session_day=last.date()) or {}
        ind = {k: m.get(k) for k in IND_KEYS}
        det = m.get("candle_rvol_detail") or {}
        ind["rvol_sessions"] = det.get("sessions")
        ind["rvol_baseline"] = det.get("baseline")
        pats = self.patterns.latest(ohlcv, fl, self.scfg.pattern_lookback)
        return CandleEval(sym, str(sid), tf, last, end, float(ohlcv["close"].iloc[-1]), pats, ind, dict(info or {}))
