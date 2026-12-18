"""Intraday signal scanner: candles, indicators, RVOL, relative strength, qualification, scoring, the database
tables, the stock universe, its settings and the service's checks. No Dhan, no NSE, no network: the database is
in memory, the index lists are files written here and the screener is a stand-in (FakeEngine)."""
from __future__ import annotations

import copy
import json
import threading
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import config
from screener import indicators as ind
from screener import settings as st
from screener.relative_strength import SectorBenchmark
from screener.signal_scanner.candles import (CandleSource, aggregate, follows, last_complete_start,
                                             sessions_needed)
from screener.signal_scanner.config import IntradayScannerConfig
from screener.signal_scanner.engine import CandleEval, IntradayScannerEngine, RelativeVolumeEngine
from screener.signal_scanner.patterns import DIRECTION, SPAN, Pattern
from screener.signal_scanner.qualification import (CONFIRMED, DEVELOPING, SignalQualificationService,
                                                   ema_alignment, macd_status)
from screener.signal_scanner.relative_strength import RelativeStrengthEngine, quadrant, rs_values
from screener.signal_scanner.repository import IntradaySignalRepository
from screener.signal_scanner.scoring import SignalScoringService
from screener.signal_scanner.service import IntradayScannerService, MarketData
from screener.signal_scanner.universe import build_universe, load_indices, read_constituents
from screener.store import SCHEMA_VERSION, MarketStore

DAY = date(2026, 12, 18)            # a Friday
PREV = date(2026, 12, 17)


def ns(**over):
    c = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    for k, v in over.items():
        setattr(c, k, v)
    return c


def at(hm: str, day: date = DAY) -> datetime:
    parts = [int(x) for x in hm.split(":")]
    return datetime.combine(day, time(*parts))


def five_min(day: date, start="09:15", end="15:30", price=100.0, step=0.05, volume=1000.0) -> pd.DataFrame:
    idx = pd.date_range(at(start, day), at(end, day) - timedelta(minutes=5), freq="5min")
    o = price + step * np.arange(len(idx))
    c = o + step
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.2, "low": np.minimum(o, c) - 0.2, "close": c,
                         "volume": volume}, index=idx)


def one_min(start: datetime, end: datetime, price=105.0, volume=10.0):
    ts = pd.date_range(start, end, freq="1min")
    n = len(ts)
    o = np.full(n, price)
    return ts.to_numpy(), o, o + 0.1, o - 0.1, o + 0.05, np.full(n, volume)


# =========================================================================== candles
def test_aggregate_anchors_at_the_open_and_cuts_the_last_candle_at_the_close():
    sub = five_min(DAY)
    sub["volume"] = np.arange(len(sub)) + 1.0
    extra = pd.DataFrame({"open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0], "close": [1.0, 1.0],
                          "volume": [9e9, 9e9]}, index=[at("09:10"), at("15:30")])     # pre-open, after the close
    h = aggregate(pd.concat([sub, extra]).sort_index(), 60)
    assert [t.strftime("%H:%M") for t in h.index] == ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    first = h.iloc[0]
    assert first["open"] == sub["open"].iloc[0] and first["close"] == sub["close"].iloc[11]
    assert first["high"] == sub["high"].iloc[:12].max() and first["low"] == sub["low"].iloc[:12].min()
    assert first["volume"] == sub["volume"].iloc[:12].sum() and first["n"] == 12
    assert pd.Timestamp(h["end"].iloc[0]) == pd.Timestamp(at("10:15"))
    assert pd.Timestamp(h["end"].iloc[-1]) == pd.Timestamp(at("15:30")) and h["n"].iloc[-1] == 3   # 15:15-15:30
    assert h["volume"].sum() == sub["volume"].sum()                                    # nothing outside the session
    assert (len(aggregate(sub, 5)), len(aggregate(sub, 15)), len(aggregate(sub, 30))) == (75, 25, 13)
    assert aggregate(sub.iloc[:0], 60).empty


def test_follows_links_session_slots_and_breaks_on_a_missing_candle():
    idx = pd.DatetimeIndex([at("14:15", PREV), at("15:15", PREV), at("09:15"), at("10:15"), at("12:15")])
    assert follows(idx, 60).tolist() == [False, True, True, True, False]                # 11:15 missing
    monday = date(2026, 12, 21)
    assert follows(pd.DatetimeIndex([at("15:15"), at("09:15", monday)]), 60).tolist() == [False, True]   # weekend
    assert follows(pd.DatetimeIndex([at("14:15", PREV), at("09:15")]), 60).tolist() == [False, False]   # 15:15 missing


@pytest.mark.parametrize("now,tf,settle,want", [
    ("13:20", 60, 0, "12:15"), ("13:20", 15, 0, "13:00"), ("13:20", 30, 0, "12:45"), ("13:20", 5, 0, "13:15"),
    ("10:14", 60, 0, None), ("10:15", 60, 0, "09:15"), ("15:29", 60, 0, "14:15"), ("15:40", 60, 0, "15:15"),
    ("13:15:03", 60, 5, "11:15"), ("13:15:06", 60, 5, "12:15"),
])
def test_last_complete_start(now, tf, settle, want):
    got = last_complete_start(at(now), tf, settle)
    assert (got.strftime("%H:%M") if got else None) == want


def test_no_candle_on_a_weekend_and_history_sizes():
    assert last_complete_start(datetime(2026, 12, 19, 13, 0), 60) is None
    assert sessions_needed(60, 20) == 39          # EMA 200 on 7 candles a day
    assert sessions_needed(5, 20) == sessions_needed(15, 20) == sessions_needed(30, 20) == 22   # the RVOL baseline


def _store_with_today(end="12:15", cov_to=None):
    store = MarketStore(":memory:")
    sub = five_min(DAY, end=end, volume=500.0)
    store.upsert_candles("NSE_EQ", "11", "5", sub)
    store.extend_coverage("NSE_EQ", "11", "5", at("09:15"), cov_to or at(end) + timedelta(minutes=1))
    return store, sub


