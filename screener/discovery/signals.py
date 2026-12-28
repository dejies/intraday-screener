"""The signals measured from the market: volume, breakout, relative strength, participation. (The catalyst: catalysts.py.)

Each function takes the screener's row (nothing is calculated twice) and a side, g = +1 for bullish and -1 for bearish, and answers
{"value": 0..1 or None, "why": [...]}: None = not measured, which is not the same as 0. No I/O, nothing kept between calls.
"""
from __future__ import annotations

PRE, UP, DOWN, FALSE, NONE = "PRE_BREAKOUT", "BREAKOUT_CONFIRMED", "BREAKDOWN_CONFIRMED", "FALSE_BREAKOUT", ""
BANDS = ((5.0, "Exceptional"), (2.5, "High"), (2.0, "Elevated"), (1.5, "Watch"), (0.0, "Normal"))


def clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def rvol_band(x: float | None) -> str | None:
    return None if x is None else next(n for lim, n in BANDS if x >= lim)


def _answer(value, why, **more) -> dict:
    return {"value": None if value is None else round(clamp(value), 3), "why": why, **more}


# ------------------------------------------------------------------------ volume (no direction)
def volume(row: dict) -> dict:
    day, slot = row.get("rvol"), row.get("candle_rvol")
    parts = [(w, clamp((v - 1) / span)) for w, v, span in ((.6, day, 3.0), (.4, slot, 4.0)) if v is not None]
    if not parts:
        return _answer(None, ["volume: not enough past sessions"])
    why = [f"day volume {day:.1f}× usual ({rvol_band(day)})"] if day is not None else []
    if slot is not None:
        why.append(f"last 5 min {slot:.1f}×")
    if row.get("bar_spike"):
        why.append("⚡ 1-min spike")
    return _answer(sum(w * x for w, x in parts) / sum(w for w, _ in parts), why, band=rvol_band(day if day is not None else slot))


# ------------------------------------------------------------------------ breakout
def levels(row: dict, extra: dict | None) -> list[dict]:
    """[{name, price, side (+1 resistance / -1 support), weight}]. `extra`: 20-day and swing levels (service.py)."""
    x = extra or {}
    out = [("Previous day high", row.get("pdh"), 1, 1.0), ("Previous day low", row.get("pdl"), -1, 1.0), ("20-day high", x.get("high20"), 1, 1.0), ("20-day low", x.get("low20"), -1, 1.0),
           ("Swing high", x.get("swing_high"), 1, .8), ("Swing low", x.get("swing_low"), -1, .8)]
    if row.get("or_complete"):
        out += [("Opening range high", row.get("or_high"), 1, .8), ("Opening range low", row.get("or_low"), -1, .8)]
    c = row.get("consol_break")
    if c and c.get("level"):
        out.append(("Consolidation top", c["level"], 1, .7))
    return [{"name": n, "price": float(p), "side": s, "weight": w} for n, p, s, w in out if p]


def breakout_states(lv: list[dict], closes: list[float], times: list[str], price: float | None, near_pct: float, buffer_pct: float = 0.05) -> list[dict]:
    """Each level's state. `closes`: today's completed 5-min candles only, oldest first (`times`: their start). A level the day opened beyond
    isn't broken by staying there."""
    out = []
    for x in lv:
        s, p = x["side"], x["price"]
        beyond = [(c - p) * s > p * buffer_pct / 100 for c in closes]
        first = next((i for i in range(1, len(beyond)) if beyond[i] and not beyond[i - 1]), None)
        state, at = NONE, None
        if first is not None:
            if beyond[-1]:
                last = next(i for i in range(len(beyond) - 1, 0, -1) if beyond[i] and not beyond[i - 1])
                state, at = (UP if s > 0 else DOWN), times[last]
            elif (closes[-1] - p) * s < 0:
                back = next(i for i in range(len(beyond) - 1, 0, -1) if beyond[i - 1] and not beyond[i])
                state, at = FALSE, times[back]
        if state in (NONE, FALSE) and price and not (beyond and beyond[-1]):
            gap = (p - price) * s / p * 100
            if state == NONE and -near_pct <= gap <= near_pct:            # (past it, but no candle has closed there yet: still only near)
                state = PRE
        if state:
            out.append({**x, "state": state, "at": at, "gap_pct": round((price - p) * s / p * 100, 2) if price else None})
    return out


