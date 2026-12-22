"""Chooses one stop and one target. Levels are never averaged: each pair of real levels is checked, then scored.

    pair score = stop weight x stop fit + target weight x target fit          (weights: shares of their total)
    stop fit   = 60% structure + 25% distance suits the volatility + 15% other methods agree
    target fit = 60% structure + 25% risk : reward + 15% other methods agree

A method picked by hand goes through the same checks with a single method in the list.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..analysis.structure import TradeContext
from ..config import STOP_METHODS, TARGET_METHODS
from ..models import Rejection, StopCandidate, TargetCandidate
from .risk_reward_validator import RiskRewardValidator
from .stop_loss_engine import StopLossEngine
from .target_engine import TargetEngine

AGREE_ATR = 0.5              # two methods "agree" when their prices are this close


@dataclass(frozen=True)
class Selection:
    stop: StopCandidate | None = None
    target: TargetCandidate | None = None
    target2: TargetCandidate | None = None
    rrr: float | None = None
    stops: tuple = ()                    # every stop that passed the stop checks
    targets: tuple = ()                  # every target found for the chosen stop
    evaluated_stops: int = 0
    reason: str = ""                     # set when nothing valid was found
    explanation: tuple = ()
    rejections: tuple = field(default=())

    @property
    def ok(self) -> bool:
        return self.stop is not None and self.target is not None


def volatility_fit(atr_distance: float) -> float:
    """1 for a stop 1-2.5 ATR away, falling to 0.3 at 0.5 and 4.5 ATR."""
    d = atr_distance
    if d < 1:
        return max(0.3, 0.3 + 0.7 * (d - 0.5) / 0.5)
    return 1.0 if d <= 2.5 else max(0.3, 1 - 0.7 * (d - 2.5) / 2)


def rrr_fit(ratio: float, minimum: float) -> float:
    """1 from the minimum to twice it, then falling: a very distant target is rarely reached in a day."""
    m = max(minimum, 1.0)
    return 1.0 if ratio <= 2 * m else max(0.3, 1 - 0.7 * (ratio - 2 * m) / (2 * m))


def agreement(price: float, method: str, others, atr: float) -> int:
    return len({o.method for o in others if o.method != method and abs(o.price - price) <= AGREE_ATR * atr})


class AutomaticSelectionEngine:
    def __init__(self, stops: StopLossEngine | None = None, targets: TargetEngine | None = None,
                 validator: RiskRewardValidator | None = None):
        self.stops, self.targets = stops or StopLossEngine(), targets or TargetEngine()
        self.validator = validator or RiskRewardValidator()

    def select(self, ctx: TradeContext) -> Selection:
        cfg = ctx.cfg
        s_methods, t_methods = cfg.stop_methods(), cfg.target_methods()
        stops, bad = self.stops.evaluate(ctx, s_methods)
        if not stops:
            return Selection(evaluated_stops=len(s_methods), rejections=tuple(bad),
                             reason="no valid stop-loss: " + "; ".join(f"{STOP_METHODS[r.method]}: {r.reason}" for r in bad[:2]))
        w_s, w_t = self._shares(cfg.stop_weights, s_methods), self._shares(cfg.target_weights, t_methods)
        best, failed, notes = None, [], list(bad)
        for st in stops:
            targets, t_bad = self.targets.evaluate(ctx, st.price, t_methods)
            notes += [r for r in t_bad if r not in notes]
            fit_s = 0.6 * st.quality + 0.25 * volatility_fit(ctx.behind(st.price)) + 0.15 * min(1, agreement(st.price, st.method, stops, ctx.atr) / 2)
            for t in targets:
                if t.second_only:
                    continue
                v = self.validator.check(ctx, st.price, t.price)
                if not v.ok:
                    failed.append((v, st, t))
                    continue
                fit_t = 0.6 * t.quality + 0.25 * rrr_fit(v.ratio, cfg.min_rrr) + 0.15 * min(1, agreement(t.price, t.method, targets, ctx.atr) / 2)
                score = w_s[st.method] * fit_s + w_t[t.method] * fit_t
                key = (score, -abs(ctx.entry - st.price))                # a tie: the closer stop
                if best is None or key > best[0]:
                    best = (key, st, t, v.ratio, targets, fit_s, fit_t)
        if best is None:
            # the stop is shown, so it is clear what was missing; a target is never invented
            top = max(stops, key=lambda x: (w_s[x.method], x.quality))
            return Selection(stop=top, stops=tuple(stops), evaluated_stops=len(s_methods), rejections=tuple(notes),
                             reason=self._why_not(failed, notes))
        _, st, t, ratio, targets, fit_s, fit_t = best
        return Selection(stop=st, target=t, target2=self._second(ctx, t, targets), rrr=ratio, stops=tuple(stops),
                         targets=tuple(targets), evaluated_stops=len(s_methods), rejections=tuple(notes),
                         explanation=self._explain(ctx, st, t, ratio, stops, targets, fit_s, fit_t, notes))

    @staticmethod
    def _shares(weights: dict, methods) -> dict:
        total = sum(weights.get(m, 0) for m in methods)
        return {m: weights.get(m, 0) / total if total > 0 else 1 / len(methods) for m in methods}

    def _second(self, ctx, first, targets):
        """The nearest further target (at least 0.5 ATR on) whose path is as clear; none is fine."""
        far = [t for t in targets if ctx.ahead(t.price) >= ctx.ahead(first.price) + 0.5 and ctx.obstruction(t.price) is None]
        return min(far, key=lambda t: ctx.ahead(t.price)) if far else None

    @staticmethod
    def _why_not(failed, notes) -> str:
        blocked = [x for x in failed if x[0].kind == "blocked"]
        if blocked:
            return f"no clear path to a target: {blocked[0][0].reason}"
        low = [x for x in failed if x[0].ratio is not None]
        if low:
            v, st, t = max(low, key=lambda x: x[0].ratio)
            return f"best pair ({STOP_METHODS[st.method]} stop {st.price:.2f}, {TARGET_METHODS[t.method]} target {t.price:.2f}): {v.reason}"
        only = [r for r in notes if r.method in TARGET_METHODS]
        return "no valid target: " + ("; ".join(f"{TARGET_METHODS[r.method]}: {r.reason}" for r in only[:2]) or "none found")

    @staticmethod
    def _explain(ctx, st, t, ratio, stops, targets, fit_s, fit_t, notes) -> tuple:
        auto_s, auto_t = ctx.cfg.stop_method == "auto", ctx.cfg.target_method == "auto"
        a_s, a_t = agreement(st.price, st.method, stops, ctx.atr), agreement(t.price, t.method, targets, ctx.atr)
        lines = [f"Stop {st.price:.2f} — {STOP_METHODS[st.method]}: {st.reason}; {ctx.behind(st.price):.1f} ATR from the entry"
                 + (f"; {a_s} other method{'s' if a_s != 1 else ''} within {AGREE_ATR:g} ATR" if len(stops) > 1 else ""),
                 f"Target {t.price:.2f} — {TARGET_METHODS[t.method]}: {t.reason}; 1:{ratio:.2f}, no major level in the way"
                 + (f"; {a_t} other method{'s' if a_t != 1 else ''} nearby" if a_t else "")]
        others = [f"{STOP_METHODS[x.method]} {x.price:.2f}" for x in stops if x is not st]
        if auto_s or auto_t:
            lines.append(f"Chosen automatically: the best weighted pair (stop fit {fit_s * 100:.0f}, target fit {fit_t * 100:.0f} of 100)"
                         + (f". Other valid stops: {', '.join(others)}" if others else ""))
        else:
            lines.append("Both methods chosen by hand")
        skipped = [f"{STOP_METHODS.get(r.method) or TARGET_METHODS.get(r.method)}: {r.reason}" for r in notes][:4]
        if skipped:
            lines.append("Not used: " + "; ".join(skipped))
        return tuple(lines)