def test_today_merges_the_database_and_the_feed_completed_candles_only():
    store, sub = _store_with_today()                                      # 5-min candles to 12:10, fetched 12:16
    bars = one_min(at("11:20"), at("13:20"))                              # the feed; 13:20 still forming
    src = CandleSource(store, lambda sym: bars)
    df, info = src.today("AAA", "11", 60, DAY, at("13:20:30"))
    assert [t.strftime("%H:%M") for t in df.index] == ["09:15", "10:15", "11:15", "12:15"]   # 13:15 not complete
    assert df.loc[at("11:15"), "volume"] == 12 * 500.0                    # from the database
    assert df.loc[at("12:15"), "volume"] == 60 * 10.0                     # from the feed, 12:15-13:14
    assert df.loc[at("12:15"), "open"] == pytest.approx(105.0)
    assert info["coverage"] == [("09:15", "13:20")] and info["from_open"]
    m15, _ = src.today("AAA", "11", 15, DAY, at("13:20:30"))
    assert m15.index[-1] == pd.Timestamp(at("13:00")) and len(m15) == 16
    # the feed keeps only ~2 hours: once its early bars are gone, the candles already built stay
    later = one_min(at("12:40"), at("13:50"))
    src.bars_fn = lambda sym: later
    df2, _ = src.today("AAA", "11", 60, DAY, at("13:50:30"))
    assert at("12:15") in df2.index and df2.loc[at("12:15"), "volume"] == 600.0


@pytest.mark.parametrize("tf", [5, 15, 60])
def test_the_candle_found_is_the_candle_the_scanner_waits_for(tf):
    """Right after a candle closes (within the settle time) the data must not offer it yet: the latest completed
    candle in the data and `last_complete_start` agree at every second around a close."""
    store, _ = _store_with_today(end="12:15")
    for now in [at("13:15") + timedelta(seconds=s) for s in (0, 2, 4, 5, 6, 30, 59)]:
        bars = one_min(at("11:20"), now.replace(second=0))               # the feed, its last bar forming
        src = CandleSource(store, lambda sym, b=bars: b)
        df, _ = src.today("AAA", "11", tf, DAY, now, settle=5)
        assert df.index[-1].to_pydatetime() == last_complete_start(now, tf, 5), (tf, now)


def test_a_candle_not_fully_covered_is_a_gap_not_a_guess():
    store, _ = _store_with_today()                                        # the database to 12:15
    src = CandleSource(store, lambda sym: one_min(at("12:40"), at("13:20")))   # the feed only from 12:40
    df, info = src.today("AAA", "11", 60, DAY, at("13:20:30"))
    assert [t.strftime("%H:%M") for t in df.index] == ["09:15", "10:15", "11:15"]    # 12:15 half missing
    assert info["coverage"] == [("09:15", "12:15"), ("12:40", "13:20")]
    # the database's last fetch was mid-candle: that candle isn't final, minus the settle time
    store2, _ = _store_with_today(end="10:30", cov_to=at("10:30:03"))
    df3, _ = CandleSource(store2).today("AAA", "11", 15, DAY, at("10:40"))
    assert df3.index[-1] == pd.Timestamp(at("10:00"))                     # 10:15-10:30 fetched 3 s after: not yet
    assert CandleSource(MarketStore(":memory:")).today("AAA", "11", 60, DAY, at("13:20"))[0].empty


class FakeHistoryClient:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def intraday_candles(self, sid, start, end, interval, segment, instrument):
        self.calls.append((sid, start, end, interval, segment, instrument))
        if self.fail:
            raise RuntimeError("429 too many requests")


def test_history_from_the_database_and_a_fetch_only_when_switched_on():
    store = MarketStore(":memory:")
    for d in (date(2026, 12, 15), date(2026, 12, 16), PREV):
        store.upsert_candles("NSE_EQ", "11", "5", five_min(d))
    store.extend_coverage("NSE_EQ", "11", "5", at("09:15", date(2026, 12, 15)), at("15:30", PREV))
    src = CandleSource(store)                                             # no client: never a request
    h = src.history("11", 60, DAY)
    assert len(h) == 21 and h.index.max() == pd.Timestamp(at("15:15", PREV)) and "11" in src.history_short
    client = FakeHistoryClient()
    src2 = CandleSource(store, history_client=client)
    src2.history("11", 60, DAY)
    src2.history("11", 60, DAY)                                           # cached
    src2.history("11", 15, DAY)                                           # same stock and day: no second fetch
    assert len(client.calls) == 1 and client.calls[0][3:] == (5, "NSE_EQ", "EQUITY")
    bad = CandleSource(store, history_client=FakeHistoryClient(fail=True))
    assert len(bad.history("11", 60, DAY)) == 21 and bad.fetch_errors == 1   # carries on with what is stored


