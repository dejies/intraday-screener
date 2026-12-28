"""Replays saved history through the same SetupFinder and TradeEngine the live worker uses.

Each 5-min candle: first its bars go to the waiting and open setups (1-min candles where the database has that stock's whole
candle, else the 5-min candle itself), then the completed candle is evaluated. Nothing later than the candle's end is read.
"""
from __future__ import annotations

from datetime import date, datetime, time

import numpy as np
import pandas as pd

from .. import backtest as bt
from .. import relative_strength as rsmod
from ..market_calendar import get_calendar
from ..ticks import TickSizes, nse_tick
from .config import STRATEGIES, SetupsConfig
from .execution import Bar, TradeEngine
from .finder import SetupFinder
from .lifecycle import State as S
from .timeframes import FIVE, build_table


def _at(day: date, hhmm: str) -> datetime:
    return datetime.combine(day, time(*map(int, hhmm.split(":"))))


class Returns:
    """Relative strength at any past moment, from the stored candles up to it."""

    def __init__(self, market, sector_map: dict):
        self.market, self.map, self.cache, self.prev = market, sector_map, {}, {}

    def index(self, sid: str, T: datetime) -> dict:
        if (sid, T) not in self.cache:
            self.cache[sid, T] = bt.index_returns(self.market, sid, T, self.prev)
        return self.cache[sid, T]

    def rs(self, info: dict, i: int, T: datetime) -> dict:
        b = info["bars"]
        a = b.days[T.date()][0]
        own = rsmod.horizon_returns(float(b.close[i]), [(b.ts[a:i + 1], b.close[a:i + 1], 5)], T, float(b.close[a - 1]) if a else None)
        sec = self.map.get(info["sector"])
        out = {"nifty": rsmod.diff(own, self.index(self.market.benchmark, T))}
        if sec is not None and sec.kind == "index":
            out["sector"] = rsmod.diff(own, self.index(str(sec.security_id), T))
        return out


