"""SetupService: the live worker. It reads the screener's shared data (rows, feed bars, stored candles) and never writes to it;
no Dhan request, no subscription, nothing on the WebSocket thread.

About once a second: the live price and the completed 1-min bars go to the waiting and open setups (TradeEngine). When a 5-min candle
has completed: every stock that passes the screener's filters is evaluated on it (SetupFinder), a few at a time, with the open
setups looked after in between. Changes are saved before they are shown. After a restart the day's setups are loaded and the bars
they missed are replayed; where those are missing the trade's result stays unknown rather than guessed.
"""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import date, datetime, timedelta

import pandas as pd

from ..market_calendar import get_calendar
from ..relative_strength import diff
from ..signal_scanner.candles import CandleSource, last_complete_start
from .config import STRATEGIES, SetupsConfig, band
from .execution import Bar, TradeEngine, price_bar
from .finder import SetupFinder
from .lifecycle import WAITING, State as S, move
from .models import Setup
from .timeframes import build_table

log = logging.getLogger(__name__)
SLICE_SECONDS = 0.5              # scanning pauses this often to look after the open setups
RETRY_SECONDS, GIVE_UP_SECONDS = 5, 150
ONE, FIVE = timedelta(minutes=1), timedelta(minutes=5)
STATUS = {S.STOCK_IDENTIFIED: "Watching", S.SETUP_DETECTED: "Watching", S.SIGNAL_CONFIRMED: "Pending", S.ENTRY_PENDING: "Pending", S.ENTRY_TRIGGERED: "Active",
          S.TRADE_ACTIVE: "Active", S.TARGET_1_HIT: "Active, T1 hit", S.TARGET_2_HIT: "Active, T2 hit", S.TARGET_3_HIT: "T3 hit", S.STOPLOSS_HIT: "Stopped",
          S.EXPIRED: "Expired", S.MISSED: "Missed", S.CANCELLED: "Cancelled", S.CLOSED: "Closed"}


def _at(day: date, hhmm: str) -> datetime:
    return datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time())


