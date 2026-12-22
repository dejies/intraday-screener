from __future__ import annotations

from .base_target import TargetStrategy

SIGNIFICANT = 0.4        # weaker levels (a single swing) aren't targets
IN_FRONT = 0.1           # x ATR: take profit just before the level, where the opposing orders wait


class SupportResistanceTarget(TargetStrategy):
    """Just in front of the next significant resistance (BUY) / support (SELL)."""
    key = "support_resistance"

    def calculate(self, ctx, stop):
        out = []
        for lv in ctx.ahead_levels:
            if lv.strength < SIGNIFICANT or ctx.ahead(lv.price) < ctx.cfg.min_target_atr + IN_FRONT:
                continue
            out.append(self.target(lv.price - ctx.sign * IN_FRONT * ctx.atr, 0.5 + 0.5 * lv.strength,
                                   f"in front of the {lv.name} {lv.price:.2f}"))
        word = "resistance" if ctx.sign > 0 else "support"
        return out[:4] or self.reject(f"no significant {word} far enough ahead")
