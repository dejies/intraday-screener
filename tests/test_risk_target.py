"""Support / resistance levels, chart patterns and the four target strategies."""
import numpy as np
import pytest

from screener.risk_management.analysis import Swing, build_levels, find_patterns, find_swings
from screener.risk_management.analysis.chart_patterns import ChartPattern
from screener.risk_management.engine import TargetEngine
from screener.risk_management.models import Rejection, Side
from screener.risk_management.target import TARGET_STRATEGIES, create_target
from tests.risk_helpers import ctx, made, path

BUY, SELL = Side.BUY, Side.SELL


def calc(key, c, stop=98.5):
    return create_target(key).calculate(c, stop)


# ---------------------------------------------------------------- levels
def test_levels_near_each_other_become_one_stronger_zone():
    row = {"pdh": 105.0, "day_high": 110.0, "or_high": 104.9, "or_low": 99.0, "or_complete": True, "pivot": None}
    sw = [Swing("high", i, 102.0 + i / 100, i + 3, 1.0) for i in (1, 2, 3)]
    lv = {x.name: x for x in build_levels(row, sw, 1.0)}
    assert lv["previous day high (+1 more)"].price == 105.0 and lv["previous day high (+1 more)"].strength == pytest.approx(0.875)
    assert lv["swing high (+2 more)"].strength == pytest.approx(1 - 0.65 ** 3, abs=1e-3)      # three touches: major
    assert "opening range low" not in {x.name for x in build_levels({**row, "or_complete": False}, [], 1.0)}
    assert build_levels({"pdh": float("nan"), "pdl": 0}, [], 1.0) == ()


# ---------------------------------------------------------------- A: support / resistance
def test_next_significant_level_ahead():
    s = made(levels=[("swing high", 101.5, 0.35), ("pivot R1", 100.8, 0.45), ("opening range high", 103.0, 0.5), ("previous day high", 106.0, 0.75),
                     ("day low", 97.0, 0.75)])
    r = calc("support_resistance", ctx(s))
    assert [t.price for t in r] == [pytest.approx(102.9), pytest.approx(105.9)]           # weak and too-close ones skipped
    assert [t.price for t in calc("support_resistance", ctx(s, SELL))] == [pytest.approx(97.1)]
    assert isinstance(calc("support_resistance", ctx(made())), Rejection)


# ---------------------------------------------------------------- B: Fibonacci
def test_fibonacci_extensions_of_the_confirmed_leg():
    s = made(swings=[("low", 10, 95.0, 1.0), ("high", 20, 100.0, 1.0), ("low", 30, 98.0, 1.0)])
    r = calc("fibonacci", ctx(s))
    assert [t.price for t in r] == [pytest.approx(95 + 5 * x) for x in (1.272, 1.618, 2.0)]
    d = made(swings=[("high", 10, 105.0, 1.0), ("low", 20, 100.0, 1.0), ("high", 30, 102.0, 1.0)])
    assert [t.price for t in calc("fibonacci", ctx(d, SELL))] == [pytest.approx(105 - 5 * x) for x in (1.272, 1.618, 2.0)]


def test_fibonacci_needs_a_real_unbroken_leg():
    assert "no confirmed leg" in calc("fibonacci", ctx(made(swings=[("high", 20, 100, 1.0)]))).reason
    assert "under 2 ATR" in calc("fibonacci", ctx(made(swings=[("low", 10, 99.0, 1), ("high", 20, 100, 1)]))).reason
    low = np.full(40, 99.7)
    low[35] = 94.0
    assert "broken" in calc("fibonacci", ctx(made(swings=[("low", 10, 95.0, 1), ("high", 20, 100, 1)], low=low))).reason
    past = calc("fibonacci", ctx(made(swings=[("low", 10, 95.0, 1), ("high", 20, 97.5, 1)]), entry=101.0))
    assert "already past" in past.reason


# ---------------------------------------------------------------- C: risk-reward
@pytest.mark.parametrize("rrr,second", [(1.0, 1.5), (1.5, 2), (2.0, 2.5), (2.5, 3), (3.0, 4), (4.0, 5)])
def test_risk_reward_targets(rrr, second):
    assert [t.price for t in calc("risk_reward", ctx(made(), rrr=rrr), 98.5)] == [pytest.approx(100 + 1.5 * x) for x in (rrr, second)]
    assert calc("risk_reward", ctx(made(), SELL, rrr=rrr), 101.5)[0].price == pytest.approx(100 - 1.5 * rrr)
    assert isinstance(calc("risk_reward", ctx(made()), 100.0), Rejection)                  # no risk: no division by zero


