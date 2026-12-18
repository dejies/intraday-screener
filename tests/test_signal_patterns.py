"""Intraday signal scanner: the 16 candlestick patterns (screener/signal_scanner/patterns.py).

Each pattern is built on top of a clean prior move (a run of candles stepping down, or up) and checked on the last
candle, then broken one rule at a time: no prior move, a gap in the candles, a tolerance tightened, a disabled
pattern. None of the rules may look at a candle after the one it reports on."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from screener.signal_scanner.config import ALL_PATTERNS, PATTERNS_BEARISH, PATTERNS_BULLISH
from screener.signal_scanner.patterns import (BEARISH, BULLISH, DIRECTION, IB_DOWN, IB_UP, NEUTRAL,
                                              CandlestickPatternEngine, primary)


def move(direction: str, n: int = 12, start: float = 100.0) -> list[tuple]:
    """n candles (open, high, low, close) of a steady move: bodies of 1, small shadows, each opening a little
    beyond the previous close (so the run itself is no soldiers / crows)."""
    out, p = [], start
    for _ in range(n):
        if direction == "down":
            out.append((p, p + 0.3, p - 1.3, p - 1.0))
            p -= 1.2
        else:
            out.append((p, p + 1.3, p - 0.3, p + 1.0))
            p += 1.2
    return out


def last_close(rows):
    return rows[-1][3]


def arrays(rows):
    a = np.array(rows, dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def names(rows, eng=None, follows=None) -> set[str]:
    eng = eng or CandlestickPatternEngine()
    return {p.name for p in eng.at(*arrays(rows), follows=follows)}


# ---------------------------------------------------------------- the patterns, X = the close before the pattern
def hammer(x):            # small body at the top, long lower shadow
    return [(x - 0.5, x - 0.15, x - 1.7, x - 0.2)]


def shooting_star(x):     # small body at the bottom, long upper shadow
    return [(x + 0.5, x + 1.7, x + 0.15, x + 0.2)]


def bull_marubozu(x):
    return [(x, x + 2.05, x - 0.05, x + 2.0)]


def bear_marubozu(x):
    return [(x, x + 0.05, x - 2.05, x - 2.0)]


def doji(x):
    return [(x, x + 1.0, x - 1.0, x + 0.05)]


def bull_engulfing(x):
    return [(x - 0.2, x, x - 1.0, x - 0.8), (x - 0.9, x + 0.2, x - 1.0, x + 0.1)]


def bear_engulfing(x):
    return [(x + 0.2, x + 1.0, x, x + 0.8), (x + 0.9, x + 1.0, x - 0.2, x - 0.1)]


def piercing(x):
    return [(x - 0.2, x - 0.1, x - 2.3, x - 2.2), (x - 2.4, x - 0.7, x - 2.5, x - 0.8)]


def dark_cloud(x):
    return [(x + 0.2, x + 2.3, x + 0.1, x + 2.2), (x + 2.4, x + 2.5, x + 0.7, x + 0.8)]


def tweezer_bottom(x):
    return [(x - 0.2, x, x - 1.2, x - 1.0), (x - 1.0, x - 0.4, x - 1.2, x - 0.5)]


def tweezer_top(x):
    return [(x + 0.2, x + 1.2, x, x + 1.0), (x + 1.0, x + 1.2, x + 0.4, x + 0.5)]


def morning_star(x):
    return [(x - 0.2, x - 0.1, x - 2.3, x - 2.2), (x - 2.4, x - 2.0, x - 2.7, x - 2.3),
            (x - 2.2, x - 0.7, x - 2.3, x - 0.8)]


def evening_star(x):
    return [(x + 0.2, x + 2.3, x + 0.1, x + 2.2), (x + 2.4, x + 2.7, x + 2.0, x + 2.3),
            (x + 2.2, x + 2.3, x + 0.7, x + 0.8)]


def soldiers(x):
    return [(x, x + 1.1, x - 0.1, x + 1.0), (x + 0.5, x + 1.7, x + 0.4, x + 1.6), (x + 1.2, x + 2.4, x + 1.1, x + 2.3)]


def crows(x):
    return [(x, x + 0.1, x - 1.1, x - 1.0), (x - 0.5, x - 0.4, x - 1.7, x - 1.6), (x - 1.2, x - 1.1, x - 2.4, x - 2.3)]


def mother_inside(x):     # the mother candle (x - 0.5 .. x + 2.5) and an inside bar
    return [(x, x + 2.5, x - 0.5, x + 2.0), (x + 1.0, x + 2.0, x + 0.5, x + 1.5)]


CASES = [  # (pattern, the move before it, builder)
    ("Hammer", "down", hammer), ("Shooting Star", "up", shooting_star),
    ("Bullish Marubozu", "down", bull_marubozu), ("Bearish Marubozu", "up", bear_marubozu),
    ("Doji", "down", doji),
    ("Bullish Engulfing", "down", bull_engulfing), ("Bearish Engulfing", "up", bear_engulfing),
    ("Piercing Line", "down", piercing), ("Dark Cloud Cover", "up", dark_cloud),
    ("Tweezer Bottom", "down", tweezer_bottom), ("Tweezer Top", "up", tweezer_top),
    ("Morning Star", "down", morning_star), ("Evening Star", "up", evening_star),
    ("Three White Soldiers", "down", soldiers), ("Three Black Crows", "up", crows),
    ("Inside Bar", "down", mother_inside),
]
REVERSALS = {"Hammer", "Shooting Star", "Bullish Engulfing", "Bearish Engulfing", "Piercing Line",
             "Dark Cloud Cover", "Tweezer Bottom", "Tweezer Top", "Morning Star", "Evening Star"}


def series(trend, build):
    rows = move(trend)
    return rows + build(last_close(rows))


def test_the_sixteen_patterns_are_the_spec_list():
    assert len(ALL_PATTERNS) == 16 and len(PATTERNS_BULLISH) == 7 and len(PATTERNS_BEARISH) == 7
    assert {c[0] for c in CASES} == set(ALL_PATTERNS)
    for name in PATTERNS_BULLISH:
        assert DIRECTION[name] == BULLISH
    for name in PATTERNS_BEARISH:
        assert DIRECTION[name] == BEARISH
    assert DIRECTION["Doji"] == DIRECTION["Inside Bar"] == NEUTRAL
    assert DIRECTION[IB_UP] == BULLISH and DIRECTION[IB_DOWN] == BEARISH


@pytest.mark.parametrize("name,trend,build", CASES, ids=[c[0] for c in CASES])
def test_each_pattern_is_found_on_its_last_candle(name, trend, build):
    rows = series(trend, build)
    found = names(rows)
    assert name in found, found
    # ...and not one candle earlier (a multi-candle pattern only completes on its last candle)
    if len(build(0)) > 1:
        assert name not in names(rows[:-1])


@pytest.mark.parametrize("name,trend,build", [c for c in CASES if c[0] in REVERSALS], ids=lambda c: str(c))
def test_reversals_need_the_opposite_move_before_them(name, trend, build):
    other = "up" if trend == "down" else "down"
    rows = move(other)
    x = last_close(rows)
    assert name not in names(rows + build(x)), "no prior move -> no reversal"
    # with the trend rule switched off, the shape alone counts
    assert name in names(rows + build(x), CandlestickPatternEngine(require_trend=False))


@pytest.mark.parametrize("name,trend,build", [c for c in CASES if len(c[2](0)) > 1], ids=lambda c: str(c))
def test_a_gap_in_the_candles_breaks_a_multi_candle_pattern(name, trend, build):
    rows = series(trend, build)
    fl = np.ones(len(rows), dtype=bool)
    fl[-1] = False                            # the last candle doesn't follow the one before (a missing candle)
    assert name not in names(rows, follows=fl)
    fl[:] = True
    assert name in names(rows, follows=fl)


def test_single_candle_patterns_ignore_gaps_and_the_first_candle_never_links():
    rows = series("down", bull_marubozu)
    fl = np.zeros(len(rows), dtype=bool)
    assert "Bullish Marubozu" in names(rows, follows=fl)
    eng = CandlestickPatternEngine()
    flags = eng.detect(*arrays(bull_engulfing(100.0)), follows=np.ones(2, dtype=bool))
    assert not flags["Bullish Engulfing"].any()     # nothing before candle 0: no prior move, no link


def test_hammer_and_star_shapes():
    x = 100.0
    rows = move("down") + [(x, x + 0.05, x - 1.0, x + 0.02)]       # body 0.02 of range 1.05: a doji, not a hammer
    assert "Hammer" not in names(rows) and "Doji" in names(rows)
    rows = move("down")
    x = last_close(rows)
    assert "Hammer" not in names(rows + [(x - 0.5, x + 0.4, x - 1.7, x - 0.2)])   # upper shadow too long
    assert "Hammer" not in names(rows + hammer(x), CandlestickPatternEngine({"shadow_ratio": 5.0}))


def test_engulfing_needs_a_bigger_body_that_covers_the_previous_one():
    rows = move("down")
    x = last_close(rows)
    small = [(x - 0.2, x, x - 1.0, x - 0.8), (x - 0.7, x - 0.1, x - 0.9, x - 0.3)]   # inside, not engulfing
    assert "Bullish Engulfing" not in names(rows + small)


def test_piercing_must_close_above_the_middle_but_below_the_open():
    rows = move("down")
    x = last_close(rows)
    weak = [(x - 0.2, x - 0.1, x - 2.3, x - 2.2), (x - 2.4, x - 1.3, x - 2.5, x - 1.4)]   # below the middle
    assert "Piercing Line" not in names(rows + weak)


def test_tweezer_lows_must_match_within_the_tolerance():
    rows = move("down")
    x = last_close(rows)
    apart = [(x - 0.2, x, x - 1.2, x - 1.0), (x - 1.0, x - 0.4, x - 1.5, x - 0.5)]       # lows 0.3 apart
    assert "Tweezer Bottom" not in names(rows + apart)
    assert "Tweezer Bottom" in names(rows + apart, CandlestickPatternEngine({"tweezer_pct": 1.0}))


def test_soldiers_need_each_open_inside_the_previous_body():
    rows = move("down")
    x = last_close(rows)
    gappy = [(x, x + 1.1, x - 0.1, x + 1.0), (x + 1.5, x + 2.6, x + 1.4, x + 2.5), (x + 3.0, x + 4.1, x + 2.9, x + 4.0)]
    assert "Three White Soldiers" not in names(rows + gappy)


def test_inside_bar_breakout_and_breakdown():
    rows = move("down")
    x = last_close(rows)
    base = rows + mother_inside(x)
    assert names(base) >= {"Inside Bar"} and not names(base) & {IB_UP, IB_DOWN}      # neutral on its own
    up_ = base + [(x + 1.5, x + 3.1, x + 1.4, x + 3.0)]                               # closes above the mother's high
    dn = base + [(x + 1.0, x + 1.1, x - 1.1, x - 1.0)]                                 # closes below the mother's low
    assert IB_UP in names(up_) and IB_DOWN not in names(up_)
    assert IB_DOWN in names(dn) and IB_UP not in names(dn)
    # the second candle after the inside bar still counts (inside_confirm_bars = 2) if the first stayed inside
    # (the candle in between pokes above the inside bar, so it isn't an inside bar of its own)
    late = base + [(x + 1.2, x + 2.2, x + 0.9, x + 1.4), (x + 1.5, x + 3.1, x + 1.4, x + 3.0)]
    assert IB_UP in names(late)
    assert IB_UP not in names(late, CandlestickPatternEngine({"inside_confirm_bars": 1}))
    # only the *first* close beyond counts: the candle after a breakout is no new breakout
    again = up_ + [(x + 3.0, x + 3.6, x + 2.9, x + 3.5)]
    assert IB_UP not in names(again)
    # a high wick through the mother's high without a close beyond is no breakout
    wick = base + [(x + 1.5, x + 3.1, x + 1.4, x + 2.2)]
    assert not names(wick) & {IB_UP, IB_DOWN}


def test_inside_bar_detail_has_the_mother_levels():
    rows = move("down")
    x = last_close(rows)
    df = pd.DataFrame(rows + mother_inside(x), columns=["open", "high", "low", "close"],
                      index=pd.date_range("2026-12-18 09:15", periods=len(rows) + 2, freq="5min"))
    p = next(p for p in CandlestickPatternEngine().latest(df) if p.name == "Inside Bar")
    assert p.detail["mother_high"] == pytest.approx(x + 2.5) and p.detail["mother_low"] == pytest.approx(x - 0.5)
    assert p.detail["candle"] == df.index[-1] and p.ref_price == pytest.approx(x + 1.5) and p.candles == 2


def test_lookback_reports_patterns_on_the_last_candles_only():
    rows = series("down", bull_engulfing) + [(200.0, 200.4, 199.8, 200.1)]      # an unrelated candle after it
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"],
                      index=pd.date_range("2026-12-18 09:15", periods=len(rows), freq="5min"))
    eng = CandlestickPatternEngine()
    assert "Bullish Engulfing" not in {p.name for p in eng.latest(df, lookback=1)}
    got = [p for p in eng.latest(df, lookback=2) if p.name == "Bullish Engulfing"]
    assert got and got[0].index == len(rows) - 2


def test_doji_and_the_unbroken_inside_bar_are_never_directional():
    for build in (doji, mother_inside):
        pats = CandlestickPatternEngine().at(*arrays(series("down", build)))
        assert pats and primary(pats, BULLISH) is None and primary(pats, BEARISH) is None
        assert all(p.direction == NEUTRAL for p in pats if p.name in ("Doji", "Inside Bar"))


def test_primary_prefers_the_stronger_multi_candle_pattern():
    rows = move("down")
    x = last_close(rows)
    # a bullish engulfing whose second candle is also a marubozu
    rows += [(x - 0.2, x, x - 1.0, x - 0.8), (x - 1.0, x + 1.55, x - 1.05, x + 1.5)]
    pats = CandlestickPatternEngine().at(*arrays(rows))
    assert {"Bullish Engulfing", "Bullish Marubozu"} <= {p.name for p in pats}
    assert primary(pats, BULLISH).name == "Bullish Engulfing"


def test_only_enabled_patterns_are_reported():
    eng = CandlestickPatternEngine(enabled=("Hammer", "Doji"))
    assert set(eng.detect(*arrays(series("down", hammer)))) == {"Hammer", "Doji"}
    assert "Bullish Engulfing" not in names(series("down", bull_engulfing), eng)
    with_ib = CandlestickPatternEngine(enabled=("Inside Bar",))
    assert set(with_ib.detect(*arrays(series("down", mother_inside)))) == {"Inside Bar", IB_UP, IB_DOWN}


def test_no_rule_looks_ahead():
    """Flags on candle t are the same whether or not later candles exist (completed candles only, no repaint)."""
    rng = np.random.default_rng(7)
    n = 300
    c = 100 + np.cumsum(rng.normal(0, 1, n))
    o = c + rng.normal(0, 0.6, n)
    h = np.maximum(o, c) + rng.random(n) * 0.8
    l = np.minimum(o, c) - rng.random(n) * 0.8
    fl = rng.random(n) > 0.05                                   # a few gaps
    eng = CandlestickPatternEngine()
    full = eng.detect(o, h, l, c, fl)
    assert sum(int(v.sum()) for v in full.values()) > 50          # the random walk has plenty of patterns
    for k in (40, 120, 299):
        part = eng.detect(o[:k], h[:k], l[:k], c[:k], fl[:k])
        for name, arr in part.items():
            assert np.array_equal(arr, full[name][:k]), (name, k)


def test_flat_and_empty_input():
    eng = CandlestickPatternEngine()
    assert eng.at([], [], [], []) == []
    flat = [(100.0, 100.0, 100.0, 100.0)] * 20                    # zero range: nothing (not even a doji)
    assert names(flat, eng) == set()
    assert eng.latest(pd.DataFrame(columns=["open", "high", "low", "close"])) == []
