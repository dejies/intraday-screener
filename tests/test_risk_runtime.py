"""The levels inside the running screener: the worker, ON / OFF, settings while it works, the API and the dashboard."""
import threading
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
from app import create_app, load_watchlist
from screener import settings as st
from screener.cache import CachedClient
from screener.demo_client import DemoClient
from screener.engine import ScreenerEngine
from screener.risk_management import RiskManagementPlugin
from screener.risk_management.config import RiskManagementConfig
from screener.risk_management.engine import LevelsCalculator
from screener.risk_management.models import Side
from screener.risk_management.services import RiskManagementService, TickSizes, TradeBook
from screener.signal_scanner.service import MarketData
from screener.store import MarketStore
from tests.risk_helpers import path, session, yesterday
from tests.test_signal_lifecycle import Page, browser_binary, free_port, wait_for
from tests.test_signal_scanner import FakeEngine, at, ns


DAY_OFF = date(2026, 12, 19)                                  # a Saturday


class Source:
    """Candles straight from memory, cut at the completed ones, like CandleSource."""

    def __init__(self, today):
        self.df = pd.concat([yesterday(), session(today)])
        self.reads, self.lag = 0, 0

    def candles(self, sym, sid, tf, day, now, settle, lookback):
        self.reads += 1
        done = self.df[self.df.index + pd.Timedelta(minutes=tf) <= pd.Timestamp(now - timedelta(seconds=settle))]
        return done.iloc[: len(done) - self.lag], None, {}

    def clear(self): pass                                     # noqa: E704
    def drop_day(self, day): pass                             # noqa: E704


UP = path((0, 100), (18, 100.2), (22, 102.5), (26, 101.8), (32, 104), (60, 110))


def service(tmp_path, now="12:01", price=104.0, bias="bullish", **over):
    rows = [{"symbol": "AAA", "ltp": price, "bias": bias, "passes_filters": True},
            {"symbol": "BBB", "ltp": 50.0, "bias": "neutral", "passes_filters": True},
            {"symbol": "CCC", "ltp": 70.0, "bias": "bearish", "passes_filters": False}]
    eng = FakeEngine(MarketStore(":memory:"), at(now), rows, {"AAA": "1", "BBB": "2", "CCC": "3"})
    src = Source(UP)
    svc = RiskManagementService(MarketData(eng), RiskManagementConfig(enabled=True, **over), LevelsCalculator(), TickSizes(None),
                                TradeBook(tmp_path / "trades.json"), source=src)
    return svc, eng, src


def row(svc, sym="AAA"):
    return svc.snapshot()["rows"].get(sym)


# ---------------------------------------------------------------- the worker
def test_only_listed_stocks_with_a_direction_get_levels_and_only_changes_are_published(tmp_path):
    svc, eng, src = service(tmp_path)
    svc.cycle()
    snap = svc.snapshot()
    assert set(snap["rows"]) == {"AAA"} and row(svc)["status"] == "VALID" and row(svc)["side"] == "BUY"
    svc.cycle()
    assert svc.snapshot()["rev"] == snap["rev"] and src.reads == 1                 # nothing changed: nothing recalculated
    eng.row("AAA")["ltp"] = 104.01
    svc.cycle()
    assert svc.stats["calculated"] == 1                                             # under 0.1 ATR
    eng.row("AAA")["ltp"] = 104.3
    svc.cycle()
    assert row(svc)["entry"] == 104.3 and svc.stats["calculated"] == 2 and src.reads == 1
    eng.clock["t"] = at("12:06")
    svc.cycle()
    assert src.reads == 2 and row(svc)["as_of"].endswith("12:00")                    # a new completed candle
    eng.row("AAA")["bias"] = "neutral"
    svc.cycle()
    assert not svc.snapshot()["rows"]


def test_a_forming_candle_is_never_used(tmp_path):
    svc, _, src = service(tmp_path, now="12:04")
    svc.cycle()
    a = {k: v for k, v in row(svc).items() if k != "rev"}
    src.df.loc[src.df.index >= pd.Timestamp(at("12:00")), ["high", "low", "close"]] = [500.0, 1.0, 400.0]
    svc.request_refresh()
    svc.cycle()
    assert {k: v for k, v in row(svc).items() if k != "rev"} == a


