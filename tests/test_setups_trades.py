"""Trade setups: entries, stops, targets, the lifecycle, the backtest (screener/trade_setups/)."""
from types import SimpleNamespace

import pandas as pd
import pytest

import config
from screener import backtest as bt
from screener.trade_setups import backtest as sb
from screener.trade_setups.execution import Bar, price_bar
from screener.trade_setups.lifecycle import NEXT, InvalidTransition, State as S, move
from tests.setups_helpers import DAY, at, breakout_day, feed, frame, only, past, signal


def up(s, n=3, size=.4, start=None):
    p = start or s.trigger
    return [(p + size * k, p + size * (k + 1), p + size * k - .02, p + size * (k + 1)) for k in range(n)]


def test_breaks_out_and_reaches_every_target():
    e, s = signal()
    feed(e, s, up(s, 12, .3))
    assert [h["to"] for h in s.history][4:] == ["ENTRY_TRIGGERED", "TRADE_ACTIVE", "TARGET_1_HIT", "TARGET_2_HIT", "TARGET_3_HIT", "CLOSED"]
    assert s.entry == s.trigger or s.entry == pytest.approx(s.planned_entry)
    assert [round(x["share"], 2) for x in s.exits] == [.5, .3, .2] and s.left == 0
    assert s.r == pytest.approx(.5 * 1 + .3 * 2 + .2 * 3, abs=.15) and s.net_pct < sum(x["share"] * (x["price"] / s.entry - 1) * 100 for x in s.exits)


def test_costs_of_partial_exits():
    e, s = signal()
    feed(e, s, up(s, 12, .3))
    m, c = e.money(s), config.BACKTEST["costs"]
    whole = bt.charges(m["value"], m["value"] + m["gross"], c)
    slip = (2 * m["value"] + m["gross"]) * c["slippage_bps"] / 1e4
    orders = [m["qty"] * x["share"] * x["price"] * .0003 for x in s.exits]             # each under the Rs 20 cap
    assert m["costs"] == pytest.approx(whole + slip + (sum(orders) - 20) * 1.18) and m["net"] == m["gross"] - m["costs"]


def test_short_is_the_mirror_image():
    e, s = signal(sign=-1)
    p = s.trigger
    feed(e, s, [(p - .3 * k, p - .3 * k + .02, p - .3 * (k + 1), p - .3 * (k + 1)) for k in range(12)])
    assert s.state == S.CLOSED and s.exit_reason == "target 3" and s.r > 1 and s.net_pct > 0


def test_breaks_out_and_reverses_at_once():
    e, s = signal()
    feed(e, s, [(s.trigger - .05, s.trigger + .02, s.trigger - .1, s.trigger - .1), (s.trigger - .1, s.trigger - .1, s.stop - .1, s.stop - .05)])
    assert s.exit_reason == "stop" and s.r == pytest.approx(-1) and s.net_pct < 0 and [h["to"] for h in s.history][-2:] == ["STOPLOSS_HIT", "CLOSED"]


def test_a_bar_that_holds_entry_and_stop_is_a_loss_and_a_gap_fills_worse_than_the_stop():
    e, s = signal()
    feed(e, s, [(s.trigger - .1, s.targets[2] + 1, s.stop - .1, s.trigger)])
    assert s.exit_reason == "stop" and s.r == pytest.approx(-1)
    e, s = signal()
    feed(e, s, [(s.trigger, s.trigger + .05, s.trigger - .05, s.trigger), (s.stop - .5, s.stop - .4, s.stop - .6, s.stop - .5)])
    assert s.exits[0]["price"] == pytest.approx(s.stop - .5) and s.r < -1


def test_never_reaches_the_entry():
    e, s = signal(expiry_min=10, retest=False)
    p = s.trigger - .2
    feed(e, s, [(p, p + .05, p - .05, p)] * 11)
    assert s.state == S.EXPIRED and s.entry is None and s.net_pct is None and "didn't reach" in s.reason
    n = len(s.history)
    feed(e, s, up(s, 3), "10:10")
    assert s.state == S.EXPIRED and len(s.history) == n                 # never entered from an expired setup


def test_too_late_for_an_intraday_entry():
    e, s = signal(retest=False)
    feed(e, s, up(s, 2), last="09:55")
    assert s.state == S.EXPIRED and "too late" in s.reason


