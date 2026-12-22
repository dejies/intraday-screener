"""Risk / reward arithmetic and NSE price steps."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .trade_levels import Side

# NSE cash-market tick by price band, used when Dhan's instrument list has no tick for the stock.
TICK_BANDS = ((250, 0.01), (1000, 0.05), (5000, 0.10), (10000, 0.50), (20000, 1.00))
TOP_TICK = 5.00


def nse_tick(price: float) -> float:
    for limit, tick in TICK_BANDS:
        if price < limit:
            return tick
    return TOP_TICK


def round_to_tick(price: float, tick: float, mode: str = "nearest") -> float:
    """A multiple of `tick`: "down", "up" or "nearest". (The epsilon keeps 100.05 / 0.05 = 2000.9999 a multiple.)"""
    if not (tick and tick > 0) or not math.isfinite(price):
        return price
    q = price / tick
    n = math.floor(q + 1e-6) if mode == "down" else math.ceil(q - 1e-6) if mode == "up" else math.floor(q + 0.5)
    return round(n * tick, 4)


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