def test_missing_stale_and_early_data_is_pending(tmp_path):
    svc, eng, src = service(tmp_path)
    src.lag = 3
    svc.cycle()
    assert row(svc)["status"] == "PENDING" and "stale" in row(svc)["reason"] and row(svc)["stop"] is None
    svc, eng, src = service(tmp_path, now="09:17")
    svc.cycle()
    assert "first completed candle" in row(svc)["reason"]
    svc, eng, _ = service(tmp_path, price=None)
    svc.cycle()
    assert row(svc)["reason"] == "no price yet"
    svc, eng, _ = service(tmp_path)
    eng.data_state = lambda now: "stale"
    svc.cycle()
    assert "prices are stale" in row(svc)["reason"]
    eng.data_state = lambda now: "live"
    svc.cycle()
    assert row(svc)["status"] == "VALID"


def test_one_failing_stock_does_not_stop_the_others(tmp_path):
    svc, eng, src = service(tmp_path)
    eng.row("BBB")["bias"] = "bullish"
    real = src.candles
    src.candles = lambda sym, *a: 1 / 0 if sym == "AAA" else real(sym, *a)
    svc.cycle()
    assert row(svc)["status"] == "PENDING" and row(svc, "BBB") is not None and svc.stats["errors"] == 1
    src.candles = real
    svc.cycle()
    assert row(svc)["status"] == "VALID"


def test_settings_changed_in_the_middle_of_a_calculation_never_mix(tmp_path):
    svc, *_ = service(tmp_path)
    calc = svc.calculator.calculate
    atr = RiskManagementConfig(enabled=True, stop_method="atr", target_method="risk_reward")

    def slow(*a):
        out = calc(*a)
        svc.apply_config(atr)                                 # another thread saves a setting meanwhile
        svc.calculator.calculate = calc
        return out
    svc.calculator.calculate = slow
    svc.cycle()
    assert row(svc) is None                                    # made with the old settings: not published
    svc.cycle()
    assert row(svc)["sl_method"] == "ATR" and row(svc)["target_method"] == "Risk-Reward"


# ---------------------------------------------------------------- intraday
def test_no_new_trade_after_the_last_entry_and_square_off_for_an_entered_one(tmp_path):
    svc, eng, src = service(tmp_path, now="14:45")
    src.df = pd.concat([yesterday(), session(path((0, 100), (55, 100.2), (60, 102), (62, 101.6), (74, 104)))])
    svc.cycle()
    assert row(svc)["status"] == "VALID" and "too late" not in svc.status()["note"]
    stop = svc.enter("AAA")["stop"]
    eng.row("BBB")["bias"] = "bullish"
    eng.clock["t"] = at("14:46")
    svc.cycle()
    late = row(svc, "BBB")
    assert late["status"] == "INVALID" and "no entries after 14:45" in late["reason"] and late["target1"] is None
    assert row(svc)["entered"] and not row(svc)["reason"] and "too late" in svc.status()["note"]
    eng.clock["t"] = at("15:15")
    svc.cycle()
    assert "should be closed" in row(svc)["reason"] and row(svc)["stop"] == stop
    svc.apply_config(RiskManagementConfig(enabled=True, last_entry="15:20", exit_time="15:25"))      # the times are settings
    svc.cycle()
    assert "too late" not in row(svc, "BBB")["reason"] and not row(svc)["reason"]


def test_targets_must_fit_the_time_left():
    from screener.intraday_window import reach_atr, window
    last, out = window(at("10:00"))
    assert (last, out) == (at("14:45"), at("15:15")) and window(at("10:00", DAY_OFF)) is None
    assert [round(reach_atr(at(t), out, 5, 12), 1) for t in ("10:00", "13:30", "14:45", "15:14")] == [12, 9.2, 4.9, 2.0]
    assert reach_atr(at("13:30"), out, 15, 12) < reach_atr(at("13:30"), out, 5, 12)


def test_a_special_session_keeps_its_distance_from_the_close(monkeypatch):
    from datetime import time as clock
    from screener import intraday_window
    monkeypatch.setattr(intraday_window, "get_calendar", lambda: SimpleNamespace(session_times=lambda d: (clock(18, 0), clock(19, 0))))
    assert intraday_window.window(at("18:05")) == (at("18:15"), at("18:45"))