# ---------------------------------------------------------------- D: chart patterns
SHAPES = {   # upward versions; the downward ones are these mirrored around 200
    "Rectangle breakout": ("Rectangle breakdown", ((0, 101), (6, 104), (12, 100), (18, 104), (24, 100), (32, 105.5)), 108.2),
    "Ascending triangle": ("Descending triangle", ((0, 102), (6, 100), (12, 104), (18, 101.5), (24, 104), (30, 102.8), (36, 105.5)), None),
    "Triangle breakout": ("Triangle breakdown", ((0, 100), (6, 106), (12, 100), (18, 104.5), (24, 101.5), (32, 106)), None),
    "Double bottom": ("Double top", ((0, 107), (8, 100), (16, 104), (24, 100.1), (34, 105.5)), 108.3),
    "Inverse head and shoulders": ("Head and shoulders", ((0, 105), (6, 101.5), (12, 104), (18, 99), (24, 104), (30, 101.5), (38, 105.5)), None),
    "Bullish flag": ("Bearish flag", ((0, 100), (6, 100), (14, 106), (22, 104.5), (27, 107)), None),
}


def patterns_of(points, up, atr=1.0):
    pts = points if up else tuple((x, 200 - y) for x, y in points)
    df = path(*pts)
    sw = find_swings(df["high"], df["low"], np.full(len(df), atr))
    return find_patterns(df["high"], df["low"], df["close"], df["volume"], sw, atr)


@pytest.mark.parametrize("name", SHAPES)
@pytest.mark.parametrize("up", [True, False])
def test_each_pattern_with_its_measured_move(name, up):
    down_name, points, target = SHAPES[name]
    found = {p.name: p for p in patterns_of(points, up)}
    p = found[name if up else down_name]
    assert p.side == ("BUY" if up else "SELL") and 0.6 <= p.quality <= 1
    assert (p.target > p.trigger) == up and p.height >= 1.5
    if target:
        assert p.target == pytest.approx(target if up else 200 - target, abs=0.25)


@pytest.mark.parametrize("name", SHAPES)
def test_no_pattern_before_its_break_is_confirmed(name):
    points = SHAPES[name][1]
    before = points[:-1] + ((points[-1][0], points[-2][1] + 0.3),)                         # it never breaks out
    assert name not in {p.name for p in patterns_of(before, True)}
    failed = points + ((points[-1][0] + 6, 100.0),)                                        # broke out, then fell back
    assert name not in {p.name for p in patterns_of(failed, True)}


def test_pattern_target_uses_only_a_pattern_of_the_trades_side():
    p = ChartPattern("Double bottom", "BUY", 99.8, 4.0, 103.8, 0.8, 38)
    assert [t.price for t in calc("chart_pattern", ctx(made(patterns=[p])))] == [103.8]
    assert "no confirmed" in calc("chart_pattern", ctx(made(patterns=[p]), SELL)).reason
    assert "already done" in calc("chart_pattern", ctx(made(patterns=[p]), entry=104.0)).reason


# ---------------------------------------------------------------- the engine's checks
def test_engine_drops_targets_too_close_or_out_of_reach_and_rounds():
    s = made(swings=[("low", 10, 95.03, 1.0), ("high", 20, 100.0, 1.0), ("low", 30, 98.0, 1.0)])
    good, bad = TargetEngine().evaluate(ctx(s, max_target_atr=4), 98.5, ["fibonacci"])
    assert [t.price for t in good] == [101.35, 103.05] and "out of reach" in bad[0].reason  # 101.351 and 103.071, towards the entry
    good, bad = TargetEngine().evaluate(ctx(made(), rrr=1.0), 99.5, ["risk_reward"])
    assert "too close" in bad[0].reason
    good, _ = TargetEngine().evaluate(ctx(made(), rrr=2.0, min_target_atr=0.5, tick=0.10), 98.95, ["risk_reward"])
    assert good[0].price == 102.1                                                          # 1:2 is really reached


def test_every_target_strategy_answers_without_data():
    for key in TARGET_STRATEGIES:
        for side, stop in ((BUY, 98.5), (SELL, 101.5)):
            r = calc(key, ctx(made(), side), stop)
            assert r if isinstance(r, list) else r.reason
