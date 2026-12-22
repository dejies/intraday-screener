from __future__ import annotations

from .base_stop_loss import StopLossStrategy, clamp


class SwingStopLoss(StopLossStrategy):
    """Behind the most recent confirmed swing low (BUY) / swing high (SELL)."""
    key = "swing"

    def calculate(self, ctx):
        s, kind = ctx.structure, "low" if ctx.sign > 0 else "high"
        sw = next((x for x in reversed(s.swings) if x.kind == kind), None)
        if sw is None:
            return self.reject(f"no confirmed swing {kind} in the candles")
        if ctx.behind(sw.price) <= 0:
            return self.reject(f"the last swing {kind} {sw.price:.2f} is on the wrong side of the entry")
        after = s.low[sw.index + 1:] if ctx.sign > 0 else s.high[sw.index + 1:]
        worst = after.min() if ctx.sign > 0 else after.max()
        if (worst - sw.price) * ctx.sign < 0:
            return self.reject(f"the last swing {kind} {sw.price:.2f} has been broken since (to {worst:.2f})")
        age = len(s.close) - 1 - sw.index
        quality = 0.45 + 0.35 * sw.strength + 0.2 * clamp(1 - age / 60)
        return self.stop(ctx.beyond(sw.price), quality,
                         f"swing {kind} {sw.price:.2f}, confirmed {len(s.close) - 1 - sw.confirmed} candles ago")
