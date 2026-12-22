"""The small value types the strategies and engines exchange. All prices are rupees per share."""
from __future__ import annotations

import enum
from dataclasses import dataclass


class Side(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        """+1 for BUY, -1 for SELL: (target - entry) x sign > 0 and (entry - stop) x sign > 0 on both sides."""
        return 1 if self is Side.BUY else -1


class TradeStatus(str, enum.Enum):
    VALID = "VALID"          # a stop and a target that pass every check
    INVALID = "INVALID"      # the data is fine, but no technically valid stop / target / RRR exists
    PENDING = "PENDING"      # not enough, or not fresh enough, data to say


@dataclass(frozen=True)
class StopCandidate:
    method: str
    price: float
    quality: float           # 0-1: how sound the structure behind it is
    reason: str


@dataclass(frozen=True)
class TargetCandidate:
    method: str
    price: float
    quality: float
    reason: str
    round_away: bool = False  # RRR targets round away from the entry, so the ratio asked for is really reached
    second_only: bool = False # may only be the second target, never stand in for the first


@dataclass(frozen=True)
class Rejection:
    method: str
    reason: str
