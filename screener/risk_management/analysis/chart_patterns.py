"""Chart patterns with a confirmed break, and their measured-move targets.

Built from confirmed swings only. A pattern is returned only when a completed candle closed beyond its trigger by
0.1 ATR, at most `max_age` candles ago, and the latest close is still beyond it. Each rule is written once for an
upward break; downward patterns are the same rules on the mirrored prices (-low, -high, -close).

    pattern (up / down)                         trigger                 measured move
    Rectangle breakout / breakdown              the flat highs          height of the box
    Ascending / Descending triangle             the flat highs          height at its widest
    Triangle breakout / breakdown               the falling line        height at its widest
    Double bottom / Double top                  the peak between        peak - lows
    Inverse / Head and shoulders                the neckline            neckline - head
    Bullish / Bearish flag                      the pole's end          the pole, from the flag's far edge
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .swings import Swing

NAMES = {"rectangle": ("Rectangle breakout", "Rectangle breakdown"),
         "flat_triangle": ("Ascending triangle", "Descending triangle"),
         "triangle": ("Triangle breakout", "Triangle breakdown"),
         "double": ("Double bottom", "Double top"),
         "head_shoulders": ("Inverse head and shoulders", "Head and shoulders"),
         "flag": ("Bullish flag", "Bearish flag")}
FLAT = 0.5               # x ATR: two swings this close are "the same price"
MIN_HEIGHT, MAX_HEIGHT = 1.5, 10.0        # x ATR
BREAK = 0.1              # x ATR beyond the trigger
WINDOWS = 5              # how many of the latest swings a pattern may end on


@dataclass(frozen=True)
class ChartPattern:
    name: str
    side: str                # "BUY" / "SELL"
    trigger: float
    height: float
    target: float
    quality: float
    index: int               # the candle that confirmed the break


def _alternate(swings) -> list[tuple[int, str, float]]:
    """Highs and lows in turn: of two highs in a row only the higher stays (of two lows the lower)."""
    out: list[tuple[int, str, float]] = []
    for i, kind, p in sorted(swings):
        if out and out[-1][1] == kind:
            if (p > out[-1][2]) == (kind == "high"):
                out[-1] = (i, kind, p)
        else:
            out.append((i, kind, p))
    return out


def _upward(h, lo, c, v, swings, atr: float, max_age: int):
    """[(key, trigger, height, target, quality, index)] for upward breaks."""
    n, found = len(c), []

    def confirm(line, start: int, end: int | None = None) -> int | None:
        for i in range(start, n if end is None else min(n, end)):
            if c[i] > line(i) + BREAK * atr:
                return i if n - 1 - i <= max_age and c[-1] > line(n - 1) else None
        return None

    def add(key, line, height, start, base=None, end=None):
        if not MIN_HEIGHT * atr <= height <= MAX_HEIGHT * atr:
            return
        i = confirm(line, start, end)
        if i is None:
            return
        avg = v[max(0, i - 20):i].mean() if i else 0
        q = 0.6 + (0.2 if avg > 0 and v[i] >= 1.2 * avg else 0) + 0.2 * (1 - (n - 1 - i) / max(1, max_age))
        found.append((key, line(i), height, (line(i) if base is None else base) + height, round(min(1.0, q), 2), i))

    z = _alternate(swings)
    for end in range(max(1, len(z) - WINDOWS + 1), len(z) + 1):
        w = z[:end]
        kinds = "".join(k[0] for _, k, _ in w[-5:])
        start = w[-1][0] + 1
        if len(w) >= 5 and kinds == "lhlhl":
            (i1, _, l1), (i2, _, h1), (i3, _, l2), (i4, _, h2), (_, _, l3) = w[-5:]
            slope = (h2 - h1) / (i4 - i2)
            neck = lambda i, a=h1, b=i2, s=slope: a + s * (i - b)               # noqa: E731
            if min(l1, l3) - l2 >= FLAT * atr and abs(l1 - l3) <= 2 * FLAT * atr and abs(h1 - h2) <= 3 * FLAT * atr:
                add("head_shoulders", neck, neck(i3) - l2, start)
        if len(w) >= 4:
            last = w[-4:]
            highs = [(i, p) for i, k, p in last if k == "high"]
            lows = [(i, p) for i, k, p in last if k == "low"]
            (a, h1), (b, h2) = highs
            (_, l1), (_, l2) = lows
            top, height = max(h1, h2), max(h1, h2) - min(l1, l2)
            flat_high = abs(h1 - h2) <= FLAT * atr
            if flat_high and abs(l1 - l2) <= FLAT * atr:
                add("rectangle", lambda i, t=top: t, height, start)
            elif flat_high and l2 - l1 > FLAT * atr:
                add("flat_triangle", lambda i, t=top: t, height, start)
            elif h1 - h2 > FLAT * atr and l2 - l1 > FLAT * atr:
                s_hi, s_lo = (h2 - h1) / (b - a), (l2 - l1) / (lows[1][0] - lows[0][0])
                apex = int(a + (h1 - (l1 + s_lo * (a - lows[0][0]))) / (s_lo - s_hi))      # where the lines meet
                add("triangle", lambda i, p=h1, x=a, s=s_hi: p + s * (i - x), height, start, end=apex)
        if len(w) >= 3 and kinds.endswith("lhl"):
            (i1, _, l1), (_, _, peak), (i2, _, l2) = w[-3:]
            if abs(l1 - l2) <= FLAT * atr and i2 - i1 >= 5 and i1 and h[max(0, i1 - 20):i1].max() >= peak:
                add("double", lambda i, t=peak: t, peak - min(l1, l2), start)          # after a decline
        if w[-1][1] == "high":
            b, _, top = w[-1]
            pole_low = lo[max(0, b - 12):b + 1].min()
            pole = top - pole_low
            if pole >= 3 * atr:
                i = confirm(lambda i: top, b + 1)
                if i is not None and 4 <= i - b <= 20 and top - lo[b + 1:i].min() <= 0.5 * pole:
                    add("flag", lambda i, t=top: t, pole, b + 1, base=lo[b + 1:i].min())
    return found


def find_patterns(high, low, close, volume, swings: list[Swing], atr: float, max_age: int = 12) -> list[ChartPattern]:
    h, lo, c, v = (np.asarray(x, dtype=float) for x in (high, low, close, volume))
    if len(c) < 10 or not atr or atr <= 0:
        return []
    out = []
    up = [(s.index, s.kind, s.price) for s in swings]
    down = [(s.index, "low" if s.kind == "high" else "high", -s.price) for s in swings]
    for side, sign, args in (("BUY", 1, (h, lo, c, v, up)), ("SELL", -1, (-lo, -h, -c, v, down))):
        best: dict[str, tuple] = {}
        for f in _upward(*args, atr, max_age):
            if f[0] not in best or f[5] > best[f[0]][5]:
                best[f[0]] = f
        out += [ChartPattern(NAMES[k][0 if sign > 0 else 1], side, float(t * sign), float(ht), float(tg * sign), q, i)
                for k, t, ht, tg, q, i in best.values()]
    return sorted(out, key=lambda p: (-p.index, -p.quality))
