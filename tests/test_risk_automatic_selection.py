"""Choosing the pair, automatically and by hand, and whole calculations from candles in different markets."""
import numpy as np
import pandas as pd
import pytest

import config
from screener.risk_management.config import STOP_METHODS, TARGET_METHODS, RiskManagementConfig
from screener.risk_management.engine import AutomaticSelectionEngine, LevelsCalculator
from screener.risk_management.models import Side, TradeStatus
from tests.risk_helpers import built, ctx, made, path

BUY, SELL = Side.BUY, Side.SELL
CALC = LevelsCalculator(costs=config.BACKTEST["costs"])


def levels(s, side, price, **cfg):
    return CALC.calculate("TEST", side, price, 0.05, s, RiskManagementConfig(**cfg))


def rich():
    """Every stop method has something at 98-99.2, and targets of all kinds lie ahead."""
    return made(swings=[("low", 10, 95.0, 1.0), ("high", 20, 100.2, 1.0), ("low", 30, 98.7, 0.9)], vwap=99.0,
                emas=[(9, 99.4, 0.4, 1.0), (20, 99.0, 0.4, 1.0), (50, 98.0, 0.3, 1.0)],
                levels=[("previous day high", 104.0, 0.75), ("pivot R1", 102.0, 0.45)])


def test_automatic_picks_real_levels_and_never_an_average():
    sel = AutomaticSelectionEngine().select(ctx(rich()))
    assert sel.ok and sel.rrr >= 2 and len(sel.stops) >= 3
    assert sel.stop in sel.stops and sel.target in sel.targets                              # one of the levels themselves
    assert sel.target.price <= 104.0 and any("Chosen automatically" in x for x in sel.explanation)
    assert any("Not used" in x and "Breakout" in x for x in sel.explanation)


def test_weights_decide_and_zero_switches_a_method_off():
    only_atr = {"swing": 0, "atr": 100, "vwap": 0, "ema": 0, "breakout": 0}
    sel = AutomaticSelectionEngine().select(ctx(rich(), stop_weights=only_atr))
    assert {s.method for s in sel.stops} == {"atr"} and sel.evaluated_stops == 1
    heavy = {"support_resistance": 0, "risk_reward": 1, "fibonacci": 100, "chart_pattern": 0}
    assert AutomaticSelectionEngine().select(ctx(rich(), min_rrr=1.0, target_weights=heavy)).target.method == "fibonacci"


@pytest.mark.parametrize("stop", STOP_METHODS)
@pytest.mark.parametrize("target", TARGET_METHODS)
def test_manual_methods_are_the_only_ones_used(stop, target):
    lv = levels(rich(), BUY, 100.0, stop_method=stop, target_method=target, min_rrr=1.0)
    if lv.status is TradeStatus.VALID:
        assert (lv.sl_method, lv.target_method) == (STOP_METHODS[stop], TARGET_METHODS[target])
        assert "Both methods chosen by hand" in lv.explanation
    else:
        assert lv.reason and lv.target1 is None
    if stop == "breakout":
        assert lv.status is TradeStatus.INVALID and lv.stop is None                         # none here: no other is used instead


def test_rrr_below_the_minimum_is_invalid_not_stretched():
    lv = levels(rich(), BUY, 100.0, stop_method="atr", target_method="risk_reward", rrr=1.5)
    assert lv.status is TradeStatus.INVALID and "minimum is 1:2" in lv.reason
    assert (lv.stop, lv.target1, lv.rrr, lv.confidence) == (98.5, None, None, None)
    assert levels(rich(), BUY, 100.0, stop_method="atr", target_method="risk_reward", rrr=1.5, min_rrr=1.5).status is TradeStatus.VALID


def test_conflicting_levels_a_wall_before_every_target_is_invalid():
    s = made(levels=[("previous day high", 101.2, 0.75), ("day low", 98.9, 0.75)])
    lv = levels(s, BUY, 100.0)
    assert lv.status is TradeStatus.INVALID and "previous day high 101.20 stands before" in lv.reason
    assert levels(s, SELL, 100.0).status is TradeStatus.INVALID                             # and no room the other way


def test_second_target_is_further_and_just_as_clear():
    lv = levels(made(), BUY, 100.0)
    assert lv.target2 > lv.target1
    lv = levels(made(levels=[("day high", 103.2, 0.75)]), BUY, 100.0)
    assert lv.status is TradeStatus.VALID and lv.target1 <= 103.2 and lv.target2 is None    # beyond it lies the day's high


