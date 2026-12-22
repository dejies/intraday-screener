"""Confirmed swing highs and lows (fractal pivots).

Candle i is a swing high when its high is above the `left` highs before it and not below the `right` highs after it.
It is known only once those `right` candles have completed: `confirmed` is that candle, and a pivot still waiting for
them isn't returned. The caller passes completed candles only, so nothing here looks ahead.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Swing:
    kind: str                # "high" / "low"
    index: int
    price: float
    confirmed: int           # index of the candle that confirmed it
    strength: float          # 0-1: how far price moved away on both sides (2 x ATR or more = 1)


def find_swings(high, low, atr, left: int = 3, right: int = 3, min_atr: float = 0.5) -> list[Swing]:
    h, lo, a = (np.asarray(x, dtype=float) for x in (high, low, atr))
    out: list[Swing] = []
    for i in range(left, len(h) - right):
        if not (np.isfinite(a[i]) and a[i] > 0):
            continue
        before, after = slice(i - left, i), slice(i + 1, i + 1 + right)
        if h[i] > h[before].max() and h[i] >= h[after].max():
            move = h[i] - max(lo[before].min(), lo[after].min())        # the smaller of the rise and the fall
            if move >= min_atr * a[i]:
                out.append(Swing("high", i, float(h[i]), i + right, float(min(1.0, move / (2 * a[i])))))
        if lo[i] < lo[before].min() and lo[i] <= lo[after].min():
            move = min(h[before].max(), h[after].max()) - lo[i]
            if move >= min_atr * a[i]:
                out.append(Swing("low", i, float(lo[i]), i + right, float(min(1.0, move / (2 * a[i])))))
    return out
