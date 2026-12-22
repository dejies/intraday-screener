"""Support / resistance levels with a strength from 0 to 1.

The day, opening-range, previous-day and pivot levels are the ones the screener already calculated (its table rows);
confirmed swings are added. Levels within 0.25 ATR of each other are one zone, stronger than its members:
1 - (1 - a)(1 - b)... Two swings at one price make 0.58, three 0.73; `major_level` (0.7) is where a level counts as
major and may not stand between the entry and a target.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .swings import Swing

ROW_LEVELS = (("pdh", "previous day high", 0.75), ("pdl", "previous day low", 0.75), ("day_high", "day high", 0.75),
              ("day_low", "day low", 0.75), ("or_high", "opening range high", 0.5), ("or_low", "opening range low", 0.5),
              ("pivot", "pivot", 0.45), ("r1", "pivot R1", 0.45), ("s1", "pivot S1", 0.45), ("r2", "pivot R2", 0.4),
              ("s2", "pivot S2", 0.4))
SWING_STRENGTH = 0.35
ZONE_ATR = 0.25


@dataclass(frozen=True)
class Level:
    name: str
    price: float
    strength: float


def build_levels(row: dict, swings: list[Swing], atr: float) -> tuple[Level, ...]:
    raw = []
    for key, name, strength in ROW_LEVELS:
        v = row.get(key)
        if v is None or not math.isfinite(float(v)) or float(v) <= 0:
            continue
        if key.startswith("or_") and not row.get("or_complete"):
            continue
        raw.append(Level(name, float(v), strength))
    raw += [Level(f"swing {s.kind}", s.price, SWING_STRENGTH) for s in swings]
    raw.sort(key=lambda x: x.price)
    zones: list[list[Level]] = []
    for lv in raw:
        if zones and lv.price - zones[-1][0].price <= ZONE_ATR * atr:
            zones[-1].append(lv)
        else:
            zones.append([lv])
    out = []
    for z in zones:
        top = max(z, key=lambda x: x.strength)
        weak = 1.0
        for lv in z:
            weak *= 1 - lv.strength
        name = top.name + (f" (+{len(z) - 1} more)" if len(z) > 1 else "")
        out.append(Level(name, top.price, round(1 - weak, 3)))
    return tuple(out)
