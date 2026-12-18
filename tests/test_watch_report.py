"""Breakout watch report (screener/watch_report.py): the signals against similar stocks that had no signal.

The report re-measures everything from the stored 5-min candles, so its pieces are checked against the live
code they copy (watch.nearest_zone, engine.compute_daily_stats), on a hand-made day, and end to end on a small
database with saved signals."""
from __future__ import annotations

import copy
import math
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import config
from screener import watch as w
from screener import watch_report as wr
from screener.engine import compute_daily_stats
from screener.store import MarketStore

D1, D2, D3 = date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 23)


@pytest.fixture
def cfg():
    return SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})


def candles(day: date, rows) -> pd.DataFrame:
    """rows: (hh:mm, open, high, low, close, volume)"""
    idx = pd.DatetimeIndex([datetime.combine(day, time(*map(int, r[0].split(":")))) for r in rows], name="ts")
    return pd.DataFrame([r[1:] for r in rows], columns=["open", "high", "low", "close", "volume"], index=idx, dtype=float)


def random_day(day: date, rng, start=100.0, sd=0.003, volume=1e5, n=75) -> pd.DataFrame:
    idx = pd.date_range(datetime.combine(day, time(9, 15)), periods=n, freq="5min", name="ts")
    close = start * np.exp(np.cumsum(rng.normal(0, sd, n)))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, sd, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, sd, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": np.full(n, volume)}, index=idx)


