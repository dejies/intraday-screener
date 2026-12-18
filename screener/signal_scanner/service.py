"""IntradayScannerService: the scanner's work, run by the controller's worker thread.

Every SIGNAL_SCANNER_REFRESH_SECONDS (or at once after "Refresh"):

1. Once a day: the universe (index constituents -> Dhan IDs, EQ series).
2. For each timeframe, when a candle of today's session has completed: each stock under the price limit is
   evaluated on it (candles -> the screener's indicator engine -> patterns). A stock whose data doesn't cover
   that candle yet is retried with a growing pause; the patterns found are saved (candlestick_patterns).
3. Every check: each evaluated candle with a bullish or bearish pattern is qualified with the *live* price,
   VWAP and relative strength, scored, and put in Confirmed or Developing; a confirmed signal is saved once
   (intraday_signals) while the session is open. The result is published for the window with a revision number.

The service reads the screener through `MarketData` (read-only) and never stops or changes anything shared.
"""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import date, datetime
from pathlib import Path

from ..market_calendar import get_calendar
from .candles import CandleSource, last_complete_start
from .config import IntradayScannerConfig
from .engine import CandleEval, IntradayScannerEngine
from .patterns import BEARISH, BULLISH, primary
from .qualification import (CONFIRMED, DEVELOPING, SignalQualificationService, ema200_side, ema_alignment,
                            macd_status, trend_strength)
from .relative_strength import QUADRANT_RANK, RelativeStrengthEngine, quadrant, rs_values
from .repository import IntradaySignalRepository
from .scoring import SignalScoringService
from .universe import build_universe, load_indices

log = logging.getLogger(__name__)

LISTS = ("bull", "bear", "dev_bull", "dev_bear")
RETRY_FIRST, RETRY_MAX = 15.0, 120.0           # seconds: a stock whose data doesn't cover the candle yet
PATTERN_KEYS = ("patterns", "tolerances", "pattern_trend", "pattern_lookback", "macd_cross_bars")


class MarketData:
    """Read-only access to the screener's shared services (engine rows, feed bars, the database)."""

    def __init__(self, engine):
        self.engine = engine

    @property
    def store(self):
        return getattr(self.engine, "store", None)

    @property
    def sector_map(self) -> dict:
        return getattr(self.engine, "sector_map", {}) or {}

    def now(self) -> datetime:
        return self.engine.client.now()

    def ids(self) -> dict[str, str]:
        with self.engine.lock:
            return dict(self.engine.ids)

    def series(self) -> dict[str, str]:
        with self.engine.lock:
            return dict(getattr(self.engine, "series", {}) or {})

    def rows(self) -> dict[str, dict]:
        with self.engine.lock:
            rows = self.engine.rows
        return {r["symbol"]: r for r in rows}

    def benchmark(self) -> tuple[dict, float | None, dict]:
        with self.engine.lock:
            return (dict(getattr(self.engine, "nifty_ret", {}) or {}), (self.engine.bench or {}).get("ltp"),
                    dict(getattr(self.engine, "index_ltp", {}) or {}))

    def bars(self, sym: str):
        fn = getattr(self.engine, "_watch_bars", None)
        return fn(sym) if fn else None

    def phase(self, now: datetime) -> str:
        return get_calendar().phase(now)


