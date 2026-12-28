"""Trade setups: the live worker, saving, restart recovery, switching at runtime, the API and the tab in a real browser."""
import copy
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

import config
from screener import settings as st
from screener.store import MarketStore
from screener.ticks import TickSizes
from screener.trade_setups.lifecycle import State as S
from screener.trade_setups.repository import SetupRepository
from screener.trade_setups.service import SetupService
from tests.setups_helpers import DAY, at, breakout_day, frame, only, past, signal


class Data:
    """The screener's shared data, scripted: a clock, live prices, 1-min feed bars and the real candle database."""

    def __init__(self, store):
        self.store, self.t, self.price, self.minutes, self.state = store, at("09:50"), 100.5, [], "live"
        self.engine = SimpleNamespace(data_state=lambda now: self.state, sector_map={})

    def now(self): return self.t
    def ids(self): return {"AAA": "1"}
    def phase(self, now): return "open" if at("09:15") <= now < at("15:30") else "closed"
    def benchmark(self): return {"day": 0.0, "15m": 0.0, "5m": 0.0}, 1.0, {}

    def rows(self):
        return {"AAA": {"symbol": "AAA", "ltp": self.price, "passes_filters": True, "rvol": 2.0, "ret": {"5m": .1, "15m": .5, "day": 1.0, "30m": None, "60m": None},
                        "vs_sector": {"5m": .1, "15m": .5, "day": .8, "30m": None, "60m": None}}}

    def bars(self, sym):
        if not self.minutes:
            return None
        t, o, h, lo, c, v = zip(*self.minutes)
        return list(t), list(o), list(h), list(lo), list(c), list(v)


def put(store, rows):
    df = frame(rows)
    store.upsert_candles("NSE_EQ", "1", "5", df)
    store.extend_coverage("NSE_EQ", "1", "5", df.index[0].to_pydatetime(), df.index[-1].to_pydatetime() + timedelta(minutes=5, seconds=8))


@pytest.fixture
def world(tmp_path):
    store = MarketStore(tmp_path / "m.sqlite")
    put(store, past() + breakout_day())
    d = Data(store)

    def make(c=None):
        s = SetupService(d, config, c or only("morning_breakout"), SetupRepository(store), TickSizes(None), config.BACKTEST["costs"])
        s.initialize(threading.Event())
        return s
    return d, make, store


def test_from_signal_to_exit_and_every_step_is_saved(world):
    d, make, store = world
    svc = make()
    d.t = at("09:55") + timedelta(seconds=2)
    svc.cycle()
    assert not svc.setups or svc.setups[0].state == S.SETUP_DETECTED                  # the 09:50 candle hasn't settled yet
    d.t = at("09:55") + timedelta(seconds=8)
    svc.cycle()
    r = svc.snapshot()["rows"]["AAA|morning_breakout"]
    assert r["group"] == "pending" and r["entry"] is None and r["trigger"] > r["signal_price"] and r["ltp"] == 100.5 and r["rr"] == 2.0
    rev, r0 = svc.snapshot()["rev"], r["rev"]
    svc.cycle()
    assert svc.snapshot()["rev"] == rev and svc.snapshot()["rows"]["AAA|morning_breakout"]["rev"] == r0       # nothing changed: nothing sent
    n = svc.stats["evaluated"]
    svc.cycle()
    assert svc.stats["evaluated"] == n                                                # a candle is evaluated once
    s = svc.setups[0]
    for sec, p in ((20, s.trigger - .05), (22, s.trigger), (24, None), (26, None)):
        d.t = at("09:55") + timedelta(seconds=sec)
        d.price = p or (s.targets[0] if sec == 24 else s.entry - .05)
        svc.cycle()
    assert [h["to"] for h in s.history][4:] == ["ENTRY_TRIGGERED", "TRADE_ACTIVE", "TARGET_1_HIT", "STOPLOSS_HIT", "CLOSED"]
    assert [h["to_state"] for h in svc.repo.states(s.id)] == [h["to"] for h in s.history]
    h = svc.repo.history(str(DAY))
    assert len(h) == 1 and h[0]["entry_price"] == s.entry and h[0]["state"] == "CLOSED" and svc.repo.performance()[0]["trades"] == 1


def test_watched_setups_are_limited_and_not_saved(world):
    from dataclasses import replace
    d, make, _ = world
    svc = make()
    d.t = at("09:50") + timedelta(seconds=8)                                          # the candle before the breakout
    svc.cycle()
    assert svc.snapshot()["rows"]["AAA|morning_breakout"]["group"] == "watching" and svc.repo.load(str(DAY)) == []
    svc.apply_config(replace(svc.scfg, watch_max=0))
    svc.cycle()
    assert svc.snapshot()["rows"] == {} and svc.status()["watched"] == 1
    d.t = at("09:55") + timedelta(seconds=8)
    svc.cycle()
    assert [h["to_state"] for h in svc.repo.states(svc.setups[0].id)][:2] == ["STOCK_IDENTIFIED", "SETUP_DETECTED"]      # its earlier steps too


