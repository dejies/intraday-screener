"""RiskManagementService: the worker that keeps the levels of the listed stocks up to date.

Every few seconds (at once after a settings change) one cycle:
1. takes one config snapshot and the screener's rows; the direction of each stock is BUY while it is a strategy
   candidate (the strategies are long only), otherwise its vote bias: bullish = BUY, bearish = SELL, neutral = none;
2. measures a stock's candles again only when a new one completed (or a measurement setting changed);
3. recalculates its levels when the candle, the settings or the direction changed, or the price moved 0.1 ATR;
   After the last entry time a stock without an entered trade is INVALID: too late for an intraday trade;
4. publishes the rows that changed, each with a revision number, so the page fetches only those.

It reads what the screener already has (rows, stored candles, feed bars): no Dhan request and no subscription.
"""
from __future__ import annotations

import logging
import threading
import time as _time
from dataclasses import replace
from datetime import datetime, timedelta

from ...intraday_window import reach_atr, window
from ...signal_scanner.candles import CandleSource, last_complete_start
from ...signal_scanner.service import MarketData
from ...ticks import TickSizes
from ..analysis import build_structure
from ..config import RiskManagementConfig
from ..engine import LevelsCalculator
from ..models import Side, TradeLevels, TradeStatus
from .trade_book import TradeBook

log = logging.getLogger(__name__)

REPRICE_ATR = 0.1
LATE_RETRY_SECONDS = 15      # a stock whose newest candle hasn't arrived is measured again this often
HISTORY_SESSIONS = 4         # past sessions of candles: EMA 50 and the swings (CandleSource adds a margin)


def directions(engine, rows: dict, now: datetime) -> dict[str, Side]:
    """symbol -> trade direction, for the stocks the dashboard tables list."""
    out = {}
    for sym, r in rows.items():
        if r.get("passes_filters", True) and r.get("bias") in ("bullish", "bearish"):
            out[sym] = Side.BUY if r["bias"] == "bullish" else Side.SELL
    book = getattr(engine, "book", None)
    if book is not None:
        with engine.lock:
            listed = {sym for (_, sym), it in book.visible(now).items() if it.get("state") != "removed"}
        out.update({s: Side.BUY for s in listed if s in rows})
    return out