class IntradayScannerService:
    def __init__(self, data: MarketData, cfg, scfg: IntradayScannerConfig, repo: IntradaySignalRepository,
                 history_client=None, sources_dir: Path | None = None, index_downloader=None):
        if data.store is None:
            raise RuntimeError("the signal scanner needs the candle database (the app was started with --no-db)")
        self.data, self.cfg, self.repo = data, cfg, repo
        self.sources_dir = Path(sources_dir or Path(getattr(cfg, "DATA_DIR", "data")) / "sources")
        self.index_downloader = index_downloader
        self.source = CandleSource(data.store, data.bars, history_client if scfg.fetch_history else None)
        self.rs = RelativeStrengthEngine(data.store, data.sector_map, str(cfg.BENCHMARK["security_id"]),
                                         getattr(cfg, "SECTOR_COMPOSITE_MIN_MEMBERS", 3))
        self._lock = threading.Lock()                # guards what the API reads (view, status)
        self._pending: IntradayScannerConfig | None = None
        self._refresh = threading.Event()
        self._configure(scfg)
        self.universe: list[tuple[str, str]] = []
        self.meta: dict[str, dict] = {}
        self.universe_day: date | None = None
        self.universe_info: dict = {}
        self.evals: dict[tuple, CandleEval] = {}
        self.done: dict[tuple, object] = {}          # (sym, tf) -> candle start evaluated
        self.retry: dict[tuple, tuple[float, float]] = {}   # (sym, tf) -> (next try, pause)
        self.first_seen: dict[tuple, datetime] = {}
        self.saved: dict[tuple, str] = {}
        self.targets: dict[int, object] = {}
        self.rev = 0
        self._sig = None
        self._view = {"lists": {k: [] for k in LISTS}}
        self.stats = {"cycles": 0, "evaluations": 0, "errors": 0, "last_error": None, "signals_saved": 0,
                      "patterns_saved": 0, "last_scan": None, "cycle_ms": None, "eligible": 0}

    def _configure(self, scfg: IntradayScannerConfig) -> None:
        self.scfg = scfg
        self.engine = IntradayScannerEngine(self.cfg, scfg, self.source)
        self.qual = SignalQualificationService(scfg)
        self.scoring = SignalScoringService(scfg)

    # ---------------------------------------------------------------- called from other threads
    def apply_config(self, scfg: IntradayScannerConfig) -> None:
        """Thresholds and rules: taken at the next check (the worker thread swaps them in)."""
        with self._lock:
            self._pending = scfg
        self._refresh.set()

    def request_refresh(self) -> None:
        with self._lock:
            self.retry.clear()
        self._refresh.set()

    def snapshot(self) -> dict:
        with self._lock:
            return {"rev": self.rev, **self._view}

    def status(self) -> dict:
        with self._lock:
            st = dict(self.stats)
            st["universe"] = dict(self.universe_info, size=len(self.universe), day=str(self.universe_day or ""))
            st["last_candle"] = {str(tf): (t.strftime("%H:%M") if t is not None else None) for tf, t in self.targets.items()}
            st["evaluated"] = {str(tf): sum(1 for (s, f), c in self.done.items() if f == tf and c == t)
                               for tf, t in self.targets.items() if t is not None}
            st["waiting"] = len(self.retry)
            st["history_short"] = len(self.source.history_short)
            st["history_fetch"] = self.scfg.fetch_history
            st["fetch_errors"] = self.source.fetch_errors
            st["counts"] = {k: len(v) for k, v in self._view["lists"].items()}
            return st

    # ---------------------------------------------------------------- worker thread
    def initialize(self, stop: threading.Event) -> None:
        self._load_universe(self.data.now().date())

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.cycle(stop)
            self._refresh.wait(self.scfg.refresh_seconds)
            self._refresh.clear()

    def close(self) -> None:
        """Release what the scanner holds (caches, results). Shared services are left as they are."""
        self.source.clear()
        self.rs.clear()
        with self._lock:
            self.evals.clear()
            self.done.clear()
            self.retry.clear()
            self.first_seen.clear()

    def _load_universe(self, day: date) -> None:
        lists, notes = load_indices(self.scfg.universe, self.sources_dir, self.index_downloader)
        uni, meta, counts = build_universe(lists, self.data.ids(), self.data.series(),
                                           getattr(self.cfg, "INTRADAY_SERIES", ("EQ",)))
        if not uni:
            raise RuntimeError("no stock to scan: " + ("; ".join(notes) if notes else
                                                       "none of the index constituents has a Dhan security ID yet"))
        with self._lock:
            self.universe, self.meta, self.universe_day = uni, meta, day
            self.universe_info = {"indices": list(lists), "notes": notes, **counts}
            self.saved = self.repo.saved_keys(day.isoformat())
        log.info("Signal scanner: %d stocks from %s (%s)", len(uni), ", ".join(lists) or "-", counts)

    def cycle(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        t0 = _time.monotonic()
        with self._lock:
            pending, self._pending = self._pending, None
        if pending is not None:
            rebuild = any(getattr(pending, k) != getattr(self.scfg, k) for k in PATTERN_KEYS)
            self._configure(pending)
            if rebuild:                                     # pattern rules changed: evaluate the candles again
                with self._lock:
                    self.done.clear()
                    self.retry.clear()
        self.engine.refresh_cfg()                           # the screener's indicator settings, as they are now
        now = self.data.now()
        day = now.date()
        if self.universe_day != day:
            self._new_day(day)
        rows = self.data.rows()
        self._evaluate(now, day, rows, stop)
        if stop.is_set():
            return
        self._publish(now, day, rows)
        with self._lock:
            self.stats["cycles"] += 1
            self.stats["last_scan"] = now.strftime("%Y-%m-%d %H:%M:%S")
            self.stats["cycle_ms"] = round((_time.monotonic() - t0) * 1000)

    def _new_day(self, day: date) -> None:
        self._load_universe(day)
        self.source.drop_day(day)
        self.rs.clear()
        with self._lock:
            self.evals.clear()
            self.done.clear()
            self.retry.clear()
            self.first_seen.clear()
            self.targets = {}

    def _eligible(self, rows: dict) -> list[tuple[str, str]]:
        cap = self.scfg.max_price
        out = []
        for sym, sid in self.universe:
            p = (rows.get(sym) or {}).get("ltp")
            if p and (not cap or p < cap):                  # an unknown price can't pass the price limit
                out.append((sym, sid))
        return out

    def _evaluate(self, now: datetime, day: date, rows: dict, stop: threading.Event) -> None:
        eligible = self._eligible(rows)
        with self._lock:
            self.stats["eligible"] = len(eligible)
        mono = _time.monotonic()
        for tf in self.scfg.timeframes:
            target = last_complete_start(now, tf, self.scfg.settle_seconds)
            with self._lock:
                self.targets[tf] = target
            if target is None:
                continue
            for sym, sid in eligible:
                if stop.is_set():
                    return
                k = (sym, tf)
                if self.done.get(k) == target:
                    continue
                nxt = self.retry.get(k)
                if nxt and nxt[0] > mono:
                    continue
                try:
                    ev = self.engine.evaluate(sym, sid, tf, day, now)
                except Exception as exc:                   # one stock's bad data never stops the scan
                    with self._lock:
                        self.stats["errors"] += 1
                        self.stats["last_error"] = f"{sym} {tf}m: {type(exc).__name__}: {exc}"
                        self.retry[k] = (mono + RETRY_MAX, RETRY_MAX)
                    log.warning("Signal scanner: %s %dm failed: %s", sym, tf, exc, exc_info=True)
                    continue
                with self._lock:
                    self.stats["evaluations"] += 1
                if ev is None or ev.candle.to_pydatetime() != target:
                    pause = min(RETRY_MAX, (nxt[1] * 2) if nxt else RETRY_FIRST)
                    with self._lock:
                        self.retry[k] = (mono + pause, pause)
                        self.evals.pop(k, None)            # an older candle's result is stale now
                    continue
                with self._lock:
                    self.evals[k] = ev
                    self.done[k] = target
                    self.retry.pop(k, None)
                self._save_patterns(ev)

    def _save_patterns(self, ev: CandleEval) -> None:
        items = [{"symbol": ev.symbol, "pattern_name": p.name, "direction": p.direction, "timeframe": ev.timeframe,
                  "candle_timestamp": p.detail.get("candle", ev.candle), "reference_price": p.ref_price,
                  "detail": {k: v for k, v in p.detail.items() if k != "candle"}} for p in ev.patterns]
        if items:
            n = self.repo.save_patterns(items)
            with self._lock:
                self.stats["patterns_saved"] += n

    # ---------------------------------------------------------------- qualification + the published view
    def _publish(self, now: datetime, day: date, rows: dict) -> None:
        s = self.scfg
        eligible = self._eligible(rows)
        nifty_ret, nifty_ltp, index_ltp = self.data.benchmark()
        rs = self.rs.compute(eligible, rows, day, nifty_ret, nifty_ltp, index_ltp)
        allowed = {sym for sym, _ in eligible}
        in_session = self.data.phase(now) == "open"
        lists = {k: [] for k in LISTS}
        with self._lock:
            evals = list(self.evals.items())
        for (sym, tf), ev in evals:
            if sym not in allowed or ev.candle.date() != day:
                continue
            live = rows.get(sym) or {}
            for direction in (BULLISH, BEARISH):
                if primary(ev.patterns, direction) is None:
                    continue
                q = self.qual.qualify(direction, ev, live, rs.get(sym))
                if q.status is None:
                    continue
                score = self.scoring.score(q)
                if score < s.min_score:
                    continue
                cat = self.scoring.category(score)
                ckey = ev.candle.strftime("%Y-%m-%d %H:%M:%S")
                skey = (sym, direction, tf, ckey)
                if q.status == CONFIRMED and skey in self.saved:
                    first = datetime.strptime(self.saved[skey], "%Y-%m-%d %H:%M:%S")
                else:
                    first = self.first_seen.setdefault(skey + (q.status,), now)
                row = self._row(sym, tf, direction, ev, q, score, cat, live, rs.get(sym), first)
                if q.status == CONFIRMED:
                    lists["bull" if direction == BULLISH else "bear"].append(row)
                    if in_session and skey not in self.saved:
                        if self.repo.save_signal(self._record(row, ev, day, first, rs.get(sym))):
                            with self._lock:
                                self.stats["signals_saved"] += 1
                        self.saved[skey] = first.strftime("%Y-%m-%d %H:%M:%S")
                elif q.status == DEVELOPING:
                    lists["dev_bull" if direction == BULLISH else "dev_bear"].append(row)
        for v in lists.values():
            v.sort(key=lambda r: (-r["score"], QUADRANT_RANK.get(r["quadrant"], 9), r["symbol"], r["timeframe"]))
        sig = tuple((k, tuple(tuple(sorted((a, str(b)) for a, b in r.items() if a != "conditions")) for r in v))
                    for k, v in lists.items())
        with self._lock:
            if sig != self._sig:
                self.rev += 1
                self._sig = sig
            self._view = {"lists": lists, "updated": now.strftime("%H:%M:%S"), "session_day": day.isoformat(),
                          "in_session": in_session}

    def _row(self, sym, tf, direction, ev: CandleEval, q, score, cat, live, rs, first) -> dict:
        s, ind = self.scfg, ev.ind
        ltp, vwap = live.get("ltp"), live.get("vwap")
        per = ((rs or {}).get("periods") or {})
        main = "day" if s.rs_period == "all" else s.rs_period
        rsn, rss = rs_values(rs, main, "vs_nifty")[0], rs_values(rs, main, "vs_sector")[0]
        pat = q.pattern
        others = [p.name for p in ev.patterns if p.direction == direction and p.name != (pat.name if pat else None)]
        rv = self.qual.rvol.value(ind)
        al = ema_alignment(ind, False)
        return {
            "key": f"{sym}|{tf}|{direction}", "symbol": sym, "direction": direction, "status": q.status,
            "company": (self.meta.get(sym) or {}).get("company") or live.get("company"),
            "sector": live.get("sector"), "ltp": ltp, "chg_pct": live.get("chg_pct"),
            "pattern": pat.name if pat else None, "patterns_more": others,
            "neutral": [p.name for p in ev.patterns if p.direction == "neutral"],
            "timeframe": tf, "candle": ev.label, "candle_ts": ev.candle.strftime("%Y-%m-%d %H:%M"),
            "rvol": None if rv is None else round(rv, 2), "rvol_sessions": ind.get("rvol_sessions"),
            "macd": macd_status(ind), "macd_value": ind.get("macd"), "macd_signal": ind.get("macd_signal"),
            "macd_hist": ind.get("macd_hist"),
            "rsi": ind.get("rsi"), "adx": ind.get("adx"), "plus_di": ind.get("plus_di"), "minus_di": ind.get("minus_di"),
            "trend": trend_strength(ind.get("adx"), s),
            "vwap": vwap, "vwap_diff_pct": (ltp / vwap - 1) * 100 if ltp and vwap else None,
            "ema": al, "ema200": ema200_side(ind, ltp),
            "rs_nifty": rsn, "rs_sector": rss, "rs_period": main,
            "rs": {k: {"vs_nifty": (per.get(k) or {}).get("vs_nifty"), "vs_sector": (per.get(k) or {}).get("vs_sector"),
                       "sector_vs_nifty": (per.get(k) or {}).get("sector_vs_nifty")} for k in ("60m", "day", "5d")},
            "benchmark": (rs or {}).get("benchmark"), "quadrant": quadrant(rs, s.rs_period),
            "score": score, "category": cat, "time": first.strftime("%H:%M:%S"),
            "missing": [f"{c.label}: {c.value} (needs {c.need})" for c in q.missing],
            "conditions": [c.as_dict() for c in q.conditions],
        }

    @staticmethod
    def _record(row: dict, ev: CandleEval, day: date, first: datetime, rs) -> dict:
        return {"symbol": row["symbol"], "company_name": row["company"], "direction": row["direction"],
                "pattern_name": row["pattern"], "timeframe": row["timeframe"], "ltp": row["ltp"], "rvol": row["rvol"],
                "macd": row["macd_value"], "macd_signal": row["macd_signal"], "rsi": row["rsi"], "adx": row["adx"],
                "plus_di": row["plus_di"], "minus_di": row["minus_di"], "vwap": row["vwap"],
                "ema_alignment": row["ema"], "rs_nifty": row["rs_nifty"], "rs_sector": row["rs_sector"],
                "rs_detail": {"period": row["rs_period"], "periods": row["rs"], "sector": row["sector"],
                              "benchmark": row["benchmark"], "quadrant": row["quadrant"]},
                "signal_score": row["score"], "signal_category": row["category"],
                "candle_timestamp": ev.candle.to_pydatetime(), "signal_timestamp": first, "session_day": day.isoformat()}
