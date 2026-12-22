"""Risk / reward arithmetic. (Price steps: screener/ticks.py.)"""
from __future__ import annotations

from dataclasses import dataclass

from ...ticks import nse_tick, round_to_tick  # noqa: F401  (re-exported by models)
from .trade_levels import Side

def tighten_only(side: Side, current: float, proposed: float) -> float:
    """The stop of an entered trade: it may move towards the price, never away from it."""
    return max(current, proposed) if side is Side.BUY else min(current, proposed)


@dataclass(frozen=True)
class RiskReward:
    risk: float
    reward: float

    @classmethod
    def of(cls, side: Side, entry: float, stop: float, target: float) -> "RiskReward":
        return cls((entry - stop) * side.sign, (target - entry) * side.sign)

    @property
    def ratio(self) -> float | None:
        return self.reward / self.risk if self.risk > 1e-9 else None


def net_ratio(side: Side, entry: float, stop: float, target: float, costs: dict, capital: float) -> float | None:
    """RRR after the brokerage, taxes and slippage of config.BACKTEST['costs'], for a `capital`-sized position."""
    from ...backtest import charges
    if not entry or entry <= 0:
        return None
    qty = max(1, int(capital // entry))

    def cost(exit_price: float) -> float:
        a, b = entry * qty, exit_price * qty
        buy, sell = (a, b) if side is Side.BUY else (b, a)
        return charges(buy, sell, costs) + (a + b) * costs["slippage_bps"] / 1e4
    rr = RiskReward.of(side, entry, stop, target)
    loss = rr.risk * qty + cost(stop)
    return (rr.reward * qty - cost(target)) / loss if loss > 0 else None