def test_a_jump_past_the_trigger_is_not_chased():
    e, s = signal(retest=False)
    far = s.trigger + 1.2 * s.atr
    feed(e, s, [(far, far + .1, far - .05, far)])
    assert s.state == S.MISSED and "not chased" in s.reason


def test_retest_gives_a_second_chance():
    e, s = signal()
    first, far = s.trigger, s.trigger + 1.2 * s.atr
    feed(e, s, [(far, far + .1, far - .05, far)])
    assert s.state == S.ENTRY_PENDING and s.crossed
    lv = s.level
    feed(e, s, [(far, far, lv + .02, lv + .05), (lv + .05, lv + .2, lv + .03, lv + .18)], "09:56")
    assert s.retest == "armed" and s.trigger < first and s.planned_entry == first
    feed(e, s, [(lv + .18, s.trigger + .05, lv + .15, s.trigger + .02)], "09:58")
    assert s.state == S.TRADE_ACTIVE and s.entry_kind == "retest" and s.entry == s.trigger
    assert s.targets[1] == pytest.approx(s.entry + 2 * (s.entry - s.stop), abs=.06)


def test_a_retest_that_fails_isnt_an_entry():
    e, s = signal()
    lv = s.level
    feed(e, s, [(lv + .1, lv + .1, lv - .05, lv - .04)])
    assert s.retest == "touched" and s.entry is None                     # touched, but no candle turned there
    assert e.on_candle(s, lv - .05, at("10:00"), None, None) and s.state == S.CANCELLED


def test_risk_reward_is_checked_at_the_price_paid():
    e, s = signal(retest=False, max_extension_atr=5, min_rr=1.9)
    p = s.trigger + .6 * (s.trigger - s.stop)
    feed(e, s, [(p, p + .05, p - .05, p)])
    assert s.state == S.CANCELLED and "risk : reward" in s.reason


def test_entry_volume_when_asked_for():
    e, s = signal(entry_volume=1.5)
    t, bar = s.trigger, lambda m, r: Bar(at(m), at(m), s.trigger, s.trigger, s.trigger, s.trigger, True, r)
    e.step(s, bar("09:56", 1.0), at("14:45"), at("15:15"))
    assert s.state == S.ENTRY_PENDING
    e.step(s, bar("09:57", 2.0), at("14:45"), at("15:15"))
    assert s.state == S.TRADE_ACTIVE and s.entry == t


def test_the_same_bar_twice_and_older_bars_change_nothing():
    e, s = signal()
    e.step(s, Bar(at("09:50"), at("09:51"), 99, 110, 99, 110), at("14:45"), at("15:15"))      # inside the signal candle
    assert s.state == S.ENTRY_PENDING
    bars = up(s, 2, .1)
    feed(e, s, bars)
    seen = s.data()
    feed(e, s, bars)
    assert s.data() == seen and sum(h["to"] == "ENTRY_TRIGGERED" for h in s.history) == 1


def test_stop_moves_to_entry_then_trails_and_never_away():
    e, s = signal()
    feed(e, s, [(s.trigger, s.trigger + .05, s.trigger - .05, s.trigger), (s.trigger, s.targets[0] + .02, s.trigger, s.targets[0])])
    assert s.state == S.TARGET_1_HIT and s.stop == s.entry
    e.on_candle(s, s.targets[0] + .3, at("10:05"), s.entry + .3, None)
    raised = s.stop
    assert raised > s.entry
    e.on_candle(s, s.targets[0] + .3, at("10:10"), s.entry + .1, None)
    assert s.stop == raised
    feed(e, s, [(raised, raised, raised - .1, raised - .1)], "10:10")
    assert s.exit_reason == "trailing stop" and s.r > .5


def test_live_prices_and_square_off():
    e, s = signal()
    e.step(s, price_bar(s.trigger + .05, at("09:56")), at("14:45"), at("15:15"))
    assert s.entry == pytest.approx(s.trigger + .05)                     # what was payable, not the planned price
    e.step(s, price_bar(s.entry + .1, at("15:15")), at("14:45"), at("15:15"))
    assert s.state == S.CLOSED and s.exit_reason == "square-off" and 0 < s.r < 1


