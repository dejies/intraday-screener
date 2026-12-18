"""Breakout model, step 1 (screener/breakout_model.py): the dataset, the walk-forward test and its report.

The features must use only what is known at each candle close (checked by changing every later candle), the test
must never predict a day the model trained on, and the scoring must find a real edge where one was planted and
none where there is nothing beyond distance and volatility."""
from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import config
from screener import breakout_model as bm
from screener import watch_report as wr
from screener.store import MarketStore

D1 = date(2026, 11, 19)


@pytest.fixture
def cfg():
    return SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})


def candles(day: date, rows) -> pd.DataFrame:
    idx = pd.DatetimeIndex([datetime.combine(day, time(*map(int, r[0].split(":")))) for r in rows], name="ts")
    return pd.DataFrame([r[1:] for r in rows], columns=["open", "high", "low", "close", "volume"], index=idx, dtype=float)


def random_day(day: date, rng, start=100.0, sd=0.003, volume=1e5, n=75) -> pd.DataFrame:
    idx = pd.date_range(datetime.combine(day, time(9, 15)), periods=n, freq="5min", name="ts")
    close = start * np.exp(np.cumsum(rng.normal(0, sd, n)))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, sd, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, sd, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": rng.uniform(5e4, 2e5, n)}, index=idx)


def random_daily(rng, last: date, n=320, start=100.0, sd=0.015, spread=0.02) -> pd.DataFrame:
    idx = pd.bdate_range(end=pd.Timestamp(last), periods=n, name="ts")
    close = start * np.exp(np.cumsum(rng.normal(0, sd, n)))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, spread, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, spread, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": np.full(n, 1e6)}, index=idx)


LV = {"pdh": 101.0, "pdc": 99.0, "w52_high": 120.0, "atr_pct": 2.5, "turnover_cr": 10.0}
DAY = [  # OR high 100.00 (09:15-09:25); tested again at 09:35 and 09:40
    ("09:15", 99.0, 100.0, 98.5, 99.5, 1e5), ("09:20", 99.5, 99.8, 99.0, 99.2, 1e5), ("09:25", 99.2, 99.6, 98.8, 99.0, 1e5),
    ("09:30", 99.0, 99.5, 98.9, 99.4, 1e5), ("09:35", 99.4, 99.9, 99.3, 99.8, 3e5), ("09:40", 99.8, 99.95, 99.6, 99.7, 1e5),
    ("09:45", 99.7, 99.8, 99.5, 99.6, 1e5), ("09:50", 99.6, 99.7, 99.4, 99.5, 1e5), ("09:55", 99.5, 99.6, 99.3, 99.4, 1e5),
]


def at(pts, hhmm):
    return int(np.flatnonzero(pts["close_t"] == np.datetime64(f"2026-11-19T{hhmm}", "m"))[0])


# --------------------------------------------------------------------------- features
def test_features_on_a_hand_made_day(cfg):
    c5 = candles(D1, DAY)
    pts = wr.day_points(c5, LV, cfg)
    nts = c5.index.values.astype("datetime64[m]")
    nifty = (nts, np.linspace(24000, 24080, len(nts)), 23900.0)
    f = bm.point_features(c5, LV, pts, cfg, 5, nifty)
    i = at(pts, "09:40")                                           # the 09:35 candle's close, 99.80
    assert f["minutes"][i] == 25 and f["dist"][i] == pytest.approx((100 / 99.8 - 1) * 100)
    assert f["lvl_or"][i] == 1 and f["lvl_day"][i] == 0 and f["n_levels"][i] == 2   # OR high + day high, both 100.00
    assert f["day_chg"][i] == pytest.approx((99.8 / 99 - 1) * 100) and f["gap"][i] == pytest.approx(0.0)
    tp = [(r[2] + r[3] + r[4]) / 3 for r in DAY[:5]]
    vol = [r[5] for r in DAY[:5]]
    assert f["vwap_pos"][i] == pytest.approx((99.8 / (np.dot(tp, vol) / sum(vol)) - 1) * 100)
    assert f["range_pos"][i] == pytest.approx((99.8 - 98.5) / (100 - 98.5))
    assert f["ret_15m"][i] == pytest.approx((99.8 / 99.2 - 1) * 100)          # vs the 09:20 close
    assert f["rvol_bar"][i] == pytest.approx(3.0)                              # 3e5 vs 1e5 before
    assert f["tests"][i] == 2                                                   # 09:15 (100.00) and 09:35 (99.90)
    assert f["atr_pct"][i] == 2.5 and f["turnover"][i] == pytest.approx(1.0)
    assert f["pdh_dist"][i] == pytest.approx((101 / 99.8 - 1) * 100)
    expect_val = 10 * 1e7 * 25 / 375
    assert f["rvol_day"][i] == pytest.approx(sum(r[5] * r[4] for r in DAY[:5]) / expect_val)
    assert f["nifty_chg"][i] == pytest.approx((nifty[1][4] / 23900 - 1) * 100)
    assert f["nifty_15m"][i] == pytest.approx((nifty[1][4] / nifty[1][1] - 1) * 100)
    assert f["rel_chg"][i] == pytest.approx(f["day_chg"][i] - f["nifty_chg"][i])
    assert np.isnan(f["squeeze"][at(pts, "09:30")]) and not np.isnan(f["squeeze"][at(pts, "09:45")])
    late = bm.point_features(candles(D1, DAY[1:]), LV, wr.day_points(candles(D1, DAY[1:]), LV, cfg), cfg)
    assert np.isnan(late["gap"]).all() and np.isnan(late["nifty_chg"]).all()  # no 09:15 candle; no NIFTY given


