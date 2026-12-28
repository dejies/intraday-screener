"""Confidence 0-100: eight components, each 0-1 times its weight. A reading that isn't there scores 0 and is named; it never
counts as good. Eligibility is decided by the strategies: a high score can't replace a missing condition."""
from __future__ import annotations

from .timeframes import View


def clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def components(v: View, rvol_min: float) -> dict[str, float | None]:
    rv, adx, m, rsi, vw, atr = v.raw("rvol"), v.raw("adx"), v.macd(), v.raw("rsi"), v.price("vwap"), v.atr
    a, b = v.di()
    out: dict[str, float | None] = {}
    out["rvol"] = None if rv is None else clamp((rv - 1) / max(0.5, 1.5 * rvol_min - 1))
    if None in (adx, a, b):
        out["adx_di"] = None
    elif a <= b:
        out["adx_di"] = 0.0
    else:
        p, q = v.raw("plus_di", 3), v.raw("minus_di", 3)
        wider = p is not None and q is not None and (a - b) > (p - q) * v.g
        out["adx_di"] = .5 * clamp((adx - 15) / 10) + .25 * ((v.adx_change() or 0) > 0) + .25 * wider
    out["macd"] = None if m is None else .5 * m["over_signal"] + .25 * bool(m["expanding"]) + .25 * m["positive"]
    e = [v.above("ema9", "ema20"), v.above("ema20", "ema50"), v.above("ema50", "ema200")]
    out["ema"] = None if e[0] is None else .4 * e[0] + .3 * bool(e[1]) + .3 * bool(e[2])
    if vw is None or not atr:
        out["vwap"] = None
    else:
        d = (v.c[-1] - vw) / atr
        out["vwap"] = 0.0 if d <= 0 else .7 + .3 * (d < 3)                   # far beyond VWAP: extended
    if rsi is None:
        out["rsi"] = None
    else:
        r = rsi if v.long else 100 - rsi
        out["rsi"] = 1.0 if 55 <= r <= 70 else .7 if 50 <= r < 55 else .5 if 70 < r <= 80 else .2 if r > 80 else 0.0
    rs = [v.strength(k, w) for k in ("nifty", "sector") for w in ("15m", "day")]
    out["rs"] = None if all(x is None for x in rs) else sum(x is not None and x > 0 for x in rs) / 4
    rng = v.h[-1] - v.l[-1]
    candle = 0.0 if rng <= 0 else .5 * clamp((v.c[-1] - v.o[-1]) / rng) + .5 * clamp((v.c[-1] - v.l[-1]) / rng)
    out["price_action"] = .6 * candle + .4 * bool(v.trend15())
    return out


def score(v: View, rvol_min: float, weights: dict) -> tuple[int, dict]:
    """(confidence, {component: [points, of] or [0, of, "no data"]})."""
    total, got, parts = sum(weights.values()), 0.0, {}
    for k, x in components(v, rvol_min).items():
        of = weights[k] / total * 100
        got += (x or 0) * of
        parts[k] = [round((x or 0) * of, 1), round(of, 1)] + (["no data"] if x is None else [])
    return round(got), parts