# =========================================================================== indicators via the screener's engine
def sixty_min_frame(sessions=40, last_slot_volume=3000.0, seed=3):
    """60-min candles of `sessions` trading days to DAY 12:15 (completed), slot 12:15 trading 1000 every day."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end=DAY, periods=sessions)
    idx = [pd.Timestamp(datetime.combine(d.date(), time(9, 15))) + pd.Timedelta(hours=k) for d in days for k in range(7)]
    idx = [t for t in idx if not (t.date() == DAY and t.hour >= 13)]      # today up to the 12:15 candle
    n = len(idx)
    c = 100 + np.cumsum(rng.normal(0.05, 0.6, n))
    o = c - rng.normal(0, 0.4, n)
    df = pd.DataFrame({"open": o, "high": np.maximum(o, c) + rng.random(n) * 0.5,
                       "low": np.minimum(o, c) - rng.random(n) * 0.5, "close": c,
                       "volume": rng.integers(500, 2000, n).astype(float)}, index=pd.DatetimeIndex(idx))
    df.loc[df.index.hour == 12, "volume"] = 1000.0
    df.loc[df.index[-1], "volume"] = last_slot_volume
    df["end"] = df.index + pd.Timedelta(minutes=60)
    return df


def test_indicators_are_the_screeners_own_on_the_scanner_candle_size():
    cfg = ns()
    scfg = IntradayScannerConfig.from_cfg(cfg)
    eng = IntradayScannerEngine(cfg, scfg, source=None)
    df = sixty_min_frame()
    ev = eng.evaluate_frame("AAA", "1", 60, df, follows(df.index, 60))
    close, high, low = df["close"], df["high"], df["low"]
    m = ind.macd(close, cfg.MACD_FAST, cfg.MACD_SLOW, cfg.MACD_SIGNAL)
    d = ind.dmi(high, low, close, cfg.DMI_PERIOD)
    assert ev.ind["macd"] == pytest.approx(m["macd"].iloc[-1])
    assert ev.ind["macd_signal"] == pytest.approx(m["signal"].iloc[-1])
    assert ev.ind["macd_hist"] == pytest.approx(m["hist"].iloc[-1])
    assert ev.ind["rsi"] == pytest.approx(ind.rsi(close, cfg.RSI_PERIOD).iloc[-1])
    assert ev.ind["adx"] == pytest.approx(d["adx"].iloc[-1])
    assert ev.ind["plus_di"] == pytest.approx(d["plus_di"].iloc[-1])
    assert ev.ind["minus_di"] == pytest.approx(d["minus_di"].iloc[-1])
    for p in (9, 20, 50, 200):
        assert ev.ind[f"ema{p}"] == pytest.approx(ind.ema(close, p).iloc[-1]), p
    # RVOL: the 12:15 candle against the 12:15 candles of the previous 20 sessions (1000 each)
    assert ev.ind["candle_rvol"] == pytest.approx(3.0) and ev.ind["rvol_sessions"] == 20
    assert ev.ind["vwap"] is not None
    assert ev.candle == pd.Timestamp(at("12:15")) and ev.label == "12:15-13:15" and ev.close == close.iloc[-1]
    # the app's own settings are untouched (the scanner works on a copy), and follow Settings changes
    assert cfg.CANDLE_INTERVAL_MIN == config.CANDLE_INTERVAL_MIN and cfg.EMA_PERIODS == config.EMA_PERIODS
    cfg.RSI_PERIOD = 7
    assert eng.indicator_cfg(60).RSI_PERIOD == 14
    eng.refresh_cfg()
    assert eng.indicator_cfg(60).RSI_PERIOD == 7 and eng.indicator_cfg(60).CANDLE_INTERVAL_MIN == 60


def test_rvol_needs_enough_sessions_and_reads_the_chosen_measure():
    cfg = ns()
    eng = IntradayScannerEngine(cfg, IntradayScannerConfig.from_cfg(cfg), source=None)
    short = sixty_min_frame(sessions=6)                                   # 5 past sessions < RVOL_MIN_SESSIONS
    ev = eng.evaluate_frame("AAA", "1", 60, short, follows(short.index, 60))
    assert ev.ind["candle_rvol"] is None and ev.ind["macd"] is not None
    rv = RelativeVolumeEngine("candle", 2.5)
    assert rv.value({"candle_rvol": 3.0, "rvol": 1.2}) == 3.0 and rv.passes({"candle_rvol": 3.0})
    assert rv.passes({"candle_rvol": 2.4}) is False and rv.passes({"candle_rvol": None}) is None
    assert RelativeVolumeEngine("day", 2.5).value({"candle_rvol": 3.0, "rvol": 1.2}) == 1.2


# =========================================================================== qualification and scoring
BULL_IND = {"macd": 1.2, "macd_signal": 0.8, "macd_hist": 0.4, "macd_cross": None, "rsi": 62.0, "adx": 28.0,
            "plus_di": 30.0, "minus_di": 15.0, "ema9": 103.0, "ema20": 102.0, "ema50": 100.0, "ema200": 95.0,
            "candle_rvol": 3.2, "rvol": 1.8}
BEAR_IND = {"macd": -1.2, "macd_signal": -0.8, "macd_hist": -0.4, "macd_cross": "bearish", "rsi": 38.0, "adx": 31.0,
            "plus_di": 14.0, "minus_di": 31.0, "ema9": 97.0, "ema20": 98.0, "ema50": 100.0, "ema200": 104.0,
            "candle_rvol": 2.8, "rvol": 1.5}
BULL_LIVE, BEAR_LIVE = {"ltp": 105.0, "vwap": 103.0}, {"ltp": 95.0, "vwap": 97.0}


def evaluation(patterns=("Bullish Engulfing",), base=None, sym="AAA", candle=None, **over) -> CandleEval:
    ind_ = {**(base or BULL_IND), **over}
    pats = [Pattern(n, DIRECTION[n], 40, SPAN[n], 104.0) for n in patterns]
    c = pd.Timestamp(candle or at("12:15"))
    end = min(c + pd.Timedelta(minutes=60), pd.Timestamp(datetime.combine(c.date(), time(15, 30))))   # cut at the close
    return CandleEval(sym, "1", 60, c, end.to_pydatetime(), 104.0, pats, ind_)


def rs_of(day=(1.3, 0.5, 0.3), m60=(0.4, 0.2, 0.1), d5=(2.0, 1.0, 0.5)) -> dict:
    keys = ("vs_nifty", "vs_sector", "sector_vs_nifty")
    return {"periods": {"60m": dict(zip(keys, m60)), "day": dict(zip(keys, day)), "5d": dict(zip(keys, d5))},
            "sector": "IT", "benchmark": "NIFTY IT"}


def neg(t):
    return tuple(None if v is None else -v for v in t)


def scfg_with(**settings) -> IntradayScannerConfig:
    return IntradayScannerConfig.from_cfg(ns(**{f"SIGNAL_SCANNER_{k.upper()}": v for k, v in settings.items()}))


def judge(ev, live, rs, direction="bullish", **settings):
    s = scfg_with(**settings)
    q = SignalQualificationService(s).qualify(direction, ev, live, rs)
    sc = SignalScoringService(s)
    return q, sc.score(q), sc.category(sc.score(q))


def test_a_bullish_signal_with_every_condition_is_confirmed_and_scores_100():
    q, score, cat = judge(evaluation(), BULL_LIVE, rs_of())
    assert q.status == CONFIRMED and q.missing == [] and q.pattern.name == "Bullish Engulfing"
    assert (score, cat) == (100, "Strong")
    assert {c.key for c in q.conditions} == {"pattern", "rvol", "macd", "rsi", "adx", "di", "vwap", "ema",
                                             "rs_nifty", "rs_sector"}


def test_the_bearish_rules_are_the_mirror_image():
    ev = evaluation(("Evening Star", "Bearish Marubozu"), base=BEAR_IND)
    rs = rs_of(neg((1.3, 0.5, 0.3)), neg((0.4, 0.2, 0.1)), neg((2.0, 1.0, 0.5)))
    q, score, cat = judge(ev, BEAR_LIVE, rs, "bearish")
    assert q.status == CONFIRMED and score == 100 and q.pattern.name == "Evening Star"
    assert judge(ev, BEAR_LIVE, rs, "bullish")[0].status is None          # no bullish pattern: nothing bullish
    # a bearish pattern on bullish readings is at most a developing setup
    q2, _, _ = judge(evaluation(("Bearish Engulfing",)), BULL_LIVE, rs_of(), "bearish")
    assert q2.status == DEVELOPING and {c.key for c in q2.missing} >= {"macd", "rsi", "di", "vwap", "rs_nifty"}


def test_developing_needs_the_pattern_and_the_volume_and_lists_what_is_missing():
    q, score, _ = judge(evaluation(rsi=45.0), BULL_LIVE, rs_of())
    assert q.status == DEVELOPING and [c.key for c in q.missing] == ["rsi"] and score == 90
    assert "RSI" in q.missing[0].label and "> 50" in q.missing[0].need
    assert judge(evaluation(candle_rvol=1.4), BULL_LIVE, rs_of())[0].status is None        # weak volume: nothing
    assert judge(evaluation(candle_rvol=None), BULL_LIVE, rs_of())[0].status is None       # unknown volume: nothing
    assert judge(evaluation(("Doji", "Inside Bar")), BULL_LIVE, rs_of())[0].status is None  # neutral only


def test_missing_data_is_never_a_pass():
    q, score, _ = judge(evaluation(), BULL_LIVE, None)                    # no relative strength yet
    assert q.status == DEVELOPING and {c.key for c in q.missing} == {"rs_nifty", "rs_sector"}
    assert all(c.passed is None and "no data" in c.value for c in q.missing) and score == 80
    q2, _, _ = judge(evaluation(macd=None, macd_hist=None, adx=None), {"ltp": 105.0, "vwap": None}, rs_of())
    assert {c.key for c in q2.missing} == {"macd", "adx", "vwap"} and q2.status == DEVELOPING


def test_macd_modes():
    fresh = dict(macd_mode="fresh_cross")
    assert judge(evaluation(), BULL_LIVE, rs_of(), **fresh)[0].status == DEVELOPING      # above, but no fresh cross
    assert judge(evaluation(macd_cross="bullish"), BULL_LIVE, rs_of(), **fresh)[0].status == CONFIRMED
    zero = dict(macd_mode="signal_and_zero")
    assert judge(evaluation(macd=-0.2, macd_signal=-0.6, macd_hist=0.4), BULL_LIVE, rs_of(), **zero)[0].status == DEVELOPING
    assert judge(evaluation(), BULL_LIVE, rs_of(), **zero)[0].status == CONFIRMED
    assert macd_status({"macd": 1.0, "macd_signal": 0.5, "macd_cross": None}) == "Bullish"
    assert macd_status({"macd": 1.0, "macd_signal": 0.5, "macd_cross": "bullish"}) == "Fresh bullish cross"
    assert macd_status({"macd": None}) is None


def test_partial_points_outside_the_preferred_rsi_and_adx_ranges():
    assert judge(evaluation(rsi=75.0), BULL_LIVE, rs_of())[1] == 95       # overbought: passes, half its points
    assert judge(evaluation(adx=22.0), BULL_LIVE, rs_of())[1] == 95       # trend, not yet a strong one
    q, score, _ = judge(evaluation(adx=18.0), BULL_LIVE, rs_of())
    assert q.status == DEVELOPING and [c.key for c in q.missing] == ["adx"] and score == 90
    q, score, _ = judge(evaluation(plus_di=12.0), BULL_LIVE, rs_of())     # -DI on top: ADX earns nothing
    assert [c.key for c in q.missing] == ["di"] and score == 90
    # the worst a confirmed signal can do with the default weights: EMA mixed, RSI and ADX partial = 80 (Strong)
    q, score, cat = judge(evaluation(rsi=75.0, adx=22.0, ema9=101.0), BULL_LIVE, rs_of())
    assert q.status == CONFIRMED and (score, cat) == (80, "Strong")


def test_optional_and_required_conditions_follow_the_settings():
    below = {"ltp": 102.0, "vwap": 103.0}
    assert judge(evaluation(), below, rs_of())[0].status == DEVELOPING
    q, score, _ = judge(evaluation(), below, rs_of(), vwap_required=False)
    assert q.status == CONFIRMED and score == 90
    assert judge(evaluation(), {"ltp": 103.5, "vwap": 103.0}, rs_of(), vwap_buffer_pct=1.0)[0].status == DEVELOPING
    mixed = evaluation(ema9=101.0)
    assert judge(mixed, BULL_LIVE, rs_of())[0].status == CONFIRMED                       # optional: points only
    assert judge(mixed, BULL_LIVE, rs_of(), ema_mode="mandatory")[0].status == DEVELOPING
    no_sector = rs_of(day=(1.3, None, None))
    assert judge(evaluation(), BULL_LIVE, no_sector)[0].status == DEVELOPING
    assert judge(evaluation(), BULL_LIVE, no_sector, rs_sector_required=False)[0].status == CONFIRMED
    # RS "all": the hour, the day and five days must all agree
    weak_hour = rs_of(m60=(-0.1, 0.2, 0.1))
    assert judge(evaluation(), BULL_LIVE, weak_hour)[0].status == CONFIRMED
    assert judge(evaluation(), BULL_LIVE, weak_hour, rs_period="all")[0].status == DEVELOPING
    assert judge(evaluation(), BULL_LIVE, rs_of(day=(0.4, 0.2, 0.1)), rs_nifty_min=0.5)[0].status == DEVELOPING


def test_scoring_weights_and_bands():
    s = scfg_with(weights={k: 0 for k in ("pattern", "rvol", "macd", "rsi", "adx", "vwap", "ema", "rs_nifty",
                                          "rs_sector")} | {"pattern": 10})
    q = SignalQualificationService(s).qualify("bullish", evaluation(rsi=45.0), BULL_LIVE, rs_of())
    assert SignalScoringService(s).score(q) == 100                        # only the pattern counts here
    zero = scfg_with(weights={"pattern": 0, "rvol": 0, "macd": 0, "rsi": 0, "adx": 0, "vwap": 0, "ema": 0,
                              "rs_nifty": 0, "rs_sector": 0})
    assert SignalScoringService(zero).score(q) == 0
    sc = SignalScoringService(scfg_with())
    assert [sc.category(x) for x in (100, 80, 79, 65, 64, 0)] == ["Strong", "Strong", "Moderate", "Moderate", "Weak", "Weak"]


def test_ema_alignment():
    assert ema_alignment(BULL_IND) == "bullish" and ema_alignment(BEAR_IND) == "bearish"
    assert ema_alignment({**BULL_IND, "ema9": 101.0}) == "mixed" and ema_alignment({"ema9": 1.0}) is None
    assert ema_alignment({**BULL_IND, "ema200": 101.0}, require_200=True) == "mixed"
    assert ema_alignment(BULL_IND, require_200=True) == "bullish"


# =========================================================================== relative strength
def _daily(store, segment, sid, closes):
    days = pd.bdate_range(end=PREV, periods=len(closes))
    df = pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes, "volume": 1.0},
                      index=pd.DatetimeIndex(days))
    store.upsert_candles(segment, sid, "D", df)


def test_relative_strength_over_the_hour_the_day_and_five_sessions():
    store = MarketStore(":memory:")
    _daily(store, "NSE_EQ", "1", [90, 100, 101, 102, 103, 104])           # 5 sessions back: 100
    _daily(store, "IDX_I", "13", [9000, 10000, 10050, 10100, 10150, 10200])   # NIFTY 50: 10000
    _daily(store, "IDX_I", "99", [30000, 32000, 32100, 32200, 32300, 32400])  # NIFTY IT: 32000
    sector_map = {"IT": SectorBenchmark("IT", "index", "NIFTY IT", "99")}
    rows = {"AAA": {"ltp": 110.0, "sector": "IT", "ret": {"60m": 0.5, "day": 1.0}, "sector_ret": {"60m": 0.3, "day": 0.6},
                    "vs_sector": {"60m": 0.2, "day": 0.4}, "sector_rs": {"60m": 0.1, "day": 0.3}}}
    rs = RelativeStrengthEngine(store, sector_map, "13").compute(
        [("AAA", "1")], rows, DAY, {"60m": 0.2, "day": 0.3}, 10200.0, {"99": 33600.0})["AAA"]
    p = rs["periods"]
    assert p["60m"]["vs_nifty"] == pytest.approx(0.3) and p["day"]["vs_nifty"] == pytest.approx(0.7)
    assert p["day"]["vs_sector"] == 0.4 and p["day"]["sector_vs_nifty"] == 0.3
    assert p["5d"]["stock"] == pytest.approx(10.0) and p["5d"]["nifty"] == pytest.approx(2.0)
    assert p["5d"]["sector"] == pytest.approx(5.0)
    assert p["5d"]["vs_nifty"] == pytest.approx(8.0) and p["5d"]["vs_sector"] == pytest.approx(5.0)
    assert p["5d"]["sector_vs_nifty"] == pytest.approx(3.0) and rs["benchmark"] == "NIFTY IT"
    assert quadrant(rs, "day") == "Strong Stock / Strong Sector"
    assert rs_values(rs, "all", "vs_nifty") == [pytest.approx(0.3), pytest.approx(0.7), pytest.approx(8.0)]


def test_a_sector_without_an_index_uses_the_median_of_its_scanned_stocks():
    store = MarketStore(":memory:")
    _daily(store, "IDX_I", "13", [10000] * 6)
    uni, rows = [], {}
    for i, (sym, now) in enumerate((("A1", 102.0), ("A2", 104.0), ("A3", 110.0))):
        _daily(store, "NSE_EQ", str(i + 1), [100.0] * 6)
        uni.append((sym, str(i + 1)))
        rows[sym] = {"ltp": now, "sector": "AUTO", "ret": {}, "sector_ret": {}, "vs_sector": {}, "sector_rs": {}}
    eng = RelativeStrengthEngine(store, {}, "13", min_members=3)
    out = eng.compute(uni, rows, DAY, {}, 10000.0, {})
    assert out["A3"]["periods"]["5d"]["sector"] == pytest.approx(4.0)                # median of 2, 4, 10
    assert out["A3"]["periods"]["5d"]["vs_sector"] == pytest.approx(6.0)
    assert out["A1"]["benchmark"] == "median of the sector's stocks"
    two = RelativeStrengthEngine(store, {}, "13", min_members=3).compute(uni[:2], rows, DAY, {}, 10000.0, {})
    assert two["A1"]["periods"]["5d"]["vs_sector"] is None                           # too few to be a sector
    assert quadrant(two["A1"], "day") is None and quadrant({"periods": {"day": {"vs_nifty": -1, "sector_vs_nifty": 2}}},
                                                           "day") == "Weak Stock / Strong Sector"


# =========================================================================== the database
def test_the_tables_exist_and_records_are_never_duplicated():
    store = MarketStore(":memory:")
    assert SCHEMA_VERSION >= 11
    tables = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
    assert {"candlestick_patterns", "intraday_signals", "patterns_by_key", "signals_by_key"} <= tables
    repo = IntradaySignalRepository(store, now_fn=lambda: at("12:16"))
    p = {"symbol": "AAA", "pattern_name": "Hammer", "direction": "bullish", "timeframe": 60,
         "candle_timestamp": at("11:15"), "reference_price": 101.5, "detail": {}}
    assert repo.save_patterns([p, {**p, "pattern_name": "Doji", "direction": "neutral"}]) == 2
    assert repo.save_patterns([p]) == 0 and repo.save_patterns([{**p, "timeframe": 15}]) == 1
    assert [r["pattern_name"] for r in repo.patterns(DAY.isoformat(), 60)] == ["Doji", "Hammer"]
    sig = {"symbol": "AAA", "company_name": "Alpha Ltd", "direction": "bullish", "pattern_name": "Hammer",
           "timeframe": 60, "ltp": 102.0, "rvol": 3.1, "macd": 1.0, "macd_signal": 0.5, "rsi": 61.0, "adx": 27.0,
           "plus_di": 30.0, "minus_di": 14.0, "vwap": 101.0, "ema_alignment": "bullish", "rs_nifty": 1.2,
           "rs_sector": 0.4, "rs_detail": {"period": "day"}, "signal_score": 100, "signal_category": "Strong",
           "candle_timestamp": at("11:15"), "signal_timestamp": at("12:16"), "session_day": DAY.isoformat()}
    assert repo.save_signal(sig) is True and repo.save_signal({**sig, "ltp": 103.0}) is False
    assert repo.save_signal({**sig, "direction": "bearish", "symbol": "BBB"}) is True
    assert len(repo.history(DAY.isoformat())) == 2
    h = repo.history(DAY.isoformat(), direction="bullish", symbol="aaa")
    assert len(h) == 1 and h[0]["ltp"] == 102.0 and h[0]["rs_detail"] == {"period": "day"}
    assert repo.days() == [{"day": DAY.isoformat(), "bullish": 1, "bearish": 1}]
    assert repo.saved_keys(DAY.isoformat()) == {("AAA", "bullish", 60, "2026-12-18 11:15:00"): "2026-12-18 12:16:00",
                                                ("BBB", "bearish", 60, "2026-12-18 11:15:00"): "2026-12-18 12:16:00"}
    assert IntradaySignalRepository(None).save_signal(sig) is False and IntradaySignalRepository(None).history() == []


def test_an_existing_database_gains_the_tables_and_keeps_its_data(tmp_path):
    path = tmp_path / "market.sqlite"
    old = MarketStore(path)
    old.upsert_candles("NSE_EQ", "11", "5", five_min(PREV))
    with old.conn:
        old.conn.execute("DROP TABLE candlestick_patterns")
        old.conn.execute("DROP TABLE intraday_signals")
        old.conn.execute("UPDATE meta SET value = '10' WHERE key = 'schema_version'")
    old.close()
    new = MarketStore(path)                                               # the app's next start
    assert new.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
    assert len(new.load_candles("NSE_EQ", "11", "5", at("09:00", PREV), at("16:00", PREV))) == 75
    assert IntradaySignalRepository(new).save_patterns([{"symbol": "AAA", "pattern_name": "Doji", "direction": "neutral",
                                                         "timeframe": 60, "candle_timestamp": at("11:15")}]) == 1


# =========================================================================== the universe
HEADER = "Company Name,Industry,Symbol,Series,ISIN Code\n"


def write_list(path, rows):
    path.write_text(HEADER + "".join(f"{c},{i},{s},{ser},INE{n:07d}\n" for n, (c, i, s, ser) in enumerate(rows)))
    return path


def test_universe_is_deduplicated_and_only_listed_equity_shares(tmp_path):
    n500 = write_list(tmp_path / "ind_nifty500list.csv", [("Alpha Ltd.", "IT", "AAA", "EQ"), ("Beta Ltd.", "Auto", "BBB", "EQ"),
                                                          ("Gamma Ltd.", "IT", "CCC", "EQ"), ("Eps Ltd.", "IT", "EEE", "BE")])
    mid = write_list(tmp_path / "ind_niftymidcap150list.csv", [("Beta Ltd.", "Auto", "BBB", "EQ"), ("Delta Ltd.", "FMCG", "DDD", "EQ")])
    lists = {"NIFTY 500": read_constituents(n500), "NIFTY MIDCAP 150": read_constituents(mid)}
    ids = {"AAA": "1", "BBB": "2", "CCC": "3", "EEE": "5"}
    uni, meta, counts = build_universe(lists, ids, {"CCC": "BE"})
    assert uni == [("AAA", "1"), ("BBB", "2")]
    assert meta["BBB"]["indices"] == ["NIFTY 500", "NIFTY MIDCAP 150"] and meta["AAA"]["company"] == "Alpha Ltd."
    assert counts == {"listed": 5, "no_security_id": 1, "series": 2}


def test_index_lists_download_fall_back_to_the_saved_copy_or_skip(tmp_path):
    write_list(tmp_path / "ind_nifty500list.csv", [("Alpha Ltd.", "IT", "AAA", "EQ")])

    def ok(dest, sources):
        return {k: dest / v[1] for k, v in sources.items()}

    def down(dest, sources):
        raise OSError("offline")

    found, notes = load_indices(["NIFTY 500"], tmp_path, ok)
    assert [r["symbol"] for r in found["NIFTY 500"]] == ["AAA"] and notes == []
    found, notes = load_indices(["NIFTY 500", "NIFTY SMALLCAP 250", "NIFTY 9999"], tmp_path, down)
    assert list(found) == ["NIFTY 500"]
    assert "using the copy saved" in notes[0] and "no saved copy" in notes[1] and "unknown index" in notes[2]


# =========================================================================== settings
def test_settings_validate_apply_live_and_feed_the_config():
    cfg = ns()
    defaults = st.capture_defaults(cfg)
    assert "Signal scanner" in st.GROUPS and "SIGNAL_SCANNER_ENABLED" in st.BY_KEY
    bad = st.apply(cfg, {"SIGNAL_SCANNER_MODERATE_SCORE": 90}, defaults, [])
    assert bad["errors"] and cfg.SIGNAL_SCANNER_MODERATE_SCORE == 65                 # moderate above strong
    assert st.apply(cfg, {"SIGNAL_SCANNER_TIMEFRAMES": [7]}, defaults, [])["errors"]
    assert st.apply(cfg, {f"SIGNAL_SCANNER_WEIGHTS.{k}": 0 for k in cfg.SIGNAL_SCANNER_WEIGHTS}, defaults, [])["errors"]
    assert st.apply(cfg, {"SIGNAL_SCANNER_ADX_MIN": 30, "SIGNAL_SCANNER_ADX_STRONG": 25}, defaults, [])["errors"]
    ok = st.apply(cfg, {"SIGNAL_SCANNER_TIMEFRAMES": [60, 15], "SIGNAL_SCANNER_RVOL_MIN": 3.0,
                        "SIGNAL_SCANNER_WEIGHTS.ema": 0}, defaults, [])
    assert not ok["errors"] and not ok["restart"]                                     # all live: no app restart
    s = IntradayScannerConfig.from_cfg(cfg)
    assert s.timeframes == (15, 60) and s.rvol_min == 3.0 and SignalScoringService(s).total == 90
    assert st.overrides(cfg, defaults) == {"SIGNAL_SCANNER_TIMEFRAMES": [15, 60], "SIGNAL_SCANNER_RVOL_MIN": 3.0,
                                           "SIGNAL_SCANNER_WEIGHTS.ema": 0}


def test_config_snapshot_normalises_and_knows_what_needs_a_restart():
    s = scfg_with(timeframes=(7, 60, 15, 15), patterns=("Hammer", "Nope"), refresh_seconds=0.1)
    assert s.timeframes == (15, 60) and s.patterns == ("Hammer",) and s.refresh_seconds == 1.0
    assert scfg_with(timeframes=()).timeframes == (60,)
    base = scfg_with()
    assert base.needs_restart(scfg_with(timeframes=(5,))) and base.needs_restart(scfg_with(universe=("NIFTY 50",)))
    assert not base.needs_restart(scfg_with(rvol_min=4.0)) and base.changed(scfg_with(rvol_min=4.0)) == {"rvol_min"}
    pub = base.public()
    assert pub["all_timeframes"] == [5, 15, 30, 60] and pub["timeframes"] == [60] and len(pub["all_patterns"]) == 16
    assert "DHAN" not in json.dumps(pub)


# =========================================================================== the service
class FakeEngine:
    """The parts of ScreenerEngine the scanner reads (MarketData)."""

    def __init__(self, store, now: datetime, rows: list[dict], ids: dict[str, str]):
        self.store, self.lock = store, threading.RLock()
        self.ids, self.series, self.rows = dict(ids), {}, rows
        self.nifty_ret, self.bench, self.index_ltp, self.sector_map = {"60m": 0.1, "day": 0.2}, {"ltp": 24000.0}, {}, {}
        self.clock = {"t": now}
        self.client = SimpleNamespace(now=lambda: self.clock["t"])

    def _watch_bars(self, sym):
        return None

    def row(self, sym):
        return next(r for r in self.rows if r["symbol"] == sym)


def live_row(sym, ltp, vwap, day_ret, vs_sector, sector_rs, sector="IT"):
    return {"symbol": sym, "ltp": ltp, "vwap": vwap, "chg_pct": day_ret, "sector": sector, "company": None,
            "ret": {"60m": day_ret / 2, "day": day_ret}, "sector_ret": {"60m": 0.1, "day": day_ret - vs_sector},
            "vs_sector": {"60m": vs_sector / 2, "day": vs_sector}, "sector_rs": {"60m": sector_rs, "day": sector_rs}}


STOCKS = [("Alpha Ltd.", "IT", "AAA", "EQ"), ("Beta Ltd.", "IT", "BBB", "EQ"), ("Gamma Ltd.", "IT", "CCC", "EQ"),
          ("Dear Ltd.", "IT", "DEAR", "EQ"), ("Nop Ltd.", "IT", "NOP", "EQ")]
IDS = {"AAA": "1", "BBB": "2", "CCC": "3", "DEAR": "4", "NOP": "5"}


def market_rows():
    return [live_row("AAA", 105.0, 103.0, 1.5, 0.5, 0.3), live_row("BBB", 205.0, 203.0, 1.2, 0.4, 0.3),
            live_row("CCC", 95.0, 97.0, -1.5, -0.5, -0.3), live_row("DEAR", 1500.0, 1490.0, 1.0, 0.2, 0.3),
            {**live_row("NOP", 50.0, 49.0, 1.0, 0.2, 0.3), "ltp": None}]


# what each stock's latest candle shows (the candle itself is set to the one being checked)
EVALS = {"AAA": (("Bullish Engulfing",), BULL_IND, {}), "BBB": (("Hammer",), BULL_IND, {"rsi": 45.0}),
         "CCC": (("Three Black Crows",), BEAR_IND, {}), "DEAR": (("Bullish Marubozu",), BULL_IND, {}),
         "NOP": (("Bullish Marubozu",), BULL_IND, {})}


@pytest.fixture
def fake_evals(monkeypatch):
    """Replaces the candle evaluation (tested above) so the service's own logic is tested on its own."""
    state = {"evals": copy.deepcopy(EVALS), "calls": [], "fail": set(), "stale": set()}

    def evaluate(self, sym, sid, tf, day, now):
        state["calls"].append((sym, tf))
        if sym in state["fail"]:
            raise ValueError(f"bad candles for {sym}")
        target = last_complete_start(now, tf, self.scfg.settle_seconds)
        if sym in state["stale"]:
            target -= timedelta(minutes=tf)                               # its data doesn't reach the candle yet
        pats, base, over = state["evals"][sym]
        return evaluation(pats, base=base, sym=sym, candle=target, **over)

    monkeypatch.setattr(IntradayScannerEngine, "evaluate", evaluate)
    return state