# ---------------------------------------------------------------- the documented examples
def test_example_calculations():
    buy = levels(made(atr=1.2, swings=[("low", 30, 298.6, 1.0)], close=np.full(40, 300.5), high=np.full(40, 300.9), low=np.full(40, 300.1)),
                 BUY, 300.5, stop_method="swing", target_method="risk_reward")
    assert (buy.entry, buy.stop, buy.risk, buy.target1, buy.reward, buy.rrr) == (300.5, 298.3, 2.2, 304.9, 4.4, 2.0)
    sell = levels(made(atr=2.0), SELL, 850.0, stop_method="atr", target_method="risk_reward", rrr=2.5)
    assert (sell.stop, sell.risk, sell.target1, sell.reward, sell.rrr) == (853.0, 3.0, 842.5, 7.5, 2.5)


def test_net_ratio_is_shown_when_asked_for_and_never_decides():
    a, b = (levels(made(), BUY, 100.0, net_costs=x) for x in (False, True))
    assert a.net_rrr is None and b.net_rrr < b.rrr and (a.stop, a.target1, a.status) == (b.stop, b.target1, b.status)


# ---------------------------------------------------------------- whole markets, from candles
def sound(lv, side):
    """What must hold for any VALID result."""
    g = side.sign
    assert (lv.entry - lv.stop) * g > 0 and (lv.target1 - lv.entry) * g > 0 and lv.rrr >= 2 - 0.005
    assert lv.target2 is None or (lv.target2 - lv.target1) * g > 0
    for p in (lv.entry, lv.stop, lv.target1):
        assert abs(p / 0.05 - round(p / 0.05)) < 1e-6
    assert lv.confidence is None or 0 <= lv.confidence <= 100


UP = path((0, 100), (18, 100.2), (22, 102.5), (26, 101.8), (32, 104))


@pytest.mark.parametrize("name,today,side", [
    ("bullish breakout", UP, BUY), ("bearish breakdown", path((0, 100), (18, 99.8), (22, 97.5), (26, 98.2), (32, 96)), SELL),
    ("strong trend", path((0, 100), (10, 102), (14, 101.4), (25, 104.5), (29, 103.8), (40, 107)), BUY)])
def test_trending_markets_give_sound_levels(name, today, side):
    s = built(today)
    lv = levels(s, side, float(today["close"].iloc[-1]))
    assert lv.status is TradeStatus.VALID, (name, lv.reason)
    sound(lv, side)
    if "break" in name:
        lv = levels(s, side, float(today["close"].iloc[-1]), stop_method="swing", target_method="fibonacci", min_rrr=0.5, max_sl_pct=4)
        assert lv.status is TradeStatus.VALID and lv.sl_method == "Swing High / Low"


def test_sideways_market_has_no_room():
    c = 100 + 0.8 * np.sin(np.arange(50) / 2.5)
    today = path(*[(i, v) for i, v in enumerate(c)])
    row = {"day_high": float(today["high"].max()), "day_low": float(today["low"].min()), "pdh": 100.9, "pdl": 99.1}
    assert levels(built(today, row), BUY, 100.0).status is TradeStatus.INVALID


def test_high_and_low_volatility():
    wild = levels(built(path((0, 100), (5, 104), (10, 98), (15, 105), (20, 99), (25, 106), wick=1.0)), BUY, 106.0, stop_method="atr")
    assert wild.status is TradeStatus.INVALID and "maximum 2%" in wild.reason
    calm_prev = pd.concat([built_prev(0.02)])
    calm = levels(built(path((0, 100), (30, 100.3), wick=0.01), prev=calm_prev), BUY, 100.3, stop_method="atr")
    assert calm.status is TradeStatus.INVALID or calm.risk >= 0.1                           # never a stop inside two ticks


def built_prev(wiggle):
    from tests.risk_helpers import yesterday
    d = yesterday(wiggle=wiggle)
    mid = d[["open", "close"]].mean(axis=1)
    return d.assign(high=mid + 0.02, low=mid - 0.02, open=mid, close=mid)


def test_random_markets_never_break_a_rule():
    rng = np.random.default_rng(7)
    seen = set()
    for k in range(120):
        c = 100 + np.cumsum(rng.normal(0, rng.choice([0.05, 0.2, 0.6]), 60))
        today = path(*[(i, v) for i, v in enumerate(c)], wick=float(rng.uniform(0.02, 0.4)))
        row = {"day_high": float(today["high"].max()), "day_low": float(today["low"].min()), "pdh": 101.0, "pdl": 99.0}
        s = built(today, row)
        for side in Side:
            lv = levels(s, side, float(c[-1]))
            seen.add(lv.status)
            if lv.status is TradeStatus.VALID:
                sound(lv, side)
            else:
                assert lv.reason and lv.target1 is None and lv.confidence is None
    assert seen == {TradeStatus.VALID, TradeStatus.INVALID}
