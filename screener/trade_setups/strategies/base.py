"""SetupStrategy: one way of finding a trade on completed 5-min candles. Written for "up"; a SHORT is the same rules on the
mirrored prices (timeframes.View). A strategy only looks: it never triggers an entry, touches the database or keeps state."""
from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd

from ..config import StrategyConfig
from ..models import Candidate
from ..timeframes import View


class Answer:
    """`found`: a Candidate or None; `reasons`: why not, in plain words; `near`: only the last step was missing."""

    def __init__(self, found: Candidate | None = None, reasons=(), near: bool = False):
        self.found, self.reasons, self.near = found, list(reasons), near


def hhmm(ts) -> str:
    return pd.Timestamp(ts).strftime("%H:%M")


class SetupStrategy(ABC):
    key: str
    name: str

    def evaluate(self, v: View, cfg: StrategyConfig) -> Answer:
        """At candle v.i, which has completed."""
        end = hhmm(v.t.end[v.i])
        if v.i - v.day < v.t.or_bars or end < cfg.start:
            return Answer(reasons=["the opening range isn't complete"])
        if end > cfg.until:
            return Answer(reasons=[f"no new signals after {cfg.until}"])
        if not v.atr:
            return Answer(reasons=["the ATR isn't measured yet"])
        return self.find(v, cfg)

    @abstractmethod
    def find(self, v: View, cfg: StrategyConfig) -> Answer: ...

    # ---------------------------------------------------------------- conditions shared by the strategies
    @staticmethod
    def conditions(v: View, cfg: StrategyConfig, macd: str = "cross") -> list[str]:
        """The mandatory conditions that fail (or aren't measured), as reasons."""
        side, bad = ("bullish", "bearish")[not v.long], []

        def need(ok: bool | None, what: str):
            if ok is None:
                bad.append(f"{what}: no data")
            elif not ok:
                bad.append(f"not {what}")
        need(v.above("ema9", "ema20"), f"EMA 9 {'above' if v.long else 'below'} EMA 20")
        need(v.di_ok(), "+DI above −DI" if v.long else "−DI above +DI")
        m = v.macd()
        if macd == "cross":
            need(None if m is None else m["over_signal"] or m["positive"], f"MACD {side}")
        else:
            need(None if m is None else m["positive"] or bool(m["expanding"]), f"MACD still supportive ({side})")
        if cfg.require_vwap:
            need(v.over("vwap"), f"price {'above' if v.long else 'below'} VWAP")
        if cfg.require_trend:
            need(v.trend15(), f"a {side} 15-min trend")
        if cfg.adx_required:
            a = v.raw("adx")
            need(None if a is None else a >= cfg.adx_min, f"ADX at least {cfg.adx_min:g}")
        if cfg.require_rs:
            n, s = v.strength("nifty", "day"), v.strength("sector", "day")
            need(None if n is None else n > 0, f"{'stronger' if v.long else 'weaker'} than Nifty")
            if s is not None:                                # a stock without a sector index isn't refused for it
                need(s > 0, f"{'stronger' if v.long else 'weaker'} than its sector")
        return bad

    @staticmethod
    def volume(v: View, cfg: StrategyConfig) -> str | None:
        r = v.raw("rvol")
        return "RVOL: not enough past sessions" if r is None else f"RVOL {r:.1f}× is under {cfg.rvol_min:g}×" if r < cfg.rvol_min else None

    @staticmethod
    def strong_candle(v: View) -> bool:
        """Closes in its direction, with a real body and near its end."""
        rng = v.h[-1] - v.l[-1]
        return rng > 0 and v.c[-1] - v.o[-1] >= .4 * rng and v.c[-1] - v.l[-1] >= .6 * rng

    def candidate(self, v: View, confirmed: bool, level: float, anchor: float, why) -> Candidate:
        hi, lo = v.real(v.h[-1]), v.real(v.l[-1])
        return Candidate(self.key, v.long, confirmed, v.real(level), v.real(v.c[-1]), max(hi, lo), min(hi, lo), v.real(anchor),
                         pd.Timestamp(v.t.ts[v.i]).to_pydatetime(), v.atr, tuple(why))

