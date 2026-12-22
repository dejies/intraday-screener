from __future__ import annotations

from .base_target import TargetStrategy

RATIOS = (1.272, 1.618, 2.0)
MIN_LEG = 2.0            # x ATR


class FibonacciTarget(TargetStrategy):
    """Extensions of the last confirmed leg: from swing A to swing B, target = A + (B - A) x ratio."""
    key = "fibonacci"

    def calculate(self, ctx, stop):
        start, end = ("low", "high") if ctx.sign > 0 else ("high", "low")
        sw = ctx.structure.swings
        b = next((x for x in reversed(sw) if x.kind == end), None)
        a = next((x for x in reversed(sw) if x.kind == start and b is not None and x.index < b.index), None)
        if a is None or b is None:
            return self.reject("no confirmed leg between two swings")
        leg = (b.price - a.price) * ctx.sign
        if leg < MIN_LEG * ctx.atr:
            return self.reject(f"the last leg {a.price:.2f} → {b.price:.2f} is under {MIN_LEG:g} ATR")
        edge = ctx.structure.low[b.index:].min() if ctx.sign > 0 else ctx.structure.high[b.index:].max()
        if (min(edge * ctx.sign, ctx.entry * ctx.sign)) <= a.price * ctx.sign:
            return self.reject(f"the leg's start {a.price:.2f} has been broken")
        q = 0.45 + 0.25 * (a.strength + b.strength) / 2
        out = [self.target(a.price + ctx.sign * leg * r, q + (0.1 if r == 1.618 else 0),
                           f"{r:g} extension of {a.price:.2f} → {b.price:.2f}") for r in RATIOS]
        out = [t for t in out if ctx.ahead(t.price) > 0]
        return out or self.reject("price is already past the 2.0 extension")
