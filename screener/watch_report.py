"""Breakout watch report: do the coiling / pressing signals beat chance?

A signal "worked" when price cleared its level within WATCH_OUTCOME_MINUTES. But a stock sitting just under a
level crosses it fairly often anyway (in the simulated demo, a random walk, about 37% of coiling and 52% of
pressing signals "broke out"). So a hit rate only means something next to the rate for similar stocks that had
no signal. This report measures both groups the same way, from the 5-min candles the app stores (the live
feed's 1-min candles aren't kept):

  * A decision point is a completed 5-min candle of a filter-passing EQ stock, closing between 09:30 and
    WATCH_UNTIL, with the next WATCH_OUTCOME_MINUTES of candles there to measure it. It counts when the close
    is under a resistance zone at most WATCH_MAX_DIST_PCT away: the opening-range high, the previous day's
    high, the 52-week high or the day's high so far (the rule of watch.nearest_zone).
  * Signal samples: the first candle close at or after each signal, when the stock is still under a level then.
    Signals that had already cleared their level by that close, or fell away from it, are counted but left out.
    No-signal samples: every other decision point, except in the minutes after one of the stock's signals.
  * Both are measured over the next WATCH_OUTCOME_MINUTES (two 5-min candles by default): did a high clear the
    level by BREAKOUT_BUFFER_PCT (a break), was the last close still above the level (held), and the best,
    worst and end move from the close.
  * Matching: how easily a stock reaches a level depends on how far away it is, how much it moves and the time
    of day. Each signal is compared with the no-signal samples in its cell (distance band x volatility tercile x
    time of day); the expected rate is the average of the signals' cells.
  * Edge = actual - expected, with a 95% range from the binomial spread. A range that includes 0 means the
    signals can't be told apart from chance yet.

Only stored data is read: no Dhan requests. The live feed's own measure (watch_signals.outcome) is reported too.
"""
from __future__ import annotations

import html
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import indicators as ind
from .engine import price_band_reason
from .watch import KINDS, LEVELS, SESSION_OPEN, ZONE_PCT, summarise

DIST_EDGES = (0.3, 0.75)          # % below the level: up to 0.3 / 0.3-0.75 / beyond (to WATCH_MAX_DIST_PCT)
DIST_LABELS = ("within 0.3%", "0.3–0.75%", "0.75% or more")
TIME_BUCKETS = ((time(9, 30), "09:30–10:30"), (time(10, 30), "10:30–12:00"), (time(12, 0), "12:00–13:30"),
                (time(13, 30), "13:30–close"))
VOL_LABELS = ("quiet", "normal", "lively")
FIRST_CLOSE = time(9, 30)         # the opening range (15 min) is known from this close on
LIQUID_BARS = 4                   # the liquidity check averages the traded value of this many candles
MIN_CELL = 30                     # fewer no-signal samples in a cell: compare with a wider one instead
MIN_SIGNALS = 30                  # fewer compared signals: too few to call
Z95 = 1.96
POINT_FIELDS = ("close_t", "dist", "level", "level_i", "vol", "broke", "held", "best", "worst", "end")


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _until(cfg) -> time:
    try:
        h, m = str(getattr(cfg, "WATCH_UNTIL", "15:10")).split(":")
        return time(int(h), int(m))
    except ValueError:
        return time(15, 10)


# --------------------------------------------------------------------------- daily levels and filters
def daily_table(daily: pd.DataFrame, cfg) -> pd.DataFrame:
    """For each daily candle: what a session *after* it gets from engine.compute_daily_stats (the previous day's
    high and close, the 52-week high, ATR % and the average turnover in Rs crore), for every day at once."""
    cols = ["pdh", "pdc", "w52_high", "atr_pct", "turnover_cr", "n"]
    if daily is None or daily.empty:
        return pd.DataFrame(columns=cols)
    d = daily.sort_index()
    atr = ind.atr(d["high"], d["low"], d["close"], cfg.DAILY_ATR_PERIOD)
    return pd.DataFrame({
        "pdh": d["high"], "pdc": d["close"],
        "w52_high": d["high"].rolling("366D").max(),             # the last 365 days, the day itself included
        "atr_pct": atr / d["close"] * 100,
        "turnover_cr": (d["close"] * d["volume"]).rolling(cfg.AVG_TURNOVER_DAYS, min_periods=1).mean() / 1e7,
        "n": np.arange(1, len(d) + 1),
    }, index=d.index)[cols]


def levels_before(table: pd.DataFrame, day: date) -> dict | None:
    """The row for the last daily candle before `day` (None with fewer than 2, as compute_daily_stats)."""
    i = int(table.index.searchsorted(pd.Timestamp(day)))
    if i < 2:
        return None
    r = table.iloc[i - 1]
    return {k: _f(r[k]) for k in table.columns}


def passes_filters(lv: dict | None, series: str | None, cfg) -> bool:
    """engine's hard filters (series, daily history, turnover, price band, ATR) from the daily levels."""
    if not lv:
        return False
    if series and series not in cfg.INTRADAY_SERIES:
        return False
    if lv.get("turnover_cr") is None or lv.get("atr_pct") is None:
        return False
    min_turnover = getattr(cfg, "MIN_AVG_TURNOVER_CR", 0) or 0
    if min_turnover > 0 and lv["turnover_cr"] < min_turnover:
        return False
    if price_band_reason({"pdc": lv.get("pdc")}, cfg):
        return False
    return lv["atr_pct"] >= cfg.MIN_ATR_PCT