def test_stop_methods_and_limits():
    assert signal(stop_method="atr")[1].stop < signal()[1].trigger
    s = signal(stop_method="swing")[1]
    assert s.stop < s.level
    wide = only("morning_breakout")
    from dataclasses import replace
    s = signal(replace(wide, max_stop_pct=.1))[1]
    assert s.state == S.CANCELLED and "stop-loss would be" in s.reason
    s = signal(replace(wide, min_stop_atr=4.0, max_stop_pct=9))[1]
    assert s.trigger - s.stop >= 4 * s.atr - .05


def test_only_allowed_transitions():
    assert set(NEXT) - {None} == set(S)
    s = SimpleNamespace(state=S.EXPIRED, symbol="A", strategy="x", history=[], reason="")
    for new in S:
        with pytest.raises(InvalidTransition):
            move(s, new, at("10:00"))
    s.state = S.ENTRY_PENDING
    with pytest.raises(InvalidTransition):
        move(s, S.TARGET_1_HIT, at("10:00"))
    move(s, S.ENTRY_TRIGGERED, at("10:00"), "x", 5.0)
    assert s.history == [{"from": "ENTRY_PENDING", "to": "ENTRY_TRIGGERED", "at": at("10:00"), "reason": "x", "price": 5.0}]


# ---------------------------------------------------------------------------- the backtest
def _market(rows):
    b = bt.Bars.from_df(frame(rows))
    none = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    return bt.Market({"AAA": {"sid": "1", "sector": None, "series": "EQ", "bars": b, "daily": none}}, {}, "13", sorted(b.days))


def _run(rows, minutes=None, **kw):
    return sb.simulate(_market(rows), config, only("morning_breakout", **kw), [DAY], {}, minutes)


GO = [(101.1 + .3 * k, 101.45 + .3 * k, 101.05 + .3 * k, 101.4 + .3 * k, 1500) for k in range(12)]


def test_backtest_uses_the_same_rules_and_no_later_data():
    rows = past() + breakout_day(extra=GO)
    res = _run(rows)
    assert len(res["trades"]) == 1 and res["coarse"] > 0 and res["fine"] == 0
    s, (_, live) = res["setups"][0], signal(rs={})
    assert (s.trigger, s.first_stop, s.confidence) == (pytest.approx(live.planned_entry, abs=.05), pytest.approx(live.stop, abs=.05), live.confidence)   # (1 paisa steps here)
    crash = _run(past() + breakout_day(extra=GO[:3] + [(90, 90, 80, 80, 9e4)] * 3))["setups"][0]
    assert crash.history[:6] == s.history[:6]                            # what follows never reaches back


def test_backtest_prefers_minute_candles():
    rows = past() + breakout_day(extra=GO)
    idx = pd.date_range(at("09:55"), periods=60, freq="1min")
    p = [101.1 + .06 * k for k in range(60)]
    m1 = pd.DataFrame({"open": p, "high": [x + .08 for x in p], "low": [x - .02 for x in p], "close": [x + .06 for x in p]}, index=idx)
    res = _run(rows, lambda sid, day: m1)
    assert res["fine"] > 0 and res["coarse"] == 0
    assert res["trades"][0]["entry_time"] < "10:00"


def test_false_breakouts_are_limited_and_reported():
    fail = [(101.1, 101.3, 100.2, 100.3, 1500), (100.3, 100.5, 100.2, 100.4, 1000), (100.4, 100.6, 100.3, 100.5, 1000), (100.5, 100.7, 100.4, 100.6, 1000), (100.6, 100.8, 100.5, 100.7, 1000)]
    again = [(100.7, 101.75, 100.65, 101.7, 4000), (101.7, 101.9, 100.2, 100.3, 2000)]
    res = _run(past() + breakout_day(extra=fail + again + fail[1:] + again), max_extension_atr=3)
    assert 1 <= len(res["setups"]) <= config.SETUPS_MAX_PER_DAY and all(t["r_multiple"] <= 0 for t in res["trades"])
    rep = sb.report(res, only("morning_breakout"), [DAY], 500_000)
    md = sb.markdown(rep)
    assert "Profit factor" in md and "Max drawdown" in md and "Entry time" in md and rep["all"]["trades"] == len(res["trades"])
    assert rep["rejected"]["morning_breakout"]