def random_daily(rng, last: date, n=320, start=100.0, sd=0.015, spread=0.02) -> pd.DataFrame:
    idx = pd.bdate_range(end=pd.Timestamp(last), periods=n, name="ts")
    close = start * np.exp(np.cumsum(rng.normal(0, sd, n)))
    open_ = np.r_[start, close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, spread, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, spread, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": np.full(n, 1e6)}, index=idx)


# --------------------------------------------------------------------------- the pieces against the live code
def test_daily_table_gives_what_compute_daily_stats_gives(cfg):
    daily = random_daily(np.random.default_rng(7), D3, n=420)
    table = wr.daily_table(daily, cfg)
    for day in (D1, D2, D3, date(2026, 6, 15), date(2025, 9, 1)):
        lv, ds = wr.levels_before(table, day), compute_daily_stats(daily, day, cfg)
        assert lv["pdh"] == pytest.approx(ds.pdh) and lv["pdc"] == pytest.approx(ds.pdc)
        assert lv["w52_high"] == pytest.approx(ds.w52_high)
        assert lv["atr_pct"] == pytest.approx(ds.atr_pct)
        assert lv["turnover_cr"] == pytest.approx(ds.avg_turnover_cr)
    first = daily.index[1].date() + timedelta(days=1)                  # one candle before it: too little history
    assert wr.levels_before(table, daily.index[0].date()) is None and wr.levels_before(table, daily.index[1].date()) is None
    assert wr.levels_before(table, first) is not None
    assert wr.daily_table(pd.DataFrame(), cfg).empty


@pytest.mark.parametrize("seed", range(6))
def test_the_zone_is_the_one_nearest_zone_picks(cfg, seed):
    rng = np.random.default_rng(seed)
    c5 = random_day(D1, rng, sd=0.004)
    hi = float(c5["high"].max())
    lv = {"pdh": hi * rng.uniform(0.985, 1.02), "w52_high": None if seed % 3 == 0 else hi * rng.uniform(0.99, 1.03)}
    pts = wr.day_points(c5, lv, cfg)
    or_high = float(c5["high"].iloc[:3].max())
    day_high = c5["high"].cummax()
    assert len(pts["close_t"]) and pts["has"].any() and not pts["has"].all()
    for i, ct in enumerate(pts["close_t"]):
        start = pd.Timestamp(ct) - pd.Timedelta(minutes=5)
        price = float(c5.loc[start, "close"])
        row = {"or_high": or_high, "or_complete": True, "pdh": lv["pdh"], "w52_high": lv["w52_high"],
               "day_high": float(day_high.loc[start])}
        z = w.nearest_zone(row, None, price, cfg)
        assert bool(pts["has"][i]) == (z is not None), str(ct)
        if z is not None:
            assert pts["level"][i] == pytest.approx(z["level"])
            assert w.LEVELS[pts["level_i"][i]][0] == z["level_name"]
            assert pts["dist"][i] == pytest.approx(z["dist"])


# --------------------------------------------------------------------------- one hand-made day
DAY = [  # OR high 100.00 (09:15-09:25); a break at 09:40
    ("09:15", 99.0, 100.0, 98.5, 99.5, 1e5), ("09:20", 99.5, 99.8, 99.0, 99.2, 1e5), ("09:25", 99.2, 99.6, 98.8, 99.0, 1e5),
    ("09:30", 99.0, 99.5, 98.9, 99.4, 1e5), ("09:35", 99.4, 99.9, 99.3, 99.8, 1e5), ("09:40", 99.8, 100.3, 99.7, 100.2, 1e5),
    ("09:45", 100.2, 100.4, 99.9, 100.0, 1e5), ("09:50", 100.0, 100.1, 99.6, 99.7, 1e5), ("09:55", 99.7, 99.9, 99.5, 99.6, 1e5),
]
LV = {"pdh": 101.0, "w52_high": 120.0}


def point(pts, hhmm):
    i = int(np.flatnonzero(pts["close_t"] == np.datetime64(datetime.combine(D1, time(*map(int, hhmm.split(":")))), "m"))[0])
    return {k: v[i] for k, v in pts.items()}


def test_day_points_on_a_hand_made_day(cfg):
    pts = wr.day_points(candles(D1, DAY), LV, cfg)
    assert [str(t)[11:16] for t in pts["close_t"]] == ["09:30", "09:35", "09:40", "09:45", "09:50"]   # 2 candles ahead
    p = point(pts, "09:30")                                    # the 09:25 candle's close, 99.00
    assert p["has"] and p["level"] == 100.0 and w.LEVELS[p["level_i"]][0] == "OR High"   # 100 also the day high
    assert p["dist"] == pytest.approx((100 / 99 - 1) * 100)    # PDH 101 is 2% away, the 52W high far
    assert not p["broke"] and not p["held"]                   # the next two highs 99.5, 99.9
    assert p["best"] == pytest.approx((99.9 / 99 - 1) * 100) and p["worst"] == pytest.approx((98.9 / 99 - 1) * 100)
    assert p["end"] == pytest.approx((99.8 / 99 - 1) * 100)
    assert p["vol"] == pytest.approx(np.mean([1.5 / 99.5, 0.8 / 99.2, 0.8 / 99.0]) * 100)
    assert p["liquid"]
    p = point(pts, "09:35")
    assert p["broke"] and p["held"]                           # 100.30 > 100.05; the 09:40 candle closed at 100.20
    p = point(pts, "09:40")
    assert p["broke"] and not p["held"]                       # the last close 100.00 is not above the level
    p = point(pts, "09:45")                                   # 100.20 is through the OR high: the day high 100.30 next
    assert p["has"] and w.LEVELS[p["level_i"]][0] == "Day high" and p["level"] == 100.3
    assert p["broke"] and not p["held"]                       # 100.40 at 09:45


def test_day_points_gaps_opening_range_liquidity_and_watch_until(cfg):
    rows = [r for r in DAY if r[0] != "09:45"] + [("10:00", 99.6, 99.8, 99.4, 99.5, 1e5)]
    gap = wr.day_points(candles(D1, rows), LV, cfg)
    assert [str(t)[11:16] for t in gap["close_t"]] == ["09:30", "09:35", "09:55"]   # no window across the hole
    late = wr.day_points(candles(D1, DAY[1:]), LV, cfg)          # from 09:20: no opening range
    assert w.LEVELS[point(late, "09:30")["level_i"]][0] == "Day high" and point(late, "09:30")["level"] == 99.8
    thin = wr.day_points(candles(D1, [r[:5] + (100,) for r in DAY]), LV, cfg)
    assert not thin["liquid"].any()                           # Rs 10,000 a candle
    cfg.WATCH_UNTIL = "09:40"
    assert str(wr.day_points(candles(D1, DAY), LV, cfg)["close_t"][-1])[11:16] == "09:40"
    assert wr.day_points(candles(D1, DAY[:2]), LV, cfg) is None


def test_signal_close_is_the_first_close_at_or_after_the_signal():
    t = lambda *a: datetime(2026, 11, 19, *a)                 # noqa: E731
    assert wr.signal_close(t(10, 7, 30)) == np.datetime64("2026-11-19T10:10")
    assert wr.signal_close(t(10, 10, 0)) == np.datetime64("2026-11-19T10:10")
    assert wr.signal_close(t(10, 10, 5)) == np.datetime64("2026-11-19T10:15")
    assert wr.signal_close(t(10, 59, 59)) == np.datetime64("2026-11-19T11:00")


def test_passes_filters(cfg):
    lv = {"pdc": 250.0, "atr_pct": 2.0, "turnover_cr": 12.0}
    assert wr.passes_filters(lv, "EQ", cfg) and wr.passes_filters(lv, None, cfg)
    assert not wr.passes_filters(lv, "BE", cfg)
    assert not wr.passes_filters({**lv, "atr_pct": 1.0}, "EQ", cfg)
    assert not wr.passes_filters(None, "EQ", cfg) and not wr.passes_filters({**lv, "atr_pct": None}, "EQ", cfg)
    cfg.MAX_PRICE, cfg.MIN_AVG_TURNOVER_CR = 200, 0
    assert not wr.passes_filters(lv, "EQ", cfg)
    cfg.MAX_PRICE, cfg.MIN_AVG_TURNOVER_CR = 0, 20
    assert not wr.passes_filters(lv, "EQ", cfg)


# --------------------------------------------------------------------------- matching and the statistics
def samples(n, broke, dist=0.1, vol=1.0, hhmm="10:00", **kw):
    t = np.datetime64(f"2026-11-19T{hhmm}", "m")
    out = {"dist": np.full(n, dist), "vol": np.full(n, vol), "close_t": np.full(n, t), "broke": np.arange(n) < broke,
           "held": np.arange(n) < broke // 2, "best": np.full(n, kw.get("best", 0.5)), "worst": np.full(n, -0.4),
           "end": np.full(n, 0.1)}
    return out


def join(*parts):
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}


