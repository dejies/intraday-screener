"""Stop-loss strategies and their factory: a new method is a class with a `key`, registered here."""
from .atr_stop_loss import AtrStopLoss
from .base_stop_loss import StopLossStrategy
from .breakout_stop_loss import BreakoutCandleStopLoss
from .ema_stop_loss import EmaStopLoss
from .swing_stop_loss import SwingStopLoss
from .vwap_stop_loss import VwapStopLoss

STOP_LOSS_STRATEGIES = {c.key: c for c in (SwingStopLoss, VwapStopLoss, EmaStopLoss, AtrStopLoss, BreakoutCandleStopLoss)}


def create_stop_loss(key: str) -> StopLossStrategy:
    return STOP_LOSS_STRATEGIES[key]()


__all__ = ["StopLossStrategy", "STOP_LOSS_STRATEGIES", "create_stop_loss", *(c.__name__ for c in STOP_LOSS_STRATEGIES.values())]
