"""Intraday signal scanner as a plugin: switching it on and off at runtime, start / stop / restart, one worker at
most, failures that stay inside the scanner, settings changes without restarting the app, the HTTP API, and the
window in a real (headless) browser when one is installed."""
from __future__ import annotations

import copy
import json
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
from app import create_app
from screener import settings as st
from screener.cache import CachedClient
from screener.demo_client import DemoClient
from screener.engine import ScreenerEngine, load_watchlist, load_watchlist_meta
from screener.signal_scanner import IntradayScannerController, IntradayScannerPlugin, State
from screener.signal_scanner.service import IntradayScannerService
from screener.store import MarketStore
from tests.test_signal_scanner import (DAY, FakeEngine, at, fake_evals, make_service, ns,  # noqa: F401 (fixture)
                                       scanner_parts, write_list)


def wait_for(pred, timeout=8.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def workers():
    return [t for t in threading.enumerate() if t.name == "signal-scanner" and t.is_alive()]


# =========================================================================== the controller, on a scripted service
class Script:
    """A stand-in service: runs until stopped, or fails / hangs when told to."""
    made = 0

    def __init__(self, fail_init=None, fail_run_after=None, hang=0.0, ignore_stop=False):
        Script.made += 1
        self.n = Script.made
        self._refresh = threading.Event()
        self.fail_init, self.fail_run_after, self.hang, self.ignore_stop = fail_init, fail_run_after, hang, ignore_stop
        self.cycles, self.closed = 0, False

    def initialize(self, stop):
        if self.fail_init:
            raise RuntimeError(self.fail_init)

    def run(self, stop):
        if self.ignore_stop:
            time.sleep(self.hang)
            raise ValueError("late failure from a detached worker")
        while not stop.is_set():
            self.cycles += 1
            if self.fail_run_after is not None and self.cycles > self.fail_run_after:
                raise ValueError("boom")
            self._refresh.wait(0.01)
            self._refresh.clear()

    def snapshot(self):
        return {"rev": self.cycles, "lists": {"bull": [{"svc": self.n}]}}

    def status(self):
        return {"cycles": self.cycles, "svc": self.n}

    def close(self):
        self.closed = True


def controller(**script):
    made, saved = [], []

    def factory():
        s = Script(**script)
        made.append(s)
        return s

    return IntradayScannerController(factory, saved.append, join_timeout=2.0), made, saved


def test_enable_start_and_repeated_calls_keep_a_single_worker():
    c, made, saved = controller()
    assert c.get_status()["state"] == "DISABLED" and not workers()
    c.enable()
    assert wait_for(lambda: c.state == State.RUNNING) and saved == [True]
    for call in (c.enable, c.start, c.enable, c.start):
        call()
    assert len(made) == 1 and len(workers()) == 1 and c.get_status()["starts"] == 1 and saved == [True]
    st_ = c.get_status()
    assert st_["enabled"] and st_["worker_alive"] and st_["svc"] == made[0].n and st_["error"] is None
    c.disable()
    assert c.state == State.DISABLED and not workers() and made[0].closed and saved == [True, False]
    c.disable()
    assert saved == [True, False] and c.view() is None                 # idempotent; results released


def test_many_threads_switching_it_on_at_once_start_one_worker():
    c, made, _ = controller()
    gate = threading.Barrier(8)

    def go():
        gate.wait()
        (c.enable if threading.get_ident() % 2 else c.start)()

    ts = [threading.Thread(target=go) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert wait_for(lambda: c.state == State.RUNNING)
    assert len(made) == 1 and len(workers()) == 1
    c.shutdown()
    assert not workers()


def test_stop_keeps_it_on_with_the_last_results_and_start_builds_a_fresh_service():
    c, made, saved = controller()
    c.enable()
    assert wait_for(lambda: c.state == State.RUNNING and made[0].cycles > 2)
    c.stop()
    assert c.state == State.STOPPED and c.enabled and not workers() and made[0].closed
    assert c.view()["lists"]["bull"] == [{"svc": made[0].n}]           # the last results stay visible
    c.stop()
    assert c.state == State.STOPPED
    c.start()
    assert wait_for(lambda: c.state == State.RUNNING) and len(made) == 2 and c.get_status()["svc"] == made[1].n
    c.restart()
    assert wait_for(lambda: c.state == State.RUNNING) and len(made) == 3 and len(workers()) == 1
    assert made[1].closed and c.get_status()["starts"] == 3 and saved == [True]   # ON / OFF untouched
    c.shutdown()
    assert c.state == State.STOPPED and saved == [True]                # closing the app doesn't switch it off


def test_start_on_a_disabled_scanner_switches_it_on_and_restart_too():
    c, made, saved = controller()
    c.start()
    assert c.enabled and saved == [True] and wait_for(lambda: c.state == State.RUNNING)
    c.disable()
    c.restart()
    assert c.enabled and wait_for(lambda: c.state == State.RUNNING) and saved == [True, False, True]
    c.disable()


def test_a_failure_is_an_error_state_not_a_crash_and_restart_recovers():
    c, made, _ = controller(fail_run_after=3)
    c.enable()
    assert wait_for(lambda: c.state == State.ERROR)
    st_ = c.get_status()
    assert st_["error"] == "ValueError: boom" and not st_["worker_alive"] and made[0].closed
    assert c.view()["lists"]["bull"] == [{"svc": made[0].n}] and threading.main_thread().is_alive()
    c.restart()                                                          # a new service; this one fails again later
    assert wait_for(lambda: c.state in (State.RUNNING, State.ERROR)) and len(made) == 2
    c.disable()
    assert c.state == State.DISABLED and not workers()


def test_a_failing_initialisation_or_factory():
    c, made, _ = controller(fail_init="no stock to scan")
    c.enable()
    assert wait_for(lambda: c.state == State.ERROR) and c.get_status()["error"] == "RuntimeError: no stock to scan"
    c.disable()

    def broken():
        raise RuntimeError("the signal scanner needs the candle database")

    c2 = IntradayScannerController(broken)
    c2.enable(persist=False)
    assert c2.state == State.ERROR and "candle database" in c2.get_status()["error"] and not workers()


def test_a_hung_worker_is_detached_and_can_no_longer_change_the_state():
    c, made, _ = controller(hang=0.6, ignore_stop=True)
    c._join_timeout = 0.05
    c.enable()
    assert wait_for(lambda: c.state == State.RUNNING)
    c.stop()
    assert c.state == State.STOPPED
    time.sleep(0.8)                                                      # its late failure arrives after the stop
    assert c.state == State.STOPPED and c.get_status()["error"] is None
    c.disable()


# =========================================================================== the plugin, on the real service
def plugin_for(tmp_path, **settings):
    eng, cfg, dl = scanner_parts(tmp_path, **settings)
    saved = []

    def persist(on):                       # like app.py: saved as the SIGNAL_SCANNER_ENABLED setting
        saved.append(on)
        cfg.SIGNAL_SCANNER_ENABLED = on

    p = IntradayScannerPlugin(eng, cfg, persist_enabled=persist, index_downloader=dl, sources_dir=tmp_path)
    return p, eng, cfg, saved


def counts(p):
    return p.get_status().get("counts") or {}


def test_plugin_runs_the_scan_and_off_leaves_the_screener_as_it_was(tmp_path, fake_evals):
    p, eng, cfg, saved = plugin_for(tmp_path)
    before = (copy.deepcopy(eng.rows), dict(eng.ids))
    p.enable()
    assert wait_for(lambda: p.get_status().get("cycles", 0) >= 1)
    assert counts(p) == {"bull": 1, "bear": 1, "dev_bull": 1, "dev_bear": 0} and saved == [True]
    v = p.view()
    assert [r["symbol"] for r in v["lists"]["bull"]] == ["AAA"] and v["stale"] is False
    assert p.view(v["rev"]).get("unchanged") is True                    # nothing changed: the window keeps its rows
    assert p.history(DAY.isoformat())["days"] == [{"day": DAY.isoformat(), "bullish": 1, "bearish": 1}]
    p.disable()
    assert not workers() and p.get_status()["state"] == "DISABLED" and saved == [True, False]
    assert (eng.rows, eng.ids) == before                                 # the feed and the rows untouched
    assert p.view()["lists"] == {"bull": [], "bear": [], "dev_bull": [], "dev_bear": []}
    assert len(p.history()["signals"]) == 2                              # records stay after OFF


def test_thresholds_change_live_and_structural_settings_restart_only_the_scanner(tmp_path, fake_evals):
    p, eng, cfg, _ = plugin_for(tmp_path)
    p.enable()
    assert wait_for(lambda: counts(p).get("bull") == 1)
    worker = workers()[0]
    cfg.SIGNAL_SCANNER_RVOL_MIN = 5.0
    p.config_changed()
    p.refresh()
    assert wait_for(lambda: counts(p).get("bull") == 0 and counts(p).get("dev_bull") == 0)
    assert workers() == [worker] and p.get_status()["starts"] == 1     # same worker: applied live
    cfg.SIGNAL_SCANNER_TIMEFRAMES = (60, 15)
    p.config_changed()
    assert wait_for(lambda: p.get_status()["state"] == "RUNNING" and p.get_status().get("cycles", 0) >= 1)
    st_ = p.get_status()
    assert st_["starts"] == 2 and st_["config"]["timeframes"] == [15, 60] and len(workers()) == 1
    assert set(st_["last_candle"]) == {"15", "60"}
    cfg.SIGNAL_SCANNER_ENABLED = False                                    # e.g. switched off on the Settings page
    p.config_changed()
    assert p.get_status()["state"] == "DISABLED" and not workers()
    cfg.SIGNAL_SCANNER_ENABLED = True
    p.config_changed()
    assert wait_for(lambda: p.get_status()["state"] == "RUNNING")
    p.shutdown()


def test_an_unsaved_switch_survives_other_settings_changes(tmp_path, fake_evals):
    eng, cfg, dl = scanner_parts(tmp_path)
    p = IntradayScannerPlugin(eng, cfg, index_downloader=dl, sources_dir=tmp_path)   # nothing saves ON / OFF
    p.enable()
    assert wait_for(lambda: p.get_status()["state"] == "RUNNING") and cfg.SIGNAL_SCANNER_ENABLED is False
    cfg.SIGNAL_SCANNER_RVOL_MIN = 3.0
    p.config_changed()
    assert p.get_status()["state"] == "RUNNING" and p.get_status()["config"]["rvol_min"] == 3.0
    cfg.SIGNAL_SCANNER_ENABLED = True                                     # now switched on in Settings: no change
    p.config_changed()
    assert p.get_status()["starts"] == 1
    cfg.SIGNAL_SCANNER_ENABLED = False                                    # ...and off
    p.config_changed()
    assert p.get_status()["state"] == "DISABLED" and not workers()


def test_it_starts_with_the_app_only_when_left_on(tmp_path, fake_evals):
    p, eng, cfg, saved = plugin_for(tmp_path)
    p.start_if_enabled()
    assert p.get_status()["state"] == "DISABLED" and not workers()
    p2, *_ = plugin_for(tmp_path, enabled=True)
    p2.start_if_enabled()
    assert wait_for(lambda: p2.get_status()["state"] == "RUNNING")
    p2.shutdown()
    assert saved == []


def test_errors_inside_the_scanner_show_and_restart_recovers(tmp_path, fake_evals, monkeypatch):
    p, eng, cfg, _ = plugin_for(tmp_path)
    ids, eng.ids = eng.ids, {}                                           # nothing in the lists has a Dhan ID
    p.enable()
    assert wait_for(lambda: p.get_status()["state"] == "ERROR")
    assert "no stock to scan" in p.get_status()["error"] and not workers()
    eng.ids = ids
    p.restart()
    assert wait_for(lambda: p.get_status().get("cycles", 0) >= 1)
    real = IntradayScannerService._publish

    def explode(self, *a, **k):
        raise KeyError("sector")

    monkeypatch.setattr(IntradayScannerService, "_publish", explode)
    p.refresh()
    assert wait_for(lambda: p.get_status()["state"] == "ERROR")
    assert p.get_status()["error"] == "KeyError: 'sector'" and p.view()["stale"] is True
    monkeypatch.setattr(IntradayScannerService, "_publish", real)
    p.restart()
    assert wait_for(lambda: p.get_status()["state"] == "RUNNING" and p.get_status().get("cycles", 0) >= 1)
    p.disable()


def test_without_the_database_it_reports_why(tmp_path):
    eng = FakeEngine(None, at("13:20"), [], {})
    p = IntradayScannerPlugin(eng, ns())
    assert p.available is False and "--no-db" in p.get_status()["reason"]
    p.enable()
    assert p.get_status()["state"] == "ERROR" and not workers()
    p.disable()


# =========================================================================== the API, on the demo screener
@pytest.fixture
def api(tmp_path):
    cfg = ns(PUSH_INTERVAL_SECONDS=0.05, SIGNAL_SCANNER_UNIVERSE=("NIFTY 500",), SIGNAL_SCANNER_REFRESH_SECONDS=1)
    syms = load_watchlist(config.NIFTY50_FILE)[:8]
    store = MarketStore(":memory:")
    b = cfg.BENCHMARK
    store.upsert_instruments({b["name"]: str(b["security_id"])}, segment=b["segment"])
    client = CachedClient(DemoClient(syms, speed=0, start="13:20", benchmark=b), store)
    eng = ScreenerEngine(client, syms, cfg, store=store, meta=load_watchlist_meta(config.WATCHLIST_FILE))
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    write_list(tmp_path / "ind_nifty500list.csv", [(f"{s} Ltd.", "X", s, "EQ") for s in syms])
    plugin = IntradayScannerPlugin(eng, cfg, index_downloader=lambda d, s: {k: tmp_path / v[1] for k, v in s.items()},
                                   sources_dir=tmp_path)
    path = tmp_path / "settings.json"
    app = create_app(eng, cfg, path, st.capture_defaults(cfg), scanner=plugin)
    yield TestClient(app), plugin, cfg, path, eng
    plugin.shutdown()


def strict(res):
    """The body parses as strict JSON (a NaN would break the browser's JSON.parse)."""
    def no(c):
        raise ValueError(f"not JSON: {c}")
    return json.loads(res.text, parse_constant=no)


def test_api_switches_it_on_and_off_and_saves_the_switch(api):
    cl, plugin, cfg, path, eng = api
    page = cl.get("/").text
    assert 'id="scannerChip"' in page and "/static/js/scanner.js" in page
    assert cl.get("/static/js/scanner.js").status_code == 200 and ".sgw" in cl.get("/static/css/app.css").text
    s = strict(cl.get("/api/scanner/status"))
    assert s["state"] == "DISABLED" and s["available"] is True and s["config"]["timeframes"] == [60]
    assert cl.post("/api/scanner/enable", content="x", headers={"content-type": "text/plain"}).status_code == 415
    assert cl.post("/api/scanner/explode", json={}).status_code == 404
    r = cl.post("/api/scanner/enable", json={})
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert cfg.SIGNAL_SCANNER_ENABLED is True and json.loads(path.read_text()) == {"SIGNAL_SCANNER_ENABLED": True}
    assert wait_for(lambda: strict(cl.get("/api/scanner/status")).get("cycles", 0) >= 1, timeout=30)
    v = strict(cl.get("/api/scanner"))
    assert set(v["lists"]) == {"bull", "bear", "dev_bull", "dev_bear"} and v["status"]["state"] == "RUNNING"
    assert v["status"]["universe"]["size"] == 8
    same = strict(cl.get(f"/api/scanner?rev={v['rev']}"))                # the demo clock stands still
    assert same.get("unchanged") is True and "lists" not in same
    assert cl.get("/api/state").status_code == 200                      # the dashboard carries on
    r = cl.post("/api/scanner/stop", json={})
    assert r.json()["state"] == "STOPPED" and r.json()["enabled"] is True and not workers()
    assert strict(cl.get("/api/scanner"))["stale"] is True
    r = cl.post("/api/scanner/disable", json={})
    assert r.json()["state"] == "DISABLED" and json.loads(path.read_text()) == {} and not workers()
    assert cl.get("/api/state").status_code == 200 and len(eng.rows) == 8


def test_api_config_validates_and_restarts_only_the_scanner(api):
    cl, plugin, cfg, path, eng = api
    cl.post("/api/scanner/enable", json={})
    assert wait_for(lambda: plugin.get_status().get("cycles", 0) >= 1, timeout=30)
    assert cl.post("/api/scanner/config", json={"changes": {"RSI_PERIOD": 5}}).status_code == 400   # scanner keys only
    assert cl.post("/api/scanner/config", json={"changes": {"SIGNAL_SCANNER_TIMEFRAMES": [7]}}).status_code == 422
    assert cl.post("/api/scanner/config", json={"x": 1}).status_code == 415
    r = cl.post("/api/scanner/config", json={"changes": {"SIGNAL_SCANNER_TIMEFRAMES": [60, 15]}})
    assert r.status_code == 200 and r.json()["applied"] == ["SIGNAL_SCANNER_TIMEFRAMES"]
    assert r.json()["status"]["config"]["timeframes"] == [15, 60] and r.json()["status"]["starts"] == 2
    assert json.loads(path.read_text())["SIGNAL_SCANNER_TIMEFRAMES"] == [15, 60]
    r = cl.post("/api/settings", json={"changes": {"SIGNAL_SCANNER_RVOL_MIN": 3.5}})   # the Settings page too
    assert r.status_code == 200 and plugin.get_status()["config"]["rvol_min"] == 3.5
    assert plugin.get_status()["starts"] == 2                            # a threshold: no restart
    for bad in ("day=18-12-2026", "direction=up", "symbol=;drop"):
        assert cl.get(f"/api/scanner/history?{bad}").status_code == 400, bad
    h = strict(cl.get("/api/scanner/history?day=2026-12-18&direction=bullish"))
    assert isinstance(h["signals"], list) and isinstance(h["days"], list)


def test_api_without_the_database(tmp_path):
    cfg = ns(PUSH_INTERVAL_SECONDS=0.05)
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), syms, cfg)
    plugin = IntradayScannerPlugin(eng, cfg)
    cl = TestClient(create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg), scanner=plugin))
    r = cl.post("/api/scanner/enable", json={})
    assert r.status_code == 409 and "--no-db" in r.json()["error"] and not workers()
    assert strict(cl.get("/api/scanner/status"))["available"] is False


