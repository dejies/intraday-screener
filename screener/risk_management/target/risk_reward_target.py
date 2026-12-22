from __future__ import annotations

from ..config.risk_management_config import RRR_CHOICES
from .base_target import TargetStrategy


class RiskRewardTarget(TargetStrategy):
    """Entry +/- risk x the chosen ratio; the second target is the next ratio in the list."""
    key = "risk_reward"

    def calculate(self, ctx, stop):
        risk = (ctx.entry - stop) * ctx.sign
        if risk <= 0:
            return self.reject("the stop isn't behind the entry")
        r = ctx.cfg.rrr
        ratios = [r, next((x for x in RRR_CHOICES if x > r), r + 1)]
        return [self.target(ctx.entry + ctx.sign * risk * x, 0.55, f"1:{x:g} of the {risk:.2f} risk", round_away=True, second_only=x != r)
                for x in ratios]