# ---------------------------------------------------------------- entered trades
def test_an_entered_trade_is_frozen_and_its_stop_never_moves_away(tmp_path):
    svc, eng, _ = service(tmp_path, max_sl_pct=5)
    svc.cycle()
    before = row(svc)
    t = svc.enter("AAA", 104.2)
    assert t["entered"] and t["entry"] == 104.2 and (t["stop"], t["target1"]) == (before["stop"], before["target1"])
    with pytest.raises(ValueError, match="already"):
        svc.enter("AAA")
    eng.row("AAA").update(ltp=101.0, bias="bearish")
    svc.apply_config(RiskManagementConfig(enabled=True, stop_method="atr", atr_mult=4, max_sl_pct=20))
    svc.cycle()
    assert row(svc)["stop"] == before["stop"] and row(svc)["side"] == "BUY"
    svc.apply_config(RiskManagementConfig(enabled=True, stop_method="atr", max_sl_pct=20, trail_stop=True))
    svc.cycle()
    assert row(svc)["stop"] == before["stop"]                   # trailing proposes a lower stop: refused
    eng.row("AAA")["ltp"] = 106.0
    svc.cycle()
    tight = row(svc)["stop"]
    assert before["stop"] < tight < 106.0
    # another start of the app the same day remembers it; ending it goes back to fresh levels
    again, eng2, _ = service(tmp_path)
    again.cycle()
    assert row(again)["entered"] and row(again)["stop"] == tight
    assert again.exit("AAA") and not again.exit("AAA")
    again.cycle()
    assert not row(again)["entered"]
    with pytest.raises(ValueError, match="between"):
        again.enter("AAA", 90.0)


def test_an_entered_trade_leaves_the_table_the_next_day(tmp_path):
    svc, eng, _ = service(tmp_path)
    svc.cycle()
    svc.enter("AAA")
    eng.row("AAA")["bias"] = "neutral"
    eng.clock["t"] = at("09:16", at("12:00").date() + timedelta(days=3))                 # the app ran over the weekend
    svc.cycle()
    assert row(svc) is None


def test_entries_of_another_day_are_dropped(tmp_path):
    svc, *_ = service(tmp_path)
    svc.cycle()
    svc.enter("AAA")
    book = TradeBook(tmp_path / "trades.json")
    book.roll(at("12:00").date() + timedelta(days=1))
    assert book.all() == {}


# ---------------------------------------------------------------- ON / OFF with the real screener
@pytest.fixture()
def world(tmp_path):
    cfg = ns(PUSH_INTERVAL_SECONDS=0.2, DATA_DIR=tmp_path, RISK_REFRESH_SECONDS=1, RISK_MIN_RRR=1.0)
    syms = load_watchlist(config.NIFTY50_FILE)[:6]
    store = MarketStore(tmp_path / "m.sqlite")
    client = CachedClient(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), store)
    eng = ScreenerEngine(client, syms, cfg, store=store)
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    for i, r in enumerate(eng.rows):                             # a direction for every stock, whatever the demo drew
        r.update(bias="bullish" if i % 2 else "bearish", passes_filters=True)
    plugin = RiskManagementPlugin(eng, cfg, tmp_path / "trades.json")
    app = create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg), risk=plugin)
    yield SimpleNamespace(cfg=cfg, eng=eng, plugin=plugin, app=app, api=TestClient(app), syms=syms, path=tmp_path / "s.json")
    plugin.shutdown()


def workers():
    return [t for t in threading.enumerate() if t.name == "risk-levels" and t.is_alive()]


def test_switching_on_and_off_at_runtime(world):
    w, api = world, world.api
    assert api.get("/api/risk").json()["rows"] == {} and not workers()                 # OFF: nothing runs, nothing is shown
    rows_before = [dict(r) for r in w.eng.rows]
    assert api.post("/api/risk/enable", json={}).json()["enabled"]
    assert wait_for(lambda: len(w.plugin.view()["rows"]) == 6, timeout=10) and len(workers()) == 1
    api.post("/api/risk/enable", json={})
    assert len(workers()) == 1 and '"RISK_ENABLED": true' in w.path.read_text()
    v = api.get("/api/risk").json()
    assert v["active"] and {r["side"] for r in v["rows"].values()} == {"BUY", "SELL"}
    assert api.get(f"/api/risk?since={v['rev']}").json()["rows"] == {} or w.plugin.view()["rev"] > v["rev"]
    assert api.post("/api/risk/disable", json={}).json()["state"] == "DISABLED" and not workers()
    off = api.get(f"/api/risk?since={v['rev']}").json()
    assert not off["active"] and set(off["symbols"]) == set(v["rows"])                    # kept, but marked inactive
    calculated = off["rev"]
    time.sleep(1.2)
    assert api.get("/api/risk").json()["rev"] == calculated                              # nothing new while OFF
    assert [dict(r) for r in w.eng.rows] == rows_before and api.get("/api/state").status_code == 200   # the scanner didn't notice
    api.post("/api/risk/enable", json={})
    assert wait_for(lambda: len(w.plugin.view(off["rev"])["rows"]) == 6, timeout=10)      # a page that waited gets every row