# =========================================================================== the window, in a headless browser
def browser_binary() -> str | None:
    for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
              "/Applications/Chromium.app/Contents/MacOS/Chromium",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(p).exists():
            return p
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "chrome", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class WindowPlugin:
    """Serves fixed lists (from the real service) so the browser test checks the window, not the scan."""
    available = True

    def __init__(self, lists, history):
        self.lists, self._history, self.rev, self.actions = lists, history, 1, []
        self.state, self.enabled = "RUNNING", True

    def persist_with(self, fn):
        pass

    def get_status(self):
        return {"state": self.state, "enabled": self.enabled, "available": True, "error": None,
                "counts": {k: len(v) for k, v in self.lists.items()}, "eligible": 3, "last_scan": "2026-12-18 13:20:05",
                "cycle_ms": 420, "last_candle": {"60": "12:15"}, "evaluated": {"60": 3},
                "universe": {"size": 5, "indices": ["NIFTY 500"], "notes": []},
                "config": {"timeframes": [60], "all_timeframes": [5, 15, 30, 60], "max_price": 1000}}

    def view(self, rev=None):
        if rev == self.rev:
            return {"rev": rev, "unchanged": True, "status": self.get_status()}
        return {"rev": self.rev, "lists": self.lists, "status": self.get_status(), "stale": False}

    def history(self, day=None, direction=None, symbol=None, limit=500):
        return {"signals": self._history, "days": [{"day": "2026-12-18", "bullish": 1, "bearish": 1}]}

    def _act(self, name):
        self.actions.append(name)
        if name == "stop":
            self.state = "STOPPED"
        return self.get_status()

    def enable(self): return self._act("enable")          # noqa: E704
    def disable(self): return self._act("disable")        # noqa: E704
    def start(self): return self._act("start")            # noqa: E704
    def stop(self): return self._act("stop")              # noqa: E704
    def restart(self): return self._act("restart")        # noqa: E704
    def refresh(self): return self._act("refresh")        # noqa: E704
    def config_changed(self): return self.get_status()    # noqa: E704


