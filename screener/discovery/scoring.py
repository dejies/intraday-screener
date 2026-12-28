"""Discovery score and stage. Kept apart from the trading confidence (trade_setups/scoring.py): a high score never makes an entry.

A signal that couldn't be measured is left out and the score is points / measurable points. A stock without any news isn't
marked down for it; a catalyst against the direction scores 0 of its points.
"""
from __future__ import annotations

from .config import SIGNALS, DiscoveryConfig, label
from .signals import DOWN, UP


def score(parts: dict[str, dict], cfg: DiscoveryConfig) -> dict | None:
    """{"score", "label", "points": {signal: [points, of, why]}, "of"} or None when too little is measurable."""
    total = sum(w for k, w in cfg.weights.items() if cfg.signals.get(k, True)) or 1
    got = of = 0.0
    pts = {}
    for k in SIGNALS:
        p, w = parts.get(k) or {}, cfg.weights[k] / total * 100
        if not cfg.signals.get(k, True):
            continue
        if p.get("value") is None:
            pts[k] = [None, round(w, 1), p.get("why") or []]
            continue
        got, of = got + w * p["value"], of + w
        pts[k] = [round(w * p["value"], 1), round(w, 1), p.get("why") or []]
    c, w = parts.get("catalyst") or {}, pts.get("catalyst")
    if w and w[0] is not None and c.get("agrees") and of > w[1]:             # good news that is only small never lowers the score
        without = (got - w[0]) / (of - w[1])
        if w[0] / w[1] < without:
            got, of = got - w[0], of - w[1]
    if of < cfg.min_scorable * (100 - (pts.get("catalyst") or [0, 0])[1]) / 100:
        return None
    s = round(100 * got / of)
    return {"score": s, "label": label(s), "points": pts, "of": round(of)}


def stage(row: dict, parts: dict[str, dict], setup: dict | None, g: int, cfg: DiscoveryConfig, rs_up: bool) -> tuple[str | None, list[str]]:
    """EARLY -> MOMENTUM -> ENTRY READY -> TRADE MANAGEMENT. The last two come only from the Trade setups module."""
    if setup:
        if setup["group"] == "active":
            return "trade", [f"{setup['strategy_name']}: entered at {setup['entry']}, stop {setup['stop']}"]
        if setup["group"] == "pending":
            return "ready", [f"{setup['strategy_name']}: entry only if price crosses {setup['trigger']}"]
    b, rv, chg = parts.get("breakout") or {}, row.get("rvol"), row.get("chg_pct")
    di = None if row.get("plus_di") is None or row.get("minus_di") is None else (row["plus_di"] - row["minus_di"]) * g > 0
    nifty = ((parts.get("relative_strength") or {}).get("nifty") or {}).get("day")
    if b.get("state") == (UP if g > 0 else DOWN):
        if rv is not None and rv >= cfg.momentum_rvol and di and nifty is not None and nifty * g > 0:
            return "momentum", [*b["why"][:1], f"volume {rv:.1f}×", "ADX direction and strength vs Nifty agree"]
        return None, []
    c = parts.get("catalyst") or {}
    news = bool(c.get("agrees") and c.get("fresh"))
    busy = (rv is not None and rv >= cfg.early_rvol) or (row.get("candle_rvol") or 0) >= 2.5
    if chg is None or abs(chg) > cfg.early_max_move or chg * g < -1:
        return None, []
    if (busy and rs_up and chg * g > 0) or (news and c["value"] >= .4):
        return "early", ([c["why"][0]] if news and c.get("why") else []) + ([f"volume {rv:.1f}×" if rv and rv >= cfg.early_rvol else f"last 5 min {row['candle_rvol']:.1f}×"] if busy else []) + (["gaining on Nifty" if g > 0 else "falling behind Nifty"] if rs_up else [])
    return None, []