def as_list(pts):
    return [{k: v[i] for k, v in pts.items()} for i in range(len(pts["dist"]))]


def test_compare_against_the_matched_cell():
    cuts = (0.5, 1.5)                                          # vol 1.0 = "normal"
    base = wr.Baseline(join(samples(40, 10), samples(200, 180, dist=1.2)), cuts)   # far-away samples don't count
    r = wr.compare(as_list(samples(40, 20, best=0.9)), base)
    assert r["n"] == 40 and r["broke"] == 20 and r["actual"] == 50 and r["expected"] == pytest.approx(25)
    spread = math.sqrt(40 * 0.25 * 0.75) / 40 * 100
    assert r["edge"] == pytest.approx(25) and r["lo"] == pytest.approx(25 - 1.96 * spread)
    assert r["hi"] == pytest.approx(25 + 1.96 * spread)
    assert r["verdict"] == "better" and base.fallbacks == 0
    assert r["held_actual"] == 25 and r["held_expected"] == pytest.approx(12.5)
    assert r["best_actual"] == pytest.approx(0.9) and r["best_expected"] == pytest.approx(0.5)
    assert [b["n"] for b in r["bands"]] == [40, 0, 0] and r["bands"][0]["actual"] == 50 and r["bands"][1]["actual"] is None
    worse = wr.compare(as_list(samples(40, 0)), base)
    assert worse["verdict"] == "worse" and worse["hi"] < 0
    few = wr.compare(as_list(samples(12, 12)), base)
    assert few["verdict"] == "few" and "12" in few["verdict_text"]
    assert wr.compare([], base) == {"n": 0}


def test_a_thin_cell_is_widened():
    cuts = (0.5, 1.5)
    base = wr.Baseline(join(samples(10, 0, vol=0.2), samples(40, 20, vol=2.0), samples(100, 100, hhmm="14:00")), cuts)
    e = base.expect(*wr.cell_of({"dist": 0.1, "vol": 0.2, "close_t": np.datetime64("2026-11-19T10:00")}, cuts))
    assert e["broke"] == pytest.approx(20 / 50) and base.fallbacks == 1           # same distance and time, any volatility
    e = base.expect(*wr.cell_of({"dist": 0.1, "vol": 0.2, "close_t": np.datetime64("2026-11-19T12:30")}, cuts))
    assert e["broke"] == pytest.approx(120 / 150) and base.fallbacks == 2         # then the whole distance band
    assert wr.Baseline(join(samples(5, 1)), cuts).expect(0, 1, 0) is None