def simulate(market, cfg, scfg: SetupsConfig, sessions: list[date], sector_map: dict, minutes=None, ticks: TickSizes | None = None, log=None) -> dict:
    """{"setups": every setup that got a trigger, "trades": the entered ones as backtest rows, ...}. `minutes(sid, day)`: that
    day's 1-min candles or None."""
    costs, capital = cfg.BACKTEST["costs"], cfg.BACKTEST["capital_per_trade"]
    engine = TradeEngine(scfg, costs, capital)
    finder, returns, test = SetupFinder(scfg, engine), Returns(market, sector_map), set(sessions)
    setups, fine, coarse, rejected = [], 0, 0, {}
    for n, (sym, info) in enumerate(market.stocks.items(), 1):
        b = info["bars"]
        if not len(b.ts):
            continue
        df = pd.DataFrame({"open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume}, index=pd.DatetimeIndex(b.ts))
        days = [d for d in b.days if d in test]
        t = build_table(df, cfg, days, scfg.lookback_sessions, scfg.min_sessions, scfg.or_minutes)
        for d in days:
            a, e = b.days[d]
            last, out = _at(d, scfg.last_entry), _at(d, scfg.exit_time)
            m1 = minutes(info["sid"], d) if minutes else None
            mine: list = []
            for i in range(a, e):
                start, end = pd.Timestamp(t.ts[i]).to_pydatetime(), pd.Timestamp(t.end[i]).to_pydatetime()
                active = [s for s in mine if s.state in (S.ENTRY_PENDING,) or s.is_open]
                if active:
                    bars = _minute_bars(m1, t.ts[i])
                    fine, coarse = fine + bool(bars), coarse + (not bars)
                    for bar in bars or [Bar(start, end, *(float(x[i]) for x in (t.o, t.h, t.l, t.c)))]:
                        for s in active:
                            engine.step(s, bar, last, out)
                if end > last and not any(not s.is_final for s in mine):
                    break
                ref = float(t.c[i])
                tick = ticks.tick(sym, ref) if ticks is not None else nse_tick(ref)
                found, no = finder.candle(sym, info["sid"], t, i, lambda i=i, end=end: returns.rs(info, i, end), tick, mine, end)
                mine += [s for s in found if s not in mine]
                for k, why in no.items():
                    if why:
                        g = rejected.setdefault(k[0], {})
                        g[_kind(why[0])] = g.get(_kind(why[0]), 0) + 1
            for s in mine:                                          # the candles end before the square-off: a short or cut session
                if s.is_open:
                    engine.close_unknown(s, pd.Timestamp(t.end[e - 1]).to_pydatetime(), float(t.c[e - 1]), "last candle of the session")
            setups += [s for s in mine if s.trigger is not None]
        if log and n % 25 == 0:
            log(f"  simulated {n}/{len(market.stocks)} stocks")
    return {"setups": setups, "trades": [x for x in (trade_row(s, engine) for s in setups) if x], "fine": fine, "coarse": coarse, "rejected": rejected}


def _kind(reason: str) -> str:
    return "".join(c for c in reason.split(":")[0] if not c.isdigit()).replace(" .", " ").strip()


def _minute_bars(m1, start) -> list[Bar]:
    if m1 is None or not len(m1):
        return []
    x = m1.loc[pd.Timestamp(start): pd.Timestamp(start + FIVE - np.timedelta64(1, "s"))]
    if len(x) < 5:
        return []
    one = pd.Timedelta(minutes=1)
    return [Bar(k.to_pydatetime(), (k + one).to_pydatetime(), float(o), float(h), float(lo), float(c)) for k, o, h, lo, c in zip(x.index, x["open"], x["high"], x["low"], x["close"])]


def trade_row(s, engine: TradeEngine) -> dict | None:
    m = engine.money(s) if s.entry else None
    if not m:
        return None
    pct = lambda p: (p / s.entry - 1) * 100 * s.g                    # noqa: E731
    return {"symbol": s.symbol, "strategy": s.strategy, "direction": s.direction, "day": s.day, "entry_time": s.entry_time.strftime("%H:%M"),
            "exit_time": s.exit_time.strftime("%H:%M"), "entry": s.entry, "stop": s.first_stop, "kind": s.entry_kind, "confidence": s.confidence,
            "exit_reason": s.exit_reason, "r_multiple": s.r, "qty": m["qty"], "net_pnl": m["net"], "costs": m["costs"],
            "ret_pct": m["gross"] / m["value"] * 100, "net_ret_pct": m["net"] / m["value"] * 100, "mfe_pct": pct(s.best), "mae_pct": pct(s.worst),
            "hold_min": (s.exit_time - s.entry_time).total_seconds() / 60, "t1": any(x["reason"] == "target 1" for x in s.exits)}


def report(res: dict, scfg: SetupsConfig, sessions: list[date], eq: float) -> dict:
    tr, su = res["trades"], res["setups"]
    ends = {}
    for s in su:
        k = "entered" if s.entry else s.state.value.lower()
        ends.setdefault(s.strategy, {}).setdefault(k, 0)
        ends[s.strategy][k] += 1
    half = sessions[len(sessions) // 2] if sessions else None
    by = lambda f: bt.breakdown(tr, f, eq)                           # noqa: E731
    conf = lambda t: next(n for lim, n in ((85, "85+"), (75, "75-84"), (65, "65-74"), (0, "under 65")) if t["confidence"] >= lim)   # noqa: E731
    return {"sessions": [str(sessions[0]), str(sessions[-1])] if sessions else [], "n_sessions": len(sessions), "signals": len(su), "outcomes": ends,
            "all": bt.summarise(tr, eq), "strategy": by(lambda t: f"{STRATEGIES[t['strategy']]} {t['direction']}"), "time": by(lambda t: bt.bucket_tod(t["entry_time"])),
            "confidence": by(conf), "entry": by(lambda t: t["kind"]), "half": by(lambda t: "1st half" if date.fromisoformat(t["day"]) < half else "2nd half"),
            "fine": res["fine"], "coarse": res["coarse"], "rejected": {k: dict(sorted(v.items(), key=lambda x: -x[1])[:6]) for k, v in res["rejected"].items()}, "trades": tr}


def markdown(rep: dict) -> str:
    def table(title, groups):
        rows = [f"| {title} | Trades | Win % | Loss % | Avg win ₹ | Avg loss ₹ | Avg R | Profit factor | Expectancy ₹ | Net ₹ | Max drawdown ₹ |", "|" + "---|" * 11]
        for k, x in groups.items():
            if x.get("trades"):
                g = lambda n: "–" if x.get(n) is None else f"{x[n]:,.2f}" if isinstance(x[n], float) else x[n]   # noqa: E731,B023
                rows.append(f"| {k} | {x['trades']} | {x['win_rate']} | {100 - x['win_rate']:.1f} | {g('avg_win_rs')} | {g('avg_loss_rs')} | {g('avg_r')} | {g('profit_factor')} | {g('expectancy_rs')} | {g('total_net_rs')} | {g('max_drawdown_rs')} |")
        return "\n".join(rows)
    total = rep["fine"] + rep["coarse"]
    out = [f"# Trade setups backtest: {' to '.join(rep['sessions'])} ({rep['n_sessions']} sessions)", "",
           "A simulation on past candles with approximate costs and slippage; not a forecast and not advice.", "",
           f"{rep['signals']} confirmed signals, {rep['all'].get('trades', 0)} entered. 1-min candles were available for {100 * rep['fine'] / total if total else 0:.0f}% of the managed candles; "
           "the rest used 5-min candles, assuming the worse order inside each.", "", table("All", {"every trade": rep["all"]}), ""]
    n = rep["all"].get("trades")
    if n:
        cost = rep["all"]["total_costs_rs"] / n
        out += [f"Per trade: {rep['all']['expectancy_rs'] + cost:+.0f} ₹ before costs, {cost:.0f} ₹ costs and slippage, {rep['all']['expectancy_rs']:+.0f} ₹ after.", ""]
    for title, key in (("Strategy", "strategy"), ("Entry time", "time"), ("Confidence", "confidence"), ("Entry", "entry"), ("Period", "half")):
        out += [table(title, rep[key]), ""]
    out += ["What became of the signals: " + "; ".join(f"{STRATEGIES[k]}: " + ", ".join(f"{n} {w}" for w, n in v.items()) for k, v in rep["outcomes"].items())]
    return "\n".join(out)


def minutes_from(store):
    """The stored 1-min candles of a stock and day, loaded once per stock."""
    cache: dict = {}

    def get(sid, day):
        if sid not in cache:
            cache.clear()
            df = store.load_candles("NSE_EQ", str(sid), "1", datetime(2000, 1, 1), datetime(2100, 1, 1))
            cache[sid] = {} if df is None or df.empty else {k: g for k, g in df.groupby(df.index.date)}
        return cache[sid].get(day)
    return get


def regular(sessions: list[date]) -> list[date]:
    return [d for d in sessions if get_calendar().session_times(d) is not None and d.weekday() < 5]
