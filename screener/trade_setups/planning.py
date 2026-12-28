"""From a confirmed signal to a plan: trigger, stop-loss and targets, all on the stock's price step."""
from __future__ import annotations

from ..risk_management.analysis.swings import find_swings
from ..ticks import round_to_tick
from .config import SetupsConfig, StrategyConfig
from .models import Candidate
from .timeframes import View


def stop_price(v: View, c: Candidate, scfg: StrategyConfig, cfg: SetupsConfig, trigger: float) -> tuple[float, str]:
    """(stop, how it was found), unrounded. The stop's level minus (plus) a buffer of `stop_buffer_atr` x ATR."""
    g, buf = v.g, scfg.stop_buffer_atr * c.atr
    if scfg.stop_method == "atr":
        return trigger - g * cfg.atr_stop_mult * c.atr, f"{cfg.atr_stop_mult:g} × ATR"
    if scfg.stop_method == "swing":
        a = max(0, v.i - 80)
        sw = [s for s in find_swings(v.t.h[a: v.i + 1], v.t.l[a: v.i + 1], v.t.x["atr"][a: v.i + 1]) if s.kind == ("low" if v.long else "high") and (trigger - s.price) * g > 0]
        # the last confirmed swing, or the setup's own low when that lies further back
        p = min([sw[-1].price * g, c.anchor * g]) * g if sw else c.anchor
        return p - g * buf, f"swing {'low' if v.long else 'high'} {p:.2f}"
    return c.anchor - g * buf, f"structure {c.anchor:.2f}"


def plan(v: View, c: Candidate, scfg: StrategyConfig, cfg: SetupsConfig, tick: float) -> dict | str:
    """{"trigger", "stop", "targets", "how"} or the reason there is no acceptable plan."""
    g, out, away = v.g, "up" if v.long else "down", "down" if v.long else "up"
    edge = c.candle_high if v.long else c.candle_low
    trigger = round_to_tick(edge + g * max(scfg.buffer_atr * c.atr, tick), tick, out)
    raw, how = stop_price(v, c, scfg, cfg, trigger)
    stop = round_to_tick(raw, tick, away)
    risk = (trigger - stop) * g
    if risk < cfg.min_stop_atr * c.atr:                    # inside normal noise: moved out to the minimum, not left there
        stop = round_to_tick(trigger - g * cfg.min_stop_atr * c.atr, tick, away)
        risk, how = (trigger - stop) * g, how + f", widened to {cfg.min_stop_atr:g} ATR"
    if stop <= 0 or risk <= 0:
        return "no valid stop-loss"
    pct = risk / trigger * 100
    if pct > cfg.max_stop_pct:
        return f"the stop-loss would be {pct:.1f}% away (at most {cfg.max_stop_pct:g}%)"
    return {"trigger": trigger, "stop": stop, "targets": targets(trigger, stop, g, scfg, tick), "how": how}


def targets(entry: float, stop: float, g: int, scfg: StrategyConfig, tick: float) -> list[float]:
    risk = abs(entry - stop)
    return [round_to_tick(entry + g * risk * m, tick, "up" if g > 0 else "down") for m in (scfg.t1, scfg.t2, scfg.t3)]
