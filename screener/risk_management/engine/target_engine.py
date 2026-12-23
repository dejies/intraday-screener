"""Runs the target strategies for one stop and drops the targets that are too near or out of reach."""
from __future__ import annotations

from dataclasses import replace

from ..analysis.structure import TradeContext
from ..models import Rejection, TargetCandidate, round_to_tick
from ..target import create_target


class TargetEngine:
    def __init__(self, factory=create_target):
        self._factory = factory

    def evaluate(self, ctx: TradeContext, stop: float, methods) -> tuple[list[TargetCandidate], list[Rejection]]:
        good, bad = [], []
        for key in methods:
            r = self._factory(key).calculate(ctx, stop)
            if isinstance(r, Rejection):
                bad.append(r)
                continue
            for t in r:
                away = t.round_away == (ctx.sign > 0)              # up for BUY + away, or SELL + towards the entry
                t = replace(t, price=round_to_tick(t.price, ctx.tick, "up" if away else "down"))
                d = ctx.ahead(t.price)
                if t.price <= 0 or d < ctx.cfg.min_target_atr:
                    bad.append(Rejection(key, f"{t.reason}: {t.price:.2f} is too close to the entry"))
                elif d > ctx.cfg.max_target_atr:
                    bad.append(Rejection(key, f"{t.reason}: {t.price:.2f} is {d:.0f} ATR away, out of reach in the time left"))
                else:
                    good.append(t)
        return good, bad