class Page:
    def __init__(self, binary, url):
        import websocket
        self.port = free_port()
        self.profile = tempfile.mkdtemp()
        self.proc = subprocess.Popen([binary, "--headless=new", f"--remote-debugging-port={self.port}",
                                      f"--user-data-dir={self.profile}", "--no-first-run", "--disable-gpu",
                                      "--window-size=1500,1000", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tabs = None
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json"))
                break
            except OSError:
                time.sleep(0.1)
        page = next(t for t in tabs if t["type"] == "page")
        self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=20)
        self.n = 0
        self.call("Page.enable")
        self.call("Page.navigate", url=url)

    def call(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.n:
                return m.get("result", {})

    def js(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True)
        if "exceptionDetails" in r:
            raise AssertionError(r["exceptionDetails"])
        return r.get("result", {}).get("value")

    def until(self, expr, timeout=10.0):
        assert wait_for(lambda: bool(self.js(expr)), timeout=timeout, step=0.1), expr

    def close(self):
        try:
            self.ws.close()
        finally:
            self.proc.terminate()
            self.proc.wait(10)
            shutil.rmtree(self.profile, ignore_errors=True)


@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium for the window test")
def test_the_window_patches_rows_in_place_keeps_the_selection_and_never_stops_the_scan(tmp_path, fake_evals):
    import uvicorn
    svc, *_ = make_service(tmp_path)
    svc.cycle()
    lists = copy.deepcopy(svc.snapshot()["lists"])
    plugin = WindowPlugin(lists, svc.repo.history())
    cfg = ns(PUSH_INTERVAL_SECONDS=0.2)
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), syms, cfg)
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    app = create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg), scanner=plugin)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    assert wait_for(lambda: server.started, timeout=10)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    rows = "[...document.querySelectorAll('#sgTable tbody tr')]"
    try:
        page.until("window.SignalWindow && document.getElementById('scannerChipText').textContent.includes('▲1')")
        page.js("SignalWindow.open()")
        page.until(f"{rows}.length === 1")
        heads = page.js("[...document.querySelectorAll('#sgTable thead th')].map(t => t.dataset.col)")
        assert heads[:6] == ["symbol", "company", "ltp", "chg_pct", "pattern", "timeframe"] and "rs_sector" in heads
        assert page.js(f"{rows}[0].dataset.sg") == "AAA|60|bullish" and page.js(f"{rows}[0].className").startswith("sg-bull")
        # select AAA and remember its row element; a click selects, it doesn't open the chart panel
        page.js(f"{rows}[0].click(); window.__aaa = {rows}[0]; 0")
        assert page.js("SignalWindow.state.selected") == "AAA|60|bullish"
        assert page.js("document.getElementById('detail').hidden") is True
        added = page.js("SignalWindow.stats.added")
        # the next result: AAA's price moved, a new signal (DDD) arrived
        a = lists["bull"][0]
        a["ltp"] = 106.25
        lists["bull"].append({**copy.deepcopy(a), "key": "DDD|60|bullish", "symbol": "DDD", "score": 95, "ltp": 88.5})
        plugin.rev = 2
        page.js("SignalWindow.reload(); 0")
        page.until(f"{rows}.length === 2")
        assert page.js(f"{rows}.map(r => r.dataset.sg)") == ["AAA|60|bullish", "DDD|60|bullish"]   # by score
        assert page.js("document.querySelector('tr[data-sg=\"AAA|60|bullish\"]') === window.__aaa")  # same element
        assert page.js("window.__aaa.classList.contains('sg-sel')")                                  # still selected
        assert page.js("window.__aaa.cells[2].textContent") == "106.25"
        assert page.js("SignalWindow.stats.added") == added + 1 and page.js("SignalWindow.stats.removed") == 0
        # sorting: by symbol (A-Z), then the other way
        page.js("document.querySelector('#sgTable th[data-col=symbol]').click(); 0")
        assert page.js(f"{rows}.map(r => r.dataset.sym)") == ["AAA", "DDD"]
        page.js("document.querySelector('#sgTable th[data-col=symbol]').click(); 0")
        assert page.js(f"{rows}.map(r => r.dataset.sym)") == ["DDD", "AAA"]
        # a symbol filter
        page.js("const s = document.getElementById('sgSearch'); s.value = 'dd'; s.dispatchEvent(new Event('input')); 0")
        assert page.js(f"{rows}.map(r => r.dataset.sym)") == ["DDD"]
        page.js("const s2 = document.getElementById('sgSearch'); s2.value = ''; s2.dispatchEvent(new Event('input')); 0")
        # double-click opens the stock's chart
        page.js("window.ScreenerDetail.open = (s) => { window.__opened = s; }; "
                f"{rows}[0].dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}})); 0")
        assert page.js("window.__opened") in ("AAA", "DDD")
        # developing setups show what is still missing
        page.js("document.querySelector('#sgTabs button[data-tab=dev_bull]').click(); 0")
        page.until(f"{rows}.length === 1 && {rows}[0].dataset.sym === 'BBB'")
        heads = page.js("[...document.querySelectorAll('#sgTable thead th')].map(t => t.dataset.col)")
        assert heads[5:7] == ["timeframe", "missing"]                          # beside the candle, not off-screen
        assert page.js(f"{rows}[0].cells[6].textContent") == "RSI > 50"     # bullish, RSI 45
        page.js(f"{rows}[0].click(); 0")
        assert page.js("document.getElementById('detail').hidden") is True
        # signal history: the saved confirmed signals
        page.js("document.querySelector('#sgTabs button[data-tab=history]').click(); 0")
        page.until(f"{rows}.length === 2")
        assert sorted(page.js(f"{rows}.map(r => r.dataset.sym)")) == ["AAA", "CCC"]
        page.js(f"{rows}[0].click(); 0")
        assert page.js("document.getElementById('detail').hidden") is True
        # closing the window (or I) never stops the scanner
        page.js("document.getElementById('sgClose').click(); 0")
        assert page.js("document.getElementById('sgWin').hidden") is True
        page.js("document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'i', bubbles: true})); 0")
        assert page.js("document.getElementById('sgWin').hidden") is False
        assert plugin.actions == []
        # the header menu's Stop
        page.js("document.getElementById('scannerChip').click(); 0")
        assert page.js("document.getElementById('scannerMenu').hidden") is False
        page.js("document.getElementById('sgmStop').click(); 0")
        page.until("document.getElementById('scannerChipText').textContent.includes('stopped')")
        assert plugin.actions == ["stop"]
    finally:
        page.close()
        server.should_exit = True
        th.join(10)
