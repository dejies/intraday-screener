"""Trade setups: candles, indicators, the three strategies, confidence (screener/trade_setups/)."""
from dataclasses import replace

import numpy as np
import pytest

import config
from screener import indicators as ind
from screener.trade_setups.scoring import score
from screener.trade_setups.strategies import REGISTRY, create_all
from screener.trade_setups.timeframes import View, build_table
from tests.setups_helpers import DAY, RS_UP, at, breakout_day, cfg, finder, frame, only, past, signal, table


def test_15_min_candles_count_only_once_complete_and_match_the_5_min_ones():
    t = table(past() + breakout_day())
    n = len(t) - 8                                         # today's first candle
    ends = {k: np.datetime64(at(k)) for k in ("09:20", "09:25", "09:30", "09:45", "09:55")}
    k = {name: t.k15[list(t.end).index(e)] for name, e in ends.items()}
    assert k["09:20"] == k["09:25"] == k["09:30"] - 1 and k["09:45"] == k["09:30"] + 1 == k["09:55"]    # 09:45-10:00 isn't there yet
    assert t.x15["close"][k["09:30"]] == t.c[n + 2]        # its close is the third 5-min candle's


def test_nothing_later_changes_an_earlier_reading():
    rows = past() + breakout_day(extra=[(101, 104, 90, 92, 90000)] * 6)
    full, i = table(rows), len(rows) - 7
    cut = table(rows[:i + 1])
    for name in full.x:
        np.testing.assert_allclose(full.x[name][i], cut.x[name][i], rtol=1e-9, err_msg=name)
    assert full.k15[i] == cut.k15[i]
    for name in full.x15:
        np.testing.assert_allclose(full.x15[name][full.k15[i]], cut.x15[name][cut.k15[i]], rtol=1e-9, err_msg=name)
    f = finder(only("morning_breakout"))
    a, b = (f.candle("A", "1", t, i, RS_UP, .05, [], at("09:55"))[0][0] for t in (full, cut))
    assert a.data() == b.data()


def test_indicators_are_the_screeners_own():
    df = frame(past() + breakout_day())
    t, d = build_table(df, config, [DAY]), ind.dmi(df["high"], df["low"], df["close"], config.DMI_PERIOD)
    assert t.x["adx"][-1] == pytest.approx(d["adx"].iloc[-1]) and t.x["ema20"][-1] == pytest.approx(ind.ema(df["close"], 20).iloc[-1])
    assert np.isnan(t.x["ema200"][100]) and np.isfinite(t.x["ema200"][-1])


def test_rvol_compares_the_same_time_of_day():
    rows = [(t, o, h, lo, c, 5000 if t.strftime("%H:%M") == "09:50" else v) for t, o, h, lo, c, v in past()]
    assert table(rows + breakout_day()).x["rvol"][-1] == pytest.approx(4000 / 5000)
    assert table(past() + breakout_day()).x["rvol"][-1] == pytest.approx(4.0)
    short = [r for r in past() if (DAY - r[0].date()).days < 8]
    assert np.isnan(table(short + breakout_day()).x["rvol"][-1])            # too few sessions: no number


@pytest.mark.parametrize("sign, name", [(1, "LONG"), (-1, "SHORT")])
def test_direction_of_the_di_lines(sign, name):
    t = table(past(slope=.004 * sign) + breakout_day(sign))
    assert View(t, len(t) - 1, sign > 0).di_ok() is True and View(t, len(t) - 1, sign < 0).di_ok() is False


@pytest.mark.parametrize("sign, name", [(1, "LONG"), (-1, "SHORT")])
def test_morning_breakout(sign, name):
    _, s = signal(sign=sign)
    m = lambda p: p if sign > 0 else 200 - p              # noqa: E731
    assert s.direction == name and s.state == "ENTRY_PENDING"
    assert s.level == pytest.approx(m(100.6)) and s.signal_price == pytest.approx(m(101.1))
    assert (s.trigger - m(101.15)) * sign >= .05 - 1e-9 and s.entry is None      # the signal's price is not an entry
    assert (s.stop - m(100.45)) * sign < 0 and [round((x - s.trigger) / (s.trigger - s.stop), 1) for x in s.targets] == [1, 2, 3]
    assert [h["to"] for h in s.history] == ["STOCK_IDENTIFIED", "SETUP_DETECTED", "SIGNAL_CONFIRMED", "ENTRY_PENDING"]


def _why(rows, c, long=True, rs=RS_UP):
    t = table(rows)
    key = next(k for k, v in c.strategies.items() if v.enabled)
    return create_all()[key].evaluate(View(t, len(t) - 1, long, rs), c.strategies[key])


def test_a_breakout_needs_volume_a_close_and_a_strong_candle():
    c = only("morning_breakout")
    a = _why(past() + breakout_day(vol=1500), c)
    assert a.found is None and a.reasons == ["RVOL 1.5× is under 2×"] and a.near
    rows = breakout_day()
    ts = rows[-1][0]
    wick = _why(past() + rows[:-1] + [(ts, 100.5, 101.6, 100.45, 100.65, 4000)], c)
    assert wick.found is None and "weak" in wick.reasons[0]
    under = _why(past() + rows[:-1] + [(ts, 100.5, 101.2, 100.45, 100.58, 4000)], c)          # above it only inside the candle
    assert not under.found.confirmed and "waiting for a 5-min close above 100.60" in under.reasons[0]


def test_no_signal_before_the_opening_range_or_after_the_cut_off():
    c = only("morning_breakout")
    assert "opening range" in _why(past() + breakout_day()[:2], c).reasons[0]
    assert "no new signals after" in _why(past() + breakout_day(), only("morning_breakout", until="09:50")).reasons[0]