# --------------------------------------------------------------------------- one stock, one day
def day_points(c5: pd.DataFrame, lv: dict, cfg, interval: int = 5) -> dict[str, np.ndarray] | None:
    """Every decision point of one stock's day (its 5-min candles, oldest first): the candle closes from 09:30
    to WATCH_UNTIL with the next WATCH_OUTCOME_MINUTES of candles there, the nearest resistance zone under
    WATCH_MAX_DIST_PCT (`has` = one was found) and what happened next. Arrays, one value per point."""
    if c5 is None or len(c5) < 2:
        return None
    ts = c5.index.values.astype("datetime64[m]")
    h, lo, c = (c5[k].to_numpy(float) for k in ("high", "low", "close"))
    v = np.nan_to_num(c5["volume"].to_numpy(float))
    day = c5.index[0].date()
    step = np.timedelta64(interval, "m")
    w = max(1, math.ceil(int(cfg.WATCH_OUTCOME_MINUTES) / interval))
    n = len(ts)
    if n <= w:
        return None
    open64 = np.datetime64(datetime.combine(day, SESSION_OPEN), "m")
    or_end = open64 + np.timedelta64(int(cfg.OPENING_RANGE_MIN), "m")
    in_or = ts < or_end
    or_high = float(h[in_or].max()) if ts[0] == open64 and in_or.any() else np.nan

    k = np.arange(n - w)
    close_t = ts[k] + step
    first = np.datetime64(datetime.combine(day, FIRST_CLOSE), "m")
    last = np.datetime64(datetime.combine(day, _until(cfg)), "m")
    ok = (close_t >= first) & (close_t <= last) & (ts[k + w] == ts[k] + w * step)   # no gap in the window
    k, close_t = k[ok], close_t[ok]
    if not len(k):
        return None

    price = c[k]
    levels = np.column_stack([np.full(len(k), or_high), np.full(len(k), lv.get("pdh") or np.nan),
                              np.full(len(k), lv.get("w52_high") or np.nan), np.maximum.accumulate(h)[k]])
    buf = float(cfg.BREAKOUT_BUFFER_PCT)
    with np.errstate(invalid="ignore", divide="ignore"):
        dist_all = (levels / price[:, None] - 1) * 100
        valid = np.isfinite(levels) & (levels > 0) & (price[:, None] < levels * (1 + buf / 100)) \
            & (dist_all <= float(cfg.WATCH_MAX_DIST_PCT))
    lm = np.where(valid, levels, np.inf)
    level_i = lm.argmin(axis=1)                         # the lowest level; ties keep the LEVELS order
    level = lm[np.arange(len(k)), level_i]
    has = np.isfinite(level)
    level = np.where(has, level, np.nan)
    with np.errstate(invalid="ignore"):
        n_levels = (np.isfinite(lm) & (lm <= level[:, None] * (1 + ZONE_PCT / 100))).sum(axis=1)   # stacked in the zone

    rng = (h - lo) / np.where(c > 0, c, np.nan) * 100
    vol = np.nancumsum(rng)[k] / (k + 1)                # the average candle range so far today, %
    value = np.cumsum(v * c)
    lo_i = np.maximum(k - LIQUID_BARS, -1)
    traded = (value[k] - np.where(lo_i >= 0, value[np.maximum(lo_i, 0)], 0.0)) / np.minimum(k + 1, LIQUID_BARS)
    liquid = traded >= interval * float(getattr(cfg, "WATCH_MIN_AVG_BAR_VALUE", 0) or 0)

    fut_h = np.max([h[k + j] for j in range(1, w + 1)], axis=0)
    fut_l = np.min([lo[k + j] for j in range(1, w + 1)], axis=0)
    end_c = c[k + w]
    with np.errstate(invalid="ignore"):
        broke = fut_h > level * (1 + buf / 100)
        return {"close_t": close_t, "k": k, "n_levels": n_levels, "price": price, "has": has, "liquid": liquid,
                "dist": (level / price - 1) * 100,
                "level": level, "level_i": level_i, "vol": vol, "broke": broke & has, "held": broke & has & (end_c > level),
                "best": (fut_h / price - 1) * 100, "worst": (fut_l / price - 1) * 100, "end": (end_c / price - 1) * 100}


def signal_close(ts: datetime, interval: int = 5) -> np.datetime64:
    """The first candle close at or after a signal's time: 10:07:30 -> 10:10, 10:10:00 -> 10:10, 10:10:05 -> 10:15
    (a signal a few seconds after a close came after that candle)."""
    floor = ts.replace(minute=ts.minute - ts.minute % interval, second=0, microsecond=0)
    return np.datetime64(floor if floor == ts else floor + timedelta(minutes=interval), "m")


# --------------------------------------------------------------------------- matching and statistics
def cells(dist: np.ndarray, vol: np.ndarray, close_t: np.ndarray, vol_cuts) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    band = np.searchsorted(np.asarray(DIST_EDGES), dist, side="left")
    vbin = np.searchsorted(np.asarray(vol_cuts), vol, side="right")
    mins = (close_t - close_t.astype("datetime64[D]")).astype(int)            # minutes since midnight
    starts = np.array([t.hour * 60 + t.minute for t, _ in TIME_BUCKETS])
    tbin = np.clip(np.searchsorted(starts, mins, side="right") - 1, 0, len(TIME_BUCKETS) - 1)
    return band, vbin, tbin


class Baseline:
    """The no-signal samples summed per cell, with the wider fallbacks for thin cells."""
    MEASURES = ("broke", "held", "best", "worst", "end")

    def __init__(self, pts: dict[str, np.ndarray], vol_cuts):
        self.vol_cuts = vol_cuts
        shape = (len(DIST_EDGES) + 1, len(VOL_LABELS), len(TIME_BUCKETS))
        self.n = np.zeros(shape)
        self.sums = {m: np.zeros(shape) for m in self.MEASURES}
        if len(pts["dist"]):
            b, v, t = cells(pts["dist"], pts["vol"], pts["close_t"], vol_cuts)
            np.add.at(self.n, (b, v, t), 1)
            for m in self.MEASURES:
                np.add.at(self.sums[m], (b, v, t), np.nan_to_num(pts[m].astype(float)))
        self.fallbacks = 0

    def expect(self, b: int, v: int, t: int) -> dict[str, float] | None:
        """Mean of each measure in the signal's cell; a thin cell widens to (distance, time), then distance."""
        for sel in ((b, v, t), (b, slice(None), t), (b, slice(None), slice(None)), (slice(None),) * 3):
            n = float(self.n[sel].sum())
            if n >= MIN_CELL:
                if sel != (b, v, t):
                    self.fallbacks += 1
                return {m: float(self.sums[m][sel].sum()) / n for m in self.MEASURES}
        return None


def verdict(n: int, lo: float, hi: float) -> tuple[str, str]:
    if n < MIN_SIGNALS:
        return "few", f"Too few signals to judge yet ({n}; about {MIN_SIGNALS} or more are needed)"
    if lo > 0:
        return "better", "Better than chance so far"
    if hi < 0:
        return "worse", "Worse than chance so far"
    return "unclear", "Can't tell from chance yet"


def cell_of(s: dict, vol_cuts) -> tuple[int, int, int]:
    b, v, t = cells(np.array([s["dist"]]), np.array([s["vol"]]), np.array([s["close_t"]], dtype="datetime64[m]"), vol_cuts)
    return int(b[0]), int(v[0]), int(t[0])