class SetupService:
    def __init__(self, data, cfg, scfg: SetupsConfig, repo, ticks, costs: dict | None = None, capital: float = 100_000, source: CandleSource | None = None):
        if data.store is None:
            raise RuntimeError("the trade setups need the candle database (the app was started with --no-db)")
        self.data, self.cfg, self.repo, self.ticks = data, cfg, repo, ticks
        self._costs, self._capital = costs, capital
        self.source = source or CandleSource(data.store, data.bars)
        self._lock = threading.Lock()                       # guards what other threads read or set
        self._wake = threading.Event()
        self._pending: SetupsConfig | None = None
        self._configure(scfg)
        self.setups: list[Setup] = []                       # worker thread only, like everything up to _rows
        self._day: date | None = None
        self._target: datetime | None = None
        self._queue: dict[str, float] = {}                  # symbol -> not before (monotonic)
        self._dirty: dict[int, Setup] = {}
        self._rows: dict[str, dict] = {}                    # published
        self._why: dict[str, dict] = {}
        self.rev = int(_time.time() * 1000)
        self.note = ""
        self.stats = {"cycles": 0, "evaluated": 0, "errors": 0, "last_error": None, "last_scan": None, "scan_seconds": None, "waiting_for_data": 0}

    def _configure(self, scfg: SetupsConfig) -> None:
        self.scfg = scfg
        self.engine = TradeEngine(scfg, self._costs, self._capital)
        self.finder = SetupFinder(scfg, self.engine)

    # ---------------------------------------------------------------- any thread
    def apply_config(self, scfg: SetupsConfig) -> None:
        with self._lock:
            self._pending = scfg
        self._wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            return {"rev": self.rev, "rows": dict(self._rows)}

    def why(self, symbol: str) -> dict:
        with self._lock:
            return dict(self._why.get(symbol) or {})

    def status(self) -> dict:
        with self._lock:
            n: dict[str, int] = {}
            for r in self._rows.values():
                n[r["group"]] = n.get(r["group"], 0) + 1
            return {**self.stats, "counts": n, "watched": self._watched, "note": self.note}

    # ---------------------------------------------------------------- worker thread
    def initialize(self, stop: threading.Event) -> None:
        self.ticks.load()
        self._start_day(self.data.now())

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            self.cycle(stop)
            self._wake.wait(0.05 if self._due() else self.scfg.refresh_seconds)

    def close(self) -> None:
        self.source.clear()

    def _due(self) -> bool:
        t = _time.monotonic()
        return any(x <= t for x in self._queue.values())

    def cycle(self, stop: threading.Event | None = None) -> None:
        with self._lock:
            new, self._pending = self._pending, None
        now = self.data.now()
        if new is not None:
            self._configure(new)
            for s in self.setups:                           # a strategy switched off: its waiting setups end, open trades are still followed
                if not s.is_final and not s.is_open and not new.strategies[s.strategy].enabled:
                    self._safe(s, lambda s=s: move(s, S.CANCELLED, now, "the strategy was switched off"))
        if now.date() != self._day:
            self._start_day(now)
        rows = self.data.rows()
        self.note = self._hold(now)
        if not self.note:
            self.manage(now, rows)
            self.scan(now, rows)
        self._save()
        self._publish(now, rows)
        with self._lock:
            self.stats["cycles"] += 1

    def _hold(self, now: datetime) -> str:
        if get_calendar().session_times(now.date()) is None:
            return "no session today"
        phase = self.data.phase(now)
        if phase == "open":
            state = getattr(self.data.engine, "data_state", lambda _n: "live")(now)
            if state in ("stale", "disconnected", "stopped", "waiting"):
                return f"prices are {state}: no entries or exits until they are live again"
            return ""
        if phase == "closed" and now.time() > datetime.min.replace(hour=15).time() and any(not s.is_final for s in self.setups):
            return ""                                       # finish what is still open from the last bars
        return "the market is closed"

    def _start_day(self, now: datetime) -> None:
        self._day, self._target = now.date(), None
        self._queue.clear()
        self.source.drop_day(self._day)
        self.ticks.load()
        self.setups = self.repo.load(str(self._day))
        for s in self.setups:
            if s.is_final:
                continue
            self._safe(s, lambda s=s: self._recover(s, now))
        self.setups = [s for s in self.setups if s.day == str(self._day)]

    def _recover(self, s: Setup, now: datetime) -> None:
        day = date.fromisoformat(s.day)
        old, last, out = day != now.date(), _at(day, self.scfg.last_entry), _at(day, self.scfg.exit_time)
        if s.state in WAITING:
            if old:
                move(s, S.EXPIRED, now, "the app was closed before a signal")
            return
        if s.state == S.SIGNAL_CONFIRMED:
            move(s, S.CANCELLED, now, "the app was closed while it was being set up")
            return
        for b in self._missed(s, day, now):
            self.engine.step(s, b, last, out)
        if s.is_final or not old:
            return
        if s.is_open:
            self.engine.close_unknown(s, now, None, "the app was closed and the candles up to the exit are missing: result unknown")
        else:
            move(s, S.EXPIRED, now, "the app was closed before the entry")

    def _missed(self, s: Setup, day: date, now: datetime) -> list[Bar]:
        """What a setup hasn't seen yet: the feed's 1-min bars, and before those the stored 5-min candles."""
        since = s.seen or s.created
        ones = [b for b in self._bars(s.symbol, day, now) if b.start >= since] if day == now.date() else []
        until = ones[0].start if ones else now
        if until - since <= ONE:
            return ones
        df = self.data.store.load_candles("NSE_EQ", str(s.security_id), "5", since, until)
        fives = [] if df is None else [Bar(t.to_pydatetime(), t.to_pydatetime() + FIVE, float(o), float(h), float(lo), float(c))
                                       for t, o, h, lo, c in zip(df.index, df["open"], df["high"], df["low"], df["close"])]
        return [b for b in fives if b.start >= since and b.end <= until] + ones

    def _bars(self, sym: str, day: date, now: datetime) -> list[Bar]:
        """The feed's completed 1-min bars of the day."""
        x = self.data.bars(sym)
        if x is None or not len(x[0]):
            return []
        edge = now - timedelta(seconds=min(2.0, self.scfg.settle_seconds))
        out = []
        for n, (t, o, h, lo, c) in enumerate(zip(*x[:5])):
            t = pd.Timestamp(t).to_pydatetime()
            if t.date() == day and t + ONE <= edge:
                past = [float(v) for v in x[5][max(0, n - 20): n]]
                out.append(Bar(t, t + ONE, float(o), float(h), float(lo), float(c), volume_ratio=float(x[5][n]) / (sum(past) / len(past)) if len(past) >= 5 and sum(past) else None))
        return out

    def manage(self, now: datetime, rows: dict) -> None:
        last, out = _at(self._day, self.scfg.last_entry), _at(self._day, self.scfg.exit_time)
        live = self.data.phase(now) == "open"
        for s in self.setups:
            if s.is_final or s.state in WAITING:
                continue

            def go(s=s):
                bars = self._bars(s.symbol, self._day, now)
                changed = False
                for b in bars:
                    if s.seen is None or b.end > s.seen:
                        changed |= self.engine.step(s, b, last, out)
                p = (rows.get(s.symbol) or {}).get("ltp")
                if live and p and not s.is_final:
                    changed |= self.engine.step(s, price_bar(float(p), now, bars[-1].volume_ratio if bars else None), last, out)
                if not live and s.is_open:                  # after the close: nothing more will come
                    self.engine.close_unknown(s, now, float(p) if p else None, "the session ended")
                elif not live and not s.is_final:
                    move(s, S.EXPIRED, now, "the session ended")
                return changed
            self._safe(s, go)

    def _safe(self, s: Setup, fn) -> None:
        """One setup's trouble never stops the others."""
        n, stop = len(s.history), s.stop
        try:
            fn()
        except Exception as exc:
            self._error(s.symbol, exc)
        self._log(s, n)
        if len(s.history) != n or s.stop != stop:          # (bars in between are safely replayed after a restart)
            self._dirty[id(s)] = s

    def _log(self, s: Setup, n: int) -> None:
        for h in s.history[n:]:
            log.log(logging.INFO if s.signal_price is not None else logging.DEBUG, "Setup %s %s %s: %s%s", s.symbol, STRATEGIES[s.strategy], s.direction, h["to"], f" ({h['reason']})" if h["reason"] else "",
                     extra={"event": "setup_state", "symbol": s.symbol, "strategy": s.strategy, "direction": s.direction, "state": h["to"], "price": h["price"]})

    def _error(self, sym: str, exc: Exception) -> None:
        log.warning("Trade setups: %s failed: %s", sym, exc, exc_info=True)
        with self._lock:
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{sym}: {type(exc).__name__}: {exc}"

    # ---------------------------------------------------------------- a completed 5-min candle
    def scan(self, now: datetime, rows: dict) -> None:
        target = last_complete_start(now, 5, self.scfg.settle_seconds)
        if target is None or self.data.phase(now) != "open":
            return
        if target != self._target:
            self._target, self._t0 = target, _time.monotonic()
            last = self._target + FIVE > _at(self._day, self.scfg.last_entry)
            busy = [s.symbol for s in self.setups if not s.is_final]
            rest = [] if last else sorted((k for k, r in rows.items() if r.get("passes_filters", True)), key=lambda k: -(rows[k].get("rvol") or 0))
            self._queue = dict.fromkeys([*busy, *rest], 0.0)       # what is open first, then the busiest stocks
        ids, end = self.data.ids(), _time.monotonic() + SLICE_SECONDS
        for sym in [k for k, t in self._queue.items() if t <= _time.monotonic()]:
            if _time.monotonic() > end:
                break
            try:
                done = sym not in ids or self._evaluate(sym, ids[sym], rows.get(sym) or {}, now)
            except Exception as exc:
                self._error(sym, exc)
                done = True
            late = _time.monotonic() - self._t0 > GIVE_UP_SECONDS
            if done or late:
                del self._queue[sym]
                if not done:
                    self._reject(sym, {("all", ""): ["this candle's data didn't arrive in time"]}, now)
            else:
                self._queue[sym] = _time.monotonic() + RETRY_SECONDS
        with self._lock:
            self.stats["waiting_for_data"] = len(self._queue)
            if not self._queue:
                self.stats["last_scan"] = f"{self._target + FIVE:%H:%M}"
                if self._t0:
                    self.stats["scan_seconds"], self._t0 = round(_time.monotonic() - self._t0, 1), 0.0

    _t0, _watched = 0.0, 0

    def _evaluate(self, sym: str, sid: str, row: dict, now: datetime) -> bool:
        df, _, _ = self.source.candles(sym, sid, 5, self._day, now, self.scfg.settle_seconds, self.scfg.lookback_sessions)
        if not len(df) or df.index[-1].to_pydatetime() < self._target:
            return False
        df = df[df.index <= pd.Timestamp(self._target)]
        t = build_table(df, self.cfg, [self._day], self.scfg.lookback_sessions, self.scfg.min_sessions, self.scfg.or_minutes)
        mine = [s for s in self.setups if s.symbol == sym]
        before = {id(s): len(s.history) for s in mine}

        def rs() -> dict:
            out = {"nifty": diff(row["ret"], self.data.benchmark()[0])} if row.get("ret") else {}
            return {**out, "sector": row["vs_sector"]} if row.get("vs_sector") else out
        found, no = self.finder.candle(sym, sid, t, len(t) - 1, rs, self.ticks.tick(sym, float(t.c[-1])), mine, now)
        for s in found:
            if id(s) not in before:
                self.setups.append(s)
            self._log(s, before.get(id(s), 0))
            self._dirty[id(s)] = s
        self._reject(sym, no, now)
        with self._lock:
            self.stats["evaluated"] += 1
        return True

    def _reject(self, sym: str, no: dict, now: datetime) -> None:
        for (k, side), why in no.items():
            log.debug("Setup %s %s %s: REJECTED (%s)", sym, STRATEGIES.get(k, k), side, "; ".join(why))
        with self._lock:
            self._why[sym] = {"candle": f"{self._target:%H:%M}", "at": f"{now:%H:%M:%S}",
                              "reasons": [{"strategy": STRATEGIES.get(k, k), "direction": side, "reasons": why} for (k, side), why in no.items()]}

    # ---------------------------------------------------------------- saving and publishing
    def _save(self) -> None:
        # A setup is saved from its signal on, with the steps before it. The hundreds only being watched stay in memory.
        todo, self._dirty = [s for s in self._dirty.values() if s.signal_price is not None], {}
        self.setups = [s for s in self.setups if not (s.is_final and s.signal_price is None)]
        try:
            for s in self.repo.save(todo):                  # the same signal is in the database: this copy isn't followed
                log.warning("Setup %s %s %s: the same signal is already saved", s.symbol, s.strategy, s.direction)
                self.setups = [x for x in self.setups if x is not s]
        except Exception as exc:                            # disk full, locked: keep them for the next cycle
            self._error("saving", exc)
            for s in todo:
                self._dirty.setdefault(id(s), s)

    def _publish(self, now: datetime, rows: dict) -> None:
        want: dict[str, Setup] = {}
        for s in self.setups:                               # one row per stock and strategy: what is alive, else the newest
            if s.is_final and (now - s.updated > timedelta(minutes=self.scfg.keep_minutes) or s.trigger is None):
                continue
            k = f"{s.symbol}|{s.strategy}"
            o = want.get(k)
            rank = lambda x: (x.is_open, not x.is_final, x.trigger is not None, x.updated)       # noqa: E731
            if o is None or rank(s) > rank(o):
                want[k] = s
        watching = sorted((k for k, s in want.items() if s.state in WAITING), key=lambda k: (-(want[k].confidence or 0), k))
        for k in watching[self.scfg.watch_max:]:
            del want[k]
        self._watched = len(watching)
        new = {k: public(s, (rows.get(s.symbol) or {}).get("ltp"), self.engine) for k, s in want.items()}
        with self._lock:
            for k, r in new.items():
                old = self._rows.get(k)
                if old is None or {**old, "rev": 0} != {**r, "rev": 0}:
                    self.rev += 1
                    r["rev"] = self.rev
                else:
                    r["rev"] = old["rev"]
            if set(self._rows) - set(new):
                self.rev += 1
            self._rows = new