def test_many_threads_switching_leave_one_worker_or_none(world):
    acts = [world.plugin.enable, world.plugin.disable, world.plugin.config_changed, world.plugin.restart] * 4
    ts = [threading.Thread(target=a) for a in acts]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert len(workers()) <= 1
    world.plugin.disable()
    assert not workers()


def test_settings_reach_the_running_worker_without_a_restart(world):
    w, api = world, world.api
    api.post("/api/risk/enable", json={})
    assert wait_for(lambda: len(w.plugin.view()["rows"]) == 6, timeout=10)
    starts = w.plugin.get_status()["starts"]
    r = api.post("/api/risk/config", json={"changes": {"RISK_STOP_METHOD": "atr", "RISK_TARGET_METHOD": "risk_reward", "RISK_RRR": 3.0}})
    assert r.status_code == 200 and r.json()["status"]["config"]["stop_method"] == "atr"

    def applied():
        rows = [x for x in w.plugin.view()["rows"].values() if x["stop"]]
        return rows and all(x["sl_method"] == "ATR" and (not x["rrr"] or 2.98 <= x["rrr"] <= 3.1) for x in rows)
    assert wait_for(applied, timeout=5)
    api.post("/api/settings", json={"changes": {"RISK_ATR_MULT": 2.0, "RISK_MAX_SL_PCT": 10.0}})       # the Settings page works too
    assert wait_for(lambda: all(not x["stop"] or "2 × ATR" in " ".join(x["explanation"]) or x["reason"] for x in w.plugin.view()["rows"].values()), timeout=5)
    time.sleep(1.2)
    stop = lambda x: abs(x["entry"] - x["stop"]) if x["stop"] else None                      # noqa: E731
    before = {k: stop(x) for k, x in w.plugin.view()["rows"].items()}
    api.post("/api/settings", json={"changes": {"RISK_ATR_MULT": 1.0, "RISK_MAX_SL_PCT": 5.0}})
    assert wait_for(lambda: any(before[k] and stop(x) and stop(x) < before[k] * 0.6 for k, x in w.plugin.view()["rows"].items()), timeout=5)
    assert w.plugin.get_status()["starts"] == starts
    api.post("/api/settings", json={"changes": {"RISK_ENABLED": False}})
    assert w.plugin.get_status()["state"] == "DISABLED"


def test_api_refuses_what_it_should(world):
    api = world.api
    assert api.post("/api/risk/enable", content="x").status_code == 415
    assert api.post("/api/risk/explode", json={}).status_code == 404
    assert api.post("/api/risk/config", json={"changes": {"MIN_PRICE": 1}}).status_code == 400
    for bad in ({"RISK_ATR_MULT": 9}, {"RISK_ATR_MULT": 0.1}, {"RISK_STOP_METHOD": "guess"}, {"RISK_RRR": 7}, {"RISK_LAST_ENTRY": "15:20"}, {"RISK_EXIT_TIME": "16:00"}, {"RISK_MIN_TARGET_ATR": 9, "RISK_MAX_TARGET_ATR": 5},
                {f"RISK_STOP_WEIGHTS.{k}": 0 for k in ("swing", "atr", "vwap", "ema", "breakout")}):
        assert api.post("/api/risk/config", json={"changes": bad}).status_code == 422, bad
    assert api.post("/api/risk/entered", json={"symbol": world.syms[0]}).status_code == 409      # OFF
    assert api.post("/api/risk/entered", json={"symbol": "<x>"}).status_code == 400
    assert api.post("/api/risk/entered", json={"symbol": "ITC", "price": -1}).status_code == 400


def test_a_failing_service_is_contained_and_recovers(world):
    def broken():
        raise RuntimeError("boom")
    good = world.plugin.controller._factory
    world.plugin.controller._factory = broken
    assert world.plugin.enable()["state"] == "ERROR" and "boom" in world.plugin.get_status()["error"]
    assert world.api.get("/api/state").status_code == 200 and world.api.get("/api/risk").json()["active"] is False
    world.plugin.controller._factory = good
    assert world.plugin.restart()["state"] in ("INITIALIZING", "RUNNING")


def test_without_a_database_it_stays_off(tmp_path):
    p = RiskManagementPlugin(FakeEngine(None, at("12:00"), [], {}), ns(DATA_DIR=tmp_path))
    assert p.get_status()["available"] is False and p.enable()["state"] == "ERROR"