def scanner_parts(tmp_path, now=None, **settings):
    """(FakeEngine, cfg, index downloader) for a service or the plugin, the index list written to tmp_path."""
    write_list(tmp_path / "ind_nifty500list.csv", STOCKS)
    store = MarketStore(":memory:")
    eng = FakeEngine(store, now or at("13:20"), market_rows(), IDS)
    cfg = ns(SIGNAL_SCANNER_UNIVERSE=("NIFTY 500",), **{f"SIGNAL_SCANNER_{k.upper()}": v for k, v in settings.items()})

    def downloader(dest, sources):
        return {k: tmp_path / v[1] for k, v in sources.items()}

    return eng, cfg, downloader


def make_service(tmp_path, eng=None, **settings):
    e, cfg, dl = scanner_parts(tmp_path, **settings)
    eng = eng or e
    repo = IntradaySignalRepository(eng.store, now_fn=lambda: eng.clock["t"])
    svc = IntradayScannerService(MarketData(eng), cfg, IntradayScannerConfig.from_cfg(cfg), repo,
                                 sources_dir=tmp_path, index_downloader=dl)
    svc.initialize(threading.Event())
    return svc, eng, cfg, repo


def keys(svc):
    return {k: [r["key"] for r in v] for k, v in svc.snapshot()["lists"].items()}


