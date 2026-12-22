"""Price steps, risk / reward arithmetic, validation and the confidence score."""
import pytest

import config
from screener.risk_management.engine import ConfidenceEngine, RiskRewardValidator, Selection
from screener.risk_management.engine.confidence_engine import POINTS, label
from screener.risk_management.models import (RiskReward, Side, StopCandidate, TargetCandidate, nse_tick, round_to_tick,
                                             tighten_only)
from screener.risk_management.models.risk_reward import net_ratio
from screener.risk_management.services import TickSizes
from tests.risk_helpers import ctx, made

BUY, SELL = Side.BUY, Side.SELL


@pytest.mark.parametrize("price,tick", [(80, 0.01), (249.99, 0.01), (250, 0.05), (999, 0.05), (1000, 0.1), (4999, 0.1),
                                        (5000, 0.5), (10000, 1.0), (20000, 5.0), (140000, 5.0)])
def test_nse_tick_bands(price, tick):
    assert nse_tick(price) == tick


def test_rounding_to_a_tick():
    assert round_to_tick(100.07, 0.05) == 100.05 and round_to_tick(100.08, 0.05) == 100.1
    assert round_to_tick(100.09, 0.05, "down") == 100.05 and round_to_tick(100.01, 0.05, "up") == 100.05
    for mode in ("down", "up", "nearest"):                              # already a multiple: unchanged (float noise)
        assert [round_to_tick(k * 0.05, 0.05, mode) for k in (2001, 5003, 19999)] == [100.05, 250.15, 999.95]
    assert round_to_tick(123.456, 0) == 123.456


def test_ticks_come_from_dhans_list_with_the_bands_as_fallback(tmp_path):
    f = tmp_path / "scrip_master.csv"
    head = "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_INSTRUMENT_NAME\n"
    f.write_text(head + "NSE,E,MARUTI,100.0000,EQUITY\nNSE,E,TATASTEEL,1.0000,EQUITY\nBSE,E,ITC,1.0000,EQUITY\n", encoding="utf-8")
    t = TickSizes(f)
    t.load()
    assert t.tick("MARUTI", 12000) == 1.0 and t.tick("TATASTEEL", 160) == 0.01 and t.tick("ITC", 300) == 0.05
    missing = TickSizes(tmp_path / "none.csv")
    missing.load()
    assert missing.tick("X", 1500) == 0.1


def test_ratio_and_the_ratchet():
    assert RiskReward.of(BUY, 100, 98, 104).ratio == 2 == RiskReward.of(SELL, 100, 102, 96).ratio
    assert RiskReward.of(BUY, 100, 100, 104).ratio is None
    assert tighten_only(BUY, 98, 97) == 98 and tighten_only(BUY, 98, 99) == 99                # never further away
    assert tighten_only(SELL, 102, 103) == 102 and tighten_only(SELL, 102, 101) == 101


def test_net_ratio_is_lower_after_costs():
    for side, stop, target in ((BUY, 495, 510), (SELL, 505, 490)):
        net = net_ratio(side, 500, stop, target, config.BACKTEST["costs"], 100_000)
        assert 1.5 < net < 2.0


@pytest.mark.parametrize("side,stop,target,kind", [
    (BUY, 98, 104, ""), (SELL, 102, 96, ""), (BUY, 101, 104, "direction"), (BUY, 98, 99, "direction"), (SELL, 99, 96, "direction"),
    (SELL, 102, 101, "direction"), (BUY, 100, 104, "direction"), (BUY, 98, 103.9, "rrr")])
def test_validation(side, stop, target, kind):
    v = RiskRewardValidator().check(ctx(made(), side), stop, target)
    assert v.ok == (kind == "") and v.kind == kind


def test_a_major_level_blocks_a_target_a_minor_or_touching_one_does_not():
    check = RiskRewardValidator().check
    wall = made(levels=[("previous day high", 102.0, 0.75)])
    v = check(ctx(wall), 98, 104)
    assert v.kind == "blocked" and "previous day high 102.00" in v.reason
    assert check(ctx(wall), 99, 102).ok                                                     # at the level is fine
    assert check(ctx(made(levels=[("pivot R1", 102.0, 0.45)])), 98, 104).ok
    assert check(ctx(made(levels=[("day high", 100.2, 0.75)])), 98, 104).ok                 # being broken right now
    assert check(ctx(made(levels=[("day low", 98.0, 0.75)]), SELL), 102, 96).kind == "blocked"
    assert check(ctx(wall, major_level=0.8), 98, 104).ok                                    # configurable


# ---------------------------------------------------------------- confidence
def selection(stops=("swing", "atr", "vwap"), evaluated=5):
    st = [StopCandidate(m, 98.5 + i / 10, 0.9, "") for i, m in enumerate(stops)]
    t = [TargetCandidate("support_resistance", 103.0, 0.9, ""), TargetCandidate("risk_reward", 103.1, 0.5, "")]
    return Selection(stop=st[0], target=t[0], rrr=2.0, stops=tuple(st), targets=tuple(t), evaluated_stops=evaluated)


def strong(**over):
    return made(**{**dict(swings=[("low", 30, 98.7, 1.0)], levels=[("previous day high", 103.1, 0.9)], vwap=99.0,
                          emas=[(9, 99.5, 0.4, 1.0), (20, 99.0, 0.4, 1.0), (50, 98.0, 0.4, 1.0)]), **over})


def test_confidence_is_higher_with_more_support_and_stays_within_0_and_100():
    c = ConfidenceEngine()
    good, parts = c.score(ctx(strong()), selection())
    weak, _ = c.score(ctx(made(vwap=101.0, emas=[(9, 101, 0, 0), (20, 102, 0, 0)], atr_ratio=3.0)), selection(("swing",)))
    assert 0 <= weak < 50 < 75 <= good <= 100 and sum(POINTS.values()) == 100
    assert set(parts) == set(POINTS) and all(p <= of for p, of in parts.values())


def test_confidence_leaves_out_what_was_not_measured_and_is_withheld_with_too_little():
    c = ConfidenceEngine()
    _, parts = c.score(ctx(strong(vwap=None)), selection())
    assert "vwap" not in parts
    none, parts = c.score(ctx(made(atr_ratio=None)), selection(("atr",), evaluated=1))
    assert none is None and "agreement" not in parts                                       # no number is made up
    assert c.score(ctx(strong()), Selection(reason="no stop")) == (None, {})
    assert [label(x) for x in (100, 85, 84, 70, 69, 50, 49, 0, None)] == ["High", "High", "Good", "Good", "Moderate", "Moderate", "Low", "Low", None]
