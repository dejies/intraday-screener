"""SetupFinder: a completed 5-min candle -> new setups, and what happens to the ones being watched. Shared by the live
worker and the backtest; no I/O."""
from __future__ import annotations

from datetime import datetime

import pandas as pd

from .config import SetupsConfig
from .execution import TradeEngine, expiry
from .lifecycle import WAITING, State as S, move
from .models import Setup
from .planning import plan
from .scoring import score
from .strategies import create_all
from .timeframes import Table, View


class SetupFinder:
    def __init__(self, cfg: SetupsConfig, engine: TradeEngine):
        self.cfg, self.engine = cfg, engine
        self.strategies = create_all()

    def candle(self, symbol: str, sid: str, t: Table, i: int, rs, tick: float, mine: list[Setup], now: datetime) -> tuple[list[Setup], dict]:
        """(setups added or changed, {(strategy, direction): reasons it isn't a setup}). `mine`: this stock's setups of the day."""
        touched, rejected = [], {}
        end, day = pd.Timestamp(t.end[i]).to_pydatetime(), str(pd.Timestamp(t.ts[i]).date())
        swing = {g: self._swing(t, i, g) for g in (1, -1)} if any(s.is_open for s in mine) and self.cfg.trail == "swing" else {}
        e9 = View(t, i, True).raw("ema9")
        for s in mine:
            if not s.is_final and s.state not in WAITING and self.engine.on_candle(s, float(t.c[i]), end, e9, swing.get(s.g)):
                touched.append(s)
            elif s.state == S.ENTRY_PENDING and end > s.created and View(t, i, s.g > 0).di_ok() is False:
                move(s, S.CANCELLED, end, f"{'−DI' if s.g > 0 else '+DI'} moved above {'+DI' if s.g > 0 else '−DI'} before the entry", float(t.c[i]))
                touched.append(s)
        for key, strat in self.strategies.items():
            scfg = self.cfg.strategies[key]
            for long in (True, False):
                name = "LONG" if long else "SHORT"
                if not scfg.enabled or scfg.direction not in ("both", name.lower()):
                    continue
                same = [s for s in mine if s.key == (symbol, key, name)]
                watched = next((s for s in same if s.state in WAITING), None)
                if any(not s.is_final and s is not watched for s in same):
                    continue                                       # one at a time: pending or open already
                v = View(t, i, long, rs)
                a = strat.evaluate(v, scfg)
                c = a.found
                if c is not None and c.confirmed and watched is None and (len([s for s in same if s.trigger is not None]) >= self.cfg.max_per_day or any(s.candle >= c.at and s.signal_price for s in same)):
                    rejected[key, name] = ["already had its setups for today (or this candle)"]
                    continue
                if c is None:
                    rejected[key, name] = a.reasons
                    if watched is not None:
                        move(watched, S.CANCELLED, end, a.reasons[0] if a.reasons else "the setup is gone", float(t.c[i]))
                        touched.append(watched)
                    continue
                s = watched
                if s is None:
                    if not c.confirmed and len(same) >= 3 * self.cfg.max_per_day:
                        continue
                    s = Setup(day, symbol, str(sid), key, name, c.at, now)
                    move(s, S.STOCK_IDENTIFIED, now, "the direction conditions agree", float(t.c[i]))
                    move(s, S.SETUP_DETECTED, now, c.why[0], float(t.c[i]))
                self._fill(s, v, c, scfg, tick)
                if c.confirmed:
                    self._confirm(s, v, c, scfg, tick, now, rejected)
                else:
                    s.reason = a.reasons[0]
                touched.append(s)
        return touched, rejected

    def _fill(self, s: Setup, v: View, c, scfg, tick: float) -> None:
        s.confidence, s.parts = score(v, scfg.rvol_min, self.cfg.weights)
        s.atr, s.tick, s.level, s.candle, s.why = c.atr, tick, round(c.level, 2), c.at, list(c.why)
        s.readings = {k: v.raw(k) for k in ("adx", "plus_di", "minus_di", "rvol", "macd", "signal", "rsi", "vwap", "ema9", "ema20")}
        s.readings.update(trend15=v.trend15(), rs_nifty=(v.rs.get("nifty") or {}).get("day"), rs_sector=(v.rs.get("sector") or {}).get("day"), adx_rising=(v.adx_change() or 0) > 0)

    def _confirm(self, s: Setup, v: View, c, scfg, tick: float, now: datetime, rejected: dict) -> None:
        p = plan(v, c, scfg, self.cfg, tick)
        why = p if isinstance(p, str) else f"confidence {s.confidence} is under {self.cfg.min_confidence}" if s.confidence < self.cfg.min_confidence else None
        s.signal_price = round(c.signal_price, 2)
        s.candle_high, s.candle_low = c.candle_high, c.candle_low
        if why:
            rejected[s.strategy, s.direction] = [why]
            move(s, S.CANCELLED, now, why, s.signal_price)
            return
        s.planned_entry = s.trigger = p["trigger"]
        s.stop = s.first_stop = p["stop"]
        s.targets = p["targets"]
        s.why.append(f"stop: {p['how']}")
        s.created, s.expires = now, expiry(now, scfg)
        move(s, S.SIGNAL_CONFIRMED, now, "; ".join(c.why), s.signal_price)
        move(s, S.ENTRY_PENDING, now, f"waiting for price to cross {s.trigger:.2f}", s.signal_price)

    @staticmethod
    def _swing(t: Table, i: int, g: int) -> float | None:
        from ..risk_management.analysis.swings import find_swings
        a = max(int(t.first[i]), i - 40)
        sw = [s for s in find_swings(t.h[a: i + 1], t.l[a: i + 1], t.x["atr"][a: i + 1], 2, 2) if s.kind == ("low" if g > 0 else "high")]
        return sw[-1].price if sw else None