def test_service_lists_confirmed_and_developing_and_saves_each_signal_once(tmp_path, fake_evals):
    svc, eng, cfg, repo = make_service(tmp_path)
    svc.cycle()
    assert keys(svc) == {"bull": ["AAA|60|bullish"], "bear": ["CCC|60|bearish"], "dev_bull": ["BBB|60|bullish"],
                         "dev_bear": []}
    st_ = svc.status()
    assert st_["universe"]["size"] == 5 and st_["eligible"] == 3                     # DEAR ≥ ₹1000, NOP no price
    assert st_["last_candle"] == {"60": "12:15"} and st_["evaluated"] == {"60": 3} and st_["counts"]["bull"] == 1
    a = svc.snapshot()["lists"]["bull"][0]
    assert (a["score"], a["category"], a["pattern"], a["candle"], a["time"]) == (100, "Strong", "Bullish Engulfing",
                                                                                 "12:15-13:15", "13:20:00")
    assert a["company"] == "Alpha Ltd." and a["rs_nifty"] == pytest.approx(1.3) and a["rs_sector"] == 0.5
    assert a["quadrant"] == "Strong Stock / Strong Sector" and a["vwap_diff_pct"] == pytest.approx((105 / 103 - 1) * 100)
    assert a["macd"] == "Bullish" and a["ema"] == "bullish" and a["ema200"] == "above 200" and a["missing"] == []
    b = svc.snapshot()["lists"]["dev_bull"][0]
    assert b["missing"] == ["RSI: 45.0 (needs > 50)"] and b["score"] == 90
    saved = repo.history(DAY.isoformat())
    assert sorted((s["symbol"], s["direction"], s["candle_timestamp"]) for s in saved) == [
        ("AAA", "bullish", "2026-12-18 12:15:00"), ("CCC", "bearish", "2026-12-18 12:15:00")]
    assert st_["patterns_saved"] == 3 and len(repo.patterns(DAY.isoformat(), 60)) == 3
    # nothing changed: same revision, nothing saved again
    rev = svc.snapshot()["rev"]
    eng.clock["t"] = at("13:20:05")
    svc.cycle()
    assert svc.snapshot()["rev"] == rev and len(repo.history(DAY.isoformat())) == 2
    assert fake_evals["calls"].count(("AAA", 60)) == 1                               # the candle is checked once
    # a live value changed: a new revision for the window, still one record
    eng.row("AAA")["ltp"] = 106.0
    svc.cycle()
    assert svc.snapshot()["rev"] == rev + 1 and len(repo.history(DAY.isoformat())) == 2


