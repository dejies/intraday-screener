from __future__ import annotations

from .base_target import TargetStrategy


class ChartPatternTarget(TargetStrategy):
    """The measured move of a confirmed chart pattern in the trade's direction."""
    key = "chart_pattern"

    def calculate(self, ctx, stop):
        mine = [p for p in ctx.structure.patterns if p.side == ctx.side.value]
        out = [self.target(p.target, p.quality, f"{p.name}: {p.height:.2f} measured move from {p.trigger:.2f}")
               for p in mine if ctx.ahead(p.target) > 0 and ctx.behind(p.trigger) >= -0.1]
        if out:
            return sorted(out, key=lambda t: ctx.ahead(t.price))
        return self.reject("a pattern's move is already done or it no longer holds" if mine else "no confirmed chart pattern")
