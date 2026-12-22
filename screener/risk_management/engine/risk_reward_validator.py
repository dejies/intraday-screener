"""The last word on a stop / target pair: direction, RRR and a clear path to the target."""
from __future__ import annotations

from dataclasses import dataclass

from ..analysis.structure import TradeContext
from ..models import RiskReward


@dataclass(frozen=True)
class Verdict:
    ok: bool
    kind: str = ""           # "direction" / "rrr" / "blocked"
    reason: str = ""
    ratio: float | None = None


class RiskRewardValidator:
    def check(self, ctx: TradeContext, stop: float, target: float) -> Verdict:
        rr = RiskReward.of(ctx.side, ctx.entry, stop, target)
        if rr.risk <= 0 or rr.reward <= 0 or rr.ratio is None:
            return Verdict(False, "direction", "stop and target must be on opposite sides of the entry")
        need = ctx.cfg.min_rrr
        if rr.ratio < need - 1e-6:
            return Verdict(False, "rrr", f"risk : reward is 1:{rr.ratio:.2f}, the minimum is 1:{need:g}", rr.ratio)
        lv = ctx.obstruction(target)
        if lv is not None:
            return Verdict(False, "blocked", f"the {lv.name} {lv.price:.2f} stands before the target {target:.2f}", rr.ratio)
        return Verdict(True, ratio=rr.ratio)