def test_stale_prices_trigger_nothing(world):
    d, make, _ = world
    svc = make()
    d.t = at("09:55") + timedelta(seconds=8)
    svc.cycle()
    d.state, d.price, d.t = "stale", 200.0, d.t + timedelta(seconds=5)
    svc.cycle()
    assert svc.setups[0].state == S.ENTRY_PENDING and "stale" in svc.status()["note"]


def _pending(d, make):
    svc = make()
    d.t = at("09:55") + timedelta(seconds=8)
    svc.cycle()
    assert svc.setups[0].state == S.ENTRY_PENDING
    return svc


def test_restart_carries_on_and_replays_what_was_missed(world):
    d, make, _ = world
    old = _pending(d, make).setups[0]
    p = old.trigger
    d.minutes = [(at("09:56") + timedelta(minutes=k), p - .02 + .1 * k, p + .1 + .1 * k, p - .05 + .1 * k, p + .08 + .1 * k, 500) for k in range(3)]
    d.t, d.price = at("10:00"), p + .3
    new = make()
    s = new.setups[0]
    assert s.id == old.id and s.is_open and s.entry_time == at("09:57") and len(new.setups) == 1
    new.cycle()
    assert len(new.repo.history()) == 1                                               # no second copy


def test_restart_the_next_day_never_invents_a_result(world):
    d, make, store = world
    svc = _pending(d, make)
    s = svc.setups[0]
    d.t, d.price = at("09:56"), s.trigger
    svc.cycle()
    assert s.is_open
    d.t = datetime(2026, 12, 23, 9, 20)
    new = make()
    new.cycle()
    assert new.setups == []
    h = new.repo.history(str(DAY))[0]
    assert h["state"] == "CLOSED" and h["result_r"] is None and new.repo.performance() == []


def test_the_database_refuses_the_same_signal_twice(world):
    _, _, store = world
    repo = SetupRepository(store)
    a, b = signal()[1], signal()[1]
    assert repo.save([a]) == [] and repo.save([b]) == [b] and len(repo.history()) == 1


def test_an_older_database_gets_the_tables(tmp_path):
    f = tmp_path / "old.sqlite"
    x = MarketStore(f)
    with x.conn:
        x.conn.executescript("DROP VIEW strategy_performance; DROP TABLE trade_state_history; DROP TABLE trade_records; DROP TABLE trading_signals; UPDATE meta SET value='13' WHERE key='schema_version'")
    x.close()
    y = MarketStore(f)
    assert SetupRepository(y).save([signal()[1]]) == []


def test_settings_apply_to_the_running_worker(world):
    d, make, _ = world
    svc = _pending(d, make)
    svc.apply_config(only("pullback"))                                                # Morning Breakout switched off
    svc.cycle()
    assert svc.setups[0].state == S.CANCELLED and "switched off" in svc.setups[0].reason


def test_one_bad_stock_doesnt_stop_the_worker(world, monkeypatch):
    d, make, _ = world
    svc = make()
    monkeypatch.setattr(svc.source, "candles", lambda *a, **k: 1 / 0)
    d.t = at("09:55") + timedelta(seconds=8)
    svc.cycle()
    assert svc.stats["errors"] == 1 and "AAA" in svc.stats["last_error"]


def test_why_not(world):
    d, make, _ = world
    svc = make(only("volume_breakout"))
    d.t = at("09:55") + timedelta(seconds=8)
    svc._configure(only("volume_breakout", rvol_min=9))
    svc.cycle()
    w = svc.why("AAA")
    assert w["candle"] == "09:50" and any("RVOL 4.0× is under 9×" in x for r in w["reasons"] for x in r["reasons"])


def test_settings_are_checked():
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    dflt = st.capture_defaults(cfg)
    ok = st.apply(cfg, {"SETUPS_STRATEGIES.pullback.rvol_min": 1.2}, dflt)
    assert ok["applied"] and not ok["restart"] and cfg.SETUPS_STRATEGIES["pullback"]["rvol_min"] == 1.2 and config.SETUPS_STRATEGIES["pullback"]["rvol_min"] == 1.5
    assert st.apply(cfg, {"SETUPS_STRATEGIES.pullback.t2": 0.5}, dflt)["errors"]
    assert st.apply(cfg, {"SETUPS_BOOK_1": 0.9}, dflt)["errors"]


