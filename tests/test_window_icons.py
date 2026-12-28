"""Announcements and My watchlist open from header icons with unread badges; Mark as read in every alert window."""
import threading
import time
from types import SimpleNamespace

import pytest
from datetime import date
from fastapi.testclient import TestClient

import config
from app import create_app, load_watchlist
from screener import demo_client, market_calendar
from screener import settings as st
from screener.demo_client import DemoClient
from screener.engine import ScreenerEngine
from screener.mywatchlist import MyWatchlist, default_words
from tests.test_announcements import LISTING, cfg, manager  # noqa: F401  (cfg is a fixture)
from tests.test_signal_lifecycle import Page, browser_binary, free_port, wait_for


def engine(cfg):                                              # noqa: F811
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    e = ScreenerEngine(DemoClient(syms, speed=0, start="11:00", benchmark=cfg.BENCHMARK), syms, cfg)
    e.bootstrap(); e.refresh_candles(); e.refresh_ltp()
    return e, syms


@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium")
def test_icons_badges_and_mark_as_read(cfg, tmp_path):        # noqa: F811
    import uvicorn
    cfg.PUSH_INTERVAL_SECONDS = .2
    eng, syms = engine(cfg)
    ann, _, _ = manager(cfg)
    mine = MyWatchlist(cfg, tmp_path / "w.json", listing=LISTING, announce=ann, now_fn=ann.now)
    mine.add("CYIENT")
    eng.announce_status, eng.mywatch_status = ann.brief, mine.brief
    for i in (1, 2):
        eng.alerts.emit({"kind": "breakout", "severity": "HIGH", "symbol": syms[i], "direction": "bullish", "level_name": "PDH", "alert_key": f"k{i}", "text": f"{syms[i]} broke out"}, eng.client.now())
    app = create_app(eng, cfg, None, st.capture_defaults(cfg), announce=ann, mywatch=mine)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started, timeout=10)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    badge = lambda i: int(page.js(f"document.querySelector('#{i} .ni-badge').textContent"))      # noqa: E731
    hidden = lambda i: page.js(f"document.getElementById('{i}').hidden")                          # noqa: E731
    try:
        page.until("!!document.getElementById('annIcon') && !document.getElementById('annIcon').hidden && !document.getElementById('mwIcon').hidden")
        assert hidden("annWin") and hidden("mwWin") and badge("annIcon") == 0                      # nothing on the page but the icons
        ann.fetch_all("test")
        page.until("Number(document.querySelector('#annIcon .ni-badge').textContent) > 1")
        n = badge("annIcon")
        assert hidden("annWin")                                                                   # new alerts don't open it by themselves
        page.js("document.getElementById('annIcon').click(); window.__w = document.getElementById('annWin'); 0")
        page.until("document.querySelectorAll('.anc [data-read]').length > 1")
        page.js("document.getElementById('anwClose').click(); 0")
        assert hidden("annWin") and ann.brief()["unseen"] == n                                    # closing isn't reading
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'n'})); 0")
        assert not hidden("annWin") and page.js("document.getElementById('annWin') === window.__w")
        page.js("document.querySelector('.anc [data-read]').click(); 0")
        page.until(f"Number(document.querySelector('#annIcon .ni-badge').textContent) === {n - 1}")
        view, slow = ann.view, threading.Event()

        def late(*args, **kw):                                # an answer from before the click that arrives after it
            out = view(*args, **kw)
            if not slow.is_set():
                slow.set()
                time.sleep(.6)
            return out
        ann.view = late
        page.js("document.getElementById('anwClose').click(); document.getElementById('annIcon').click(); 0")
        assert slow.wait(5)
        page.js("document.getElementById('anwRead').click(); 0")
        page.until("document.querySelector('#annIcon .ni-badge').textContent === '0' && !document.querySelector('.anc [data-read]')")
        assert wait_for(lambda: ann.brief()["unseen"] == 0, timeout=5)
        # My watchlist
        page.js("document.getElementById('mwIcon').click(); 0")
        page.until("!!document.querySelector('#mwTable') && !document.getElementById('mwWin').hidden")
        if badge("mwIcon"):
            page.js("document.getElementById('mwRead').click(); 0")
            page.until("document.querySelector('#mwIcon .ni-badge').textContent === '0'")
        page.js("document.getElementById('mwClose').click(); 0")
        assert hidden("mwWin") and not hidden("mwIcon")
        # the alert bar
        page.js("document.getElementById('alertBadge').click(); 0")
        page.until("document.querySelectorAll('#alertTable [data-ack]').length >= 2")
        k = page.js("document.querySelectorAll('#alertTable [data-ack]').length")
        assert page.js("document.querySelector('#alertTable [data-ack]').textContent") == "Mark as read"
        page.js("document.querySelector('#alertTable [data-ack]').click(); 0")
        page.until(f"document.querySelectorAll('#alertTable [data-ack]').length === {k - 1}")
        page.js("document.getElementById('ackShown').click(); 0")
        assert wait_for(lambda: all(a.get("acknowledged") for a in eng.alerts.alerts), timeout=5)
    finally:
        page.close()
        server.should_exit = True


def test_a_chart_without_internet_says_so(cfg):               # noqa: F811
    eng, syms = engine(cfg)
    eng._chart_cache.clear()
    eng.client.intraday_candles = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Network error calling /charts/intraday: no DNS"))
    r = TestClient(create_app(eng, cfg, None, st.capture_defaults(cfg)), raise_server_exceptions=False).get(f"/api/chart/{syms[0]}")
    assert r.status_code == 502 and "no connection to Dhan" in r.json()["error"] and r.json()["retry_in"] == 60


def test_the_simulated_market_never_trades_on_a_holiday(monkeypatch):
    cal = market_calendar.load_calendar(config.ROOT / "nse_holidays.csv")
    monkeypatch.setattr(market_calendar, "get_calendar", lambda: cal)
    assert demo_client._last_weekday(date(2026, 12, 27)) == date(2026, 12, 24)                    # Christmas was the Friday
    assert demo_client._last_weekday(date(2026, 12, 23)) == date(2026, 12, 23)


def test_watchlist_headlines_find_companies_called_the():
    assert default_words("The Federal Bank Limited") == ["Federal Bank"]
