from __future__ import annotations

from .base_stop_loss import StopLossStrategy


class AtrStopLoss(StopLossStrategy):
    """Entry -/+ ATR x multiplier (completed candles). Always available; sounder when volatility is normal."""
    key = "atr"

    def calculate(self, ctx):
        s, m = ctx.structure, ctx.cfg.atr_mult
        r = s.atr_ratio
        normal = r is not None and 0.6 <= r <= 1.7
        return self.stop(ctx.entry - ctx.sign * m * ctx.atr, 0.65 if normal else 0.4,
                         f"{m:g} × ATR {ctx.atr:.2f}" + ("" if normal else ", volatility is unusual or its norm unknown"))
