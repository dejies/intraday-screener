"""TradeLevels: one stock's suggested levels, as the dashboard shows them. Suggestions only - never an order."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .trade_levels import TradeStatus


@dataclass(frozen=True)
class TradeLevels:
    symbol: str
    status: TradeStatus
    reason: str = ""                       # why INVALID / PENDING
    side: str | None = None
    entry: float | None = None
    stop: float | None = None
    target1: float | None = None
    target2: float | None = None
    risk: float | None = None
    reward: float | None = None            # to target 1
    rrr: float | None = None
    net_rrr: float | None = None
    sl_method: str | None = None
    target_method: str | None = None
    target2_method: str | None = None
    sl_distance_pct: float | None = None
    confidence: int | None = None          # agreement and quality of the levels, NOT a probability of profit
    confidence_label: str | None = None
    confidence_parts: dict = field(default_factory=dict)
    explanation: tuple = ()
    as_of: str | None = None               # start of the last completed candle used
    entered: bool = False

    def as_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        d["explanation"] = list(self.explanation)
        return d
