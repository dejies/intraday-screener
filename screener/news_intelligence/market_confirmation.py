"""Is the market reacting? Read from the screener's own rows (price, RVOL, VWAP, EMAs, MACD, RSI, ADX, relative strength): no
indicator is calculated here. A stock that hasn't moved is "pending", never dropped.
"""
from __future__ import annotations

from datetime import datetime

from ..market_calendar import get_calendar

PENDING, POSITIVE, NEGATIVE = "pending", "positive", "negative"


def traded_since(published: datetime, now: datetime) -> bool:
    """Has the market been open since the news? (A 7 PM story says nothing about today's move.)"""
    st = get_calendar().session_times(now.date())
    if st is None:
        return False
    a, b = datetime.combine(now.date(), st[0]), datetime.combine(now.date(), st[1])
    return a <= now and published < min(now, b)


def checks(row: dict, sign: int) -> list[tuple[str, bool | None]]:
    """(what, agrees with `sign`?), None = not known."""
    def cmp(v, zero=0.0):
        return None if v is None else (v - zero) * sign > 0
    day = lambda k: (row.get(k) or {}).get("day") if isinstance(row.get(k), dict) else None      # noqa: E731
    stack = row.get("ema_align") or {}
    emas = [row.get(k) for k in ("ema9", "ema20", "ema50")]
    ema = None if any(e is None for e in emas) else (emas[0] > emas[1] > emas[2]) if sign > 0 else (emas[0] < emas[1] < emas[2])
    if ema is None and isinstance(stack, str):
        ema = stack == ("bullish" if sign > 0 else "bearish")
    brk = row.get("breakout_level") is not None or (row.get("votes") or {}).get("orb") == "bull"
    drop = (row.get("votes") or {}).get("orb") == "bear"
    di = None if row.get("plus_di") is None or row.get("minus_di") is None else (row["plus_di"] - row["minus_di"]) * sign > 0
    return [("price", cmp(row.get("chg_pct"))), ("VWAP", cmp(row.get("vwap_dist_pct"))), ("MACD", cmp(row.get("macd_hist"))), ("RSI", cmp(row.get("rsi"), 50)),
            ("trend (ADX)", di), ("EMA 9/20/50", ema), ("vs Nifty", cmp(row.get("rs"))), ("vs sector", cmp(day("vs_sector"))),
            ("breakout" if sign > 0 else "breakdown", brk if sign > 0 else drop)]


def confirm(row: dict | None, sign: int, published: datetime, now: datetime, cfg) -> dict:
    """{"state", "label", "why", "chg_pct", "rvol", ...}. `sign`: the expected direction (0 = unknown: judged by the move)."""
    if row is None or row.get("ltp") is None:
        return {"state": PENDING, "label": "Not scanned", "why": "the screener doesn't follow this stock, so there is nothing to check"}
    chg, rvol = row.get("chg_pct"), row.get("rvol")
    base = {"ltp": row.get("ltp"), "chg_pct": chg, "gap_pct": row.get("gap_pct"), "rvol": rvol, "rsi": row.get("rsi"), "vwap_dist_pct": row.get("vwap_dist_pct"), "rs": row.get("rs"),
            "vs_sector": (row.get("vs_sector") or {}).get("day") if isinstance(row.get("vs_sector"), dict) else None, "atr_pct": row.get("atr_pct"), "unusual_volume": bool(rvol and rvol >= cfg.confirm_min_rvol)}
    if not traded_since(published, now):
        return {**base, "state": PENDING, "label": "Pending", "why": "the market hasn't traded since the news"}
    if chg is None:
        return {**base, "state": PENDING, "label": "Pending", "why": "no price change yet"}
    want = sign or (1 if chg > 0 else -1)
    cs = checks(row, want)
    yes, no = [n for n, ok in cs if ok], [n for n, ok in cs if ok is False]
    move, loud, known = chg * want, base["unusual_volume"], len(yes) + len(no)
    why = (f"{'agrees' if sign else 'moving up' if want > 0 else 'moving down'}: {', '.join(yes) or 'nothing'}" + (f"; against: {', '.join(no)}" if no else "")
           + (f"; volume {rvol:.1f}× usual" if rvol else ""))
    if sign and move >= cfg.confirm_min_move_pct and known and len(yes) / known >= .6:
        return {**base, "state": POSITIVE, "label": "Strong" if loud and len(yes) / known >= .75 else "Moderate", "why": why}
    if sign and move <= -cfg.confirm_min_move_pct and known and len(no) / known >= .6:
        return {**base, "state": NEGATIVE, "label": "Against", "why": why}
    if abs(chg) < cfg.confirm_min_move_pct and not loud:
        return {**base, "state": PENDING, "label": "Not reacting", "why": why}
    return {**base, "state": PENDING, "label": "Weak" if sign else "Moving", "why": why + ("" if sign else "; the news has no clear direction")}


def compare(stocks: list[dict]) -> str:
    """One line on the group: who responds, who doesn't, where volume is unusual."""
    live = [s for s in stocks if s.get("market", {}).get("chg_pct") is not None]
    if len(live) < 2:
        return ""
    say = []
    for lab, text in (("Strong", "strongest response"), ("Moderate", "responding"), ("Weak", "weak"), ("Not reacting", "not participating"), ("Against", "moving the other way")):
        names = [f"{s['symbol']} {s['market']['chg_pct']:+.1f}%" for s in sorted(live, key=lambda s: -abs(s["market"]["chg_pct"])) if s["market"]["label"] == lab]
        if names:
            say.append(f"{text}: {', '.join(names[:5])}")
    loud = [s["symbol"] for s in live if s["market"].get("unusual_volume")]
    if loud:
        say.append(f"unusual volume: {', '.join(loud[:5])}")
    return " · ".join(say)