def compare(sig: list[dict], base: Baseline) -> dict:
    """Actual vs expected for one kind's matched signal samples."""
    out = {"n": len(sig)}
    if not sig:
        return out
    exp = [base.expect(*cell_of(s, base.vol_cuts)) for s in sig]
    for s, e in zip(sig, exp):
        s["expected"] = e["broke"] * 100 if e is not None else None      # for the per-signal list
    pairs = [(s, e) for s, e in zip(sig, exp) if e is not None]
    out["n"] = n = len(pairs)
    if not n:
        return out
    p = np.array([e["broke"] for _, e in pairs])
    k = sum(bool(s["broke"]) for s, _ in pairs)
    spread = math.sqrt(float((p * (1 - p)).sum())) / n * 100
    actual, expected = k / n * 100, float(p.mean()) * 100
    edge = actual - expected
    out.update(broke=k, actual=actual, expected=expected, edge=edge, lo=edge - Z95 * spread, hi=edge + Z95 * spread)
    out["verdict"], out["verdict_text"] = verdict(n, out["lo"], out["hi"])
    for m in ("held", "best", "worst", "end"):
        out[f"{m}_actual"] = float(np.mean([float(s[m]) for s, _ in pairs])) * (100 if m == "held" else 1)
        out[f"{m}_expected"] = float(np.mean([e[m] for _, e in pairs])) * (100 if m == "held" else 1)
    bands = []
    for b, label in enumerate(DIST_LABELS):
        sel = [(s, e) for s, e in pairs if int(np.searchsorted(np.asarray(DIST_EDGES), s["dist"], side="left")) == b]
        bands.append({"label": label, "n": len(sel),
                      "actual": sum(bool(s["broke"]) for s, _ in sel) / len(sel) * 100 if sel else None,
                      "expected": float(np.mean([e["broke"] for _, e in sel])) * 100 if sel else None})
    out["bands"] = bands
    return out


# --------------------------------------------------------------------------- the report
def _series_with_5min(store, start: date, end: date) -> list[tuple[str, str]]:
    with store._lock:
        rows = store.conn.execute(
            "SELECT segment, security_id FROM coverage WHERE interval = '5' AND segment = 'NSE_EQ' "
            "AND fetched_to >= ? AND fetched_from <= ?",
            (f"{start} 00:00:00", f"{end} 23:59:59")).fetchall()
    return [(r[0], str(r[1])) for r in rows]


def build(store, cfg, start: date | None = None, end: date | None = None, series_by_symbol: dict | None = None,
          progress=None) -> dict:
    """Everything the report shows, from the database. `start`/`end` limit the session days (default: the days
    with Breakout watch signals, or the last two weeks of 5-min candles when there are none)."""
    interval = int(getattr(cfg, "CANDLE_INTERVAL_MIN", 5))
    window = int(cfg.WATCH_OUTCOME_MINUTES)
    signals = store.watch_signals(since=str(start) if start else None, limit=1_000_000)
    if end:
        signals = [s for s in signals if s["session_day"] <= str(end)]
    sig_days = sorted({s["session_day"] for s in signals})
    if sig_days:
        start = start or date.fromisoformat(sig_days[0])
        end = end or date.fromisoformat(sig_days[-1])
    else:
        with store._lock:
            row = store.conn.execute("SELECT MAX(fetched_to) FROM coverage WHERE interval = '5' AND segment = 'NSE_EQ'").fetchone()
        newest = date.fromisoformat(row[0][:10]) if row and row[0] else date.today()
        end = end or newest
        start = start or end - timedelta(days=13)
    days_allowed = set(sig_days) if sig_days else None          # the baseline uses the days the watch was running

    sym_of = {sid: sym for sym, sid in store.instruments("NSE_EQ").items()}
    sid_of = {sym: sid for sid, sym in sym_of.items()}
    by_stock_day: dict[tuple[str, str], list[dict]] = {}
    for s in signals:
        by_stock_day.setdefault((s["symbol"], s["session_day"]), []).append(s)
    series_by_symbol = series_by_symbol or {}

    series = _series_with_5min(store, start, end)
    wanted = {sid_of[s["symbol"]] for s in signals if s["symbol"] in sid_of}
    have = {sid for _, sid in series}
    series += [("NSE_EQ", sid) for sid in sorted(wanted - have)]

    base_parts: list[dict[str, np.ndarray]] = []
    sig_samples: dict[str, list[dict]] = {k: [] for k in KINDS}
    excluded = {k: {"through": 0, "away": 0, "no_candles": 0} for k in KINDS}
    status: dict[int, str] = {}                  # signal id -> compared / through / away (not there: no_candles)
    stocks, days_seen = set(), set()
    t_start = datetime.now()
    for i, (seg, sid) in enumerate(series):
        if progress and i and i % 250 == 0:
            progress(i, len(series))
        sym = sym_of.get(sid, f"{seg}:{sid}")
        c5 = store.load_candles(seg, sid, str(interval), datetime.combine(start, time(0)), datetime.combine(end, time(23, 59)))
        if c5.empty:
            continue
        daily = store.load_candles(seg, sid, "D", datetime.combine(start - timedelta(days=420), time(0)),
                                   datetime.combine(end, time(0)))
        table = daily_table(daily, cfg)
        for day_ts, c_day in c5.groupby(c5.index.normalize()):
            day = day_ts.date()
            dkey = str(day)
            if days_allowed is not None and dkey not in days_allowed:
                continue
            lv = levels_before(table, day)
            pts = day_points(c_day, lv or {}, cfg, interval)
            todays = by_stock_day.get((sym, dkey), [])
            if pts is None:
                continue
            exclude = np.zeros(len(pts["close_t"]), bool)
            for s in todays:
                t0 = datetime.strptime(s["ts"], "%Y-%m-%d %H:%M:%S")
                t0_64 = np.datetime64(t0, "m")
                exclude |= (pts["close_t"] >= t0_64) & (pts["close_t"] <= t0_64 + np.timedelta64(window + interval, "m"))
                if s.get("kind") not in KINDS:
                    continue
                at = np.flatnonzero(pts["close_t"] == signal_close(t0, interval))
                if not len(at):
                    continue                                  # counted as no_candles below
                j = int(at[0])
                if pts["price"][j] > float(s["level"]) * (1 + float(cfg.BREAKOUT_BUFFER_PCT) / 100):
                    status[int(s["id"])] = "through"
                elif not pts["has"][j]:
                    status[int(s["id"])] = "away"
                else:
                    status[int(s["id"])] = "compared"
                    sig_samples[s["kind"]].append({"id": s["id"], "symbol": sym, **{f: pts[f][j] for f in POINT_FIELDS}})
            if passes_filters(lv, series_by_symbol.get(sym), cfg):
                keep = pts["has"] & pts["liquid"] & ~exclude
                if keep.any():
                    base_parts.append({f: pts[f][keep] for f in POINT_FIELDS})
                    stocks.add(sym)
                    days_seen.add(dkey)
    for s in signals:
        if s.get("kind") in KINDS:
            st = status.get(int(s["id"]), "no_candles")
            if st != "compared":
                excluded[s["kind"]][st] += 1

    pts = {f: (np.concatenate([p[f] for p in base_parts]) if base_parts else np.array([])) for f in POINT_FIELDS}
    if not base_parts:
        pts["close_t"] = np.array([], dtype="datetime64[m]")
    vol_cuts = tuple(float(x) for x in np.quantile(pts["vol"], [1 / 3, 2 / 3])) if len(pts["vol"]) else (0.0, 0.0)
    base = Baseline(pts, vol_cuts)

    result = {
        "period": (str(start), str(end)), "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "seconds": round((datetime.now() - t_start).total_seconds(), 1),
        "sessions": sorted(days_seen), "stocks": len(stocks), "samples": int(len(pts["dist"])),
        "vol_cuts": vol_cuts, "window": window, "interval": interval,
        "settings": {"buffer": float(cfg.BREAKOUT_BUFFER_PCT), "max_dist": float(cfg.WATCH_MAX_DIST_PCT),
                     "press_dist": float(cfg.WATCH_PRESS_DIST_PCT), "until": _until(cfg).strftime("%H:%M"),
                     "min_atr": float(cfg.MIN_ATR_PCT), "min_turnover": float(getattr(cfg, "MIN_AVG_TURNOVER_CR", 0) or 0),
                     "min_price": float(getattr(cfg, "MIN_PRICE", 0) or 0), "max_price": float(getattr(cfg, "MAX_PRICE", 0) or 0)},
        "signals": len(signals), "live": summarise(signals, cfg), "kinds": {}, "baseline": baseline_table(base),
    }
    for kind in KINDS:
        r = compare(sig_samples[kind], base)
        r["excluded"] = excluded[kind]
        r["total"] = sum(1 for s in signals if s.get("kind") == kind)
        result["kinds"][kind] = r
    result["fallbacks"] = base.fallbacks
    samples_by_id = {int(x["id"]): x for kind in KINDS for x in sig_samples[kind]}
    result["signal_rows"] = signal_rows(signals, status, samples_by_id)
    result["by_stock"] = by_stock(result["signal_rows"])
    return result


