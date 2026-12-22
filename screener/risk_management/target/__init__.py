"""Target strategies and their factory: a new method is a class with a `key`, registered here."""
from .base_target import TargetStrategy
from .chart_pattern_target import ChartPatternTarget
from .fibonacci_target import FibonacciTarget
from .risk_reward_target import RiskRewardTarget
from .support_resistance_target import SupportResistanceTarget

TARGET_STRATEGIES = {c.key: c for c in (SupportResistanceTarget, FibonacciTarget, RiskRewardTarget, ChartPatternTarget)}


def create_target(key: str) -> TargetStrategy:
    return TARGET_STRATEGIES[key]()


__all__ = ["TargetStrategy", "TARGET_STRATEGIES", "create_target", *(c.__name__ for c in TARGET_STRATEGIES.values())]