@pytest.mark.parametrize("seed", range(4))
def test_features_only_use_candles_up_to_the_close(cfg, seed):
    rng = np.random.default_rng(seed)
    c5 = random_day(D1, rng, sd=0.004)
    lv = {**LV, "pdh": float(c5["high"].max()) * 0.995, "pdc": float(c5["open"].iloc[0])}
    pts = wr.day_points(c5, lv, cfg)
    f = bm.point_features(c5, lv, pts, cfg)
    cut = 40                                                        # change every candle after the 40th
    later = c5.copy()
    later.iloc[cut + 1:, :4] *= rng.uniform(0.95, 1.05, size=(len(c5) - cut - 1, 1))
    later.iloc[cut + 1:, 4] *= 7
    later["high"] = later[["open", "high", "close"]].max(axis=1)
    later["low"] = later[["open", "low", "close"]].min(axis=1)
    pts2 = wr.day_points(later, lv, cfg)
    f2 = bm.point_features(later, lv, pts2, cfg)
    known = np.asarray(pts["k"]) <= cut
    assert known.sum() > 10 and (np.asarray(pts2["k"])[known] == np.asarray(pts["k"])[known]).all()
    for name in (*bm.FEATURE_NAMES, "slot"):
        if name == "breadth":
            continue
        a, b = np.asarray(f[name])[known], np.asarray(f2[name])[known]
        assert np.allclose(a, b, equal_nan=True), name


# --------------------------------------------------------------------------- folds and scores
def test_folds_never_train_on_the_days_they_test():
    days = [str(date(2026, 1, 1) + timedelta(days=i)) for i in range(103)]
    blocks = bm.folds(days, 20, 60)
    assert [len(te) for _, te in blocks] == [20, 23]                # the 3-day tail joins the last block
    assert [len(tr) for tr, _ in blocks] == [60, 80]
    for tr, te in blocks:
        assert max(tr) < min(te)
    assert sorted(d for _, te in blocks for d in te) == days[60:]
    assert bm.folds(days[:50], 20, 60) == []