# --------------------------------------------------------------------------- per signal and per stock
STATUS_TEXT = {"through": "Through at the next close", "away": "Moved away", "no_candles": "Not measured",
               "no_base": "No comparison"}
SIGNAL_ROWS_MAX = 3000            # the list on the page: the newest this many


def signal_rows(signals: list[dict], status: dict[int, str], samples_by_id: dict[int, dict]) -> list[dict]:
    """One row per saved signal, newest first: the stock, its level and what the 5-min comparison and the live
    feed saw after it."""
    rows = []
    for s in signals:
        if s.get("kind") not in KINDS:
            continue
        sid = int(s["id"])
        sm = samples_by_id.get(sid)
        st = status.get(sid, "no_candles")
        if st == "compared" and (sm is None or sm.get("expected") is None):
            st = "no_base"                                    # no no-signal samples to compare it with
        ok = st == "compared"
        rows.append({
            "id": sid, "day": str(s["session_day"]), "time": str(s.get("ts") or "")[11:19], "symbol": str(s["symbol"]),
            "kind": s["kind"], "level_name": s.get("level_name"), "level": _f(s.get("level")), "price": _f(s.get("price")),
            "dist": _f(s.get("dist_pct")), "status": st,
            "broke": bool(sm["broke"]) if ok else None, "held": bool(sm["held"]) if ok else None,
            "expected": sm["expected"] if ok else None, "best": _f(sm["best"]) if ok else None,
            "end": _f(sm["end"]) if ok else None,
            "close_dist": _f(sm["dist"]) if ok else None, "close_level": _f(sm["level"]) if ok else None,
            "close_level_name": LEVELS[int(sm["level_i"])][0] if ok else None,
            "live": s.get("outcome"), "live_minutes": _f(s.get("minutes_to_break")),
            "live_gain": _f(s.get("max_gain_pct")), "live_drop": _f(s.get("max_drop_pct")),
        })
    rows.sort(key=lambda r: (r["day"], r["time"], r["id"]), reverse=True)
    return rows


def by_stock(rows: list[dict]) -> list[dict]:
    """Per stock: its signals, how many of the compared ones broke out against the rate expected for them, and
    the live record. Most signals first."""
    acc: dict[str, dict] = {}
    for r in rows:
        d = acc.setdefault(r["symbol"], {"symbol": r["symbol"], "signals": 0, **{k: 0 for k in KINDS}, "compared": 0,
                                         "broke": 0, "exp_sum": 0.0, "live_measured": 0, "live_broke": 0, "last": ""})
        d["signals"] += 1
        d[r["kind"]] += 1
        d["last"] = max(d["last"], f'{r["day"]} {r["time"]}')
        if r["status"] == "compared":
            d["compared"] += 1
            d["broke"] += int(r["broke"])
            d["exp_sum"] += r["expected"]
        if r["live"] in ("broke", "no_break"):
            d["live_measured"] += 1
            d["live_broke"] += int(r["live"] == "broke")
    out = []
    for d in acc.values():
        n, exp_sum = d["compared"], d.pop("exp_sum")
        d["actual"] = d["broke"] / n * 100 if n else None
        d["expected"] = exp_sum / n if n else None
        d["edge"] = d["actual"] - d["expected"] if n else None
        d["live_pct"] = d["live_broke"] / d["live_measured"] * 100 if d["live_measured"] else None
        out.append(d)
    out.sort(key=lambda d: (-d["signals"], d["symbol"]))
    return out


def baseline_table(base: Baseline) -> dict:
    """How often a no-signal stock near a level broke out: distance band x volatility, all day."""
    rows = []
    for b, label in enumerate(DIST_LABELS):
        cells_ = []
        for v in range(len(VOL_LABELS)):
            n = float(base.n[b, v].sum())
            cells_.append({"n": int(n), "rate": float(base.sums["broke"][b, v].sum()) / n * 100 if n else None})
        n = float(base.n[b].sum())
        rows.append({"label": label, "cells": cells_, "n": int(n),
                     "rate": float(base.sums["broke"][b].sum()) / n * 100 if n else None})
    n = float(base.n.sum())
    return {"rows": rows, "n": int(n), "rate": float(base.sums["broke"].sum()) / n * 100 if n else None,
            "by_time": [{"label": label, "n": int(base.n[:, :, t].sum()),
                         "rate": float(base.sums["broke"][:, :, t].sum()) / base.n[:, :, t].sum() * 100
                         if base.n[:, :, t].sum() else None} for t, (_, label) in enumerate(TIME_BUCKETS)]}


# --------------------------------------------------------------------------- text
def _pct(v, d=0) -> str:
    return "—" if v is None else f"{v:.{d}f}%"


def _pts(v) -> str:
    return "—" if v is None else f"{v:+.1f}"