def test_volume_breakout_needs_relative_strength_and_missing_data_is_not_a_pass():
    c = only("volume_breakout", start="09:30")
    assert _why(past() + breakout_day(), c).found.confirmed
    assert any("than Nifty" in r for r in _why(past() + breakout_day(), c, rs={"nifty": {"day": -1}}).reasons)
    assert any("no data" in r for r in _why(past() + breakout_day(), c, rs={}).reasons)
    assert any("RVOL" in r for r in _why(past() + breakout_day(vol=2300), c).reasons)


def pullback_day(turn=True, sign=1) -> list:
    from datetime import timedelta
    p, day = 100.0, []
    for n in range(24):
        day.append((p, p + .33, p - .05, p + .25, 1200))
        p += .22
    top = p
    for _ in range(4):
        day.append((p, p + .05, p - .5, p - .42, 900))
        p -= .42
    day.append((p, p + .75, p - .1, p + .7, 2500) if turn else (p, p + .1, p - .2, p - .1, 2500))
    out = []
    for i, (o, h, lo, c, v) in enumerate(day):
        if sign < 0:
            o, h, lo, c = 200 - o, 200 - lo, 200 - h, 200 - c
        out.append((at("09:15") + timedelta(minutes=5 * i), o, h, lo, c, v))
    assert top > 105
    return out


@pytest.mark.parametrize("sign", [1, -1])
def test_pullback_needs_the_reversal_candle(sign):
    c, h = only("pullback"), past(slope=.004 * sign)
    rs = {k: {w: x * sign for w, x in v.items()} for k, v in RS_UP.items()}
    a = _why(h + pullback_day(sign=sign), c, sign > 0, rs)
    assert a.found and a.found.confirmed, a.reasons
    b = _why(h + pullback_day(False, sign), c, sign > 0, rs)
    assert b.found is None or not b.found.confirmed
    assert _why(h + pullback_day(sign=sign), c, sign < 0, rs).found is None         # never against the trend


def test_pullback_stop_is_behind_the_pullback_low():
    f, t = finder(replace(only("pullback"), max_stop_pct=6)), table(past() + pullback_day())
    s = f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("11:40"))[0][0]
    assert s.stop < min(t.l[-5:]) and s.state == "ENTRY_PENDING"


def test_same_signal_isnt_made_twice_and_a_disabled_strategy_is_silent():
    c = only("morning_breakout")
    f, t = finder(c), table(past() + breakout_day())
    found, _ = f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("09:55"))
    again, _ = f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, found, at("09:56"))
    assert len(found) == 1 and again == []
    found[0].state = type(found[0].state).EXPIRED                 # over: the same candle can't start it again
    assert f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, found, at("09:57"))[0] == []
    off = finder(cfg(**{k: {"enabled": False} for k in REGISTRY}))
    assert off.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("09:55")) == ([], {})
    long_only = finder(only("morning_breakout", direction="short"))
    assert long_only.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("09:55"))[0] == []


def test_di_turning_before_the_entry_cancels_it():
    f, rows = finder(only("morning_breakout")), past() + breakout_day()
    t = table(rows)
    s = f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("09:55"))[0]
    later = table(past() + breakout_day(extra=[(101.1, 101.15, 98.0, 100.7, 1500)]))          # a long wick down, but closes above the level
    f.candle("AAA", "1", later, len(later) - 1, RS_UP, .05, s, at("10:00"))
    assert s[0].state == "CANCELLED" and "DI moved above" in s[0].reason


def test_a_watched_setup_becomes_the_signal_or_ends():
    f, rows = finder(only("morning_breakout")), past() + breakout_day()
    t = table(rows)
    w = f.candle("AAA", "1", t, len(t) - 2, RS_UP, .05, [], at("09:50"))[0]
    assert w[0].state == "SETUP_DETECTED" and w[0].trigger is None
    f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, w, at("09:55"))
    assert w[0].state == "ENTRY_PENDING" and w[0].candle == at("09:50")
    w = f.candle("AAA", "1", t, len(t) - 2, RS_UP, .05, [], at("09:50"))[0]
    down = table(rows[:-1] + [(rows[-1][0], 100.4, 100.4, 98, 98.1, 3000)])
    f.candle("AAA", "1", down, len(down) - 1, RS_UP, .05, w, at("09:55"))
    assert w[0].state == "CANCELLED" and w[0].reason


def test_confidence_is_directional_and_missing_data_scores_nothing():
    t, w = table(past() + breakout_day()), cfg().weights
    v = lambda long, rs: View(t, len(t) - 1, long, rs)            # noqa: E731
    up, parts = score(v(True, RS_UP), 2.0, w)
    down, _ = score(v(False, RS_UP), 2.0, w)
    none, p2 = score(v(True, {}), 2.0, w)
    assert 60 <= up <= 100 and down < 40 and sum(of for _, of, *_ in parts.values()) == pytest.approx(100)
    assert p2["rs"] == [0, 15.0, "no data"] and none == pytest.approx(up - parts["rs"][0], abs=1)
    t.x["rvol"][-1] = t.x["adx"][-1] = np.nan
    assert score(v(True, RS_UP), 2.0, w)[1]["rvol"][2] == score(v(True, RS_UP), 2.0, w)[1]["adx_di"][2] == "no data"


def test_a_high_confidence_never_replaces_a_condition():
    c = only("morning_breakout")
    assert _why(past() + breakout_day(vol=1900), c).found is None
    c = replace(c, min_confidence=100)
    f, t = finder(c), table(past() + breakout_day())
    s = f.candle("AAA", "1", t, len(t) - 1, RS_UP, .05, [], at("09:55"))[0][0]
    assert s.state == "CANCELLED" and "confidence" in s.reason
