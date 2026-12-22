from __future__ import annotations

from .base_stop_loss import StopLossStrategy, clamp


class EmaStopLoss(StopLossStrategy):
    """Behind the EMA that has been carrying the move: on the right side, sloping with the trade, and held by at least
    70% of the last 10 closes. Among those the best mix of holding, slope and proximity is used."""
    key = "ema"

    def calculate(self, ctx):
        s = ctx.structure
        if not s.emas:
            return self.reject("not enough candles for the EMAs")
        best = None
        for e in s.emas:
            d, slope = ctx.behind(e.value), e.slope_atr * ctx.sign
            held = e.above if ctx.sign > 0 else 1 - e.above
            if d < ctx.cfg.min_sl_atr * 0.5 or d > 4 or slope <= 0 or held < 0.7:
                continue
            q = 0.4 * held + 0.3 * clamp(slope / 0.5) + 0.3 * clamp(1 - abs(d - 1.0) / 3)
            if best is None or q > best[0]:
                best = (q, e, held)
        if best is None:
            return self.reject("no EMA is close behind price, sloping with the trade and holding")
        q, e, held = best
        order = [x.value * ctx.sign for x in s.emas]
        aligned = len(order) > 1 and all(a > b for a, b in zip(order, order[1:]))
        return self.stop(ctx.beyond(e.value), 0.85 * q + 0.15 * aligned,
                         f"EMA {e.period} {e.value:.2f}, held by {held:.0%} of the last closes" + (", EMAs aligned" if aligned else ""))