def text_summary(r: dict) -> str:
    a, b = r["period"]
    lines = [f"Breakout watch report, {a} to {b}: {len(r['sessions'])} sessions, {r['signals']} signals, "
             f"{r['samples']:,} no-signal samples from {r['stocks']:,} stocks"]
    for kind, name in KINDS.items():
        k = r["kinds"][kind]
        if not k.get("n") or "actual" not in k:
            lines.append(f"  {name}: no signal could be compared ({k.get('total', 0)} saved)")
            continue
        lines.append(f"  {name}: {k['n']} compared, broke {k['actual']:.0f}% vs {k['expected']:.0f}% expected for "
                     f"similar stocks -> edge {k['edge']:+.1f} points (95% range {k['lo']:+.1f} to {k['hi']:+.1f}): "
                     f"{k['verdict_text']}")
    top = r.get("by_stock") or []
    if top:
        lines.append("  Most signals: " + ", ".join(f"{d['symbol']} ({d['signals']})" for d in top[:8])
                     + (f" and {len(top) - 8} more stocks" if len(top) > 8 else ""))
    if r["baseline"]["rate"] is not None:
        lines.append(f"  Any stock near a level (no signal): broke out within {r['window']} min "
                     f"{r['baseline']['rate']:.0f}% of the time")
    return "\n".join(lines)


# --------------------------------------------------------------------------- HTML
_CSS = """
:root { --bg:#f5f6f8; --panel:#fff; --text:#1a1f26; --muted:#5d6877; --border:#e1e5ea; --grid:#e9ecf0; --chip:#eef1f5;
  --series:#257de0; --good:#0b7a43; --good-bg:#e3f4ea; --bad:#c0262d; --bad-bg:#fbe8e9; --warn:#8a5300; --warn-bg:#fff3dc; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#0e1115; --panel:#161a20; --text:#e5e8ed;
  --muted:#97a2af; --border:#283039; --grid:#222831; --chip:#222831; --series:#338ced; --good:#3ecf8e; --good-bg:#10291d;
  --bad:#ff6b6f; --bad-bg:#2d1416; --warn:#f2b558; --warn-bg:#2c220f; } }
:root[data-theme="dark"] { --bg:#0e1115; --panel:#161a20; --text:#e5e8ed; --muted:#97a2af; --border:#283039; --grid:#222831;
  --chip:#222831; --series:#338ced; --good:#3ecf8e; --good-bg:#10291d; --bad:#ff6b6f; --bad-bg:#2d1416; --warn:#f2b558; --warn-bg:#2c220f; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }
main { max-width:1080px; margin:0 auto; padding:28px 16px 56px; }
h1 { font-size:26px; line-height:1.2; margin:0 0 6px; } h2 { font-size:18px; margin:30px 0 10px; } h3 { font-size:16px; margin:0; }
p { margin:6px 0; } .muted { color:var(--muted); } .small { font-size:13px; }
.sub { color:var(--muted); margin:0 0 16px; }
.card { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px 18px; margin:12px 0; }
.facts { display:flex; flex-wrap:wrap; gap:8px; margin:10px 0 0; }
.fact { background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:8px 12px; }
.fact b { display:block; font-size:18px; font-variant-numeric:tabular-nums; } .fact span { color:var(--muted); font-size:12.5px; }
.verdict { display:inline-block; font-size:12.5px; font-weight:700; padding:2px 9px; border-radius:999px; margin-left:8px; vertical-align:2px; }
.verdict.better { background:var(--good-bg); color:var(--good); } .verdict.worse { background:var(--bad-bg); color:var(--bad); }
.verdict.unclear, .verdict.few { background:var(--chip); color:var(--muted); }
.kindhead { display:flex; flex-wrap:wrap; align-items:center; gap:4px 0; margin-bottom:8px; }
.headline { font-size:15px; margin:4px 0 12px; }
.bullet { position:relative; height:46px; margin:18px 0 6px; }
.bullet .track { position:absolute; left:0; right:0; top:14px; height:18px; border-left:1px solid var(--muted); }
.bullet .grid { position:absolute; top:10px; bottom:6px; width:1px; background:var(--grid); }
.bullet .bar { position:absolute; left:0; top:14px; height:18px; background:var(--series); border-radius:0 4px 4px 0; }
.bullet .val { position:absolute; top:14px; height:18px; line-height:18px; font-size:12.5px; font-weight:700; padding-left:6px;
  font-variant-numeric:tabular-nums; white-space:nowrap; }
.bullet .tick { position:absolute; top:6px; height:34px; width:2px; background:var(--text); }
.bullet .ticklbl { position:absolute; top:-12px; font-size:12px; color:var(--muted); white-space:nowrap; transform:translateX(-50%); }
.axis { position:relative; height:16px; font-size:11px; color:var(--muted); font-variant-numeric:tabular-nums; }
.axis span { position:absolute; transform:translateX(-50%); }
.edge { position:relative; height:40px; margin:14px 0 4px; }
.edge .zero { position:absolute; top:4px; bottom:4px; width:1px; background:var(--muted); }
.edge .line { position:absolute; top:19px; height:2px; background:var(--series); }
.edge .dot { position:absolute; top:14px; width:12px; height:12px; border-radius:50%; background:var(--series);
  box-shadow:0 0 0 2px var(--panel); transform:translateX(-50%); }
.edge .cap { position:absolute; top:13px; height:14px; width:2px; background:var(--series); }
.legendline { font-size:12.5px; color:var(--muted); }
table { border-collapse:collapse; width:100%; font-size:14px; font-variant-numeric:tabular-nums; }
th, td { padding:6px 8px; border-bottom:1px solid var(--border); text-align:right; white-space:nowrap; }
th { color:var(--muted); font-weight:600; font-size:12.5px; white-space:normal; vertical-align:bottom; }
th:first-child, td:first-child { text-align:left; } td:first-child { white-space:normal; min-width:9em; }
.scroll { overflow-x:auto; }
.two { display:grid; grid-template-columns:minmax(0, 1.3fr) minmax(0, 1fr); gap:4px 24px; } @media (max-width:700px) { .two { grid-template-columns:1fr; } }
ul { padding-left:20px; margin:6px 0; } li { margin:3px 0; }
.note { background:var(--warn-bg); border-left:3px solid var(--warn); border-radius:8px; padding:10px 14px; margin:12px 0; }
.tall { max-height:560px; overflow:auto; border:1px solid var(--border); border-radius:8px; }
.tall thead th { position:sticky; top:0; background:var(--panel); z-index:1; box-shadow:0 1px 0 var(--border); }
.list td:first-child { min-width:0; white-space:nowrap; } .list td.sym-cell { font-weight:700; }
.list th, .list td { padding:6px 7px; } .list .small { font-size:11.5px; }
.yes { color:var(--good); font-weight:600; } th.t, td.t { text-align:left; }
a.sym { color:var(--series); font-weight:700; text-decoration:none; } a.sym:hover { text-decoration:underline; }
.filters { display:flex; flex-wrap:wrap; align-items:center; gap:8px 16px; margin:4px 0 10px; font-size:13.5px; }
.filters input, .filters select { font:inherit; color:var(--text); background:var(--panel); border:1px solid var(--border);
  border-radius:6px; padding:5px 8px; } .filters input { width:11em; }
"""