def test_cells_bands_terciles_and_time_buckets():
    t = np.array(["2026-11-19T09:30", "2026-11-19T10:30", "2026-11-19T11:59", "2026-11-19T13:30", "2026-11-19T15:10"],
                 dtype="datetime64[m]")
    b, v, tb = wr.cells(np.array([0.0, 0.3, 0.31, 0.75, 1.4]), np.array([0.1, 0.5, 0.6, 1.0, 3.0]), t, (0.5, 1.0))
    assert b.tolist() == [0, 0, 1, 1, 2] and v.tolist() == [0, 1, 1, 2, 2] and tb.tolist() == [0, 1, 1, 3, 3]


# --------------------------------------------------------------------------- end to end
DAYS = (D1, D2, D3)


def make_store(path, with_signals=True) -> tuple[MarketStore, dict]:
    """AAA and CCC: lively random days; BBB: rises to 104 and falls back (away from every level from 11:00);
    FLAT: too quiet for the ATR filter; DDD a BE-series stock."""
    st = MarketStore(str(path))
    syms = {"AAA": "1", "BBB": "2", "CCC": "3", "FLAT": "4", "DDD": "5"}
    st.upsert_instruments(syms)
    rng = np.random.default_rng(42)
    for sym, sid in syms.items():
        daily = random_daily(rng, D3, start=95.0 if sym != "BBB" else 80.0, spread=0.002 if sym == "FLAT" else 0.02,
                             sd=0.001 if sym == "FLAT" else 0.015)
        st.upsert_candles("NSE_EQ", sid, "D", daily)
        for day in DAYS:
            if sym == "BBB" and day == D1:
                c = np.interp(np.arange(75), [0, 15, 21, 75], [96, 104, 100, 100.2])
                c5 = random_day(day, rng, sd=0.0005)
                c5["close"], c5["open"] = c, np.r_[c[0], c[:-1]]
                c5["high"], c5["low"] = np.maximum(c5["open"], c) * 1.0005, np.minimum(c5["open"], c) * 0.9995
            else:
                c5 = random_day(day, rng, start=float(daily["close"].iloc[-1]))
            st.upsert_candles("NSE_EQ", sid, "5", c5)
        st.extend_coverage("NSE_EQ", sid, "5", datetime.combine(D1, time(9, 15)), datetime.combine(D3, time(15, 25)))
    info = {"syms": syms}
    if not with_signals:
        return st, info
    cfg = SimpleNamespace(**{k: getattr(config, k) for k in dir(config) if k.isupper()})
    load = lambda sym, day: st.load_candles("NSE_EQ", syms[sym], "5", datetime.combine(day, time(0)),   # noqa: E731
                                           datetime.combine(day, time(23, 59)))
    table = lambda sym: wr.daily_table(st.load_candles("NSE_EQ", syms[sym], "D", datetime(2025, 1, 1), datetime(2026, 12, 1)), cfg)  # noqa: E731
    sigs, nid = [], 1

    def add(sym, day, kind, ts, level, outcome="no_break", gain=0.3):
        nonlocal nid
        sigs.append({"id": nid, "session_day": str(day), "ts": ts.strftime("%Y-%m-%d %H:%M:%S"), "symbol": sym,
                     "kind": kind, "level_name": "PDH", "zone": "PDH", "level": float(level), "price": float(level) * 0.997,
                     "dist_pct": 0.3, "tests": 2, "window_min": 10, "outcome": outcome, "broke_at": None,
                     "minutes_to_break": 4.0 if outcome == "broke" else None, "max_gain_pct": gain, "max_drop_pct": -0.2})
        nid += 1

    matched = {"coiling": 0, "pressing": 0}
    for sym, day in (("AAA", D1), ("CCC", D1), ("AAA", D2), ("CCC", D2)):
        pts = wr.day_points(load(sym, day), wr.levels_before(table(sym), day), cfg)
        good = [i for i in np.flatnonzero(pts["has"]) if pts["close_t"][i] >= np.datetime64(datetime.combine(day, time(10)))]
        for n, i in enumerate(good[::12][:3]):
            kind = "coiling" if n % 2 == 0 else "pressing"
            t0 = pd.Timestamp(pts["close_t"][i]).to_pydatetime() - timedelta(seconds=150)
            add(sym, day, kind, t0, pts["level"][i], outcome="broke" if pts["broke"][i] else "no_break")
            matched[kind] += 1
    aaa = wr.day_points(load("AAA", D1), wr.levels_before(table("AAA"), D1), cfg)
    i = 60                                                     # 'through': the level is 1% under that close
    add("AAA", D1, "coiling", pd.Timestamp(aaa["close_t"][i]).to_pydatetime() - timedelta(seconds=60), aaa["price"][i] / 1.01,
        outcome="broke")
    bbb = wr.day_points(load("BBB", D1), wr.levels_before(table("BBB"), D1), cfg)
    away = int(np.flatnonzero(~bbb["has"] & (bbb["close_t"] >= np.datetime64(datetime.combine(D1, time(11, 30)))))[0])
    add("BBB", D1, "coiling", pd.Timestamp(bbb["close_t"][away]).to_pydatetime() - timedelta(seconds=90), 104.0)
    add("AAA", D1, "pressing", datetime.combine(D1, time(15, 20)), 100.0, outcome="no_data")     # after WATCH_UNTIL
    add("ZZZ", D1, "coiling", datetime.combine(D1, time(10, 2, 30)), 50.0)                      # not in the database
    add("AAA", D2, "other", datetime.combine(D2, time(10, 2, 30)), 50.0)                         # an unknown kind
    for s in sigs:
        st.insert_watch_signal(s)
    info.update(matched=matched, signals=sigs, aaa=aaa, bbb=bbb, away=away)
    return st, info


