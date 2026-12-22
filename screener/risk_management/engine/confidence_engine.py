"""Confidence 0-100: how well the levels are supported. It is NOT a probability of profit.

Nine components, each 0-1 times its points. A component without data is left out of the total instead of guessed; with
less than 60 of the 100 points measurable there is no score at all.
"""
from __future__ import annotations

from ..analysis.structure import TradeContext
from .automatic_selection_engine import Selection, agreement, rrr_fit, volatility_fit

POINTS = {"methods": 12, "agreement": 15, "swing": 12, "atr": 11, "vwap": 10, "ema": 10, "levels": 12, "pattern": 5,
          "risk_reward": 13}
MIN_MEASURED = 60
BANDS = ((85, "High"), (70, "Good"), (50, "Moderate"), (0, "Low"))


def label(score: int | None) -> str | None:
    return None if score is None else next(name for limit, name in BANDS if score >= limit)


class ConfidenceEngine:
    def score(self, ctx: TradeContext, sel: Selection) -> tuple[int | None, dict]:
        """(score, {component: [points, of]}); (None, ...) when too little could be measured."""
        if not sel.ok:
            return None, {}
        parts = {k: v for k, v in self._parts(ctx, sel).items() if v is not None}
        of = sum(POINTS[k] for k in parts)
        shown = {k: [round(POINTS[k] * v, 1), POINTS[k]] for k, v in parts.items()}
        if of < MIN_MEASURED:
            return None, shown
        return round(sum(POINTS[k] * v for k, v in parts.items()) / of * 100), shown

    @staticmethod
    def _parts(ctx: TradeContext, sel: Selection) -> dict:
        s, st, t = ctx.structure, sel.stop, sel.target
        single = sel.evaluated_stops < 2                    # one method chosen by hand: nothing to compare with
        sided = [x for x in s.swings if x.kind == ("low" if ctx.sign > 0 else "high")]
        emas = [e.value * ctx.sign for e in s.emas]
        ups = sum(a > b for a, b in zip(emas, emas[1:]))
        near = [lv.strength for lv in s.levels if abs(lv.price - t.price) <= 0.35 * ctx.atr
                or 0 <= (lv.price - st.price) * ctx.sign <= max(ctx.buffer, 0.35 * ctx.atr)]
        vwap = None
        if s.vwap is not None:
            vwap = 0.0 if ctx.behind(s.vwap) <= 0 else 1.0 if (s.vwap_slope_atr or 0) * ctx.sign >= 0 else 0.6
        ratio_ok = s.atr_ratio is not None and 0.6 <= s.atr_ratio <= 1.7
        return {
            "methods": None if single else len(sel.stops) / sel.evaluated_stops,
            "agreement": None if single else min(1.0, (agreement(st.price, st.method, sel.stops, ctx.atr)
                                                       + agreement(t.price, t.method, sel.targets, ctx.atr)) / 3),
            "swing": max((x.strength for x in sided[-2:]), default=0.0),
            "atr": None if s.atr_ratio is None else volatility_fit(ctx.behind(st.price)) * (1.0 if ratio_ok else 0.5),
            "vwap": vwap,
            "ema": None if len(emas) < 2 else ups / (len(emas) - 1),
            "levels": max(near, default=0.0),
            "pattern": max((p.quality for p in s.patterns if p.side == ctx.side.value), default=0.0),
            "risk_reward": rrr_fit(sel.rrr, ctx.cfg.min_rrr),
        }
