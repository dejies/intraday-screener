"""CandlestickPatternEngine: 16 candlestick patterns from OHLC arrays of *completed* candles.

Notation for candle t:  O, H, L, C = open, high, low, close;  range = H - L;  body = |C - O|;
top = max(O, C);  bottom = min(O, C);  upper shadow = H - top;  lower shadow = bottom - L;
bullish = C > O;  bearish = C < O;  mid = (O + C) / 2 (the middle of the body).
avg_body(t) = mean body of the `avg_bars` candles before t.  A candle has a
    long body  when body >= long_body x avg_body(t) and body >= long_body_range x range
    small body when body <= small_body x range
    doji       when range > 0 and body <= doji_body x range
Prior move (only with require_trend, for the reversal patterns): the close before the pattern's first candle f
against the close `trend_bars` candles earlier:  down before f = C(f-1) < C(f-1-trend_bars), up = the opposite.
Candles of a multi-candle pattern must follow each other without a gap (`follows`: candle i is the session slot
right after candle i-1; a missing candle - e.g. before the feed started - breaks a pattern instead of faking one).

  Hammer              not doji, lower >= shadow_ratio x body, upper <= opposite_shadow x range, down before
  Shooting Star       not doji, upper >= shadow_ratio x body, lower <= opposite_shadow x range, up before
  Bullish Marubozu    bullish, long body, both shadows <= marubozu_shadow x range
  Bearish Marubozu    bearish, long body, both shadows <= marubozu_shadow x range
  Doji (neutral)      doji: indecision, never a buy or sell signal on its own
  Bullish Engulfing   t-1 bearish, t bullish, O(t) <= C(t-1), C(t) >= O(t-1), body(t) > body(t-1), down before t-1
  Bearish Engulfing   t-1 bullish, t bearish, O(t) >= C(t-1), C(t) <= O(t-1), body(t) > body(t-1), up before t-1
  Piercing Line       t-1 bearish with a long body, t bullish, O(t) <= C(t-1), mid(t-1) < C(t) < O(t-1), down before
  Dark Cloud Cover    t-1 bullish with a long body, t bearish, O(t) >= C(t-1), O(t-1) < C(t) < mid(t-1), up before
  Tweezer Bottom      t-1 bearish, t bullish, |L(t) - L(t-1)| <= tweezer_pct % of C(t-1), down before t-1
  Tweezer Top         t-1 bullish, t bearish, |H(t) - H(t-1)| <= tweezer_pct % of C(t-1), up before t-1
  Morning Star        t-2 bearish with a long body; t-1 small body, body(t-1) <= star_body x body(t-2), its bottom at or
                      below C(t-2) and its top below mid(t-2); t bullish closing above mid(t-2); down before t-2
  Evening Star        the mirror image: t-2 bullish long, a small t-1 at or above C(t-2) with its bottom above mid(t-2),
                      t bearish closing below mid(t-2); up before t-2
  Three White Soldiers  three bullish candles, each body >= soldier_body x range and upper <= soldier_shadow x range,
                      each close above the previous close and each open inside the previous body
  Three Black Crows   the mirror image (lower shadows small, closes falling, opens inside the previous body)
  Inside Bar (neutral) H(t) <= H(t-1) and L(t) >= L(t-1), not both equal; candle t-1 is the "mother". Its high and
                      low are the breakout levels. Not a direction by itself:
  Inside Bar Breakout  (bullish) the first close above the mother's high within inside_confirm_bars candles after the
  Inside Bar Breakdown (bearish) inside bar, every close in between inside the mother's range; for a breakdown, the
                      first close below the mother's low
Every tolerance is a setting (SIGNAL_SCANNER_PATTERN_TOLERANCES); none of these rules looks at a candle after t.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import ALL_PATTERNS, DEFAULT_TOLERANCES

BULLISH, BEARISH, NEUTRAL = "bullish", "bearish", "neutral"
IB_UP, IB_DOWN = "Inside Bar Breakout", "Inside Bar Breakdown"
# Strongest first: the pattern a row shows when one candle completes several
PRIORITY = {BULLISH: ("Morning Star", "Three White Soldiers", "Bullish Engulfing", "Piercing Line", IB_UP,
                      "Tweezer Bottom", "Hammer", "Bullish Marubozu"),
            BEARISH: ("Evening Star", "Three Black Crows", "Bearish Engulfing", "Dark Cloud Cover", IB_DOWN,
                      "Tweezer Top", "Shooting Star", "Bearish Marubozu"),
            NEUTRAL: ("Inside Bar", "Doji")}
DIRECTION = {n: d for d, names in PRIORITY.items() for n in names}
SPAN = {"Hammer": 1, "Shooting Star": 1, "Bullish Marubozu": 1, "Bearish Marubozu": 1, "Doji": 1,
        "Bullish Engulfing": 2, "Bearish Engulfing": 2, "Piercing Line": 2, "Dark Cloud Cover": 2,
        "Tweezer Bottom": 2, "Tweezer Top": 2, "Inside Bar": 2, "Morning Star": 3, "Evening Star": 3,
        "Three White Soldiers": 3, "Three Black Crows": 3, IB_UP: 3, IB_DOWN: 3}
TOLERANCE_KEYS = tuple(DEFAULT_TOLERANCES)


@dataclass(frozen=True)
class Pattern:
    name: str
    direction: str                 # bullish / bearish / neutral
    index: int                     # position of the pattern's last candle
    candles: int                   # how many candles it spans
    ref_price: float               # the last candle's close
    detail: dict = field(default_factory=dict)

    @property
    def directional(self) -> bool:
        return self.direction in (BULLISH, BEARISH)


def _prev(x: np.ndarray, k: int) -> np.ndarray:
    """x shifted k candles later: _prev(x, 1)[t] = x[t-1] (NaN / False where there is no earlier candle)."""
    if x.dtype == bool:
        out = np.zeros(len(x), dtype=bool)
    else:
        out = np.full(len(x), np.nan)
    if k == 0:
        return x.copy()
    if k < len(x):
        out[k:] = x[:-k]
    return out


class CandlestickPatternEngine:
    def __init__(self, tolerances: dict | None = None, require_trend: bool = True,
                 enabled: tuple | list | None = None):
        t = dict(DEFAULT_TOLERANCES)
        t.update(tolerances or {})
        self.tol = t
        self.require_trend = require_trend
        self.enabled = set(ALL_PATTERNS if enabled is None else enabled)
        if "Inside Bar" in self.enabled:                 # its confirmed breakouts come with it
            self.enabled |= {IB_UP, IB_DOWN}

    # ------------------------------------------------------------------ every candle at once
    def detect(self, o, h, l, c, follows=None) -> dict[str, np.ndarray]:
        """{pattern name: boolean array, True where a pattern ends on that candle}."""
        o, h, l, c = (np.asarray(x, dtype=float) for x in (o, h, l, c))
        n = len(c)
        tol = self.tol
        fl = np.ones(n, dtype=bool) if follows is None else np.asarray(follows, dtype=bool).copy()
        if n:
            fl[0] = False
        rng = h - l
        body = np.abs(c - o)
        top, bot = np.maximum(o, c), np.minimum(o, c)
        upper, lower = h - top, bot - l
        bull, bear = c > o, c < o
        mid = (o + c) / 2
        valid = rng > 0
        ab = max(1, int(tol["avg_bars"]))
        avg_body = pd.Series(body).rolling(ab, min_periods=ab).mean().shift(1).to_numpy()
        with np.errstate(invalid="ignore"):
            long_ = valid & (body >= tol["long_body"] * avg_body) & (body >= tol["long_body_range"] * rng)
            small = valid & (body <= tol["small_body"] * rng)
            doji = valid & (body <= tol["doji_body"] * rng)
            tb = max(1, int(tol["trend_bars"]))
            if self.require_trend:
                down = _prev(c, 1) < _prev(c, 1 + tb)    # down[f]: the move into candle f was down
                up = _prev(c, 1) > _prev(c, 1 + tb)
            else:
                down = up = np.ones(n, dtype=bool)
            link1 = fl                                   # t follows t-1
            link2 = fl & _prev(fl, 1)                    # t-2, t-1, t follow each other
            P = _prev

            out = {}
            out["Hammer"] = valid & ~doji & (lower >= tol["shadow_ratio"] * body) & \
                (upper <= tol["opposite_shadow"] * rng) & down
            out["Shooting Star"] = valid & ~doji & (upper >= tol["shadow_ratio"] * body) & \
                (lower <= tol["opposite_shadow"] * rng) & up
            ms = tol["marubozu_shadow"]
            out["Bullish Marubozu"] = bull & long_ & (upper <= ms * rng) & (lower <= ms * rng)
            out["Bearish Marubozu"] = bear & long_ & (upper <= ms * rng) & (lower <= ms * rng)
            out["Doji"] = doji
            out["Bullish Engulfing"] = link1 & P(bear, 1) & bull & (o <= P(c, 1)) & (c >= P(o, 1)) & \
                (body > P(body, 1)) & P(down, 1)
            out["Bearish Engulfing"] = link1 & P(bull, 1) & bear & (o >= P(c, 1)) & (c <= P(o, 1)) & \
                (body > P(body, 1)) & P(up, 1)
            out["Piercing Line"] = link1 & P(bear, 1) & P(long_, 1) & bull & (o <= P(c, 1)) & \
                (c > P(mid, 1)) & (c < P(o, 1)) & P(down, 1)
            out["Dark Cloud Cover"] = link1 & P(bull, 1) & P(long_, 1) & bear & (o >= P(c, 1)) & \
                (c < P(mid, 1)) & (c > P(o, 1)) & P(up, 1)
            tw = tol["tweezer_pct"] / 100 * P(c, 1)
            out["Tweezer Bottom"] = link1 & P(bear, 1) & bull & (np.abs(l - P(l, 1)) <= tw) & P(down, 1)
            out["Tweezer Top"] = link1 & P(bull, 1) & bear & (np.abs(h - P(h, 1)) <= tw) & P(up, 1)
            sb = tol["star_body"]
            out["Morning Star"] = link2 & P(bear, 2) & P(long_, 2) & P(small, 1) & (P(body, 1) <= sb * P(body, 2)) & \
                (P(bot, 1) <= P(c, 2)) & (P(top, 1) < P(mid, 2)) & bull & (c > P(mid, 2)) & P(down, 2)
            out["Evening Star"] = link2 & P(bull, 2) & P(long_, 2) & P(small, 1) & (P(body, 1) <= sb * P(body, 2)) & \
                (P(top, 1) >= P(c, 2)) & (P(bot, 1) > P(mid, 2)) & bear & (c < P(mid, 2)) & P(up, 2)
            sbd, ssh = tol["soldier_body"], tol["soldier_shadow"]
            soldier = bull & (body >= sbd * rng) & (upper <= ssh * rng) & valid
            crow = bear & (body >= sbd * rng) & (lower <= ssh * rng) & valid
            opens_in_bull = (o >= P(o, 1)) & (o <= P(c, 1)) & (c > P(c, 1))      # inside the previous (bullish) body
            opens_in_bear = (o <= P(o, 1)) & (o >= P(c, 1)) & (c < P(c, 1))
            out["Three White Soldiers"] = link2 & soldier & P(soldier, 1) & P(soldier, 2) & opens_in_bull & \
                P(opens_in_bull, 1)
            out["Three Black Crows"] = link2 & crow & P(crow, 1) & P(crow, 2) & opens_in_bear & P(opens_in_bear, 1)
            inside = link1 & P(valid, 1) & (h <= P(h, 1)) & (l >= P(l, 1)) & ((h < P(h, 1)) | (l > P(l, 1)))
            out["Inside Bar"] = inside
            up_b, dn_b = self._inside_breaks(inside, h, l, c, fl, int(tol["inside_confirm_bars"]))
            out[IB_UP], out[IB_DOWN] = up_b, dn_b
        return {k: v for k, v in out.items() if k in self.enabled}

    @staticmethod
    def _inside_breaks(inside, h, l, c, fl, k_max: int):
        """Breakout / breakdown of an inside bar: candle t is the first close beyond the mother's range, at most
        k_max candles after the inside bar, with every close in between inside that range."""
        n = len(c)
        up = np.zeros(n, dtype=bool)
        dn = np.zeros(n, dtype=bool)
        for t in range(n):
            for j in range(1, max(1, k_max) + 1):
                ib = t - j                                  # the inside bar
                if ib < 1 or not inside[ib]:
                    continue
                if not fl[ib + 1:t + 1].all():
                    break
                hi, lo = h[ib - 1], l[ib - 1]               # the mother candle
                between = c[ib + 1:t]
                if ((between > hi) | (between < lo)).any():
                    continue                                 # already broken earlier: not the first close beyond
                if c[t] > hi:
                    up[t] = True
                elif c[t] < lo:
                    dn[t] = True
                break                                        # the most recent inside bar decides
        return up, dn

    # ------------------------------------------------------------------ the candles that matter
    def at(self, o, h, l, c, follows=None, indices=None) -> list[Pattern]:
        """Patterns ending on the given candle positions (default: the last candle)."""
        o, h, l, c = (np.asarray(x, dtype=float) for x in (o, h, l, c))
        n = len(c)
        if not n:
            return []
        flags = self.detect(o, h, l, c, follows)
        idx = [n - 1] if indices is None else [i for i in indices if 0 <= i < n]
        out = []
        for i in idx:
            for name, arr in flags.items():
                if arr[i]:
                    out.append(Pattern(name, DIRECTION[name], i, SPAN[name], float(c[i]),
                                       self._detail(name, i, h, l)))
        return out

    def latest(self, candles: pd.DataFrame, follows=None, lookback: int = 1) -> list[Pattern]:
        """Patterns ending on the last `lookback` candles of a DataFrame (open, high, low, close)."""
        if candles is None or candles.empty:
            return []
        n = len(candles)
        pats = self.at(candles["open"].to_numpy(float), candles["high"].to_numpy(float),
                       candles["low"].to_numpy(float), candles["close"].to_numpy(float), follows,
                       range(max(0, n - lookback), n))
        return [Pattern(p.name, p.direction, p.index, p.candles, p.ref_price,
                        {**p.detail, "candle": candles.index[p.index]}) for p in pats]

    @staticmethod
    def _detail(name: str, i: int, h, l) -> dict:
        if name == "Inside Bar":
            return {"mother_high": float(h[i - 1]), "mother_low": float(l[i - 1]),
                    "upside_break": float(h[i - 1]), "downside_break": float(l[i - 1])}
        return {}


def primary(patterns: list[Pattern], direction: str) -> Pattern | None:
    """The strongest pattern of a direction (multi-candle first, see PRIORITY), on the latest candle among ties."""
    cands = [p for p in patterns if p.direction == direction]
    if not cands:
        return None
    order = {n: k for k, n in enumerate(PRIORITY[direction])}
    return sorted(cands, key=lambda p: (-p.index, order.get(p.name, 99)))[0]
