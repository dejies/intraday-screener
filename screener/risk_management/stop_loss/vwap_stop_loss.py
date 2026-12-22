from __future__ import annotations

from .base_stop_loss import StopLossStrategy, clamp


class VwapStopLoss(StopLossStrategy):
    """Behind VWAP, when price is on the right side of it, near it, and VWAP isn't moving against the trade."""
    key = "vwap"

    def calculate(self, ctx):
        s = ctx.structure
        if s.vwap is None:
            return self.reject("no VWAP yet today")
        d = ctx.behind(s.vwap)
        if d <= 0:
            return self.reject(f"price is {'below' if ctx.sign > 0 else 'above'} VWAP {s.vwap:.2f}")
        if d > ctx.cfg.vwap_max_atr:
            return self.reject(f"VWAP {s.vwap:.2f} is {d:.1f} ATR away (more than {ctx.cfg.vwap_max_atr:g}): not relevant here")
        slope = (s.vwap_slope_atr or 0.0) * ctx.sign
        if slope < -0.3:
            return self.reject(f"VWAP {s.vwap:.2f} is moving against the trade")
        lo, hi = s.low[max(s.today, len(s.low) - 20):], s.high[max(s.today, len(s.high) - 20):]
        edge = lo if ctx.sign > 0 else hi
        tested = bool((abs(edge - s.vwap) <= 0.3 * ctx.atr).any())           # price came back to it and held
        quality = 0.45 + 0.2 * clamp(slope / 0.3) + 0.2 * tested + 0.15 * (1 - d / ctx.cfg.vwap_max_atr)
        return self.stop(ctx.beyond(s.vwap), quality,
                         f"VWAP {s.vwap:.2f} as {'support' if ctx.sign > 0 else 'resistance'}" + (", tested recently" if tested else ""))