class RiskManagementService:
    def __init__(self, data: MarketData, cfg: RiskManagementConfig, calculator: LevelsCalculator, ticks: TickSizes,
                 book: TradeBook, source: CandleSource | None = None, directions_fn=directions):
        if data.store is None:
            raise RuntimeError("the stop-loss / target levels need the candle database (the app was started with --no-db)")
        self.data, self.calculator, self.ticks, self.book = data, calculator, ticks, book
        self.source = source or CandleSource(data.store, data.bars)
        self._directions = directions_fn
        self._lock = threading.Lock()                       # guards everything below that other threads touch
        self._refresh = threading.Event()
        self._cfg = cfg
        self._rows: dict[str, dict] = {}                    # symbol -> published row (with "rev")
        self._levels: dict[str, TradeLevels] = {}
        self.rev = int(_time.time() * 1000)                 # grows across restarts, so a page never misses a change
        self.stats = {"cycles": 0, "calculated": 0, "errors": 0, "last_error": None, "last_run": None, "cycle_ms": None}
        self.note = ""
        # worker thread only
        self._structures: dict[str, tuple] = {}             # symbol -> (key, structure or None, why, late?, measured at)
        self._inputs: dict[str, tuple] = {}                 # symbol -> what its levels were calculated from
        self._force = False
        self._day = None

    # ---------------------------------------------------------------- any thread
    def apply_config(self, cfg: RiskManagementConfig) -> None:
        with self._lock:
            self._cfg = cfg
        self._refresh.set()

    def request_refresh(self) -> None:
        with self._lock:
            self._force = True
        self._refresh.set()

    def enter(self, symbol: str, price: float | None = None) -> dict:
        with self._lock:
            lv = self._levels.get(symbol)
            if lv is None:
                raise ValueError(f"{symbol} has no levels right now")
            if lv.entered:
                raise ValueError(f"{symbol} is already marked as entered")
            t = self.book.enter(lv, price)
            self._put(t)
            return dict(self._rows[symbol])

    def exit(self, symbol: str) -> bool:
        with self._lock:
            done = self.book.exit(symbol)
            if done:
                self._levels.pop(symbol, None)
                self._rows.pop(symbol, None)
                self.rev += 1
        self._refresh.set()
        return done

    def snapshot(self) -> dict:
        with self._lock:
            return {"rev": self.rev, "rows": {k: dict(v) for k, v in self._rows.items()}}

    def status(self) -> dict:
        with self._lock:
            n = {s.value.lower(): 0 for s in TradeStatus}
            for lv in self._levels.values():
                n[lv.status.value.lower()] += 1
            return {**self.stats, "counts": n, "stocks": len(self._levels), "note": self.note}

    # ---------------------------------------------------------------- worker thread
    def initialize(self, stop: threading.Event) -> None:
        self.ticks.load()

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._refresh.clear()                           # before reading: a change during the cycle runs another
            self.cycle(stop)
            with self._lock:
                wait = self._cfg.refresh_seconds
            self._refresh.wait(wait)

    def close(self) -> None:
        self.source.clear()
        self._structures.clear()
        self._inputs.clear()

    def cycle(self, stop: threading.Event | None = None) -> None:
        t0 = _time.monotonic()
        with self._lock:
            cfg, force, self._force = self._cfg, self._force, False
        if force:
            self._inputs.clear()
            self._structures.clear()
        now = self.data.now()
        day = now.date()
        if day != self._day:
            self.ticks.load()
            self.source.drop_day(day)
            self._structures.clear()
            self._inputs.clear()
            self._day = day
        self.book.roll(day)
        rows = self.data.rows()
        want = self._directions(self.data.engine, rows, now)
        trades = self.book.all()
        target = last_complete_start(now, cfg.timeframe, cfg.settle_seconds)
        hold = self._hold(now, target)
        for sym in sorted(set(want) | set(trades)):
            if stop is not None and stop.is_set():
                return
            try:
                self._one(sym, want.get(sym), rows.get(sym) or {}, trades.get(sym), cfg, now, day, target, hold)
            except Exception as exc:                        # one stock's bad data never stops the others
                log.warning("Risk levels: %s failed: %s", sym, exc, exc_info=True)
                self._inputs.pop(sym, None)
                with self._lock:
                    self.stats["errors"] += 1
                    self.stats["last_error"] = f"{sym}: {type(exc).__name__}: {exc}"
                    if sym not in trades:
                        self._put(TradeLevels(sym, TradeStatus.PENDING, "the calculation failed (see the log)"))
        with self._lock:
            open_trades = self.book.all()                   # (yesterday's are gone from it)
            for sym in [s for s in self._rows if s not in want and s not in open_trades]:
                del self._rows[sym], self._levels[sym]      # no direction any more: it left the lists
                self._inputs.pop(sym, None)
                self._structures.pop(sym, None)
                self.rev += 1
            self.note = hold or self._too_late(now, cfg) or ""
            self.stats["cycles"] += 1
            self.stats["last_run"] = now.strftime("%Y-%m-%d %H:%M:%S")
            self.stats["cycle_ms"] = round((_time.monotonic() - t0) * 1000)

    def _hold(self, now: datetime, target) -> str | None:
        """Why nothing can be calculated for any stock right now, or None."""
        if target is None:
            return "waiting for today's first completed candle"
        state = getattr(self.data.engine, "data_state", lambda _n: "live")(now)
        if self.data.phase(now) == "open" and state in ("stale", "disconnected", "stopped"):
            return f"prices are {state}: levels wait for fresh data"
        return None

    def _one(self, sym, side, row, trade, cfg, now, day, target, hold) -> None:
        if trade is not None:                               # entered: frozen, whatever the market or settings do
            if cfg.trail_stop and not hold and row.get("ltp"):
                lv = self._calculate(sym, Side(trade.side), row, cfg, now, day, target)
                if lv is not None and lv.stop is not None:
                    trade = self.book.trail(sym, lv.stop) or trade
            times = window(now, cfg.last_entry, cfg.exit_time)
            if times is not None and now >= times[1]:       # shown only; the saved trade stays as it is
                trade = replace(trade, reason=f"intraday: past the square-off time {times[1]:%H:%M}, this trade should be closed")
            with self._lock:
                if sym in self.book.all():                  # (not ended by the page meanwhile)
                    self._put(trade)
            return
        price = row.get("ltp")
        if hold or not price or not price > 0:
            self._inputs.pop(sym, None)
            lv = TradeLevels(sym, TradeStatus.PENDING, hold or "no price yet", side=side.value)
        elif self._too_late(now, cfg):
            self._inputs.pop(sym, None)
            lv = TradeLevels(sym, TradeStatus.INVALID, self._too_late(now, cfg), side=side.value)
        else:
            lv = self._calculate(sym, side, row, cfg, now, day, target)
            if lv is None:
                return
        with self._lock:
            if self._cfg is cfg and sym not in self.book.all():     # settings changed meanwhile: the next cycle decides
                self._put(lv)
            else:
                self._inputs.pop(sym, None)

    @staticmethod
    def _too_late(now: datetime, cfg) -> str | None:
        times = window(now, cfg.last_entry, cfg.exit_time)
        if times is None or now <= times[0]:
            return None
        return f"too late for a new intraday trade: no entries after {times[0]:%H:%M}, square-off by {times[1]:%H:%M}"

    def _calculate(self, sym, side, row, cfg, now, day, target) -> TradeLevels | None:
        """New levels, or None when nothing they depend on changed."""
        price = float(row["ltp"])
        key = (target, cfg.structure_key())
        hit = self._structures.get(sym)
        if hit is None or hit[0] != key or (hit[3] and _time.monotonic() - hit[4] >= LATE_RETRY_SECONDS):
            s, why, late = self._measure(sym, row, cfg, now, day, target)
            if hit is not None and s is not None and hit[1] is not None and hit[0] == key and s.as_of == hit[1].as_of:
                s = hit[1]                                  # still the same candle while the newest one is on its way
            hit = self._structures[sym] = (key, s, why, late, _time.monotonic())
        s, why = hit[1], hit[2]
        if s is None:
            self._inputs.pop(sym, None)
            return TradeLevels(sym, TradeStatus.PENDING, why, side=side.value)
        last = self._inputs.get(sym)
        if (last is not None and last[:3] == (id(s), side, cfg) and abs(price - last[3]) < REPRICE_ATR * s.atr):
            return None
        times = window(now, cfg.last_entry, cfg.exit_time)
        reach = reach_atr(now, times[1], cfg.timeframe, cfg.max_target_atr) if times else cfg.max_target_atr
        lv = self.calculator.calculate(sym, side, price, self.ticks.tick(sym, price), s, replace(cfg, max_target_atr=reach))
        self._inputs[sym] = (id(s), side, cfg, price)
        with self._lock:
            self.stats["calculated"] += 1
        return lv

    def _measure(self, sym, row, cfg, now, day, target):
        """(structure or None, why not, is the newest candle still missing?)"""
        sid = self.data.ids().get(sym)
        if sid is None:
            return None, "no security ID", False
        df, _, _ = self.source.candles(sym, sid, cfg.timeframe, day, now, cfg.settle_seconds, HISTORY_SESSIONS)
        if df.empty or df.index[-1].date() != day:
            return None, "no completed candle of today yet", True
        behind = round((target - df.index[-1].to_pydatetime()) / timedelta(minutes=cfg.timeframe))
        if behind > cfg.max_stale_candles:
            return None, f"candles are stale: the last one is {df.index[-1]:%H:%M}", True
        s, why = build_structure(df, row, cfg)
        return s, why, behind > 0

    def _put(self, lv: TradeLevels) -> None:                # caller holds the lock
        if self._levels.get(lv.symbol) == lv and lv.symbol in self._rows:
            return
        self.rev += 1
        self._levels[lv.symbol] = lv
        self._rows[lv.symbol] = {**lv.as_dict(), "rev": self.rev}