# ---------------------------------------------------------------------------- the app
def test_api_and_tab_in_a_real_browser(tmp_path):
    import uvicorn
    from fastapi.testclient import TestClient

    from app import create_app
    from screener.demo_client import DemoClient
    from screener.engine import ScreenerEngine
    from screener.trade_setups import TradeSetupsPlugin
    from tests.test_signal_lifecycle import Page, browser_binary, free_port, wait_for
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    cfg.SETUPS_STRATEGIES["pullback"]["enabled"] = True
    client = DemoClient(["ITC", "TCS"], speed=0, start="11:00", benchmark=cfg.BENCHMARK)
    engine = ScreenerEngine(client, ["ITC", "TCS"], cfg)
    engine.store = MarketStore(tmp_path / "x.sqlite")
    plugin = TradeSetupsPlugin(engine, cfg)
    app = create_app(engine, cfg, tmp_path / "settings.json", st.capture_defaults(cfg), setups=plugin)
    http = TestClient(app)
    assert http.get("/api/setups").json()["status"]["state"] == "DISABLED"
    assert http.post("/api/setups/enable", content="x").status_code == 415
    assert http.post("/api/setups/order", json={}).status_code == 404                 # there is nothing here that trades
    assert http.post("/api/setups/config", json={"changes": {"PORT": 1}}).status_code == 400
    assert http.get("/api/setups/history?day=x").status_code == 400
    http.post("/api/setups/enable", json={})
    assert wait_for(lambda: http.get("/api/setups/status").json()["state"] == "RUNNING")
    http.post("/api/setups/enable", json={})
    assert sum(t.name == "trade-setups" for t in threading.enumerate()) == 1
    http.post("/api/setups/config", json={"changes": {"SETUPS_STRATEGIES.pullback.enabled": False}})
    assert plugin.controller.service is not None and not plugin.scfg.strategies["pullback"].enabled
    http.post("/api/setups/disable", json={})
    assert http.get("/api/setups/status").json()["state"] == "DISABLED" and cfg.SETUPS_ENABLED is False
    http.post("/api/setups/enable", json={})
    assert wait_for(lambda: http.get("/api/setups/status").json()["state"] == "RUNNING")
    if not browser_binary():
        plugin.shutdown()
        pytest.skip("no Chrome here")
    from screener.trade_setups.execution import price_bar
    from screener.trade_setups.service import public
    e, a = signal()
    b = signal(sign=-1)[1]
    b.symbol, b.confidence = "BBB", 99
    svc = plugin.controller.service
    rows = {"AAA|morning_breakout": a, "BBB|morning_breakout": b}

    def publish(*_):
        svc.rev += 1
        svc._rows = {k: {**public(s, 101.0, e), "rev": svc.rev} for k, s in rows.items()}
    svc._publish = publish
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=(port := free_port()), log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started)
    engine.run_once() if hasattr(engine, "run_once") else None
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    try:
        js = page.js
        page.until("window.SetupsTab && window.SetupsTab.count() === 2")
        page.until("!!document.querySelector('[data-tab=setups]')")
        js("document.querySelector('[data-tab=setups]').click()")
        page.until("document.querySelectorAll('#suTable tbody tr').length === 2")
        assert js("document.querySelector('#suTable tbody tr').dataset.setup") == "BBB|morning_breakout"        # the highest confidence first
        js("document.querySelector('tr[data-setup^=AAA]').cells[3].click(); window._tr = document.querySelector('tr[data-setup^=AAA]'); window._cell = _tr.cells[0].firstChild; 1")
        page.until("!document.getElementById('suDetail').hidden")
        e.step(a, price_bar(a.trigger, at("09:56")), at("14:45"), at("15:15"))
        page.until("document.querySelector('tr[data-setup^=AAA]').textContent.includes('Active')")
        assert js("_tr.isConnected && _tr.classList.contains('su-sel') && _tr.cells[0].firstChild === _cell") is True   # same row, still selected, only changed cells rewritten
        js("(() => { const s = document.getElementById('suDir'); s.value = 'SHORT'; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        page.until("document.querySelectorAll('#suTable tbody tr').length === 1")
        js("document.querySelector('[data-strat=pullback]').click()")
        assert wait_for(lambda: plugin.scfg.strategies["pullback"].enabled)
        page.until("!document.getElementById('suOn').disabled")
        js("document.getElementById('suOn').click()")
        assert wait_for(lambda: not plugin.controller.enabled)
        page.until("document.getElementById('suEmpty').textContent.includes('Switched off') && !document.getElementById('suOn').disabled")
        js("document.getElementById('suOn').click()")
        assert wait_for(lambda: plugin.controller.enabled)
    finally:
        page.close()
        server.should_exit = True
        plugin.shutdown()