def _e(s) -> str:
    return html.escape(str(s))


def _bullet(actual: float, expected: float, n: int, broke: int) -> str:
    pos = lambda x: f"{max(0.0, min(100.0, x)):.2f}%"           # noqa: E731
    grid = "".join(f'<div class="grid" style="left:{g}%"></div>' for g in (25, 50, 75, 100))
    near = 0 <= expected - actual < 7                           # the tick just past the bar: label after the tick
    label_left = f"calc({pos(expected)} + 6px)" if near else f"calc({pos(actual)} + 2px)"
    return (f'<div class="bullet" role="img" aria-label="Signals broke out {actual:.0f}% of the time; similar stocks '
            f'without a signal {expected:.0f}%">{grid}<div class="track"></div>'
            f'<div class="bar" style="width:{pos(actual)}" title="Signals: {broke} of {n} broke out ({actual:.1f}%)"></div>'
            f'<div class="val" style="left:{label_left}">{actual:.0f}%</div>'
            f'<div class="tick" style="left:{pos(expected)}" title="Expected for similar stocks without a signal: {expected:.1f}%"></div>'
            f'<div class="ticklbl" style="left:{pos(expected)}">expected {expected:.0f}%</div></div>'
            '<div class="axis">' + "".join(f'<span style="left:{g}%">{g}%</span>' for g in (0, 25, 50, 75, 100)) + "</div>")


def _edge_plot(edge: float, lo: float, hi: float) -> str:
    span = max(20.0, math.ceil(max(abs(lo), abs(hi)) / 10) * 10)
    x = lambda v: (max(-span, min(span, v)) + span) / (2 * span) * 100   # noqa: E731
    ticks = (-span, -span / 2, 0, span / 2, span)
    return (f'<div class="edge" role="img" aria-label="Edge {edge:+.1f} points, 95% range {lo:+.1f} to {hi:+.1f}">'
            f'<div class="zero" style="left:{x(0):.2f}%"></div>'
            f'<div class="line" style="left:{x(lo):.2f}%;width:{x(hi) - x(lo):.2f}%" title="95% range {lo:+.1f} to {hi:+.1f} points"></div>'
            f'<div class="cap" style="left:{x(lo):.2f}%"></div><div class="cap" style="left:calc({x(hi):.2f}% - 2px)"></div>'
            f'<div class="dot" style="left:{x(edge):.2f}%" title="Edge {edge:+.1f} points"></div></div>'
            '<div class="axis">' + "".join(f'<span style="left:{x(t):.2f}%">{t:+.0f}</span>' if t else f'<span style="left:{x(0):.2f}%">0</span>'
                                    for t in ticks) + "</div>")


