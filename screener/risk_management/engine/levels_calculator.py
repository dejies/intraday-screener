"""One stock's market structure + direction + price -> TradeLevels. Pure (no I/O, no state)."""
from __future__ import annotations

from ..analysis.structure import MarketStructure, TradeContext
from ..config import STOP_METHODS, TARGET_METHODS, RiskManagementConfig
from ..models import RiskReward, Side, TradeLevels, TradeStatus, round_to_tick
from ..models.risk_reward import net_ratio
from .automatic_selection_engine import AutomaticSelectionEngine
from .confidence_engine import ConfidenceEngine, label


class LevelsCalculator:
    def __init__(self, selector: AutomaticSelectionEngine | None = None, confidence: ConfidenceEngine | None = None,
                 costs: dict | None = None, capital: float = 100_000):
        self.selector = selector or AutomaticSelectionEngine()
        self.confidence = confidence or ConfidenceEngine()
        self.costs, self.capital = costs, capital

    def calculate(self, symbol: str, side: Side, price: float, tick: float, structure: MarketStructure,
                  cfg: RiskManagementConfig) -> TradeLevels:
        entry = round_to_tick(price, tick)
        ctx = TradeContext(symbol, side, entry, tick, structure, cfg)
        sel = self.selector.select(ctx)
        base = {"symbol": symbol, "side": side.value, "entry": entry, "as_of": structure.as_of.strftime("%Y-%m-%d %H:%M")}
        if sel.stop is not None:
            risk = round((entry - sel.stop.price) * side.sign, 4)
            base.update(stop=sel.stop.price, sl_method=STOP_METHODS[sel.stop.method], risk=risk,
                        sl_distance_pct=round(risk / entry * 100, 3))
        if not sel.ok:
            return TradeLevels(status=TradeStatus.INVALID, reason=sel.reason, **base)
        rr = RiskReward.of(side, entry, sel.stop.price, sel.target.price)
        score, parts = self.confidence.score(ctx, sel)
        net = (net_ratio(side, entry, sel.stop.price, sel.target.price, self.costs, self.capital)
               if cfg.net_costs and self.costs else None)
        t2 = sel.target2
        return TradeLevels(
            status=TradeStatus.VALID, target1=sel.target.price, target_method=TARGET_METHODS[sel.target.method],
            target2=t2.price if t2 else None, target2_method=TARGET_METHODS[t2.method] if t2 else None,
            reward=round(rr.reward, 4), rrr=round(rr.ratio, 2), net_rrr=round(net, 2) if net is not None else None,
            confidence=score, confidence_label=label(score), confidence_parts=parts, explanation=sel.explanation, **base)