def test_after_a_restart_a_signal_keeps_its_first_time_and_isnt_saved_again(tmp_path, fake_evals):
    svc, eng, cfg, repo = make_service(tmp_path)
    svc.cycle()
    eng.clock["t"] = at("13:40")
    svc2, *_ = make_service(tmp_path, eng=eng)
    svc2.cycle()
    assert len(repo.history(DAY.isoformat())) == 2
    assert svc2.snapshot()["lists"]["bull"][0]["time"] == "13:20:00"
    assert svc2.snapshot()["lists"]["dev_bull"][0]["time"] == "13:40:00"             # setups aren't saved


def test_thresholds_apply_from_the_next_check(tmp_path, fake_evals):
    svc, eng, cfg, repo = make_service(tmp_path)
    svc.cycle()
    cfg.SIGNAL_SCANNER_RVOL_MIN = 5.0
    svc.apply_config(IntradayScannerConfig.from_cfg(cfg))
    svc.cycle()
    assert keys(svc) == {"bull": [], "bear": [], "dev_bull": [], "dev_bear": []}     # volume no longer enough
    cfg.SIGNAL_SCANNER_RVOL_MIN, cfg.SIGNAL_SCANNER_MIN_SCORE = 2.5, 95
    svc.apply_config(IntradayScannerConfig.from_cfg(cfg))
    svc.cycle()
    assert keys(svc)["dev_bull"] == [] and keys(svc)["bull"] == ["AAA|60|bullish"]  # BBB (90) hidden
    cfg.SIGNAL_SCANNER_MAX_PRICE = 0.0                                               # no price limit
    svc.apply_config(IntradayScannerConfig.from_cfg(cfg))
    svc.cycle()
    assert "DEAR|60|bullish" in keys(svc)["bull"] and svc.status()["eligible"] == 4


