"""Breakout model, step 1: does a model trained on the stored candles predict a breakout better than simple
rules, on days it has never seen?

  * Dataset: the decision points of the Breakout watch report (watch_report.day_points): every completed 5-min
    candle close from 09:30 to WATCH_UNTIL of a liquid EQ stock that is under a resistance zone at most
    WATCH_MAX_DIST_PCT away. Label: a high in the next WATCH_OUTCOME_MINUTES cleared the level by
    BREAKOUT_BUFFER_PCT. Features: only what is known at that close (FEATURES), so nothing looks ahead.
  * Walk-forward test by session day: the days are cut into blocks of FOLD_DAYS, and each block is predicted by
    models trained on all the days before it (at least MIN_TRAIN_DAYS). Every prediction is for a day the model
    never saw, like using it for real.
  * Compared, on the same days:
      - the report's cells: the break rate of training points in the same distance band (3 bands), volatility
        tercile and time of day;
      - the distance model: gradient boosting on only how far below the level the stock is, how much it moves
        and the time (MECH_FEATURES). Much of a "breakout" within minutes is mechanics: a stock 0.01% under a
        level needs a 0.06% tick to cross it. This is the yardstick: what the other features add beyond it;
      - logistic regression and gradient boosting on all the features.
  * Scores: the error removed (Brier skill: the share of the yardstick's squared error a model takes away; its
    95% range comes from resampling whole days, since stocks on one day move together), AUC (how well it ranks,
    0.5 = no better than a coin) and the break rate of the 10% of points each one ranks highest.

Step 1 only asks whether there is something to learn. It predicts a break of the level, not a profitable trade
(that is step 2), and nothing here trades: it only reads the database.
"""
from __future__ import annotations

import html
import math
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import watch_report as wr
from .watch import SESSION_OPEN

FOLD_DAYS = 20                    # session days per test block
MIN_TRAIN_DAYS = 60               # the first block is predicted from at least this many earlier days
MIN_FOLDS = 3                     # fewer blocks: too little data to judge
MIN_TEST_DAYS = 30
MAX_TRAIN_ROWS = 300_000          # a random sample of the training days' points per block (speed)
TOP_SHARE = 0.10
BOOT = 1000                       # day resamples for the 95% ranges
SESSION_MIN = 375                 # 09:15-15:30
N_SLOTS = 80                      # 5-min candle slots in a day (09:15 = 0)
CORE_MIN = 20                     # breadth from the stocks covering most of the period, when there are this many
CORE_SHARE = 0.8                  # ... "most" = their 5-min candles span this share of the period's calendar days
CAPS = {                          # extreme values (unadjusted splits, a halted stock) held at these bounds
    "squeeze": (0, 10), "rvol_bar": (0, 50), "rvol_day": (0, 50), "vwap_pos": (-10, 10), "day_chg": (-20, 20),
    "gap": (-20, 20), "ret_15m": (-10, 10), "atr_pct": (0, 20), "pdh_dist": (-20, 50), "w52_dist": (-20, 100),
    "vol": (0, 5), "rel_chg": (-20, 20), "tests": (0, 10),
}
SEED = 0

FEATURES = (
    ("dist", "% below the level"),
    ("lvl_or", "the level is the opening-range high"),
    ("lvl_pdh", "the level is the previous day's high"),
    ("lvl_w52", "the level is the 52-week high"),
    ("lvl_day", "the level is today's high so far"),
    ("n_levels", "levels stacked in the zone (within 0.3%)"),
    ("tests", "5-min candles that tested the level today"),
    ("minutes", "minutes since 09:15"),
    ("vol", "average 5-min candle range today, %"),
    ("squeeze", "the last 3 candles' range / today's earlier candles"),
    ("rvol_bar", "the candle's volume / today's earlier candles"),
    ("rvol_day", "value traded today / the 20-day average, at this time of day"),
    ("vwap_pos", "% above VWAP"),
    ("day_chg", "% change from the previous close"),
    ("gap", "opening gap, %"),
    ("range_pos", "position in today's range (0 = low, 1 = high)"),
    ("ret_15m", "% change over the last 15 minutes"),
    ("atr_pct", "daily ATR, % of price"),
    ("pdh_dist", "% below the previous day's high"),
    ("w52_dist", "% below the 52-week high"),
    ("turnover", "20-day average turnover (log10 Rs crore)"),
    ("nifty_chg", "NIFTY 50 % change from its previous close"),
    ("nifty_15m", "NIFTY 50 % change over the last 15 minutes"),
    ("rel_chg", "the stock's % change minus NIFTY's"),
    ("breadth", "share of the core stocks above their previous close"),
)
FEATURE_NAMES = tuple(f for f, _ in FEATURES)
LABELS = ("broke", "held", "best", "worst", "end")
MECH_FEATURES = ("dist", "vol", "minutes")   # the distance model: how far below, how much it moves, what time
MODELS = {"gbm": "Gradient boosting", "logit": "Logistic regression"}      # both on all the features
ALL = ("cells", "mech", *MODELS)
NAMES = {"cells": "Report cells", "mech": "Distance model", **MODELS}
DIST_BANDS = ((-1.0, 0.02, "at the level (under 0.02%)"), (0.02, 0.1, "0.02–0.1% below"), (0.1, 0.3, "0.1–0.3% below"),
              (0.3, 0.75, "0.3–0.75% below"), (0.75, 99.0, "0.75% or more below"))