def _kind_card(kind: str, name: str, k: dict, window: int) -> str:
    ex = k.get("excluded", {})
    left_out = (f'{k.get("total", 0)} saved; left out of the comparison: {ex.get("through", 0)} had already cleared the level by '
                f'the next candle close (they count as breaks in the live measure below), {ex.get("away", 0)} had moved away '
                f'from it, {ex.get("no_candles", 0)} could not be measured (the 5-min candles for that time or the {window} '
                f'minutes after it aren\'t stored).')
    if "actual" not in k:
        return (f'<div class="card"><div class="kindhead"><h3>{_e(name)}</h3><span class="verdict few">No comparison</span></div>'
                f'<p class="muted small">No signal of this kind could be compared. {_e(left_out)}</p></div>')
    rows = [("Broke out (a high cleared the level)", _pct(k["actual"]), _pct(k["expected"])),
            ("…and held: last close still above the level", _pct(k["held_actual"]), _pct(k["held_expected"])),
            ("Average best move (highest high)", f'{k["best_actual"]:+.2f}%', f'{k["best_expected"]:+.2f}%'),
            ("Average worst move (lowest low)", f'{k["worst_actual"]:+.2f}%', f'{k["worst_expected"]:+.2f}%'),
            (f"Average move by the end ({window} min)", f'{k["end_actual"]:+.2f}%', f'{k["end_expected"]:+.2f}%')]
    table = ('<table><thead><tr><th>In the next ' + str(window) + ' minutes</th><th>Signals</th><th>Similar, no signal</th></tr></thead><tbody>'
             + "".join(f"<tr><td>{_e(a)}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in rows) + "</tbody></table>")
    bands = ('<table><thead><tr><th>Distance below the level</th><th>Signals</th><th>Broke</th><th>Expected</th></tr></thead><tbody>'
             + "".join(f'<tr><td>{_e(b["label"])}</td><td>{b["n"]}</td><td>{_pct(b["actual"])}</td><td>{_pct(b["expected"])}</td></tr>'
                       for b in k["bands"]) + "</tbody></table>")
    return f"""<div class="card">
  <div class="kindhead"><h3>{_e(name)}</h3><span class="verdict {k['verdict']}">{_e(k['verdict_text'])}</span></div>
  <p class="headline"><strong>{k['broke']} of {k['n']}</strong> signals broke out within {window} min (<strong>{k['actual']:.0f}%</strong>).
    Similar stocks without a signal: <strong>{k['expected']:.0f}%</strong>. Edge <strong>{k['edge']:+.1f} points</strong>
    (95% range {k['lo']:+.1f} to {k['hi']:+.1f}).</p>
  <div class="legendline">Break-out rate: the bar is the signals, the tick what similar stocks without a signal did</div>
  {_bullet(k['actual'], k['expected'], k['n'], k['broke'])}
  <div class="legendline" style="margin-top:14px">Edge in percentage points, with its 95% range (crossing 0 = not distinguishable from chance)</div>
  {_edge_plot(k['edge'], k['lo'], k['hi'])}
  <div class="two" style="margin-top:14px"><div class="scroll">{table}</div><div class="scroll">{bands}</div></div>
  <p class="muted small" style="margin-top:10px">{_e(left_out)}</p>
</div>"""


def _live_row(name: str, x: dict) -> str:
    mins = "—" if x["median_minutes"] is None else f"{x['median_minutes']:g} min"
    gain = "—" if x["avg_gain_pct"] is None else f"{x['avg_gain_pct']:+.2f}%"
    drop = "—" if x["avg_drop_pct"] is None else f"{x['avg_drop_pct']:+.2f}%"
    return (f"<tr><td>{_e(name)}</td><td>{x['signals']}</td><td>{x['measured']}</td><td>{_pct(x['hit_pct'])}</td>"
            f"<td>{_pct(x['hit_fast_pct'])}</td><td>{mins}</td><td>{gain}</td><td>{drop}</td></tr>")


def _count(k: int, n: int) -> str:
    return "—" if not n else f"{k} of {n} ({k / n * 100:.0f}%)"


def _by_stock_card(stocks: list[dict], window: int) -> str:
    if not stocks:
        return ""
    kinds = list(KINDS)
    rows = "".join(
        f'<tr><td><a href="#signals" class="sym" data-sym="{_e(d["symbol"])}" title="Show its signals below">{_e(d["symbol"])}</a></td>'
        f'<td>{d["signals"]}</td>' + "".join(f"<td>{d[k]}</td>" for k in kinds)
        + f'<td>{_count(d["broke"], d["compared"])}</td><td>{_pct(d["expected"])}</td><td>{_pts(d["edge"])}</td>'
        f'<td>{_count(d["live_broke"], d["live_measured"])}</td><td class="muted">{_e(d["last"][:16])}</td></tr>'
        for d in stocks)
    head = "".join(f"<th>{_e(KINDS[k].split()[0])}</th>" for k in kinds)
    return f"""<h2>By stock</h2>
<div class="card">
  <p class="small muted">Click a stock to list its signals below. A stock has only a handful of signals, so this shows which stocks
    fired and how they went, not that one stock's signals are better (that needs about {MIN_SIGNALS}).
    <em>Broke out</em> and <em>Expected</em> are the {window}-minute comparison above; <em>Live</em> is the live feed's own measure.</p>
  <div class="tall"><table class="list"><thead><tr><th>Stock</th><th>Signals</th>{head}<th>Broke out (compared)</th>
    <th>Expected</th><th>Edge, points</th><th>Live: broke out</th><th>Last signal</th></tr></thead><tbody>{rows}</tbody></table></div>
</div>"""


def _signal_tr(r: dict) -> str:
    try:
        day = date.fromisoformat(r["day"]).strftime("%d %b")
    except ValueError:
        day = r["day"]
    kind = KINDS.get(r["kind"], r["kind"]).split()[0]
    level = f'{_e(r["level_name"] or "")} {r["level"]:,.2f}' if r["level"] is not None else "—"
    below = "—" if r["dist"] is None else f'{r["dist"]:.2f}%'
    at_close = "—"
    if r["close_dist"] is not None:
        at_close = f'{r["close_dist"]:.2f}%'
        if r["level"] and abs(r["close_level"] / r["level"] - 1) > 0.0001:      # measured against another level
            at_close += f'<br><span class="muted small">{_e(r["close_level_name"])} {r["close_level"]:,.2f}</span>'
    if r["status"] == "compared":
        res, cls = (("Broke out, held" if r["held"] else "Broke out"), "yes") if r["broke"] else ("No break", "")
        tip = f'Best move {r["best"]:+.2f}%, at the end {r["end"]:+.2f}%' if r["best"] is not None else ""
    else:
        res, cls, tip = STATUS_TEXT.get(r["status"], r["status"]), "muted", ""
    if r["live"] == "broke":
        live = "Broke" + ("" if r["live_minutes"] is None else f', {r["live_minutes"]:g} min')
    else:
        live = {"no_break": "No break", "no_data": "No data", None: "Measuring"}.get(r["live"], str(r["live"]))
    live_tip = ("" if r["live_gain"] is None else f'Best {r["live_gain"]:+.2f}%, worst {r["live_drop"] or 0:+.2f}%')
    return (f'<tr data-sym="{_e(r["symbol"])}" data-kind="{_e(r["kind"])}"><td>{day} {_e(r["time"][:5])}</td>'
            f'<td class="t sym-cell">{_e(r["symbol"])}</td><td class="t">{_e(kind)}</td><td class="t">{level}</td><td>{below}</td>'
            f'<td>{at_close}</td><td class="t {cls}" title="{_e(tip)}">{_e(res)}</td><td>{_pct(r["expected"])}</td>'
            f'<td class="t" title="{_e(live_tip)}">{_e(live)}</td></tr>')


_FILTER_JS = """
(() => {
  const q = document.getElementById("fsym"), k = document.getElementById("fkind"), n = document.getElementById("fcount");
  if (!q) return;
  const rows = Array.from(document.querySelectorAll("#sigtable tbody tr"));
  const run = () => {
    const s = q.value.trim().toUpperCase(), kind = k.value;
    const exact = s && rows.some((r) => r.dataset.sym.toUpperCase() === s);     // a whole name: that stock only
    let c = 0;
    rows.forEach((r) => {
      const sym = r.dataset.sym.toUpperCase();
      const ok = (!s || (exact ? sym === s : sym.includes(s))) && (!kind || r.dataset.kind === kind);
      r.hidden = !ok;
      if (ok) c += 1;
    });
    n.textContent = c === rows.length ? `${c} signals` : `${c} of ${rows.length} signals`;
  };
  q.addEventListener("input", run);
  k.addEventListener("change", run);
  document.querySelectorAll("a.sym").forEach((a) => a.addEventListener("click", () => { q.value = a.dataset.sym; k.value = ""; run(); }));
  run();
})();
"""


def _signals_card(rows: list[dict], window: int, interval: int, buffer: float) -> str:
    if not rows:
        return ""
    shown = rows[:SIGNAL_ROWS_MAX]
    more = (f'<p class="muted small">The newest {len(shown):,} of {len(rows):,} are listed.</p>' if len(rows) > len(shown) else "")
    opts = "".join(f'<option value="{_e(k)}">{_e(v.split()[0])}</option>' for k, v in KINDS.items())
    return f"""<h2 id="signals">Every signal</h2>
<div class="card">
  <div class="filters"><label>Stock <input id="fsym" type="search" placeholder="e.g. INFY" autocomplete="off"></label>
    <label>Signal <select id="fkind"><option value="">All</option>{opts}</select></label>
    <span id="fcount" class="muted">{len(shown):,} signals</span></div>
  <div class="tall"><table class="list" id="sigtable"><thead><tr><th>When</th><th class="t">Stock</th><th class="t">Signal</th>
    <th class="t">Level</th><th>Below it</th><th>At the next close</th><th class="t">Next {window} min</th><th>Expected</th>
    <th class="t">Live</th></tr></thead>
    <tbody>{"".join(_signal_tr(r) for r in shown)}</tbody></table></div>
  {more}
  <p class="muted small" style="margin-top:8px"><em>Below it</em>: how far under the level the price was when the signal fired (below 0: just above it, still inside
    the {buffer:g}% breakout buffer).
    <em>At the next close</em>: the same at the first {interval}-min candle close after it, where the comparison starts
    (with the level's name when the nearest level had changed by then). <em>Next {window} min</em>: did a high clear that level
    (<em>held</em> = the last close stayed above it). <em>Expected</em>: how often similar stocks without a signal broke out.
    <em>Live</em>: the live feed's own measure from the signal's second. <em>Through at the next close</em>, <em>Moved away</em> and
    <em>Not measured</em> are the signals left out of the comparison. Hover a result for the best move.</p>
</div>"""


def render_html(r: dict) -> str:
    a, b = r["period"]
    st = r["settings"]
    filt = [f"ATR ≥ {st['min_atr']:g}%"]
    if st["min_turnover"]:
        filt.append(f"20-day turnover ≥ ₹{st['min_turnover']:g} cr")
    if st["min_price"] or st["max_price"]:
        filt.append("previous close " + (f"₹{st['min_price']:,.0f}–₹{st['max_price']:,.0f}" if st["min_price"] and st["max_price"]
                                         else f"≤ ₹{st['max_price']:,.0f}" if st["max_price"] else f"≥ ₹{st['min_price']:,.0f}"))
    facts = [(len(r["sessions"]), "sessions"), (r["signals"], "signals saved"), (f"{r['samples']:,}", "no-signal samples"),
             (f"{r['stocks']:,}", "stocks"), (f"{r['window']} min", "measured window")]
    kinds = "".join(_kind_card(kind, name, r["kinds"][kind], r["window"]) for kind, name in KINDS.items())
    bt = r["baseline"]
    q1, q2 = r["vol_cuts"]
    base_rows = "".join(
        f'<tr><td>{_e(row["label"])}</td>' + "".join(f'<td title="{c["n"]:,} samples">{_pct(c["rate"])}</td>' for c in row["cells"])
        + f'<td>{_pct(row["rate"])}</td><td class="muted">{row["n"]:,}</td></tr>' for row in bt["rows"])
    time_rows = "".join(f'<tr><td>{_e(t["label"])}</td><td>{_pct(t["rate"])}</td><td class="muted">{t["n"]:,}</td></tr>'
                        for t in bt["by_time"])
    live_rows = "".join(_live_row(name, r["live"][kind]) for kind, name in KINDS.items())
    no_signals = "" if r["signals"] else (
        '<div class="note">No Breakout watch signals are saved in this database yet, so only the no-signal side is shown. '
        "They are saved while the app runs in live mode (the <em>Breakout watch</em> tab); run this again after a few weeks.</div>")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Breakout Watch Report</title><style>{_CSS}</style></head>
<body><main>
<h1>Breakout watch: do the signals beat chance?</h1>
<p class="sub">Sessions {a} to {b}, from the candles saved in the database · made {r['generated']} in {r['seconds']:g} s</p>
<div class="facts">{"".join(f'<div class="fact"><b>{v}</b><span>{_e(t)}</span></div>' for v, t in facts)}</div>
{no_signals}
<div class="note">A stock just under a level crosses it fairly often by chance, so a signal's hit rate only means something next to
  the rate for <strong>similar stocks without a signal</strong>: as close to their level, moving as much, at the same time of day.
  The edge is the difference. It ranks the signals; it isn't a trading result (no costs, no entries or exits).</div>

<h2>The signals against chance</h2>
{kinds}
{_by_stock_card(r.get("by_stock") or [], r["window"])}
{_signals_card(r.get("signal_rows") or [], r["window"], r["interval"], st["buffer"])}

<h2>How often any stock near a level breaks out</h2>
<div class="card">
  <p>All the no-signal samples: a filter-passing stock whose {r['interval']}-min candle closed under a resistance zone, and whether
    a high in the next {r['window']} minutes cleared it by {st['buffer']:g}%. Overall: <strong>{_pct(bt['rate'])}</strong>.
    Nearer levels and livelier stocks break more often, which is why the signals are compared cell by cell.</p>
  <div class="two">
    <div class="scroll"><table><thead><tr><th>Distance below</th><th>Quiet</th><th>Normal</th><th>Lively</th><th>All</th><th>Samples</th></tr></thead>
      <tbody>{base_rows}</tbody></table>
      <p class="muted small">Volatility = the stock's average {r['interval']}-min candle range so far that day: quiet under {q1:.2f}%,
        lively over {q2:.2f}% (the thirds of all samples).</p></div>
    <div class="scroll"><table><thead><tr><th>Time of the candle close</th><th>Broke</th><th>Samples</th></tr></thead>
      <tbody>{time_rows}</tbody></table></div>
  </div>
</div>

<h2>As measured live</h2>
<div class="card scroll">
  <p class="small muted">What the <em>Breakout watch</em> tab recorded from the live feed: from the signal's own second, over
    {r['window']} minutes, including breaks before the next candle close.</p>
  <table><thead><tr><th>Signal</th><th>Saved</th><th>Measured</th><th>Broke</th><th>Within 5 min</th><th>Median time</th>
    <th>Avg best</th><th>Avg worst</th></tr></thead><tbody>{live_rows}</tbody></table>
</div>

<h2>How this is measured</h2>
<div class="card small">
  <ul>
    <li><strong>Samples.</strong> Every completed {r['interval']}-min candle closing from 09:30 to {st['until']}, of a stock that passes
      the hard filters ({_e(", ".join(filt))}, EQ series) and trades at least the watch's minimum value, whose close is under a resistance
      zone at most {st['max_dist']:g}% away: the opening-range high, the previous day's high, the 52-week high or the day's high so far.</li>
    <li><strong>Signal samples</strong> start at the first candle close at or after each signal, when the stock is still under a level;
      the no-signal samples are all the others, except the {r['window']} minutes after one of the stock's signals.
      {"The no-signal side uses only the sessions with signals." if r["signals"] else ""}</li>
    <li><strong>Matching.</strong> Each signal is compared with no-signal samples as far below their level (within 0.3% / 0.3–0.75% / more),
      as volatile (quiet / normal / lively) and at the same time of day. A cell with fewer than {MIN_CELL} samples is widened
      ({r['fallbacks']} times here).</li>
    <li><strong>95% range</strong> from the binomial spread of the expected rates: with few signals it is wide. A verdict needs about
      {MIN_SIGNALS} signals and a range that doesn't include 0.</li>
    <li><strong>Limits.</strong> {r['interval']}-min candles can't see a break inside the candle the signal fired in (those are listed as left out),
      today's filters are applied to past days, and two weeks of one kind of market can differ from the next two. Re-run it as data builds up.</li>
  </ul>
</div>
</main><script>{_FILTER_JS}</script></body></html>
"""


def write(r: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(r), encoding="utf-8")
    return path
