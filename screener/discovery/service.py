"""DiscoveryService: the worker behind the Stock Discovery page.

Every few seconds it scores the screener's rows: the five signals for both directions, the better one kept. What needs candles (levels broken
at a close, how steady the volume is) is measured once per completed 5-min candle; news and results once a minute. It reads the app's shared
data only: no Dhan request and no subscription. NSE's delivery file is fetched on a thread of its own, once per session.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time as _time
from datetime import date, datetime, timedelta

from ..alerts import KINDS
from ..risk_management.analysis.swings import find_swings
from ..signal_scanner.candles import CandleSource, last_complete_start
from . import signals as sg
from .catalysts import TS, signal as catalyst_signal
from .config import STAGES, UNIVERSES, DiscoveryConfig
from .scoring import score, stage
from .watch_alerts import WatchAlerts

log = logging.getLogger(__name__)
SLICE_SECONDS = 0.4
RETRY_SECONDS, GIVE_UP_SECONDS = 5, 150


class DiscoveryService:
    def __init__(self, data, cfg, dcfg: DiscoveryConfig, repo, catalysts, results=None, delivery=None, watch=None, setups_fn=None, indices_fn=None, source=None):
        if data.store is None:
            raise RuntimeError("Stock Discovery needs the candle database (the app was started with --no-db)")
        self.data, self.cfg, self.repo, self.catalysts, self.results, self.delivery, self.watch = data, cfg, repo, catalysts, results, delivery, watch
        self._setups, self._indices = setups_fn, indices_fn
        self.source = source or CandleSource(data.store, data.bars)
        self._lock = threading.Lock()                       # guards what the API reads
        self._wake = threading.Event()
        self._pending: DiscoveryConfig | None = None
        self.dcfg = dcfg
        self.alerts = WatchAlerts()
        self._rows: dict[str, dict] = {}
        self.news: dict[str, list[dict]] = {}
        self.rev = int(_time.time() * 1000)
        self.note = ""
        self.stats = {"scanned": 0, "scored": 0, "errors": 0, "last_error": None, "last_run": None, "cycle_ms": None, "candles_waiting": 0}
        # worker thread only
        self._day: date | None = None
        self._target: datetime | None = None
        self._since = 0.0
        self._queue: dict[str, float] = {}
        self._flow: dict[str, dict] = {}                    # symbol -> closes, times, steady, up_share of the day
        self._levels: dict[str, dict] = {}                  # symbol -> 20-day and swing levels
        self._events: dict[tuple, dict] = {}
        self._saved_at = self._news_at = 0.0
        self._cap: dict[str, str] = {}
        self._universe: set[str] | None = None
        self._crossed: set[str] = set()

    # ---------------------------------------------------------------- any thread
    def apply_config(self, dcfg: DiscoveryConfig) -> None:
        with self._lock:
            self._pending = dcfg
        self._wake.set()

    def snapshot(self) -> dict:
        with self._lock:
            return {"rev": self.rev, "rows": dict(self._rows)}

    def status(self) -> dict:
        with self._lock:
            rows = list(self._rows.values())
            n = {k: sum(r["stage"] == k for r in rows) for k in STAGES}
            n.update(bullish=sum(r["direction"] == "bullish" and r["score"] >= 50 for r in rows), bearish=sum(r["direction"] == "bearish" and r["score"] >= 50 for r in rows),
                     strong=sum(r["score"] >= 70 for r in rows), fresh_news=sum(any(c["fresh"] and c["sign"] for c in l) for l in self.news.values()),   # noqa: E741
                     breakouts=sum(r["breakout"] in (sg.UP, sg.DOWN) for r in rows))
            return {**self.stats, "counts": n, "note": self.note, "delivery_error": self.delivery.error if self.delivery else None}

    # ---------------------------------------------------------------- worker thread
    def initialize(self, stop: threading.Event) -> None:
        self._load_caps()
        self._load_universe()
        if self.delivery is not None:
            threading.Thread(target=self._fetch_delivery, args=(stop,), daemon=True, name="delivery-data").start()

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            self.cycle(stop)
            self._wake.wait(.05 if any(t <= _time.monotonic() for t in self._queue.values()) else self.dcfg.refresh_seconds)

    def close(self) -> None:
        self._save_events(force=True)
        self.source.clear()

    def _fetch_delivery(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                for d in self.delivery.missing(self.data.now()):
                    if stop.is_set():
                        return
                    self.delivery.fetch(d, self.data.now())
                    stop.wait(2)
            except Exception as exc:
                self._error("delivery data", exc)
            stop.wait(900)

    def _load_caps(self) -> None:
        """Large / mid / small by rank of market value (100 / 150 / the rest), from Dhan's company data stored by the stock-list update."""
        try:
            caps = sorted(((float(v["market_cap"]), v["symbol"]) for v in self.data.store.company_info().values() if v.get("market_cap") and v.get("symbol")), reverse=True)
            self._cap = {s: "Large" if n < 100 else "Mid" if n < 250 else "Small" for n, (_, s) in enumerate(caps)}
        except Exception as exc:
            self._error("market values", exc)

    def _load_universe(self) -> None:
        names = UNIVERSES.get(self.dcfg.universe, ())
        self._universe = None
        if names and self._indices:
            found, notes = self._indices(names)
            self._universe = {r["symbol"] for l in found.values() for r in l} or None          # noqa: E741
            if self._universe is None:
                self.note = "; ".join(notes)

    def _error(self, what: str, exc: Exception) -> None:
        log.warning("Discovery: %s failed: %s", what, exc, exc_info=True)
        with self._lock:
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{what}: {type(exc).__name__}: {exc}"

    def cycle(self, stop: threading.Event | None = None) -> None:
        t0 = _time.monotonic()
        with self._lock:
            new, self._pending = self._pending, None
        if new is not None:
            uni = new.universe != self.dcfg.universe
            self.dcfg = self.catalysts.cfg = new
            if uni:
                self._load_universe()
        now, rows = self.data.now(), self.data.rows()
        day = max((r["session_day"] if isinstance(r["session_day"], date) else date.fromisoformat(str(r["session_day"])) for r in rows.values() if r.get("session_day")), default=now.date())
        if day != self._day:
            self._new_day(day, now)
        if t0 - self._news_at > 60 or new is not None:
            self._news_at = t0
            try:
                news = self.catalysts.collect(now, rows)
                with self._lock:
                    self.news = news
            except Exception as exc:
                self._error("news", exc)
        ids = self.data.ids()
        watched = set(self.watch.symbols()) if self.watch else set()
        use = {s: r for s, r in rows.items() if s in watched or self._eligible(s, r, watched)}
        self._candles(use, ids, now, day)
        self._score(use, watched, now, day)
        with self._lock:
            self.stats.update(scanned=len(use), last_run=now.strftime("%H:%M:%S"), cycle_ms=round((_time.monotonic() - t0) * 1000), candles_waiting=len(self._queue))
            if not (self._universe is None and UNIVERSES.get(self.dcfg.universe)):
                self.note = "" if day == now.date() else f"showing the last session ({day:%d %b})"

    def _new_day(self, day: date, now: datetime) -> None:
        self._save_events(force=True)
        self._day, self._target = day, None
        self.source.drop_day(day)
        self._flow, self._levels, self._queue, self._crossed = {}, {}, {}, set()
        self._events = {(e["symbol"], e["direction"], e["stage"]): e for e in self.repo.events(str(day))}
        self.repo.prune(now)

    def _eligible(self, sym: str, r: dict, watched: set) -> bool:
        c, p = self.dcfg, r.get("ltp")
        if c.universe == "watchlist" or not p or r.get("series") not in (None, "EQ", "SM"):
            return False
        return (self._universe is None or sym in self._universe) and p >= c.min_price and (not c.max_price or p <= c.max_price) and (r.get("avg_turnover_cr") or 0) >= c.min_turnover_cr

    # ---------------------------------------------------------------- once per completed 5-min candle
    def _candles(self, use: dict, ids: dict, now: datetime, day: date) -> None:
        settle = getattr(self.cfg, "DEEP_SETTLE_SECONDS", 5)
        at = now if day == now.date() else datetime.combine(day, datetime.min.time()).replace(hour=15, minute=31)
        target = last_complete_start(at, 5, settle)
        if target is None:
            return
        t = _time.monotonic()
        if target != self._target:
            self._target, self._since = target, t
            self._queue = dict.fromkeys(sorted(use, key=lambda s: -(use[s].get("rvol") or 0)), 0.0)
            self._history_due = True
        end = t + SLICE_SECONDS
        for sym in [s for s, x in self._queue.items() if x <= t]:
            if _time.monotonic() > end:
                break
            done = True
            try:
                if sym in ids and sym in use:
                    df, _ = self.source.today(sym, ids[sym], 5, day, now, settle)
                    done = len(df) > 0 and df.index[-1].to_pydatetime() >= target
                    if len(df):
                        self._flow[sym] = day_flow(df, use[sym])
                    if sym not in self._levels:
                        self._levels[sym] = self._daily_levels(ids[sym], day)
            except Exception as exc:
                self._error(sym, exc)
            if done or t - self._since > GIVE_UP_SECONDS:
                del self._queue[sym]
            else:
                self._queue[sym] = t + RETRY_SECONDS

    def _daily_levels(self, sid: str, day: date) -> dict:
        d0 = datetime.combine(day, datetime.min.time())
        df = self.data.store.load_candles("NSE_EQ", str(sid), "D", d0 - timedelta(days=130), d0 - timedelta(seconds=1))
        if df is None or len(df) < 21:
            return {}
        h, lo, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
        from ..indicators import atr
        sw = find_swings(h, lo, atr(df["high"], df["low"], df["close"], 14).to_numpy(float))
        last = {k: next((s.price for s in reversed(sw) if s.kind == k), None) for k in ("high", "low")}
        out = {"high20": float(h[-20:].max()), "low20": float(lo[-20:].min())}
        if last["high"] and last["high"] > c[-1]:
            out["swing_high"] = float(last["high"])
        if last["low"] and last["low"] < c[-1]:
            out["swing_low"] = float(last["low"])
        return out

    _history_due = False

    # ---------------------------------------------------------------- scoring and publishing
    def _score(self, use: dict, watched: set, now: datetime, day: date) -> None:
        c, nifty = self.dcfg, self.data.benchmark()[0]
        setups = self._by_symbol()
        deliv = self.delivery.stats(day) if self.delivery is not None else {}
        live = self.data.phase(now) == "open" and getattr(self.data.engine, "data_state", lambda _n: "live")(now) == "live" and day == now.date()
        out, hist = {}, []
        for sym, r in use.items():
            try:
                v = evaluate(r, nifty, self._flow.get(sym), self._levels.get(sym), self.news.get(sym), deliv.get(sym), setups.get(sym), c)
            except Exception as exc:
                self._error(sym, exc)
                continue
            if v is None and sym not in watched:
                continue
            v = v or {"score": 0, "label": "No score", "direction": "neutral", "points": {}, "stage": None, "stage_why": [], "breakout": "", "levels": [], "rs_nifty": None, "rs_sector": None, "setup": None}
            v.update(self._facts(sym, r, sym in watched))
            out[sym] = v
            if live:
                self._event(sym, v, r, now)
                self._alert(sym, v, r, now, sym in watched)
            if self._history_due and day == now.date() and (sym in watched or v["score"] >= c.history_score):
                hist.append((sym, self._target.strftime(TS), v["direction"], v["score"], v["stage"], r.get("ltp"), r.get("rvol"), v["rs_nifty"], v["rs_sector"], r.get("adx"), v["breakout"], None))
        if self._history_due and not self._queue:           # every stock has this candle's levels
            self._history_due = False
            if hist:
                self.repo.save_history(hist)
        self._save_events()
        order = sorted(out, key=lambda s: -out[s]["score"])
        keep = set(order[:c.top]) | {s for s in out if out[s]["stage"] or s in watched}
        with self._lock:
            self.stats["scored"] = len(out)
            new = {}
            for s in keep:
                old = self._rows.get(s)
                if old is None or {**old, "rev": 0} != {**out[s], "rev": 0}:
                    self.rev += 1
                    out[s]["rev"] = self.rev
                else:
                    out[s]["rev"] = old["rev"]
                new[s] = out[s]
            if set(self._rows) - set(new):
                self.rev += 1
            self._rows = new

    def _by_symbol(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for r in (self._setups() if self._setups else {}).values():
            if r["group"] in ("active", "pending"):
                out.setdefault(r["symbol"], []).append({k: r[k] for k in ("strategy_name", "direction", "group", "status", "trigger", "entry", "stop", "t1", "t2", "t3", "rr", "confidence", "expires")})
        for l in out.values():                              # noqa: E741
            l.sort(key=lambda x: (x["group"] != "active", -(x["confidence"] or 0)))
        return out

    def _facts(self, sym: str, r: dict, watched: bool) -> dict:
        n = [c for c in self.news.get(sym, []) if c["sign"]] or self.news.get(sym, [])
        top = max(n, key=lambda c: c["score"]) if n else None
        two = lambda k: None if r.get(k) is None else round(r[k], 2)                          # noqa: E731
        return {"symbol": sym, "company": r.get("company"), "sector": r.get("sector"), "cap": self._cap.get(sym), "ltp": two("ltp"), "chg_pct": two("chg_pct"), "rvol": two("rvol"), "candle_rvol": two("candle_rvol"),
                "band": sg.rvol_band(r.get("rvol")), "adx": two("adx"), "plus_di": two("plus_di"), "minus_di": two("minus_di"), "rsi": two("rsi"), "watched": watched,
                "catalyst": top and {**{k: top[k] for k in ("category", "direction", "score", "fresh", "source", "link")}, "published": top["published"].strftime("%Y-%m-%d %H:%M")}}

    # ---------------------------------------------------------------- what the finds did, alerts
    def _event(self, sym: str, v: dict, r: dict, now: datetime) -> None:
        p = r.get("ltp")
        if not p:
            return
        for (s, d, _), e in ((k, e) for k, e in self._events.items() if k[0] == sym):
            m = (p / e["price"] - 1) * 100 * (1 if d == "bullish" else -1)
            e["last_price"], e["best_pct"], e["worst_pct"] = p, round(max(e["best_pct"] or 0, m), 3), round(min(e["worst_pct"] or 0, m), 3)
        k = (sym, v["direction"], v["stage"])
        if v["stage"] and k not in self._events:
            self._events[k] = {"day": str(self._day), "symbol": sym, "direction": v["direction"], "stage": v["stage"], "at": now.strftime(TS), "price": p, "score": v["score"], "reasons": v["stage_why"],
                               "parts": {n: x[0] for n, x in v["points"].items()}, "last_price": p, "best_pct": 0.0, "worst_pct": 0.0}
            self._saved_at = 0.0

    def _save_events(self, force: bool = False) -> None:
        if self._events and (force or _time.monotonic() - self._saved_at > 60):
            self._saved_at = _time.monotonic()
            try:
                self.repo.save_events(list(self._events.values()))
            except Exception as exc:
                self._error("saving", exc)

    def _alert(self, sym: str, v: dict, r: dict, now: datetime, watched: bool) -> None:
        found = []
        if watched and self.watch is not None:
            found = [("watchlist", k, d, f"★ {sym}: {t}") for k, d, t in self.alerts.check(sym, self.watch.alerts_of(sym), r, v, self.news.get(sym, []), self.results.latest(sym) if self.results else None)]
        if self.dcfg.alert_score and v["score"] >= self.dcfg.alert_score and v["stage"] and sym not in self._crossed:
            self._crossed.add(sym)
            found.append(("discovery", v["direction"], "up" if v["direction"] == "bullish" else "down", f"Discovery score {v['score']} ({v['direction']}, {STAGES[v['stage']].lower()}): " + "; ".join(v["stage_why"])))
        centre = getattr(self.data.engine, "alerts", None)
        for kind, key, d, text in found:
            rule = (getattr(self.cfg, "ALERT_RULES", {}) or {}).get(kind, {})
            if centre is None or not rule.get("enabled", True):
                continue
            tag = hashlib.sha1(text.encode()).hexdigest()[:10] if key in ("catalyst", "results") else now.strftime("%H%M")
            centre.emit({"kind": kind, "severity": rule.get("severity", "MEDIUM"), "category": KINDS[kind][1], "label": KINDS[kind][0], "symbol": sym, "sector": r.get("sector"), "series": r.get("series"), "price": r.get("ltp"),
                         "direction": d, "level_name": KINDS[kind][0], "rvol": r.get("rvol"), "adx": r.get("adx"), "text": text, "alert_key": f"{now.date()}|{kind}|{sym}|{key}|{tag}"}, now)


def day_flow(df, row: dict) -> dict:
    """The day's completed 5-min candles in short: closes, how many were busier than usual, and the share of volume in rising ones."""
    o, c, v = (df[k].to_numpy(float) for k in ("open", "close", "volume"))
    rv = (row.get("session_bars") or {}).get("slot_rvol")
    known = [float(x) for x in rv if x == x] if rv is not None else []
    total = v.sum()
    return {"closes": [float(x) for x in c], "times": [t.strftime("%H:%M") for t in df.index], "steady": sum(x > 1 for x in known) / len(known) if len(known) >= 3 else None,
            "up_share": float((v[c > o].sum() + .5 * v[c == o].sum()) / total) if total > 0 and len(v) >= 3 else None}


def evaluate(r, nifty, flow, extra, news, deliv, setups, c) -> dict | None:
    """One stock's row -> its discovery view, or None when too little is measured. Pure: the live worker and the replay (backtest_discovery.py) share it."""
    best = None
    lv = sg.levels(r, extra)
    states = sg.breakout_states(lv, flow["closes"], flow["times"], r.get("ltp"), c.near_pct) if flow else []
    vol = sg.volume(r)
    for g in (1, -1):
        parts = {"catalyst": catalyst_signal(news, g), "volume": vol, "breakout": sg.breakout(states, g, c.near_pct, bool(flow)), "relative_strength": sg.relative_strength(r, nifty, g),
                 "participation": sg.participation(r, flow, deliv, g)}
        s = score(parts, c)
        setup = next((x for x in setups or [] if (x["direction"] == "LONG") == (g > 0)), None)
        if s is None and not setup:
            continue
        rs = parts["relative_strength"]
        st, why = stage(r, parts, setup, g, c, sg.improving(rs, g))
        v = {**(s or {"score": 0, "label": "Not enough data", "points": {}, "of": 0}), "direction": "bullish" if g > 0 else "bearish", "stage": st, "stage_why": why, "breakout": parts["breakout"]["state"],
             "rs_nifty": (rs.get("nifty") or {}).get("day"), "rs_sector": (rs.get("sector") or {}).get("day"), "setup": setup}
        rank = (st in ("trade", "ready"), v["score"])
        if best is None or rank > best[0]:
            best = (rank, v)
    if best is None:
        return None
    v = best[1]
    v["levels"] = [{k: x[k] for k in ("name", "price", "state", "at", "gap_pct")} for x in states]
    return v