def test_build_measures_signals_and_the_rest(tmp_path, cfg):
    st, info = make_store(tmp_path / "m.sqlite")
    r = wr.build(st, cfg, series_by_symbol={"DDD": "BE"})
    assert r["period"] == (str(D1), str(D2)) and r["sessions"] == [str(D1), str(D2)]   # D3 had no signal
    assert r["signals"] == len(info["signals"]) and r["stocks"] == 3                # AAA, BBB, CCC (FLAT, DDD filtered)
    co, pr = r["kinds"]["coiling"], r["kinds"]["pressing"]
    assert co["excluded"] == {"through": 1, "away": 1, "no_candles": 1}
    assert pr["excluded"] == {"through": 0, "away": 0, "no_candles": 1}
    assert co["n"] == info["matched"]["coiling"] and pr["n"] == info["matched"]["pressing"]
    assert co["total"] == info["matched"]["coiling"] + 3 and pr["total"] == info["matched"]["pressing"] + 1
    assert co["verdict"] == "few" and 0 <= co["expected"] <= 100 and co["lo"] <= co["edge"] <= co["hi"]
    assert r["live"]["coiling"]["signals"] == co["total"]
    rows = r["signal_rows"]                                    # every signal of a known kind, newest first
    assert len(rows) == len(info["signals"]) - 1 and [x["day"] for x in rows] == sorted((x["day"] for x in rows), reverse=True)
    status = [x["status"] for x in rows]
    assert status.count("through") == 1 and status.count("away") == 1 and status.count("no_candles") == 2
    assert status.count("compared") == co["n"] + pr["n"]
    away = next(x for x in rows if x["status"] == "away")
    assert away["symbol"] == "BBB" and away["broke"] is None and away["expected"] is None
    done = [x for x in rows if x["status"] == "compared"]
    assert all(0 <= x["expected"] <= 100 and isinstance(x["broke"], bool) for x in done)
    assert sum(x["broke"] for x in done) == co["broke"] + pr["broke"]
    stocks = {d["symbol"]: d for d in r["by_stock"]}
    assert set(stocks) == {"AAA", "BBB", "CCC", "ZZZ"} and r["by_stock"][0]["symbol"] == "AAA"   # most signals first
    aaa = [x for x in rows if x["symbol"] == "AAA"]
    assert stocks["AAA"]["signals"] == len(aaa) and stocks["AAA"]["compared"] == sum(x["status"] == "compared" for x in aaa)
    assert stocks["AAA"]["expected"] == pytest.approx(np.mean([x["expected"] for x in aaa if x["status"] == "compared"]))
    assert stocks["ZZZ"]["compared"] == 0 and stocks["ZZZ"]["actual"] is None and stocks["ZZZ"]["edge"] is None
    assert r["baseline"]["n"] == r["samples"] > 150                              # 3 stocks x 2 days x up to 57
    assert sum(t["n"] for t in r["baseline"]["by_time"]) == r["samples"]
    assert r["vol_cuts"][0] < r["vol_cuts"][1]

    # the minutes after each signal are left out of the no-signal side
    st2, _ = make_store(tmp_path / "plain.sqlite", with_signals=False)
    plain = wr.build(st2, cfg, start=D1, end=D2, series_by_symbol={"DDD": "BE"})
    assert plain["signals"] == 0 and plain["sessions"] == [str(D1), str(D2)]
    lv = {(sym, day): wr.levels_before(wr.daily_table(st.load_candles("NSE_EQ", sid, "D", datetime(2025, 1, 1),
                                                                      datetime(2026, 12, 1)), cfg), day)
          for sym, sid in info["syms"].items() for day in (D1, D2)}
    dropped = 0
    for (sym, day), group in pd.DataFrame(info["signals"]).groupby(["symbol", "session_day"]):
        if sym not in ("AAA", "BBB", "CCC"):
            continue
        day = date.fromisoformat(day)
        pts = wr.day_points(st.load_candles("NSE_EQ", info["syms"][sym], "5", datetime.combine(day, time(0)),
                                            datetime.combine(day, time(23, 59))), lv[(sym, day)], cfg)
        out = np.zeros(len(pts["close_t"]), bool)
        for ts in group["ts"]:
            t0 = np.datetime64(datetime.strptime(ts, "%Y-%m-%d %H:%M:%S"), "m")
            out |= (pts["close_t"] >= t0) & (pts["close_t"] <= t0 + np.timedelta64(15, "m"))
        dropped += int((out & pts["has"] & pts["liquid"]).sum())
    assert dropped > 0 and plain["samples"] - r["samples"] == dropped


