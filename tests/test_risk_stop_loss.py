"""Swing points and the five stop-loss strategies, each for BUY and SELL, with their reasons not to be used."""
import numpy as np
import pytest

from screener.risk_management.analysis import build_structure, find_swings
from screener.risk_management.config import RiskManagementConfig
from screener.risk_management.engine import StopLossEngine
from screener.risk_management.models import Rejection, Side
from screener.risk_management.stop_loss import STOP_LOSS_STRATEGIES, create_stop_loss
from tests.risk_helpers import built, ctx, made, path, session, yesterday

BUY, SELL = Side.BUY, Side.SELL


def calc(key, c):
    return create_stop_loss(key).calculate(c)


# ---------------------------------------------------------------- swings
def test_swings_need_their_confirming_candles_and_never_change_later():
    df = path((0, 100), (10, 104), (20, 101), (30, 106))
    atr = np.full(len(df), 1.0)
    h, lo = df["high"].to_numpy(), df["low"].to_numpy()
    sw = find_swings(h, lo, atr)
    assert [(s.kind, s.index) for s in sw if s.index in (10, 20)] == [("high", 10), ("low", 20)] and sw[0].confirmed == sw[0].index + 3
    assert not [s for s in find_swings(h[:13], lo[:13], atr[:13]) if s.index == 10]      # two candles after: not yet
    assert [s for s in find_swings(h[:14], lo[:14], atr[:14]) if s.index == 10]          # the third confirms it
    for n in range(14, len(df)):                                                         # no look-ahead at any point
        part = find_swings(h[:n], lo[:n], atr[:n])
        assert part == [s for s in sw if s.confirmed < n]


def test_small_wiggles_are_not_swings():
    df = path((0, 100), (5, 100.2), (10, 100), (15, 100.2), (20, 100), wick=0.01)
    assert find_swings(df["high"], df["low"], np.full(21, 1.0)) == []


# ---------------------------------------------------------------- A: swing
def test_swing_stop_is_behind_the_last_confirmed_swing():
    s = made(swings=[("low", 20, 97.0, 1.0), ("high", 25, 101.5, 1.0), ("low", 30, 98.5, 0.8)])
    r = calc("swing", ctx(s))
    assert r.price == pytest.approx(98.25) and "98.50" in r.reason                       # 0.25 ATR below
    assert calc("swing", ctx(s, buffer_mode="percent", buffer_pct=0.2)).price == pytest.approx(98.3)
    r = calc("swing", ctx(s, SELL))
    assert r.price == pytest.approx(101.75)


def test_invalid_swings_are_rejected():
    assert "no confirmed swing low" in calc("swing", ctx(made())).reason
    above = made(swings=[("low", 20, 100.5, 1.0)], low=np.full(40, 100.6))
    assert "wrong side" in calc("swing", ctx(above)).reason
    low = np.full(40, 99.7)
    low[35] = 98.0
    assert "broken" in calc("swing", ctx(made(swings=[("low", 20, 98.5, 1.0)], low=low))).reason


# ---------------------------------------------------------------- B: VWAP
def test_vwap_stop_only_when_vwap_is_relevant():
    assert calc("vwap", ctx(made(vwap=99.0))).price == pytest.approx(98.75)
    assert calc("vwap", ctx(made(vwap=101.0, vwap_slope=-0.1), SELL)).price == pytest.approx(101.25)
    assert "not relevant" in calc("vwap", ctx(made(vwap=96.0))).reason                   # 4 ATR away
    assert "below VWAP" in calc("vwap", ctx(made(vwap=101.0))).reason
    assert "against" in calc("vwap", ctx(made(vwap=99.0, vwap_slope=-0.5))).reason
    assert isinstance(calc("vwap", ctx(made(vwap=None))), Rejection)


# ---------------------------------------------------------------- C: EMA (period, value, slope in ATR, share of closes above)
def test_ema_stop_uses_the_ema_that_carries_the_trend():
    s = made(emas=[(9, 99.9, 0.6, 0.6), (20, 99.0, 0.5, 1.0), (50, 97.0, 0.3, 1.0)])
    r = calc("ema", ctx(s))
    assert "EMA 20" in r.reason and "aligned" in r.reason and r.price == pytest.approx(98.75)   # 9: too near, not held
    down = made(emas=[(9, 100.8, -0.6, 0.1), (20, 101.5, -0.4, 0.0), (50, 103.0, -0.2, 0.0)])
    assert "EMA 9" in calc("ema", ctx(down, SELL)).reason
    flat = made(emas=[(9, 99.0, -0.1, 1.0), (20, 98.8, 0.4, 0.4)])
    assert isinstance(calc("ema", ctx(flat)), Rejection)                                  # against the trade / not holding
    assert "not enough candles" in calc("ema", ctx(made())).reason


