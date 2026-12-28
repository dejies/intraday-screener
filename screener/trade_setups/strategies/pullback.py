"""Pullback Continuation: an established trend comes back to EMA 9 / 20 or VWAP and turns with a reversal candle."""
from __future__ import annotations

from ...signal_scanner.patterns import CandlestickPatternEngine
from ..config import StrategyConfig
from .base import Answer, SetupStrategy

ZONE = 0.25                  # x ATR: "at" the EMA or VWAP
REVERSALS = {"bullish": ("Bullish Engulfing", "Hammer", "Morning Star", "Piercing Line", "Bullish Marubozu", "Tweezer Bottom"),
             "bearish": ("Bearish Engulfing", "Shooting Star", "Evening Star", "Dark Cloud Cover", "Bearish Marubozu", "Tweezer Top")}


class PullbackContinuation(SetupStrategy):
    key, name = "pullback", "Pullback Continuation"

    def __init__(self):
        self.patterns = CandlestickPatternEngine(require_trend=False)       # the pullback itself is the move before it

    def find(self, v, cfg: StrategyConfig):
        atr = v.atr
        bad = [] if v.above("ema20", "ema50") else [f"not EMA 20 {'above' if v.long else 'below'} EMA 50" if v.above("ema20", "ema50") is False else "EMA 20 / 50: no data"]
        bad += [b for b in self.conditions(v, cfg, "structure") if "EMA 9" not in b]         # EMA 9 may dip under 20 in a pullback
        drop, adx = v.adx_change(), v.raw("adx")
        if drop is not None and drop < -4 and adx < cfg.adx_min + 5:          # (it always dips in a pullback; a strong trend stays strong)
            bad.append(f"ADX is weakening ({drop:.1f} in 3 candles)")
        if bad:
            return Answer(reasons=bad)
        n = min(cfg.pullback_bars, v.i - v.day)
        low_at = v.i - n + 1 + int(v.l[-n:].argmin())
        low = float(v.l[low_at])
        before = v.h[max(v.day, low_at - 12): low_at + 1]
        high = float(before.max())
        if high - low < 1.0 * atr:
            return Answer(reasons=["no pullback: price hasn't come back by 1 ATR"])
        zones = {"EMA 9": v.t.x["ema9"][low_at] * v.g, "EMA 20": v.t.x["ema20"][low_at] * v.g, "VWAP": v.t.x["vwap"][low_at] * v.g}
        hit = [k for k, p in zones.items() if low <= p + ZONE * atr]
        if not hit:
            return Answer(reasons=["the pullback hasn't reached EMA 9, EMA 20 or VWAP"])
        e50 = v.price("ema50")
        if e50 is not None and v.c[-1] < e50:
            return Answer(reasons=["price is through EMA 50: the trend is broken, not pulling back"])
        turn = self.reversal(v)
        if low_at < v.i - 2 or not turn:
            return Answer(self.candidate(v, False, low, low, [f"pullback to {hit[-1]}"]), [f"at {hit[-1]}, waiting for a reversal candle"], True)
        vol = self.volume(v, cfg)
        if vol:
            return Answer(reasons=[vol], near=True)
        return Answer(self.candidate(v, True, float(v.l[-1]), low, [f"pullback to {hit[-1]} and {turn}", f"RVOL {v.raw('rvol'):.1f}×"]))

    def reversal(self, v) -> str | None:
        """A named reversal pattern on this candle, or a strong candle that closes beyond the one before it."""
        side = "bullish" if v.long else "bearish"
        names = {p.name for p in self.patterns.latest(v.t.frame(max(0, v.i - 25), v.i + 1)) if p.direction == side}
        named = next((n for n in REVERSALS[side] if n in names), None)
        if named and v.c[-1] > v.o[-1]:
            return named
        return "a strong reversal candle" if self.strong_candle(v) and v.c[-1] > v.h[-2] else None