def test_report_html_and_text(tmp_path, cfg):
    st, _ = make_store(tmp_path / "m.sqlite")
    r = wr.build(st, cfg)
    page = wr.render_html(r)
    assert "<title>Breakout Watch Report</title>" in page and "Coiling under a level" in page and "Pressing a level" in page
    assert "Too few signals to judge yet" in page and "How often any stock near a level breaks out" in page
    assert "1 had already cleared the level" in page and "1 had moved away" in page
    assert "<h2>By stock</h2>" in page and 'id="sigtable"' in page and 'class="sym" data-sym="AAA"' in page
    assert page.count('<tr data-sym="') == len(r["signal_rows"]) and "Moved away" in page and "Through at the next close" in page
    assert page.count("<script>") == 1 and "fsym" in page
    for bad in ("None", "nan%", "inf"):
        assert bad not in page
    text = wr.text_summary(r)
    assert text.startswith(f"Breakout watch report, {D1} to {D2}: 2 sessions") and "edge" in text
    assert "Most signals: AAA (" in text

    empty, _ = make_store(tmp_path / "plain.sqlite", with_signals=False)
    r0 = wr.build(empty, cfg)
    assert r0["period"] == (str(D3 - timedelta(days=13)), str(D3)) and len(r0["sessions"]) == 3
    page0 = wr.render_html(r0)
    assert "No Breakout watch signals are saved" in page0 and "No comparison" in page0
    assert "<h2>By stock</h2>" not in page0 and 'id="sigtable"' not in page0
    assert "no signal could be compared" in wr.text_summary(r0)


def test_history_watch_report_command(tmp_path, capsys, monkeypatch):
    import history
    st, _ = make_store(tmp_path / "m.sqlite")
    st.close()
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    wl = tmp_path / "watchlist.csv"
    wl.write_text("symbol,series\nDDD,BE\nAAA,EQ\n", encoding="utf-8")
    out = tmp_path / "rep" / "watch.html"
    history.cmd_watch_report(SimpleNamespace(db=str(tmp_path / "m.sqlite"), date_from=None, date_to=None, out=str(out),
                                             watchlist=str(wl), no_open=True))
    assert out.exists() and "Breakout Watch Report" in out.read_text(encoding="utf-8") and not opened
    printed = capsys.readouterr().out
    assert "Breakout watch report, 2026-11-19 to 2026-11-20" in printed and str(out) in printed
    history.cmd_watch_report(SimpleNamespace(db=str(tmp_path / "m.sqlite"), date_from="2026-11-20", date_to="2026-11-20",
                                             out=str(out), watchlist=str(tmp_path / "missing.csv"), no_open=False))
    assert len(opened) == 1 and opened[0].startswith("file://")
    assert "2026-11-20 to 2026-11-20" in capsys.readouterr().out
