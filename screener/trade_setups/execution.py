"""The trade engine: entries, stops, targets and exits, one bar or one price at a time.

The same code runs live (completed 1-min bars and the live price) and in the backtest (1-min bars, or 5-min ones where no
1-min history exists). Inside one bar nobody knows what came first, so the worse case is taken: a bar that reaches both
the entry and the stop is a loss, and the stop is checked before the targets.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..risk_management.models.risk_reward import tighten_only
from ..risk_management.models.trade_levels import Side
from ..ticks import round_to_tick
from .config import SetupsConfig, StrategyConfig
from .lifecycle import State as S, move
from .models import Setup
from .planning import targets

RETEST_ZONE = 0.25           # x ATR around the broken level
CAPITAL = 100_000


@dataclass(frozen=True)
class Bar:
    start: datetime
    end: datetime
    o: float
    h: float
    l: float                         # noqa: E741
    c: float
    tick: bool = False               # one live price: it has no candle shape
    volume_ratio: float | None = None    # this minute's volume / the 20 before


def price_bar(p: float, now: datetime, volume_ratio: float | None = None) -> Bar:
    return Bar(now, now, p, p, p, p, True, volume_ratio)


class TradeEngine:
    def __init__(self, cfg: SetupsConfig, costs: dict | None = None, capital: float = CAPITAL):
        self.cfg, self.costs, self.capital = cfg, costs, capital

    # ---------------------------------------------------------------- one bar
    def step(self, s: Setup, bar: Bar, last_entry: datetime, exit_at: datetime) -> bool:
        """Feed one bar (or price). True when the setup changed."""
        if s.is_final or s.state is None:
            return False
        if not bar.tick:
            if s.seen is not None and bar.end <= s.seen:
                return False                                       # already processed
            s.seen = bar.end
        before = (s.state, s.stop, s.trigger, s.retest, s.crossed)
        if s.state == S.ENTRY_PENDING:
            self._pending(s, bar, last_entry)
        elif s.is_open:
            self._open(s, bar, exit_at)
        return before != (s.state, s.stop, s.trigger, s.retest, s.crossed)

    def _pending(self, s: Setup, b: Bar, last_entry: datetime) -> None:
        scfg, g = self.cfg.strategies[s.strategy], s.g
        if b.start < s.created:
            return                                                 # part of it is older than the signal
        if b.start >= min(s.expires, last_entry):
            late = b.start >= last_entry
            if s.crossed:
                move(s, S.MISSED, b.start, "price ran past the trigger and didn't come back for a retest", b.o)
            else:
                move(s, S.EXPIRED, b.start, f"too late for an intraday entry (after {last_entry:%H:%M})" if late
                     else f"price didn't reach the {s.trigger:.2f} trigger in {scfg.expiry_min} min", b.o)
            return
        o, h, lo = b.o * g, (b.h if g > 0 else -b.l), (b.l if g > 0 else -b.h)
        trig, stop, room = s.trigger * g, s.stop * g, scfg.max_extension_atr * s.atr
        if h >= trig and not (s.crossed and s.retest != "armed"):
            fill = max(o, trig)
            if fill - trig > room:
                if scfg.retest and s.strategy != "pullback":
                    s.crossed = True                               # not chased; a retest may still give an entry
                    s.reason = f"price jumped {(fill - trig) / s.atr:.1f} ATR past the trigger: waiting for a retest"
                    return
                return move(s, S.MISSED, b.start, f"price jumped {(fill - trig) / s.atr:.1f} ATR past the trigger (at most {scfg.max_extension_atr:g}): not chased", b.o)
            if scfg.entry_volume > 0 and (b.volume_ratio is None or b.volume_ratio < scfg.entry_volume):
                s.reason = "at the trigger, but the minute's volume is too low"
                return
            price = round_to_tick(fill * g, s.tick, "up" if g > 0 else "down")
            rr = s.rr(price)
            if rr is None or rr < scfg.min_rr:
                return move(s, S.CANCELLED, b.end, f"risk : reward at {price:.2f} is 1:{rr or 0:.1f}, below 1:{scfg.min_rr:g}", price)
            self._enter(s, price, b, scfg)
            if lo <= stop:                                         # the same bar also reached the stop: assume the worst
                self._stopped(s, stop, b)
            return
        if lo <= stop:
            return move(s, S.CANCELLED, b.end, f"price reached the {s.stop:.2f} stop before the entry", s.stop)
        if not b.tick and scfg.retest and s.strategy != "pullback":
            self._retest(s, b, scfg, lo, h)

    def _retest(self, s: Setup, b: Bar, scfg: StrategyConfig, lo: float, h: float) -> None:
        """Price comes back to the broken level, holds it, and turns: the turn's high (+ buffer) is the new trigger."""
        g, level = s.g, s.level * s.g
        c, o = b.c * g, b.o * g
        if s.retest != "armed" and lo <= level + RETEST_ZONE * s.atr:
            s.retest = "touched"
        if s.retest == "touched" and c > o and c > level:
            trig = round_to_tick((h + max(scfg.buffer_atr * s.atr, s.tick)) * g, s.tick, "up" if g > 0 else "down")
            if s.crossed or trig * g < s.trigger * g:
                s.trigger, s.retest = trig, "armed"
                s.targets = targets(trig, s.stop, g, scfg, s.tick)
                s.reason = f"retest of {s.level:.2f} held: entry above {trig:.2f}" if g > 0 else f"retest of {s.level:.2f} held: entry below {trig:.2f}"

    def _enter(self, s: Setup, price: float, b: Bar, scfg: StrategyConfig) -> None:
        kind = "retest" if s.retest == "armed" else "breakout"
        move(s, S.ENTRY_TRIGGERED, b.end, f"{'price' if b.tick else 'bar'} crossed the {s.trigger:.2f} {kind} trigger", price)
        s.entry, s.entry_kind, s.entry_time, s.stop_since = price, kind, b.end, b.end
        s.targets = targets(price, s.stop, s.g, scfg, s.tick)      # from what was really paid
        s.best = s.worst = price
        move(s, S.TRADE_ACTIVE, b.end, "", price)

    def _open(self, s: Setup, b: Bar, exit_at: datetime) -> None:
        g = s.g
        if b.start < s.stop_since:
            return                                                 # began before the entry (or the stop's last move)
        o, h, lo = b.o * g, (b.h if g > 0 else -b.l), (b.l if g > 0 else -b.h)
        if b.start >= exit_at:
            return self._finish(s, b.o, b.start, "square-off", f"squared off at {exit_at:%H:%M}")
        s.best, s.worst = max(s.best * g, h) * g, min(s.worst * g, lo) * g
        if lo <= s.stop * g:
            return self._stopped(s, min(o, s.stop * g), b)
        for n, state, share in ((0, S.TARGET_1_HIT, self.cfg.book_1), (1, S.TARGET_2_HIT, self.cfg.book_2), (2, S.TARGET_3_HIT, 1.0)):
            t = s.targets[n] * g
            if len([x for x in s.exits if x["reason"].startswith("target")]) != n or h < t:
                continue
            px = max(o, t) * g
            part = s.left if n == 2 else min(s.left, share)
            self._book(s, px, part, b.end, f"target {n + 1}")
            move(s, state, b.end, f"target {n + 1} at {px:.2f}: {part:.0%} booked", px)
            if n == 0 and self.cfg.breakeven:
                self._tighten(s, s.entry, b.end)
            if s.left <= 1e-9:
                return self._finish(s, px, b.end, f"target {n + 1}", "all booked")

    def _stopped(self, s: Setup, oriented: float, b: Bar) -> None:
        px = oriented * s.g
        better = (s.stop - s.first_stop) * s.g > 1e-9
        move(s, S.STOPLOSS_HIT, b.end, f"{'trailing stop' if better else 'stop-loss'} at {px:.2f}", px)
        self._finish(s, px, b.end, "trailing stop" if better else "stop", "stopped out")

    # ---------------------------------------------------------------- on a completed 5-min candle
    def on_candle(self, s: Setup, close: float, end: datetime, ema9: float | None, swing: float | None) -> bool:
        """Before the entry: a close back through the level ends the setup. After target 1: the stop trails."""
        if s.state == S.ENTRY_PENDING and end > s.created and (close - s.level) * s.g < 0:
            move(s, S.CANCELLED, end, f"a 5-min candle closed back {'below' if s.g > 0 else 'above'} {s.level:.2f} before the entry", close)
            return True
        if s.state in (S.TARGET_1_HIT, S.TARGET_2_HIT) and self.cfg.trail != "off":
            ref = ema9 if self.cfg.trail == "ema9" else swing
            if ref is not None and (close - ref) * s.g > 0:
                return self._tighten(s, ref - s.g * .1 * s.atr, end)
        return False

    def _tighten(self, s: Setup, proposed: float, at: datetime) -> bool:
        p = round_to_tick(proposed, s.tick, "down" if s.g > 0 else "up")
        new = tighten_only(Side.BUY if s.g > 0 else Side.SELL, s.stop, p)
        if new == s.stop:
            return False
        s.stop, s.stop_since = new, at
        return True

    # ---------------------------------------------------------------- the money
    @staticmethod
    def _book(s: Setup, price: float, share: float, at: datetime, reason: str) -> None:
        s.exits.append({"price": round(price, 4), "share": share, "at": at, "reason": reason})
        s.left = round(s.left - share, 6)

    def _finish(self, s: Setup, price: float | None, at: datetime, reason: str, text: str) -> None:
        if s.left > 1e-9 and price is not None:
            self._book(s, price, s.left, at, reason)
        move(s, S.CLOSED, at, text, price)
        s.exit_time, s.exit_reason = at, reason
        if s.left > 1e-9:
            return                                                 # no price to close at: the result stays unknown
        risk = abs(s.entry - s.first_stop)
        s.r = round(sum(x["share"] * (x["price"] - s.entry) for x in s.exits) * s.g / risk, 3) if risk else None
        s.net_pct = self.net(s)

    def close_unknown(self, s: Setup, at: datetime, price: float | None, text: str) -> None:
        self._finish(s, price, at, "square-off", text)

    def money(self, s: Setup) -> dict | None:
        """Gross, costs and net of a `capital`-sized position (costs: config.BACKTEST, every partial exit is an order)."""
        if not s.exits or s.left > 1e-9 or not self.costs:
            return None
        from ..backtest import charges
        qty = int(self.capital // s.entry)
        if qty < 1:
            return None
        a, b = qty * s.entry, qty * sum(x["share"] * x["price"] for x in s.exits)
        c = self.costs
        cost = charges(*((a, b) if s.g > 0 else (b, a)), c) + (a + b) * c["slippage_bps"] / 1e4
        fee = lambda v: min(c["brokerage_per_order"], v * c["brokerage_pct"] / 100)        # noqa: E731
        cost += (sum(fee(qty * x["share"] * x["price"]) for x in s.exits) - fee(b)) * (1 + c["gst_pct"] / 100)
        gross = (b - a) * s.g
        return {"qty": qty, "gross": gross, "costs": cost, "net": gross - cost, "value": a}

    def net(self, s: Setup) -> float | None:
        m = self.money(s)
        return round(m["net"] / m["value"] * 100, 3) if m else None


def expiry(created: datetime, scfg: StrategyConfig) -> datetime:
    return created + timedelta(minutes=scfg.expiry_min)
