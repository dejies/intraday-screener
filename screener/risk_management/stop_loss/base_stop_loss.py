"""StopLossStrategy: one way of finding a stop. Pure: the same context always gives the same answer."""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..analysis.structure import TradeContext
from ..models import Rejection, StopCandidate


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


class StopLossStrategy(ABC):
    key: str

    @abstractmethod
    def calculate(self, ctx: TradeContext) -> StopCandidate | Rejection:
        """A stop (unrounded) with its quality and reason, or why this method doesn't apply here."""

    def reject(self, reason: str) -> Rejection:
        return Rejection(self.key, reason)

    def stop(self, price: float, quality: float, reason: str) -> StopCandidate:
        return StopCandidate(self.key, float(price), round(clamp(quality), 3), reason)
