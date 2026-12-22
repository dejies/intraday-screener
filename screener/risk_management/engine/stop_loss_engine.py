"""Runs the stop-loss strategies and checks what each returns."""
from __future__ import annotations

from dataclasses import replace

from ..analysis.structure import TradeContext
from ..models import Rejection, StopCandidate, round_to_tick
from ..stop_loss import create_stop_loss


class StopLossEngine:
    def __init__(self, factory=create_stop_loss):
        self._factory = factory

    def evaluate(self, ctx: TradeContext, methods) -> tuple[list[StopCandidate], list[Rejection]]:
        good, bad = [], []
        for key in methods:
            r = self._factory(key).calculate(ctx)
            if isinstance(r, StopCandidate):
                # away from the entry: the rounded stop never sits inside the level it protects
                r = replace(r, price=round_to_tick(r.price, ctx.tick, "down" if ctx.sign > 0 else "up"))
                why = self.problem(ctx, r.price)
                r = Rejection(key, f"{r.reason}: {why}") if why else r
            (good if isinstance(r, StopCandidate) else bad).append(r)
        return good, bad

    @staticmethod
    def problem(ctx: TradeContext, stop: float) -> str | None:
        risk = (ctx.entry - stop) * ctx.sign
        if stop <= 0 or risk <= 0:
            return f"a stop at {stop:.2f} isn't {'below' if ctx.sign > 0 else 'above'} the entry"
        if risk < ctx.cfg.min_sl_atr * ctx.atr or risk < 2 * ctx.tick - 1e-9:
            return f"a stop at {stop:.2f} is inside normal noise ({risk / ctx.atr:.1f} ATR, needs {ctx.cfg.min_sl_atr:g})"
        pct = risk / ctx.entry * 100
        if pct > ctx.cfg.max_sl_pct:
            return f"a stop at {stop:.2f} is {pct:.2f}% away (maximum {ctx.cfg.max_sl_pct:g}%)"
        return None