# ---------------------------------------------------------------- the dashboard
@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium")
def test_the_dashboard_section_and_columns(world):
    import uvicorn
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(world.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started, timeout=10)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    heads = "[...document.querySelectorAll('#bullTable thead th')].map(t => t.textContent.replace(/ [▲▼]$/, ''))"
    try:
        page.until("!!document.querySelector('#tabs button[data-tab=votes]') && !document.getElementById('riskPanel').hidden")
        page.js("document.querySelector('#tabs button[data-tab=votes]').click(); 0")
        page.until("document.querySelectorAll('#bullTable tbody tr[data-key]').length > 0")
        plain = page.js(heads)
        assert "Stop-loss" not in plain and page.js("document.getElementById('riskOn').checked") is False      # OFF: tables as before
        page.js("window.__row = document.querySelector('#bullTable tbody tr[data-key]'); document.getElementById('riskOn').click(); 0")
        page.until("RiskLevels.state.active && RiskLevels.state.rows.size === 6", timeout=15)
        page.until(f"{heads}.includes('Confidence')")
        at_ = plain.index("Chg %") + 1
        assert page.js(heads) == plain[:at_] + ["Entry", "Stop-loss", "Target 1", "Target 2", "Risk / share", "Reward / share", "RRR", "SL method",
                                          "Target method", "SL distance %", "Confidence", "Trade status"] + plain[at_:]
        n = page.js("document.querySelectorAll('#bullTable tbody tr[data-key]').length")
        assert n == page.js("new Set([...document.querySelectorAll('#bullTable tbody tr')].map(t => t.dataset.key)).size")   # one row per stock
        # an update rewrites only the changed cells of the same row
        sym = page.js("document.querySelector('#bullTable tbody tr[data-key]').dataset.key")
        page.js("window.__tr = document.querySelector('#bullTable tbody tr[data-key]'); window.__cells = [...__tr.children].map(c => c.firstChild); 0")
        page.js(f"{{ const l = RiskLevels.state.rows.get('{sym}'); RiskLevels.state.rows.set('{sym}', {{...l, confidence: 77, confidence_label: 'Good', confidence_parts: {{}}}}); "
                "window.dispatchEvent(new Event('risk-change')); } 0")
        same = page.js("[__tr.isConnected, ...[...__tr.children].map((c, i) => c.firstChild === __cells[i])]")
        assert same[0] and same.count(False) == 1 and "77" in page.js(f"__tr.children[{at_ + 10}].textContent")
        # choosing methods by hand, with the ratio shown only where it matters
        page.js("document.querySelector('#riskConfig').open = true; document.querySelector('input[name=riskStopM][value=atr]').click(); 0")
        page.until("RiskLevels.state.status.config.stop_method === 'atr' && document.querySelector('input[name=riskStopM][value=atr]').checked")
        page.js("document.querySelector('input[name=riskTargetM][value=fibonacci]').click(); 0")
        page.until("document.getElementById('riskRrrBox').hidden === true")
        page.js("document.querySelector('input[name=riskTargetM][value=risk_reward]').click(); 0")
        page.until("document.getElementById('riskRrrBox').hidden === false")
        page.js("{ const m = document.getElementById('riskMin'); m.value = '3'; m.dispatchEvent(new Event('change', {bubbles: true})); } 0")
        page.until("document.getElementById('riskHint').textContent.includes('every setup will be Invalid')")
        # OFF: the last levels stay, marked inactive, and the button to enter a trade is gone
        page.js("document.getElementById('riskOn').click(); 0")
        page.until("!RiskLevels.state.active && document.querySelectorAll('#bullTable .rk-old').length > 0")
        assert page.js("document.querySelectorAll('[data-risk]').length") == 0 and "inactive" in page.js("document.getElementById('riskState').textContent")
        assert not workers()
    finally:
        page.close()
        server.should_exit = True


@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium")
def test_the_settings_page_changes_the_methods_without_a_restart(world):
    import uvicorn
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(world.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started, timeout=10)
    world.plugin.enable()
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/settings")
    try:
        page.until("!!document.querySelector('select[data-key=RISK_STOP_METHOD]')")
        assert "restart" not in page.js("document.querySelector('tr[data-row=RISK_STOP_METHOD]').innerText")
        page.js("for (const [k, v] of [['RISK_STOP_METHOD', 'atr'], ['RISK_TARGET_METHOD', 'risk_reward']]) { const e = document.querySelector(`select[data-key=${k}]`); "
                "e.value = v; e.dispatchEvent(new Event('change', {bubbles: true})); } document.getElementById('save').click(); 0")
        page.until("document.getElementById('result').textContent === 'saved and working now, no restart needed: Stop-loss method, Target method'")
        assert wait_for(lambda: {r["sl_method"] for r in world.plugin.view()["rows"].values() if r["stop"]} == {"ATR"}, timeout=5)
    finally:
        page.close()
        server.should_exit = True