def breakout(states: list[dict], g: int, near_pct: float, measured: bool) -> dict:
    if not measured:
        return _answer(None, ["breakout: no completed candle yet"], state="")
    mine = [x for x in states if x["side"] == g]
    won, near, lost = ([x for x in mine if x["state"] == s] for s in (UP if g > 0 else DOWN, PRE, FALSE))
    if won:
        best = max(x["weight"] for x in won)
        return _answer(.75 * best + .25 * min(1, (len(won) - 1) / 2), [f"5-min close {'above' if g > 0 else 'below'} {x['name'].lower()} {x['price']:.2f} ({x['at']})" for x in won], state=won[0]["state"])
    if near:
        b = max(near, key=lambda x: (x["weight"], -abs(x["gap_pct"] or 0)))
        return _answer(.5 * b["weight"] * (1 - .5 * abs(b["gap_pct"] or 0) / max(near_pct, .01)), [f"{abs(b['gap_pct'] or 0):.2f}% from {b['name'].lower()} {b['price']:.2f}"], state=PRE)
    if lost:
        return _answer(0, [f"false break of {lost[0]['name'].lower()} {lost[0]['price']:.2f}: closed back at {lost[0]['at']}"], state=FALSE)
    return _answer(0, [], state=NONE)


# ------------------------------------------------------------------------ relative strength
def relative_strength(row: dict, nifty: dict, g: int) -> dict:
    ret, vs = row.get("ret") or {}, row.get("vs_sector") or {}
    n = {k: ret[k] - nifty[k] for k in ret if ret.get(k) is not None and nifty.get(k) is not None}
    parts = [(w, clamp(.5 + d.get(k) * g / span / 2)) for d, k, w, span in ((n, "day", .35, 1.5), (n, "15m", .15, .5), (n, "60m", .1, 1.0), (vs, "day", .3, 1.5), (vs, "15m", .1, .5)) if d.get(k) is not None]
    if n.get("day") is None:
        return _answer(None, ["relative strength: no data"], nifty=n, sector=vs)
    x = sum(w * v for w, v in parts) / sum(w for w, _ in parts)
    why = [f"{n['day']:+.1f} points vs Nifty today"] + ([f"{vs['day']:+.1f} vs its sector"] if vs.get("day") is not None else [])
    return _answer(2 * x - 1, why, nifty=n, sector=vs)                # half way = in line with the market = nothing


def improving(rs: dict, g: int) -> bool:
    """Short-term strength pointing the same way: the last 15 minutes, faster than the day's average pace."""
    a = (rs.get("nifty") or {}).get("15m")
    return a is not None and a * g > 0.1


# ------------------------------------------------------------------------ participation
def participation(row: dict, day_flow: dict | None, delivery: dict | None, g: int) -> dict:
    """How broad and steady the trading is. Not the amount of volume (that is the volume signal, counted once), but: is it steady, on which side,
    are the waiting orders on this side, and did past days end in delivery. Delivery is always from finished days."""
    parts, why = [], []
    f = day_flow or {}
    if f.get("steady") is not None:
        parts.append((.3, f["steady"]))
        why.append(f"{f['steady']:.0%} of today's candles busier than usual")
    if f.get("up_share") is not None:
        side = f["up_share"] if g > 0 else 1 - f["up_share"]
        parts.append((.3, clamp((side - .45) / .3)))
        why.append(f"{side:.0%} of the volume in {'rising' if g > 0 else 'falling'} candles")
    b, s = row.get("buy_qty"), row.get("sell_qty")
    if b and s:
        side = (b if g > 0 else s) / (b + s)
        parts.append((.1, clamp((side - .4) / .3)))
        why.append(f"{side:.0%} of the waiting orders are {'buy' if g > 0 else 'sell'} orders")
    d = delivery or {}
    if d.get("pct") is not None and d.get("avg20"):
        parts.append((.3, clamp(.5 + (d["pct"] / d["avg20"] - 1))))
        why.append(f"delivery {d['pct']:.0f}% on {d['day'][8:10]}-{d['day'][5:7]} vs {d['avg20']:.0f}% usual")
    if not parts:
        return _answer(None, ["participation: no data"])
    return _answer(sum(w * x for w, x in parts) / sum(w for w, _ in parts), why)