def test_scores_find_a_real_edge_and_none_in_noise():
    rng = np.random.default_rng(1)
    n = 60_000
    days = np.repeat([f"d{i:03d}" for i in range(60)], n // 60)
    p_true = rng.uniform(0.02, 0.6, n)
    y = rng.random(n) < p_true
    flat = np.full(n, y.mean())
    good = bm.scores(y, p_true, flat, days, rng)
    assert good["bss"] > 5 and good["bss_lo"] > 0 and good["auc"] > 0.7 and good["auc_ref"] == pytest.approx(0.5)
    assert good["top"] > good["top_ref"] + 20 and good["top_lo"] > 0
    assert bm.verdict(good, 3, 3)[0] == "better"
    same = bm.scores(y, p_true + rng.normal(0, 1e-4, n), p_true, days, rng)
    assert abs(same["bss"]) < 0.5 and same["bss_lo"] < 0 < same["bss_hi"]
    assert bm.verdict(same, 2, 3)[0] == "unclear"
    noisy = bm.scores(y, np.clip(p_true + rng.normal(0, 0.2, n), 0, 1), p_true, days, rng)
    assert noisy["bss_hi"] < 0 and bm.verdict(noisy, 0, 3)[0] == "worse"
    assert bm.verdict(good, 2, 2)[0] == "few"                       # fewer than 3 blocks
    assert bm.size_text(1.7) == "by a little" and bm.size_text(9) == "clearly" and bm.size_text(30) == "by a wide margin"


def synthetic(n_days=100, per_day=400, extra_signal=True, seed=0) -> pd.DataFrame:
    """Points whose break chance depends on the distance (always) and on rvol_bar (when `extra_signal`)."""
    rng = np.random.default_rng(seed)
    n = n_days * per_day
    day_list = [str(date(2026, 1, 1) + timedelta(days=i)) for i in range(n_days)]
    days = np.repeat(day_list, per_day)
    df = pd.DataFrame({f: rng.normal(0, 1, n) for f in bm.FEATURE_NAMES})
    df["dist"] = rng.uniform(-0.05, 1.5, n)
    df["vol"] = rng.uniform(0.1, 1.0, n)
    df["minutes"] = rng.integers(15, 355, n).astype(float)
    df["rvol_bar"] = rng.lognormal(0, 0.6, n)
    logit = 1.5 - 4.0 * df["dist"] + 1.5 * df["vol"] + (1.2 * np.log(df["rvol_bar"]) if extra_signal else 0)
    df["broke"] = rng.random(n) < 1 / (1 + np.exp(-logit))
    df["held"] = df["broke"] & (rng.random(n) < 0.5)
    df["best"], df["worst"], df["end"] = rng.normal(0.2, 0.3, n), rng.normal(-0.2, 0.3, n), rng.normal(0, 0.3, n)
    df["day"], df["symbol"], df["passes"] = days, "SYN", rng.random(n) < 0.5
    df["close_t"] = (pd.to_datetime(df["day"]) + pd.to_timedelta(9 * 60 + 15 + df["minutes"], unit="m")).to_numpy().astype("datetime64[m]")
    return df


def test_evaluate_finds_the_planted_edge():
    pytest.importorskip("sklearn")
    r = bm.evaluate(synthetic(extra_signal=True), fold_days=20, min_train_days=40, max_train_rows=20_000)
    assert r["n_folds"] == 3 and len(r["folds"]) == 3 and r["test"]["days"] == 60
    s = r["scores"]["gbm"]
    assert r["verdict"] == "better" and s["bss_lo"] > 0 and s["auc"] > s["auc_ref"] and r["fold_wins"] == 3
    assert r["scores_cells"]["mech"]["auc"] > r["scores_cells"]["mech"]["auc_ref"] - 0.02     # exact distance >= 3 bands
    assert [x["rank"] for x in r["deciles"]] == list(range(10))
    assert r["deciles"][0]["actual"] > r["deciles"][-1]["actual"]
    assert {x["label"] for x in r["by_dist"]} <= {b[2] for b in bm.DIST_BANDS}
    top = r["importance"][0]
    assert top["feature"] in ("dist", "rvol_bar") and {x["feature"] for x in r["importance"][:3]} >= {"dist", "rvol_bar"}
    assert r["scores_passes"] is not None and r["scores_passes"]["gbm"]["n"] < r["test"]["rows"]


def test_evaluate_finds_nothing_beyond_distance_when_there_is_nothing():
    pytest.importorskip("sklearn")
    r = bm.evaluate(synthetic(extra_signal=False, seed=3), fold_days=20, min_train_days=40, max_train_rows=20_000,
                    importance=False)
    assert r["verdict"] in ("unclear", "worse") and r["scores"]["gbm"]["bss_lo"] < 1.0
    assert r["importance"] == []


def test_evaluate_with_too_little_history():
    r = bm.evaluate(synthetic(n_days=30, per_day=50), fold_days=20, min_train_days=60)
    assert r["verdict"] == "few" and "30 days" in r["verdict_text"] and "scores" not in r
    page = bm.render_html({**r, "data": {"period": ("2026-01-01", "2026-01-30"), "rows": 1500, "days": 30, "stocks": 1}})
    assert "Not run" in page and "<title>Breakout Model Test</title>" in page


# --------------------------------------------------------------------------- dataset and command, end to end
DAYS = [date(2026, 11, 2) + timedelta(days=i) for i in range(30) if (date(2026, 11, 2) + timedelta(days=i)).weekday() < 5]


def make_store(path) -> MarketStore:
    st = MarketStore(str(path))
    syms = {"AAA": "1", "BBB": "2", "CCC": "3", "FLAT": "4", "DDD": "5"}
    st.upsert_instruments(syms)
    st.upsert_instruments({"NIFTY 50": "13"}, segment="IDX_I")
    rng = np.random.default_rng(5)
    for sym, sid in {**syms, "NIFTY 50": "13"}.items():
        seg = "IDX_I" if sym == "NIFTY 50" else "NSE_EQ"
        daily = random_daily(rng, DAYS[-1], start=24000.0 if seg == "IDX_I" else 100.0,
                             spread=0.002 if sym == "FLAT" else 0.02, sd=0.001 if sym == "FLAT" else 0.015)
        st.upsert_candles(seg, sid, "D", daily)
        for day in DAYS:
            prev = daily[daily.index < pd.Timestamp(day)]["close"].iloc[-1]
            st.upsert_candles(seg, sid, "5", random_day(day, rng, start=float(prev)))
        st.extend_coverage(seg, sid, "5", datetime.combine(DAYS[0], time(9, 15)), datetime.combine(DAYS[-1], time(15, 25)))
    return st


def test_build_dataset(tmp_path, cfg):
    st = make_store(tmp_path / "m.sqlite")
    df, info = bm.build_dataset(st, cfg, series_by_symbol={"DDD": "BE"})
    assert info["days"] == len(DAYS) and info["stocks"] == 4 and info["core"] == 5           # core: DDD's candles count too
    assert set(df["symbol"].astype(str)) == {"AAA", "BBB", "CCC", "FLAT"}                    # DDD is BE
    assert not df.loc[df["symbol"] == "FLAT", "passes"].any() and df.loc[df["symbol"] == "AAA", "passes"].all()
    assert set(bm.FEATURE_NAMES) <= set(df.columns) and set(bm.LABELS) <= set(df.columns)
    assert df["breadth"].between(0, 1).all() and df["nifty_chg"].notna().mean() > 0.9         # DDD counts in the breadth
    assert df["day"].is_monotonic_increasing
    # the rows and labels are the report's decision points of each stock-day
    one = df[(df["symbol"] == "AAA") & (df["day"] == str(DAYS[3]))]
    c5 = st.load_candles("NSE_EQ", "1", "5", datetime.combine(DAYS[3], time(0)), datetime.combine(DAYS[3], time(23, 59)))
    lv = wr.levels_before(wr.daily_table(st.load_candles("NSE_EQ", "1", "D", datetime(2025, 1, 1), datetime(2026, 12, 31)), cfg), DAYS[3])
    pts = wr.day_points(c5, lv, cfg)
    keep = pts["has"] & pts["liquid"]
    assert len(one) == keep.sum() and (one["broke"].to_numpy() == pts["broke"][keep]).all()
    assert np.allclose(one["dist"], pts["dist"][keep])


def test_model_test_command(tmp_path, capsys, monkeypatch):
    pytest.importorskip("sklearn")
    import history
    make_store(tmp_path / "m.sqlite").close()
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    out = tmp_path / "models" / "test.html"
    history.cmd_model_test(SimpleNamespace(db=str(tmp_path / "m.sqlite"), date_from=None, date_to=None, fold_days=5,
                                           min_train_days=10, max_train_rows=50_000, out=str(out),
                                           watchlist=str(tmp_path / "none.csv"), no_open=True))
    page = out.read_text(encoding="utf-8")
    assert "<title>Breakout Model Test</title>" in page and "The mechanical part" in page and "Block by block" in page
    for bad in ("None", "nan%", "inf"):
        assert bad not in page
    printed = capsys.readouterr().out
    assert "Breakout model test" in printed and "Distance model" in printed and str(out) in printed and not opened
