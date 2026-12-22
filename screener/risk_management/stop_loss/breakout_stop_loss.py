from __future__ import annotations

from .base_stop_loss import StopLossStrategy, clamp


class BreakoutCandleStopLoss(StopLossStrategy):
    """Behind the low (BUY) / high (SELL) of the breakout candle, if it is a sound one and its level still holds."""
    key = "breakout"

    def calculate(self, ctx):
        s = ctx.structure
        brk = s.breaks.get(ctx.side)
        word = "breakout" if ctx.sign > 0 else "breakdown"
        if brk is None:
            return self.reject(f"no recent {word} candle")
        i, level = brk
        o, h, lo, c = s.open[i], s.high[i], s.low[i], s.close[i]
        rng, atr = h - lo, s.atr_series[i]
        if rng <= 0 or rng < 0.5 * atr:
            return self.reject(f"the {word} candle is too small to mean much")
        if rng > 3 * atr:
            return self.reject(f"the {word} candle is abnormal ({rng / atr:.1f} × ATR)")
        body = (c - o) * ctx.sign / rng
        near = ((c - lo) if ctx.sign > 0 else (h - c)) / rng                    # 1 = closed at its extreme
        if body < 0.4 or near < 0.6:
            return self.reject(f"weak {word} candle: small body or a long wick against it")
        if ((s.close[i:] - level) * ctx.sign <= 0).any():
            return self.reject(f"the {word} failed: a later close is back through {level:.2f}")
        base = s.volume[max(0, i - 20):i].mean() if i else 0
        loud = base > 0 and s.volume[i] >= 1.2 * base
        edge = lo if ctx.sign > 0 else h
        return self.stop(ctx.beyond(edge), 0.4 + 0.2 * clamp(body) + 0.15 * near + 0.25 * loud,
                         f"{word} candle {'low' if ctx.sign > 0 else 'high'} {edge:.2f}" + (", on raised volume" if loud else ""))