# --------------------------------------------------------------------------- features
def point_features(c5: pd.DataFrame, lv: dict, pts: dict, cfg, interval: int = 5, nifty: tuple | None = None) -> dict:
    """The features of every decision point of one stock's day (`pts` from watch_report.day_points), from the
    candles up to and including the one closing at the point only. `nifty` = (candle starts, closes, previous
    close) of NIFTY 50 that day."""
    ts = c5.index.values.astype("datetime64[m]")
    o, h, lo, c = (c5[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    v = np.nan_to_num(c5["volume"].to_numpy(float))
    k = np.asarray(pts["k"], int)
    step = np.timedelta64(interval, "m")
    day = c5.index[0].date()
    open64 = np.datetime64(datetime.combine(day, SESSION_OPEN), "m")
    price = c[k]
    minutes = (np.asarray(pts["close_t"], "datetime64[m]") - open64).astype(int).astype(float)
    pdc, pdh, w52 = (lv.get(x) or np.nan for x in ("pdc", "pdh", "w52_high"))
    turnover = lv.get("turnover_cr") or np.nan
    nan = np.full(len(k), np.nan)
    fill = lambda x: np.full(len(k), x, dtype=float)                 # noqa: E731
    with np.errstate(invalid="ignore", divide="ignore"):
        tp = (h + lo + c) / 3
        cum_v, cum_pv, cum_val = np.cumsum(v), np.cumsum(tp * v), np.cumsum(v * c)
        vwap = np.where(cum_v[k] > 0, cum_pv[k] / np.where(cum_v[k] > 0, cum_v[k], 1), np.nan)
        hi_c, lo_c = np.maximum.accumulate(h)[k], np.minimum.accumulate(lo)[k]
        span = hi_c - lo_c
        rng = (h - lo) / np.where(c > 0, c, np.nan) * 100
        cs = np.concatenate([[0.0], np.nancumsum(rng)])               # cs[i] = the sum of rng[:i]
        recent = (cs[k + 1] - cs[np.maximum(k - 2, 0)]) / 3
        before = cs[np.maximum(k - 2, 0)] / np.maximum(k - 2, 1)
        cv = np.concatenate([[0.0], np.cumsum(v)])
        prev_mean = cv[k] / np.maximum(k, 1)
        expect_val = turnover * 1e7 * minutes / SESSION_MIN
        back = np.maximum(k - 3, 0)
        f = {
            "dist": np.asarray(pts["dist"], float),
            "n_levels": np.asarray(pts["n_levels"], float),
            "minutes": minutes,
            "vol": np.asarray(pts["vol"], float),
            "squeeze": np.where((k >= 5) & (before > 0), recent / np.where(before > 0, before, 1), np.nan),
            "rvol_bar": np.where((k >= 3) & (prev_mean > 0), v[k] / prev_mean, np.nan),
            "rvol_day": np.where(expect_val > 0, cum_val[k] / expect_val, np.nan),
            "vwap_pos": (price / vwap - 1) * 100,
            "day_chg": (price / pdc - 1) * 100,
            "gap": fill((o[0] / pdc - 1) * 100 if ts[0] == open64 else np.nan),
            "range_pos": np.where(span > 0, (price - lo_c) / np.where(span > 0, span, 1), np.nan),
            "ret_15m": np.where(k >= 3, (price / c[back] - 1) * 100, np.nan),
            "atr_pct": fill(lv.get("atr_pct") or np.nan),
            "pdh_dist": (pdh / price - 1) * 100,
            "w52_dist": (w52 / price - 1) * 100,
            "turnover": fill(math.log10(turnover) if turnover and turnover > 0 else np.nan),
        }
    li = np.asarray(pts["level_i"], int)
    for i, name in enumerate(("lvl_or", "lvl_pdh", "lvl_w52", "lvl_day")):
        f[name] = (li == i).astype(float)
    touch = float(getattr(cfg, "WATCH_TOUCH_PCT", 0.15))
    lvl = np.asarray(pts["level"], float)[:, None]
    with np.errstate(invalid="ignore"):
        t = (h[None, :] >= lvl * (1 - touch / 100)) & (lo[None, :] <= lvl) & (np.arange(len(ts))[None, :] <= k[:, None])
    starts = t & ~np.concatenate([np.zeros((len(k), 1), bool), t[:, :-1]], axis=1)   # touching candles in a row: one test
    f["tests"] = starts.sum(axis=1).astype(float)
    f["nifty_chg"], f["nifty_15m"] = nan.copy(), nan.copy()
    if nifty is not None and len(nifty[0]):
        nts, ncl, nprev = nifty
        at = ts[k]
        i = np.minimum(np.searchsorted(nts, at), len(nts) - 1)
        ok = nts[i] == at
        i3 = np.maximum(i - 3, 0)
        ok3 = ok & (i >= 3) & (nts[i3] == at - 3 * step)
        with np.errstate(invalid="ignore", divide="ignore"):
            if nprev:
                f["nifty_chg"] = np.where(ok, (ncl[i] / nprev - 1) * 100, np.nan)
            f["nifty_15m"] = np.where(ok3, (ncl[i] / ncl[i3] - 1) * 100, np.nan)
    f["rel_chg"] = f["day_chg"] - f["nifty_chg"]
    for name, (a, b) in CAPS.items():
        f[name] = np.clip(f[name], a, b)
    f["slot"] = ((ts[k] - open64) / step).astype(int)
    return f


def _coverage(store) -> list[tuple[str, datetime, datetime]]:
    with store._lock:
        rows = store.conn.execute("SELECT security_id, fetched_from, fetched_to FROM coverage "
                                  "WHERE segment = 'NSE_EQ' AND interval = '5'").fetchall()
    return [(str(r[0]), datetime.fromisoformat(r[1]), datetime.fromisoformat(r[2])) for r in rows]


def _nifty_days(store, start: date, end: date, interval: int) -> dict[str, tuple]:
    sid = store.instruments("IDX_I").get("NIFTY 50", "13")
    c5 = store.load_candles("IDX_I", sid, str(interval), datetime.combine(start, time(0)), datetime.combine(end, time(23, 59)))
    daily = store.load_candles("IDX_I", sid, "D", datetime.combine(start - timedelta(days=14), time(0)),
                               datetime.combine(end, time(0)))
    out = {}
    for day_ts, g in c5.groupby(c5.index.normalize()):
        prev = daily[daily.index < day_ts]
        out[str(day_ts.date())] = (g.index.values.astype("datetime64[m]"), g["close"].to_numpy(float),
                                   float(prev["close"].iloc[-1]) if len(prev) else None)
    return out


def build_dataset(store, cfg, start: date | None = None, end: date | None = None, series_by_symbol: dict | None = None,
                  progress=None) -> tuple[pd.DataFrame, dict]:
    """One row per decision point (liquid EQ stocks, any filter result; `passes` = the app's hard filters)."""
    interval = int(getattr(cfg, "CANDLE_INTERVAL_MIN", 5))
    t0 = datetime.now()
    cov = _coverage(store)
    empty = pd.DataFrame(columns=["day", "symbol", "close_t", "passes", *FEATURE_NAMES, *LABELS])
    if not cov:
        return empty, {"rows": 0, "days": 0, "stocks": 0, "core": 0, "period": (None, None), "seconds": 0.0}
    start = start or min(f for _, f, _ in cov).date()
    end = end or max(t for _, _, t in cov).date()
    series = sorted(sid for sid, f, t in cov if t.date() >= start and f.date() <= end)
    period = max(1, (end - start).days)
    core = {sid for sid, f, t in cov
            if (min(t.date(), end) - max(f.date(), start)).days >= CORE_SHARE * period}
    if len(core) < CORE_MIN:
        core = set(series)
    nifty = _nifty_days(store, start, end, interval)
    sym_of = {sid: sym for sym, sid in store.instruments("NSE_EQ").items()}
    series_by_symbol = series_by_symbol or {}
    cols: dict[str, list] = {x: [] for x in ("day", "symbol", "close_t", "passes", "slot", *FEATURE_NAMES, *LABELS)}
    up: dict[str, np.ndarray] = {}
    seen: dict[str, np.ndarray] = {}
    stocks = set()
    for n, sid in enumerate(series):
        if progress and n and n % 100 == 0:
            progress(n, len(series))
        sym = sym_of.get(sid, f"NSE_EQ:{sid}")
        ser = series_by_symbol.get(sym)
        no_points = bool(ser) and ser not in cfg.INTRADAY_SERIES     # not traded intraday: only counts in the breadth
        if no_points and sid not in core:
            continue
        c5 = store.load_candles("NSE_EQ", sid, str(interval), datetime.combine(start, time(0)), datetime.combine(end, time(23, 59)))
        if c5.empty:
            continue
        table = wr.daily_table(store.load_candles("NSE_EQ", sid, "D", datetime.combine(start - timedelta(days=420), time(0)),
                                                  datetime.combine(end, time(0))), cfg)
        for day_ts, c_day in c5.groupby(c5.index.normalize()):
            day = day_ts.date()
            dkey = str(day)
            lv = wr.levels_before(table, day)
            if lv is None or not lv.get("pdc"):
                continue
            if sid in core:                                              # market breadth at every candle close
                slot = ((c_day.index.values.astype("datetime64[m]") - np.datetime64(datetime.combine(day, SESSION_OPEN), "m"))
                        / np.timedelta64(interval, "m")).astype(int)
                ok = (slot >= 0) & (slot < N_SLOTS)
                u, s = up.setdefault(dkey, np.zeros(N_SLOTS)), seen.setdefault(dkey, np.zeros(N_SLOTS))
                np.add.at(u, slot[ok], (c_day["close"].to_numpy(float) > lv["pdc"])[ok])
                np.add.at(s, slot[ok], 1)
            if no_points:
                continue
            pts = wr.day_points(c_day, lv, cfg, interval)
            if pts is None:
                continue
            keep = pts["has"] & pts["liquid"]
            if not keep.any():
                continue
            f = point_features(c_day, lv, pts, cfg, interval, nifty.get(dkey))
            m = int(keep.sum())
            cols["day"].append(np.full(m, dkey, dtype=object))
            cols["symbol"].append(np.full(m, sym, dtype=object))
            cols["close_t"].append(np.asarray(pts["close_t"], "datetime64[m]")[keep])
            cols["passes"].append(np.full(m, wr.passes_filters(lv, ser, cfg)))
            for x in ("slot", *(fn for fn in FEATURE_NAMES if fn != "breadth")):
                cols[x].append(np.asarray(f[x])[keep])
            for x in LABELS:
                cols[x].append(np.asarray(pts[x])[keep])
            stocks.add(sym)
    if not cols["day"]:
        return empty, {"rows": 0, "days": 0, "stocks": 0, "core": len(core), "period": (str(start), str(end)),
                       "seconds": round((datetime.now() - t0).total_seconds(), 1)}
    df = pd.DataFrame({x: np.concatenate(v) for x, v in cols.items() if x != "breadth"})
    days = sorted(up)
    di = {d: i for i, d in enumerate(days)}
    share = np.full((max(1, len(days)), N_SLOTS), np.nan)
    for d in days:
        with np.errstate(invalid="ignore", divide="ignore"):
            share[di[d]] = np.where(seen[d] >= min(10, len(core)), up[d] / seen[d], np.nan)
    row_d = df["day"].map(di).fillna(-1).astype(int).to_numpy()
    slot = np.clip(df["slot"].to_numpy(int), 0, N_SLOTS - 1)
    df["breadth"] = np.where(row_d >= 0, share[np.maximum(row_d, 0), slot], np.nan)
    df["broke"] = df["broke"].astype(bool)
    df["held"] = df["held"].astype(bool)
    df["passes"] = df["passes"].astype(bool)
    df["day"], df["symbol"] = df["day"].astype(str), df["symbol"].astype("category")
    df = df.drop(columns="slot").sort_values(["day", "close_t", "symbol"], kind="stable").reset_index(drop=True)
    info = {"rows": len(df), "days": int(df["day"].nunique()), "stocks": len(stocks), "core": len(core),
            "period": (str(df["day"].iloc[0]), str(df["day"].iloc[-1])), "positive": float(df["broke"].mean() * 100),
            "passes_share": float(df["passes"].mean() * 100),
            "seconds": round((datetime.now() - t0).total_seconds(), 1)}
    return df, info


# --------------------------------------------------------------------------- walk-forward test
def folds(days, fold_days: int = FOLD_DAYS, min_train_days: int = MIN_TRAIN_DAYS) -> list[tuple[list, list]]:
    """(training days, test days) blocks in time order: each test block comes after all its training days."""
    days = sorted(set(days))
    out, i = [], min_train_days
    while i < len(days):
        j = min(i + fold_days, len(days))
        if len(days) - j < max(5, fold_days // 4):                   # a short tail joins the last block
            j = len(days)
        out.append((days[:i], days[i:j]))
        i = j
    return out


def _pts(df: pd.DataFrame) -> dict[str, np.ndarray]:
    return {"dist": df["dist"].to_numpy(float), "vol": df["vol"].to_numpy(float),
            "close_t": df["close_t"].to_numpy().astype("datetime64[m]"),
            **{m: df[m].to_numpy(float) for m in wr.Baseline.MEASURES}}


def baseline_probs(train: pd.DataFrame, test: pd.DataFrame) -> np.ndarray:
    """The report's matching cells learnt on `train`: the break rate of similar points, for each test point."""
    cuts = tuple(float(x) for x in np.quantile(train["vol"], [1 / 3, 2 / 3]))
    base = wr.Baseline(_pts(train), cuts)
    overall = float(train["broke"].mean())
    rate = np.full(base.n.shape, overall)
    for b in range(rate.shape[0]):
        for v in range(rate.shape[1]):
            for t in range(rate.shape[2]):
                e = base.expect(b, v, t)
                if e is not None:
                    rate[b, v, t] = e["broke"]
    p = _pts(test)
    b, v, t = wr.cells(p["dist"], p["vol"], p["close_t"], cuts)
    return rate[b, v, t]


def make_models(seed: int = SEED) -> dict:
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    def boosting():
        return HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200,
                                              l2_regularization=1.0, random_state=seed)
    return {"mech": boosting(), "gbm": boosting(),
            "logit": make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler(),
                                   LogisticRegression(C=1.0, max_iter=500))}


def _auc(y: np.ndarray, p: np.ndarray) -> float | None:
    from sklearn.metrics import roc_auc_score
    return float(roc_auc_score(y, p)) if 0 < y.sum() < len(y) else None


def _top(score: np.ndarray, share: float, rng) -> np.ndarray:
    """The `share` of rows with the highest score (ties broken at random, so a coarse score gets exactly as many)."""
    n = max(1, int(round(len(score) * share)))
    order = np.lexsort((rng.random(len(score)), -score))
    mask = np.zeros(len(score), bool)
    mask[order[:n]] = True
    return mask


def _deciles(score: np.ndarray, rng) -> np.ndarray:
    order = np.lexsort((rng.random(len(score)), -score))
    d = np.empty(len(score), int)
    d[order] = np.arange(len(score)) * 10 // max(1, len(score))
    return d                                                          # 0 = the highest-ranked tenth


def _boot(day_idx: np.ndarray, n_days: int, nums: list[np.ndarray], rng, fn) -> tuple[float, float, float]:
    """fn(*per-day sums) and its 95% range from resampling whole days."""
    sums = [np.bincount(day_idx, weights=x, minlength=n_days) for x in nums]
    pick = rng.integers(0, n_days, size=(BOOT, n_days))
    with np.errstate(invalid="ignore", divide="ignore"):
        point = fn(*[s.sum() for s in sums])
        vals = fn(*[s[pick].sum(axis=1) for s in sums])
    lo, hi = np.nanpercentile(vals, [2.5, 97.5])
    return float(point), float(lo), float(hi)


def scores(y: np.ndarray, p: np.ndarray, p_ref: np.ndarray, days: np.ndarray, rng) -> dict:
    """`p` against the yardstick `p_ref`: Brier skill (with its 95% range), AUC and the top-10% break rates."""
    _, day_idx = np.unique(days, return_inverse=True)
    n_days = int(day_idx.max()) + 1 if len(day_idx) else 0
    yf = y.astype(float)
    se_m, se_r = (p - yf) ** 2, (p_ref - yf) ** 2
    bss = _boot(day_idx, n_days, [se_m, se_r], rng, lambda a, b: (1 - a / b) * 100)
    top_m, top_r = _top(p, TOP_SHARE, rng), _top(p_ref, TOP_SHARE, rng)
    lift = _boot(day_idx, n_days, [yf * top_m, top_m.astype(float), yf * top_r, top_r.astype(float)], rng,
                 lambda a, b, c, d: (a / b - c / d) * 100)
    return {"n": int(len(y)), "days": n_days, "rate": float(yf.mean() * 100),
            "auc": _auc(y, p), "auc_ref": _auc(y, p_ref),
            "brier": float(se_m.mean()), "brier_ref": float(se_r.mean()),
            "bss": bss[0], "bss_lo": bss[1], "bss_hi": bss[2],
            "top": float(yf[top_m].mean() * 100), "top_ref": float(yf[top_r].mean() * 100),
            "top_diff": lift[0], "top_lo": lift[1], "top_hi": lift[2]}


def size_text(bss: float) -> str:
    return "by a little" if bss < 5 else ("clearly" if bss < 15 else "by a wide margin")


def verdict(s: dict, fold_wins: int, n_folds: int) -> tuple[str, str]:
    """All the features (gradient boosting) against the distance model, on the unseen days."""
    if n_folds < MIN_FOLDS or s["days"] < MIN_TEST_DAYS:
        return "few", (f"Too little history to judge ({n_folds} test blocks, {s['days']} unseen days; "
                       f"about {MIN_FOLDS} blocks and {MIN_TEST_DAYS} days are needed)")
    if s["bss_lo"] > 0 and fold_wins * 3 >= n_folds * 2:
        return "better", f"Beats distance and volatility alone, {size_text(s['bss'])}"
    if s["bss_hi"] < 0:
        return "worse", "Worse than distance and volatility alone"
    return "unclear", "Adds nothing clear beyond distance and volatility"


def _fold_stats(y: np.ndarray, p: dict, te: np.ndarray) -> dict:
    yf = y.astype(float)
    se = {m: ((p[m][te] - yf) ** 2).mean() for m in ALL}
    return {**{f"auc_{m}": _auc(y, p[m][te]) for m in ALL},
            **{f"bss_{m}": float((1 - se[m] / se["mech"]) * 100) for m in MODELS},
            "bss_mech": float((1 - se["mech"] / se["cells"]) * 100)}


def evaluate(df: pd.DataFrame, fold_days: int = FOLD_DAYS, min_train_days: int = MIN_TRAIN_DAYS,
             max_train_rows: int = MAX_TRAIN_ROWS, seed: int = SEED, progress=None, importance: bool = True) -> dict:
    """Train on the days before each test block, predict the block; the scores pool every block's predictions."""
    rng = np.random.default_rng(seed)
    blocks = folds(df["day"].unique() if len(df) else [], fold_days, min_train_days)
    out = {"folds": [], "fold_days": fold_days, "min_train_days": min_train_days, "max_train_rows": max_train_rows,
           "n_folds": len(blocks)}
    if not blocks:
        n_days = int(df["day"].nunique()) if len(df) else 0
        out["verdict"] = "few"
        out["verdict_text"] = (f"Too little history to judge: {n_days} days, at least {min_train_days + 5} are needed "
                               f"(the first {min_train_days} only train)")
        return out
    X = {"all": df[list(FEATURE_NAMES)].to_numpy(np.float32), "mech": df[list(MECH_FEATURES)].to_numpy(np.float32)}
    y_all = df["broke"].to_numpy(bool)
    day_all = df["day"].to_numpy()
    preds = {m: np.full(len(df), np.nan) for m in ALL}
    tested = np.zeros(len(df), bool)
    last = None
    for f_i, (train_days, test_days) in enumerate(blocks):
        if progress:
            progress(f_i + 1, len(blocks))
        tr = np.flatnonzero(np.isin(day_all, train_days))
        te = np.flatnonzero(np.isin(day_all, test_days))
        if not len(te) or y_all[tr].sum() == 0 or y_all[tr].all():
            continue
        fit = tr if len(tr) <= max_train_rows else np.sort(rng.choice(tr, max_train_rows, replace=False))
        preds["cells"][te] = baseline_probs(df.iloc[tr], df.iloc[te])
        models = make_models(seed)
        for name, model in models.items():
            x = X["mech"] if name == "mech" else X["all"]
            model.fit(x[fit], y_all[fit])
            preds[name][te] = model.predict_proba(x[te])[:, 1]
        tested[te] = True
        y = y_all[te]
        out["folds"].append({"first": str(test_days[0]), "last": str(test_days[-1]), "train_days": len(train_days),
                             "test_days": len(test_days), "train_rows": int(len(tr)), "rows": int(len(te)),
                             "rate": float(y.mean() * 100), **_fold_stats(y, preds, te)})
        last = (models["gbm"], te)
    idx = np.flatnonzero(tested)
    y, days = y_all[idx], day_all[idx]
    p = {m: preds[m][idx] for m in ALL}
    out["test"] = {"rows": int(len(idx)), "days": int(len(np.unique(days))), "rate": float(y.mean() * 100) if len(y) else None,
                   "first": str(days.min()) if len(days) else None, "last": str(days.max()) if len(days) else None}
    out["scores"] = {m: scores(y, p[m], p["mech"], days, rng) for m in MODELS}             # against the distance model
    out["scores_cells"] = {m: scores(y, p[m], p["cells"], days, rng) for m in ("mech", *MODELS)}   # against the cells
    passes = df["passes"].to_numpy(bool)[idx]
    if passes.sum() >= 1000 and 0 < y[passes].sum() < passes.sum():
        q = {m: v[passes] for m, v in p.items()}
        out["scores_passes"] = {**{m: scores(y[passes], q[m], q["mech"], days[passes], rng) for m in MODELS},
                                "mech": scores(y[passes], q["mech"], q["cells"], days[passes], rng)}
    else:
        out["scores_passes"] = None
    wins = {m: sum(1 for f in out["folds"] if f[f"auc_{m}"] is not None and f["auc_mech"] is not None
                   and f[f"auc_{m}"] > f["auc_mech"]) for m in MODELS}
    out["fold_wins"] = wins["gbm"]
    out["fold_wins_logit"] = wins["logit"]
    out["verdict"], out["verdict_text"] = verdict(out["scores"]["gbm"], wins["gbm"], len(out["folds"]))
    dm, dr = _deciles(p["gbm"], rng), _deciles(p["mech"], rng)
    out["deciles"] = [{"rank": d, "n": int((dm == d).sum()), "predicted": float(p["gbm"][dm == d].mean() * 100),
                       "actual": float(y[dm == d].mean() * 100), "ref_actual": float(y[dr == d].mean() * 100)}
                      for d in range(10) if (dm == d).any()]
    dist = df["dist"].to_numpy(float)[idx]
    out["by_dist"] = []
    for lo, hi, label in DIST_BANDS:
        sel = (dist >= lo) & (dist < hi)
        if sel.sum() >= 100:
            out["by_dist"].append({"label": label, "n": int(sel.sum()), "rate": float(y[sel].mean() * 100),
                                   **{f"auc_{m}": _auc(y[sel], p[m][sel]) for m in ALL}})
    out["importance"] = _importance(*last, X["all"], y_all, rng) if importance and last is not None else []
    return out


def _importance(model, te: np.ndarray, X_all: np.ndarray, y_all: np.ndarray, rng) -> list[dict]:
    """How much ranking quality (AUC points) the last block loses when one feature's values are shuffled."""
    from sklearn.inspection import permutation_importance
    pick = te if len(te) <= 40_000 else rng.choice(te, 40_000, replace=False)
    y = y_all[pick]
    if not 0 < y.sum() < len(y):
        return []
    r = permutation_importance(model, X_all[pick], y, scoring="roc_auc", n_repeats=3, random_state=SEED)
    desc = dict(FEATURES)
    rows = [{"feature": f, "text": desc[f], "auc_drop": float(r.importances_mean[i] * 100),
             "sd": float(r.importances_std[i] * 100)} for i, f in enumerate(FEATURE_NAMES)]
    return sorted(rows, key=lambda x: -x["auc_drop"])


def run(store, cfg, start=None, end=None, series_by_symbol=None, fold_days=FOLD_DAYS, min_train_days=MIN_TRAIN_DAYS,
        max_train_rows=MAX_TRAIN_ROWS, progress=None) -> dict:
    t0 = datetime.now()
    df, info = build_dataset(store, cfg, start, end, series_by_symbol,
                             progress=(lambda i, n: progress(f"dataset: {i:,} of {n:,} stocks")) if progress else None)
    res = evaluate(df, fold_days, min_train_days, max_train_rows,
                   progress=(lambda i, n: progress(f"training: block {i} of {n}")) if progress else None)
    res["data"] = info
    res["generated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    res["seconds"] = round((datetime.now() - t0).total_seconds(), 1)
    res["settings"] = {"window": int(cfg.WATCH_OUTCOME_MINUTES), "buffer": float(cfg.BREAKOUT_BUFFER_PCT),
                       "max_dist": float(cfg.WATCH_MAX_DIST_PCT), "interval": int(getattr(cfg, "CANDLE_INTERVAL_MIN", 5))}
    return res


# --------------------------------------------------------------------------- text
def _p(v, d=1) -> str:
    return "—" if v is None else f"{v:.{d}f}%"


def _a(v) -> str:
    return "—" if v is None else f"{v:.3f}"


def text_summary(r: dict) -> str:
    d = r.get("data", {})
    a, b = d.get("period", (None, None))
    lines = [f"Breakout model test, {a} to {b}: {d.get('rows', 0):,} points near a level, {d.get('days', 0)} days, "
             f"{d.get('stocks', 0):,} stocks"]
    if "scores" not in r:
        lines.append(f"  {r['verdict_text']}")
        return "\n".join(lines)
    t, c = r["test"], r["scores_cells"]
    lines.append(f"  Tested on {t['days']} unseen days ({t['first']} to {t['last']}, {len(r['folds'])} blocks): "
                 f"{r['verdict_text']}")
    lines.append(f"  Distance model (distance, volatility, time only): AUC {_a(c['mech']['auc'])}; the report's cells "
                 f"{_a(c['mech']['auc_ref'])}")
    for m, name in MODELS.items():
        s = r["scores"][m]
        lines.append(f"  {name} (all {len(FEATURE_NAMES)} features): AUC {_a(s['auc'])}, removes {s['bss']:+.1f}% of the "
                     f"distance model's error (95% range {s['bss_lo']:+.1f} to {s['bss_hi']:+.1f}); top 10% broke out "
                     f"{s['top']:.1f}% vs {s['top_ref']:.1f}%")
    near = r["by_dist"][0] if r.get("by_dist") else None
    far = r["by_dist"][-1] if r.get("by_dist") else None
    extra = f"; {near['label']} {near['rate']:.0f}%, {far['label']} {far['rate']:.1f}%" if near and far else ""
    lines.append(f"  Any point near a level: {t['rate']:.0f}% broke out within {r['settings']['window']} min{extra}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- HTML
_CSS = wr._CSS + """
.verdict.better { background:var(--good-bg); color:var(--good); }
.cellbar { position:relative; height:18px; min-width:160px; }
.cellbar .track { position:absolute; left:0; right:0; top:3px; height:12px; border-left:1px solid var(--muted); }
.cellbar .bar { position:absolute; left:0; top:3px; height:12px; background:var(--series); border-radius:0 4px 4px 0; }
.cellbar .tick { position:absolute; top:0; height:18px; width:2px; background:var(--text); }
.cellbar .zero { position:absolute; top:0; bottom:0; width:1px; background:var(--muted); }
.cellbar .dot { position:absolute; top:3px; width:12px; height:12px; border-radius:50%; background:var(--series);
  box-shadow:0 0 0 2px var(--panel); transform:translateX(-50%); }
.key { display:inline-flex; align-items:center; gap:6px; margin-right:16px; }
.key i { display:inline-block; width:14px; height:10px; background:var(--series); border-radius:0 3px 3px 0; }
.key b { display:inline-block; width:2px; height:14px; background:var(--text); }
td.bar-cell { width:38%; }
.mono { font-variant-numeric:tabular-nums; }
"""


def _e(s) -> str:
    return html.escape(str(s))


def _bar(value: float, scale: float, tick: float | None = None, title: str = "") -> str:
    pos = lambda x: f"{max(0.0, min(100.0, x / scale * 100)):.2f}%"   # noqa: E731
    t = f'<div class="tick" style="left:{pos(tick)}"></div>' if tick is not None else ""
    return (f'<div class="cellbar" title="{_e(title)}"><div class="track"></div>'
            f'<div class="bar" style="width:{pos(value)}"></div>{t}</div>')


def _dot(value: float, span: float, title: str = "") -> str:
    x = lambda v: (max(-span, min(span, v)) + span) / (2 * span) * 100   # noqa: E731
    return (f'<div class="cellbar" title="{_e(title)}"><div class="zero" style="left:{x(0):.2f}%"></div>'
            f'<div class="dot" style="left:{x(value):.2f}%"></div></div>')


def _verdict_card(r: dict) -> str:
    if "scores" not in r:
        return (f'<div class="card"><div class="kindhead"><h3>The model test</h3><span class="verdict few">Not run</span></div>'
                f'<p>{_e(r["verdict_text"])}.</p></div>')
    s, lg, t, c = r["scores"]["gbm"], r["scores"]["logit"], r["test"], r["scores_cells"]
    nf = len(r["folds"])
    near = r["by_dist"][0] if r.get("by_dist") else None
    far = r["by_dist"][-1] if r.get("by_dist") else None
    mech_line = (f" A stock {near['label']} broke it {near['rate']:.0f}% of the time within {r['settings']['window']} minutes;"
                 f" one {far['label']}, {far['rate']:.1f}%." if near and far else "")
    if r["verdict"] == "better" and s["bss"] < 5:
        go = ("Go to step 2, with low expectations: the gain over distance and volatility is real but small, and a break by "
              f"{r['settings']['buffer']:g}% isn't a profit. Step 2 asks whether a rule-based trade on the model's top picks "
              "would have made money after costs.")
    else:
        go = {"better": "Go: step 2 (what a rule-based trade on the model's top picks would have made after costs) is worth building.",
              "worse": "No-go: the extra features make the predictions worse on days the model hadn't seen.",
              "unclear": "No-go for now: nothing beyond distance and volatility shows up. Re-run it as more history builds up.",
              "few": "Re-run it once more history is stored."}.get(r["verdict"], "")
    row = lambda label, vals: f"<tr><td>{_e(label)}</td>" + "".join(f"<td>{v}</td>" for v in vals) + "</tr>"   # noqa: E731
    table = "".join([
        row("Ranking quality (AUC; 0.5 = a coin)", [_a(c["mech"]["auc_ref"]), _a(c["mech"]["auc"]), _a(s["auc"]), _a(lg["auc"])]),
        row("Prediction error (Brier, lower is better)", [f'{c["mech"]["brier_ref"]:.4f}', f'{c["mech"]["brier"]:.4f}',
                                                         f'{s["brier"]:.4f}', f'{lg["brier"]:.4f}']),
        row("Error removed vs the report cells", ["—", f'{c["mech"]["bss"]:+.1f}%', f'{c["gbm"]["bss"]:+.1f}%', f'{c["logit"]["bss"]:+.1f}%']),
        row("Error removed vs the distance model", ["—", "—", f'{s["bss"]:+.1f}% ({s["bss_lo"]:+.1f} to {s["bss_hi"]:+.1f})',
                                                    f'{lg["bss"]:+.1f}% ({lg["bss_lo"]:+.1f} to {lg["bss_hi"]:+.1f})']),
        row("Top 10% broke out", [f'{c["mech"]["top_ref"]:.1f}%', f'{s["top_ref"]:.1f}%', f'{s["top"]:.1f}%', f'{lg["top"]:.1f}%']),
        row("Blocks ranked better than the distance model", ["—", "—", f'{r["fold_wins"]} of {nf}', f'{r["fold_wins_logit"]} of {nf}']),
    ])
    return f"""<div class="card">
  <div class="kindhead"><h3>All the features against distance and volatility alone</h3><span class="verdict {r['verdict']}">{_e(r['verdict_text'])}</span></div>
  <p class="headline">On <strong>{t['days']} days it had never seen</strong> ({t['first']} to {t['last']}, {nf} blocks), the model with all
    {len(FEATURE_NAMES)} features removed <strong>{s['bss']:+.1f}%</strong> of the prediction error left by the <em>distance model</em>, which knows
    only how far below its level the stock is, how much it moves and the time of day (95% range {s['bss_lo']:+.1f} to {s['bss_hi']:+.1f}).
    It ranked better in <strong>{r['fold_wins']} of {nf}</strong> blocks. Its top 10% broke out <strong>{s['top']:.1f}%</strong> of the time,
    the distance model's top 10% <strong>{s['top_ref']:.1f}%</strong>.</p>
  <p>Most of what can be predicted is <strong>mechanical</strong>: the distance model alone ranks with AUC {_a(c['mech']['auc'])}
    (the report's three distance bands {_a(c['mech']['auc_ref'])}, a coin 0.5).{_e(mech_line)}</p>
  <div class="scroll"><table><thead><tr><th>On the unseen days</th><th>Report cells</th><th>Distance model</th>
    <th>Gradient boosting</th><th>Logistic regression</th></tr></thead><tbody>{table}</tbody></table></div>
  <p class="small muted" style="margin-top:6px">Report cells and the distance model are the yardsticks; gradient boosting and logistic
    regression use all the features.</p>
  <p class="small" style="margin-top:10px"><strong>{_e(go)}</strong></p>
</div>"""


def _mech_card(r: dict) -> str:
    rows = r.get("by_dist") or []
    if not rows:
        return ""
    scale = max(10.0, math.ceil(max(x["rate"] for x in rows) / 10) * 10)
    body = "".join(
        f'<tr><td>{_e(x["label"])}</td><td class="bar-cell">{_bar(x["rate"], scale, None, format(x["rate"], ".1f") + "% broke out")}</td>'
        f'<td>{x["rate"]:.1f}%</td><td>{_a(x["auc_cells"])}</td><td>{_a(x["auc_mech"])}</td><td>{_a(x["auc_gbm"])}</td>'
        f'<td class="muted">{x["n"]:,}</td></tr>' for x in rows)
    return f"""<h2>The mechanical part: distance to the level</h2>
<div class="card">
  <p class="small muted">How often a point broke out by how far below the level it was. Inside each band the AUC columns show how well each
    one still ranks the points: there the distance itself explains less, and the other features have to earn their place.</p>
  <div class="scroll"><table><thead><tr><th>Below the level</th><th class="t">Broke out (0–{scale:.0f}%)</th><th>Broke out</th>
    <th>AUC cells</th><th>AUC distance</th><th>AUC boosting</th><th>Points</th></tr></thead><tbody>{body}</tbody></table></div>
</div>"""


def _tenth(rank: int) -> str:
    return {0: "Top 10%", 9: "Bottom 10%"}.get(rank, f"{rank * 10}–{rank * 10 + 10}%")


def _decile_card(r: dict) -> str:
    rows = r.get("deciles") or []
    if not rows:
        return ""
    scale = max(10.0, math.ceil(max(max(x["actual"], x["ref_actual"]) for x in rows) / 10) * 10)
    body = "".join(
        f'<tr><td>{_tenth(x["rank"])}</td><td class="bar-cell">'
        + _bar(x["actual"], scale, x["ref_actual"],
               f'All features: {x["actual"]:.1f}% broke out; the distance model\'s same tenth: {x["ref_actual"]:.1f}%')
        + f'</td><td>{x["actual"]:.1f}%</td><td>{x["predicted"]:.1f}%</td><td>{x["ref_actual"]:.1f}%</td>'
          f'<td class="muted">{x["n"]:,}</td></tr>'
        for x in rows)
    return f"""<h2>Ranked by the model</h2>
<div class="card">
  <p class="small muted">Every point of the unseen days, sorted by the model's predicted chance and cut into tenths. A useful model has a
    steep staircase: high break rates at the top, low at the bottom. The tick is the same tenth when the distance model does the sorting.
    <em>Predicted</em> next to <em>broke out</em> shows whether its odds can be taken at face value.</p>
  <p class="legendline"><span class="key"><i></i>broke out, ranked with all the features</span><span class="key"><b></b>ranked by the distance model</span></p>
  <div class="scroll"><table><thead><tr><th>Model's rank</th><th class="t">Break rate (0–{scale:.0f}%)</th><th>Broke out</th><th>Predicted</th>
    <th>Distance model's tenth</th><th>Points</th></tr></thead><tbody>{body}</tbody></table></div>
</div>"""


def _fold_card(r: dict) -> str:
    fs = r.get("folds") or []
    if not fs:
        return ""
    span = max(5.0, math.ceil(max(abs(f["bss_gbm"]) for f in fs) / 5) * 5)
    body = "".join(
        f'<tr><td>{f["first"]} to {f["last"]}</td><td>{f["train_days"]}</td><td>{f["test_days"]}</td><td>{f["rows"]:,}</td>'
        f'<td>{f["rate"]:.0f}%</td><td>{_a(f["auc_cells"])}</td><td>{_a(f["auc_mech"])}</td><td>{_a(f["auc_gbm"])}</td>'
        f'<td>{_a(f["auc_logit"])}</td>'
        f'<td class="bar-cell">{_dot(f["bss_gbm"], span, "Error removed vs the distance model: " + format(f["bss_gbm"], "+.1f") + "%")}</td>'
        f'<td>{f["bss_gbm"]:+.1f}%</td></tr>' for f in fs)
    return f"""<h2>Block by block</h2>
<div class="card">
  <p class="small muted">Each block of days was predicted by models trained only on the days before it. A model worth having wins in most
    blocks, not in one lucky stretch. The dot is the error gradient boosting removed against the distance model in that block
    (−{span:.0f} to +{span:.0f}%, the line is 0).</p>
  <div class="scroll"><table><thead><tr><th>Test days</th><th>Trained on (days)</th><th>Days</th><th>Points</th><th>Broke</th>
    <th>AUC cells</th><th>AUC distance</th><th>AUC boosting</th><th>AUC logistic</th><th class="t">Error removed</th><th></th></tr></thead>
    <tbody>{body}</tbody></table></div>
</div>"""


def _importance_card(r: dict) -> str:
    imp = r.get("importance") or []
    if not imp:
        return ""
    scale = max(0.5, max(x["auc_drop"] for x in imp) * 1.1)
    body = "".join(
        f'<tr><td class="t"><code>{_e(x["feature"])}</code></td><td class="t">{_e(x["text"])}</td>'
        f'<td class="bar-cell">{_bar(max(0.0, x["auc_drop"]), scale, None, format(x["auc_drop"], ".2f") + " AUC points")}</td>'
        f'<td>{(x["auc_drop"] if abs(x["auc_drop"]) >= 0.005 else 0.0):+.2f}</td></tr>' for x in imp)
    return f"""<h2>What the model leans on</h2>
<div class="card">
  <p class="small muted">How much ranking quality (AUC points ×100) gradient boosting loses on the last block when one feature's values are
    shuffled. Near 0 = it hardly uses it. Features that move together share the credit, so read this as a rough guide.</p>
  <div class="scroll"><table><thead><tr><th class="t">Feature</th><th class="t">What it is</th><th class="t">Loss when shuffled</th><th></th></tr></thead>
    <tbody>{body}</tbody></table></div>
</div>"""


def _passes_card(r: dict) -> str:
    sp = r.get("scores_passes")
    if not sp:
        return ""
    s, lg, m = sp["gbm"], sp["logit"], sp["mech"]
    return f"""<h2>Only the stocks the app would watch</h2>
<div class="card">
  <p class="small muted">The same unseen days, only the points of stocks that pass the hard filters (the Breakout watch's own stocks):
    {s['n']:,} points, {s['rate']:.0f}% broke out.</p>
  <div class="scroll"><table><thead><tr><th>Filter-passing stocks</th><th>Report cells</th><th>Distance model</th><th>Gradient boosting</th>
    <th>Logistic regression</th></tr></thead><tbody>
    <tr><td>Ranking quality (AUC)</td><td>{_a(m['auc_ref'])}</td><td>{_a(m['auc'])}</td><td>{_a(s['auc'])}</td><td>{_a(lg['auc'])}</td></tr>
    <tr><td>Error removed vs the distance model (95% range)</td><td>—</td><td>—</td><td>{s['bss']:+.1f}% ({s['bss_lo']:+.1f} to {s['bss_hi']:+.1f})</td>
      <td>{lg['bss']:+.1f}% ({lg['bss_lo']:+.1f} to {lg['bss_hi']:+.1f})</td></tr>
    <tr><td>Top 10% broke out</td><td>{m['top_ref']:.1f}%</td><td>{m['top']:.1f}%</td><td>{s['top']:.1f}%</td><td>{lg['top']:.1f}%</td></tr>
  </tbody></table></div>
</div>"""


def render_html(r: dict) -> str:
    d, st = r.get("data", {}), r.get("settings", {})
    a, b = d.get("period", (None, None))
    facts = [(f"{d.get('days', 0)}", "days"), (f"{d.get('stocks', 0):,}", "stocks"), (f"{d.get('rows', 0):,}", "points near a level"),
             (_p(d.get("positive"), 0), "broke out"), (f"{len(r.get('folds', []))}", "test blocks")]
    feats = "".join(f"<li><code>{_e(f)}</code> {_e(t)}</li>" for f, t in FEATURES)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Breakout Model Test</title><style>{_CSS}</style></head>
<body><main>
<h1>Breakout model: does it predict more than the obvious?</h1>
<p class="sub">Step 1 of the breakout model · stored candles {a} to {b} · made {r.get('generated', '')} in {r.get('seconds', 0):g} s</p>
<div class="facts">{"".join(f'<div class="fact"><b>{v}</b><span>{_e(t)}</span></div>' for v, t in facts)}</div>
<div class="note">A model trained on past candles gives <strong>odds, not certainty</strong>: the chance that a stock just under a level
  breaks it within {st.get('window', 10)} minutes. This page checks, on days the model never saw, whether its odds are better than
  the obvious: how close the stock is to its level, how much it moves and the time of day. It's a learning exercise and not a trading result:
  no entries, exits or costs yet, and nothing here places an order.</div>
<h2>The answer</h2>
{_verdict_card(r)}
{_mech_card(r)}
{_decile_card(r)}
{_fold_card(r)}
{_importance_card(r)}
{_passes_card(r)}
<h2>How this is tested</h2>
<div class="card small">
  <ul>
    <li><strong>Points.</strong> Every completed {st.get('interval', 5)}-min candle close from 09:30 to the watch's last time, of a liquid EQ stock
      under a resistance zone at most {st.get('max_dist', 1.5):g}% away (the opening-range high, the previous day's high, the 52-week high
      or today's high so far). <strong>Broke out</strong> = a high in the next {st.get('window', 10)} minutes cleared the level by
      {st.get('buffer', 0.05):g}%.</li>
    <li><strong>Walk-forward.</strong> The days are cut into blocks of {r.get('fold_days', FOLD_DAYS)}; each block is predicted by models trained on
      every day before it (at least {r.get('min_train_days', MIN_TRAIN_DAYS)}, at most {r.get('max_train_rows', MAX_TRAIN_ROWS):,} points sampled
      from them). No day is ever predicted by a model that saw it.</li>
    <li><strong>Yardsticks.</strong> <em>Report cells</em>: the Breakout watch report's matching, the break rate of training points in the
      same distance band (3 bands), volatility third and time of day. <em>Distance model</em>: gradient boosting on only the exact
      distance below the level, the day's average candle range and the time of day. The question is what the other features add to it.</li>
    <li><strong>95% ranges</strong> come from resampling whole days, because stocks on one day move together: 100,000 points from
      40 days are worth far less than 100,000 independent ones.</li>
    <li><strong>Breadth</strong> uses the {d.get('core', 0):,} stocks with 5-min candles for the whole period, so the measure doesn't change
      when more stocks were stored later.</li>
    <li><strong>Limits.</strong> 5-min candles only; today's filters on past days; markets change, so a model that worked last quarter
      can fade. Not in yet: sector strength, news and announcements, the order book.</li>
  </ul>
  <p><strong>Features</strong> (all known at the candle close):</p>
  <ul class="two">{feats}</ul>
</div>
</main></body></html>
"""


def write(r: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(r), encoding="utf-8")
    return path
