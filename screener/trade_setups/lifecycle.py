"""The states of a setup and which may follow which. Every change goes through `move`, which refuses anything else."""
from __future__ import annotations

import enum
from datetime import datetime


class State(str, enum.Enum):
    STOCK_IDENTIFIED = "STOCK_IDENTIFIED"
    SETUP_DETECTED = "SETUP_DETECTED"
    SIGNAL_CONFIRMED = "SIGNAL_CONFIRMED"
    ENTRY_PENDING = "ENTRY_PENDING"
    ENTRY_TRIGGERED = "ENTRY_TRIGGERED"
    TRADE_ACTIVE = "TRADE_ACTIVE"
    TARGET_1_HIT = "TARGET_1_HIT"
    TARGET_2_HIT = "TARGET_2_HIT"
    TARGET_3_HIT = "TARGET_3_HIT"
    STOPLOSS_HIT = "STOPLOSS_HIT"
    EXPIRED = "EXPIRED"
    MISSED = "MISSED"
    CANCELLED = "CANCELLED"
    CLOSED = "CLOSED"


S = State
_DROPPED = {S.EXPIRED, S.CANCELLED}
NEXT = {
    None: {S.STOCK_IDENTIFIED},
    S.STOCK_IDENTIFIED: {S.SETUP_DETECTED} | _DROPPED,
    S.SETUP_DETECTED: {S.SIGNAL_CONFIRMED} | _DROPPED,
    S.SIGNAL_CONFIRMED: {S.ENTRY_PENDING} | _DROPPED,
    S.ENTRY_PENDING: {S.ENTRY_TRIGGERED, S.MISSED} | _DROPPED,
    S.ENTRY_TRIGGERED: {S.TRADE_ACTIVE},
    S.TRADE_ACTIVE: {S.TARGET_1_HIT, S.STOPLOSS_HIT, S.CLOSED},
    S.TARGET_1_HIT: {S.TARGET_2_HIT, S.STOPLOSS_HIT, S.CLOSED},
    S.TARGET_2_HIT: {S.TARGET_3_HIT, S.STOPLOSS_HIT, S.CLOSED},
    S.TARGET_3_HIT: {S.CLOSED},
    S.STOPLOSS_HIT: {S.CLOSED},
    S.EXPIRED: set(), S.MISSED: set(), S.CANCELLED: set(), S.CLOSED: set(),
}
WAITING = {S.STOCK_IDENTIFIED, S.SETUP_DETECTED}
OPEN = {S.ENTRY_TRIGGERED, S.TRADE_ACTIVE, S.TARGET_1_HIT, S.TARGET_2_HIT, S.TARGET_3_HIT}
FINAL = {s for s, n in NEXT.items() if s is not None and not n}


class InvalidTransition(ValueError):
    pass


def move(setup, new: State, at: datetime, reason: str = "", price: float | None = None) -> None:
    if new not in NEXT[setup.state]:
        raise InvalidTransition(f"{setup.symbol} {setup.strategy}: {setup.state and setup.state.value} -> {new.value} isn't allowed")
    setup.history.append({"from": setup.state.value if setup.state else None, "to": new.value, "at": at, "reason": reason, "price": price})
    setup.state, setup.updated = new, at
    if reason:
        setup.reason = reason
