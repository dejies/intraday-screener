"""Morning Breakout and High-Volume Breakout: a completed 5-min candle closes beyond the day's resistance after a pause."""
from __future__ import annotations

from .base import Answer, SetupStrategy

NEAR = 1.0                   # x ATR: price this close under the level is "waiting under it"


class _Breakout(SetupStrategy):
    label = "resistance"

    def level(self, v) -> float:
        """The day's highest high before this candle: never below the opening range's, and after a false breakout the
        false high itself (so the same level isn't broken twice)."""
        return float(v.h[v.day: v.i].max())

    def find(self, v, cfg):
        atr, level = v.atr, self.level(v)
        bars = min(cfg.consol_bars, v.i - v.day)
        lo, hi = v.l[-1 - bars:-1].min(), v.h[-1 - bars:-1].max()
        tight = (hi - lo) / atr
        word = "above" if v.long else "below"
        if tight > cfg.consol_max_atr:
            return Answer(reasons=[f"no consolidation: the last {bars} candles span {tight:.1f} ATR (at most {cfg.consol_max_atr:g})"])
        if hi < level - 1.5 * atr:
            return Answer(reasons=["price hasn't consolidated near the level"])
        bad = self.conditions(v, cfg)
        broke = v.c[-1] > level
        if not broke:
            if bad or v.c[-1] < level - NEAR * atr:
                return Answer(reasons=bad or [f"price isn't near the {v.real(level):.2f} level"])
            return Answer(self.candidate(v, False, level, lo, [f"consolidating {tight:.1f} ATR under {v.real(level):.2f}" if v.long else f"consolidating {tight:.1f} ATR over {v.real(level):.2f}"]),
                          [f"waiting for a 5-min close {word} {v.real(level):.2f}"], True)
        vol = self.volume(v, cfg)
        bad += [vol] if vol else []
        if not self.strong_candle(v):
            bad.append("the breakout candle is weak (small body or a long wick)")
        if v.c[-1] - level > 2 * atr:
            bad.append(f"already {(v.c[-1] - level) / atr:.1f} ATR past the level: too extended")
        if bad:
            return Answer(reasons=bad, near=len(bad) == 1)
        return Answer(self.candidate(v, True, level, max(lo, v.l[-1] - atr) if v.l[-1] > level else min(v.l[-1], level),
                                     [f"5-min close {v.real(v.c[-1]):.2f} {word} {v.real(level):.2f} after {tight:.1f} ATR of consolidation", f"RVOL {v.raw('rvol'):.1f}×"]))


class MorningBreakout(_Breakout):
    key, name = "morning_breakout", "Morning Breakout"


class VolumeBreakout(_Breakout):
    key, name = "volume_breakout", "High-Volume Breakout"