def test_outside_the_session_signals_show_but_are_not_saved(tmp_path, fake_evals):
    svc, eng, cfg, repo = make_service(tmp_path, eng=scanner_parts(tmp_path, now=at("16:00"))[0])
    svc.cycle()
    assert keys(svc)["bull"] == ["AAA|60|bullish"] and svc.snapshot()["lists"]["bull"][0]["candle"] == "15:15-15:30"
    assert repo.history() == [] and svc.snapshot()["in_session"] is False


def test_one_bad_stock_never_stops_the_scan_and_late_data_is_retried(tmp_path, fake_evals):
    fake_evals["fail"].add("BBB")
    fake_evals["stale"].add("CCC")
    svc, eng, cfg, repo = make_service(tmp_path)
    svc.cycle()
    st_ = svc.status()
    assert st_["errors"] == 1 and "BBB" in st_["last_error"] and st_["waiting"] == 2
    assert keys(svc)["bull"] == ["AAA|60|bullish"] and keys(svc)["bear"] == []
    calls = len(fake_evals["calls"])
    svc.cycle()                                                                       # within the pause: not again
    assert len(fake_evals["calls"]) == calls
    fake_evals["stale"].clear()
    svc.request_refresh()                                                             # "Refresh": everyone again
    svc.cycle()
    assert keys(svc)["bear"] == ["CCC|60|bearish"] and svc.status()["waiting"] == 1   # BBB still failing


def test_a_new_session_reloads_the_universe_and_starts_afresh(tmp_path, fake_evals):
    svc, eng, cfg, repo = make_service(tmp_path)
    svc.cycle()
    eng.clock["t"] = datetime(2026, 12, 21, 10, 20)                                  # Monday
    svc.cycle()
    assert str(svc.universe_day) == "2026-12-21" and svc.status()["last_candle"] == {"60": "09:15"}
    assert svc.snapshot()["lists"]["bull"][0]["candle"] == "09:15-10:15"
    assert {d["day"] for d in repo.days()} == {"2026-12-18", "2026-12-21"}
    svc.close()
    assert not svc.evals and not svc.done


def test_the_service_needs_the_database(tmp_path):
    eng = FakeEngine(None, at("13:20"), [], {})
    with pytest.raises(RuntimeError, match="candle database"):
        IntradayScannerService(MarketData(eng), ns(), IntradayScannerConfig(), IntradaySignalRepository(None))