# ---------------------------------------------------------------- D: ATR
@pytest.mark.parametrize("side,mult,stop", [(BUY, 1.5, 98.5), (SELL, 1.5, 101.5), (BUY, 3, 97), (SELL, 0.5, 100.5)])
def test_atr_stop(side, mult, stop):
    assert calc("atr", ctx(made(), side, atr_mult=mult)).price == pytest.approx(stop)


def test_atr_multiplier_is_kept_between_half_and_four_and_unusual_volatility_lowers_quality():
    from tests.test_signal_scanner import ns
    assert RiskManagementConfig.from_cfg(ns(RISK_ATR_MULT=9)).atr_mult == 4.0
    assert RiskManagementConfig.from_cfg(ns(RISK_ATR_MULT=0.1)).atr_mult == 0.5
    normal, wild = calc("atr", ctx(made())), calc("atr", ctx(made(atr_ratio=2.5)))
    assert normal.quality > wild.quality and "unusual" in wild.reason


# ---------------------------------------------------------------- E: breakout candle
def breakout(bar, later=(), volume=2000.0, up=True):
    """A tight range around 100, then `bar` (open, high, low, close), then closes `later`."""
    rows = [(100, 100.3, 99.7, 100)] * 30 + [bar] + [(c, c + 0.1, c - 0.1, c) for c in later]
    o, h, lo, c = np.array(rows, dtype=float).T
    vol = np.full(len(rows), 1000.0)
    vol[30] = volume
    side, level = (BUY, 100.3) if up else (SELL, 99.7)
    return made(close=c, open=o, high=h, low=lo, volume=vol, breaks={side: (30, level)})


def test_breakout_candle_stop():
    r = calc("breakout", ctx(breakout((100, 101.6, 99.9, 101.5), later=(101.6,)), entry=101.6))
    assert r.price == pytest.approx(99.65) and "raised volume" in r.reason
    r = calc("breakout", ctx(breakout((100, 100.1, 98.4, 98.5), up=False), SELL, entry=98.5))
    assert r.price == pytest.approx(100.35)


@pytest.mark.parametrize("bar,later,why", [
    ((100, 105, 99.9, 104.9), (), "abnormal"), ((100.3, 100.6, 100.25, 100.55), (), "too small"),
    ((100.4, 102.0, 100.0, 100.5), (), "weak"), ((100, 101.6, 99.9, 101.5), (100.2, 101.4), "failed")])
def test_poor_breakout_candles_are_rejected(bar, later, why):
    assert why in calc("breakout", ctx(breakout(bar, later), entry=bar[3])).reason


def test_breakout_candle_is_found_in_candles_both_ways_and_ages_out():
    up = built(path((0, 100), (20, 100), (22, 102), (25, 102.5)))
    i, level = up.breaks[BUY]
    assert up.close[i] > level and up.breaks[SELL] is None
    assert built(path((0, 100), (20, 100), (22, 98), (25, 97.5))).breaks[SELL] is not None
    assert built(path((0, 100), (20, 100), (22, 102), (60, 102))).breaks[BUY] is None


# ---------------------------------------------------------------- the engine's checks
def test_engine_rounds_away_from_the_entry_and_enforces_distance():
    eng = StopLossEngine()
    s = made(swings=[("low", 30, 98.52, 1.0)])
    (r,), _ = eng.evaluate(ctx(s), ["swing"])
    assert r.price == 98.25                                                              # 98.27 rounds down to a 0.05 tick
    good, bad = eng.evaluate(ctx(made(swings=[("low", 30, 99.9, 1.0)], low=np.full(40, 99.95))), ["swing"])
    assert not good and "noise" in bad[0].reason
    good, bad = eng.evaluate(ctx(made(atr=2.0), atr_mult=1.5), ["atr"])
    assert not good and "maximum 2%" in bad[0].reason                                    # high volatility: 3% away


def test_every_strategy_answers_with_little_or_missing_data():
    """Missing indicators or history give a reason, never an exception or an invented stop."""
    bare = made(atr_ratio=None)
    for key in STOP_LOSS_STRATEGIES:
        for side in Side:
            assert calc(key, ctx(bare, side)).reason
    df = session(path((0, 100), (6, 101)))
    s, why = build_structure(df, {}, RiskManagementConfig())
    assert s is None and "needs 21 completed candles, has 7" in why
    flat = yesterday().assign(open=100.0, high=100.0, low=100.0, close=100.0)
    assert build_structure(flat, {}, RiskManagementConfig())[0] is None                   # no movement: no ATR, no division
    hole = yesterday()
    hole.iloc[5, 3] = np.nan
    assert "missing price" in build_structure(hole, {}, RiskManagementConfig())[1]