def group(s: Setup) -> str:
    return "active" if s.is_open else "watching" if s.state in WAITING else "pending" if not s.is_final else "closed" if s.entry is not None else "ended"


def public(s: Setup, ltp: float | None, engine: TradeEngine) -> dict:
    """The table row."""
    x = s.readings
    t = (list(s.targets) + [None] * 3)[:3]
    now_r = None
    if s.is_open and ltp and s.first_stop is not None and s.entry != s.first_stop:
        now_r = round((sum(e["share"] * (e["price"] - s.entry) for e in s.exits) + s.left * (ltp - s.entry)) * s.g / abs(s.entry - s.first_stop), 2)
    return {"id": s.id, "symbol": s.symbol, "strategy": s.strategy, "strategy_name": STRATEGIES[s.strategy], "direction": s.direction, "state": s.state.value,
            "status": "Pending retest" if s.state == S.ENTRY_PENDING and s.crossed and s.retest != "armed" else STATUS[s.state] + (f" ({s.exit_reason})" if s.exit_reason else ""), "group": group(s), "reason": s.reason, "why": list(s.why),
            "confidence": s.confidence, "band": band(s.confidence or 0), "parts": s.parts, "ltp": ltp, "level": s.level, "signal_price": s.signal_price,
            "planned_entry": s.planned_entry, "trigger": s.trigger, "entry": s.entry, "entry_kind": s.entry_kind, "stop": s.stop, "first_stop": s.first_stop,
            "t1": t[0], "t2": t[1], "t3": t[2], "rr": s.rr(), "rr_now": s.rr(ltp) if s.state == S.ENTRY_PENDING and ltp else None, "r_now": now_r, "r": s.r, "net_pct": s.net_pct,
            "left": s.left, **{k: x.get(k) for k in ("adx", "adx_rising", "plus_di", "minus_di", "rvol", "macd", "rsi", "vwap", "trend15", "rs_nifty", "rs_sector")},
            "candle": f"{s.candle:%H:%M}", "created": f"{s.created:%H:%M}", "expires": f"{s.expires:%H:%M}" if s.expires else None,
            "entry_time": f"{s.entry_time:%H:%M}" if s.entry_time else None, "exit_time": f"{s.exit_time:%H:%M}" if s.exit_time else None,
            "history": [{"to": h["to"], "at": f"{h['at']:%H:%M:%S}", "reason": h["reason"], "price": h["price"]} for h in s.history]}
