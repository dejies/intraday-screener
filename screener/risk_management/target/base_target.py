"""TargetStrategy: one way of finding profit targets for an entry and a stop."""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..analysis.structure import TradeContext
from ..models import Rejection, TargetCandidate


class TargetStrategy(ABC):
    key: str

    @abstractmethod
    def calculate(self, ctx: TradeContext, stop: float) -> list[TargetCandidate] | Rejection:
        """Targets (unrounded), nearest first, or why this method has none here."""

    def reject(self, reason: str) -> Rejection:
        return Rejection(self.key, reason)

    def target(self, price: float, quality: float, reason: str, round_away: bool = False,
               second_only: bool = False) -> TargetCandidate:
        return TargetCandidate(self.key, float(price), round(max(0.0, min(1.0, quality)), 3), reason, round_away, second_only)
