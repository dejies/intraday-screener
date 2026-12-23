"""The chart panel's stop loss & target strip: the server's measurements, the arithmetic and the lines (in a browser)."""
import json
import threading
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
from app import create_app, load_watchlist
from screener import indicators as ind
from screener import settings as st
from screener import trade_plan
from screener.demo_client import DemoClient
from screener.engine import ScreenerEngine
from tests.test_signal_lifecycle import Page, browser_binary, free_port, ns, wait_for


def two_days(n_today=20, freq=5):
    """Yesterday 100-110 (closing at 105), today climbing from 106; `n_today` candles."""
    y = pd.date_range("2026-12-17 09:15", periods=375 // freq, freq=f"{freq}min")
    t = pd.date_range("2026-12-18 09:15", periods=n_today, freq=f"{freq}min")
    c = np.r_[np.linspace(101, 105, len(y)), 106 + 0.1 * np.arange(n_today)]
    df = pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 1000.0}, index=y.append(t))
    df.loc[y[10], "high"], df.loc[y[11], "low"] = 110.0, 100.0
    return df


def by_name(m):
    return {x["name"]: x["price"] for x in m["levels"]}


def test_levels_and_atr_come_from_completed_candles():
    df = two_days()
    now = datetime(2026, 12, 18, 10, 52)                      # the 10:50 candle (the last) is still forming
    df.iloc[-1, df.columns.get_loc("high")] = 120.0
    m = trade_plan.measurements(df, now, config)
    done, lv = df.iloc[:-1], by_name(m)
    assert m["atr"] == pytest.approx(ind.atr(done["high"], done["low"], done["close"], 14).iloc[-1])
    assert lv["swing high"] == pytest.approx(done["high"].tail(10).max())       # not the forming spike
    assert lv["swing low"] == pytest.approx(done["low"].tail(10).min())
    assert lv["day high"] == 120.0 and lv["day low"] == 105.5                   # the day's real extremes so far
    assert lv["opening range low"] == 105.5 and lv["opening range high"] == pytest.approx(106.7)
    assert (lv["previous day high"], lv["previous day low"]) == (110.0, 100.0)
    assert lv["pivot"] == pytest.approx(105) and lv["pivot S1"] == pytest.approx(100) and lv["pivot R1"] == pytest.approx(110)
    assert "swing_bars" not in m["params"] and m["params"]["fallback_atr"] == 1.5


def test_early_session_missing_history_and_the_daily_row():
    df = two_days(n_today=2)
    m = trade_plan.measurements(df, datetime(2026, 12, 18, 9, 22), config)
    assert not {"swing low", "opening range low"} & set(by_name(m)) and "VWAP" in by_name(m)
    row = {"prev_date": "2026-12-17", "pdh": 111.0, "pdl": 99.0, "pivot": 105.1, "s1": None, "r1": 112.0}
    lv = by_name(trade_plan.measurements(df, datetime(2026, 12, 18, 9, 22), config, row))
    assert lv["previous day high"] == 111.0 and lv["pivot S1"] == pytest.approx(100)    # None: from the candles
    old = by_name(trade_plan.measurements(df, datetime(2026, 12, 18, 9, 22), config, dict(row, prev_date="2026-12-16")))
    assert old["previous day high"] == 110.0                                            # another day's row is ignored
    one = trade_plan.measurements(df.iloc[-2:], datetime(2026, 12, 18, 9, 22), config)
    assert one["atr"] is None and "pivot" not in by_name(one)
    assert trade_plan.measurements(df.iloc[:0], datetime(2026, 12, 18), config) is None


@pytest.fixture()
def app_(tmp_path):
    cfg = ns(PUSH_INTERVAL_SECONDS=0.2)
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), syms, cfg)
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    return create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg)), syms


def test_the_chart_api_sends_5_min_measurements_on_every_candle_size(app_):
    app, syms = app_
    cl = TestClient(app)
    p5, p15 = (cl.get(f"/api/chart/{syms[0]}?interval={i}").json()["plan"] for i in (5, 15))
    p1 = cl.get(f"/api/chart/{syms[0]}?interval=1").json()["plan"]
    assert p5 == p15 and p5["atr"] > 0 and p5["interval"] == 5
    assert p1["interval"] == 5 and set(by_name(p1)) == set(by_name(p5))


def test_the_chart_api_sends_the_stocks_own_price_step(tmp_path):
    head = "SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_INSTRUMENT_NAME\n"
    syms = load_watchlist(config.NIFTY50_FILE)[:2]
    (tmp_path / "scrip_master.csv").write_text(head + f"NSE,E,{syms[0]},50.0000,EQUITY\n", encoding="utf-8")
    cfg = ns(DATA_DIR=tmp_path)
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), syms, cfg)
    eng.bootstrap()
    assert eng.chart_data(syms[0], 5)["plan"]["tick"] == 0.5
    assert eng.chart_data(syms[1], 5)["plan"]["tick"] is None                          # not in the list: the page's bands


@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium")
def test_the_strip_calculates_and_draws_the_lines(app_):
    import uvicorn
    app, syms = app_
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started, timeout=10)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    P = {"min_atr": 1, "max_atr": 3, "cushion_atr": 0.25, "fallback_atr": 1.5}

    def calc(levels=(), atr=2.0, **kw):
        m = {"atr": atr, "params": P, "levels": [{"name": n, "price": v} for n, v in levels]}
        i = {"side": "buy", "entry": 500, "rr": 2, "method": "auto", "manual": 0, **kw}
        return page.js(f"TradePlan.compute({json.dumps(m)}, {json.dumps(i)})")

    def put(el, v, ev="input"):
        page.js(f"{{ const e = document.getElementById('{el}'); e.value = '{v}'; e.dispatchEvent(new Event('{ev}', {{bubbles: true}})); }} 0")
    val = lambda el: float(page.js(f"document.getElementById('{el}').textContent").replace(",", ""))      # noqa: E731
    line = lambda k: float(page.js(f"document.querySelector('.pl-{k}').dataset.price"))                   # noqa: E731
    try:
        page.until("!!(window.TradePlan && window.ScreenerDetail)")
        # the nearest level 1-3 ATR away, with the cushion; 499 is too close, 490 too far
        r = calc([("VWAP", 499), ("swing low", 497), ("day low", 496), ("pivot", 490), ("day high", 505)])
        assert (r["stop"], r["target"], r["risk"], r["reward"]) == (496.5, 507.0, 3.5, 7.0)
        assert "swing low" in r["why"] and r["blocker"]["name"] == "day high"
        r = calc([("swing high", 503), ("day low", 480)], side="sell", rr=3)
        assert (r["stop"], r["target"], r["blocker"]) == (503.5, 489.5, None)
        assert calc([("pivot", 490)])["stop"] == 497 == calc([("swing low", 497.5)], method="atr")["stop"]
        assert calc(method="manual", manual=495)["target"] == 510
        assert calc(entry=20.0, atr=0.02)["stop"] == pytest.approx(19.97)              # paise steps on a cheap stock
        # each price is a multiple of the stock's NSE step: Dhan's (m.tick), else the band of the entry
        for entry, atr, want in ((100, 1.003, 0.01), (500, 2.013, 0.05), (2105.8, 6.82, 0.1), (8915, 30.3, 0.5), (12000, 41.7, 1), (45000, 160, 5)):
            r = calc(entry=entry, atr=atr)
            exact = entry - 1.5 * atr
            assert abs(r["stop"] / want - round(r["stop"] / want)) < 1e-6 and abs(r["stop"] - exact) <= want / 2 + 1e-9, entry
            assert abs(r["target"] / want - round(r["target"] / want)) < 1e-6
        m = {"atr": 30.3, "params": P, "levels": [], "tick": 1.0}
        r = page.js(f"TradePlan.compute({json.dumps(m)}, {{side: 'sell', entry: 3229, rr: 2, method: 'atr', manual: 0}})")
        assert (r["stop"], r["target"]) == (3274, 3139)                                 # MARUTI-like: whole rupees
        for bad in (calc(method="manual", manual=501), calc(entry=0), calc(rr=0), calc(atr=None), calc(side="sell", rr=500)):
            assert bad["error"]
        assert calc(atr=None, method="manual", manual=495)["stop"] == 495

        page.js(f"ScreenerDetail.open('{syms[0]}'); 0")
        page.until("!!document.querySelector('.pl-stop')")
        entry = float(page.js("document.getElementById('planEntry').value"))
        stop, target = val("planStop"), val("planTarget")
        assert stop < entry < target and target - entry == pytest.approx(2 * (entry - stop), abs=0.03)
        assert (line("stop"), line("target"), line("entry")) == (stop, target, entry)
        put("planRR", 3)
        assert val("planTarget") - entry == pytest.approx(3 * (entry - stop), abs=0.03) and line("target") == val("planTarget")
        page.js("document.querySelector('[data-side=sell]').click(); 0")
        assert val("planTarget") < entry < val("planStop")
        page.js("document.querySelector('[data-side=buy]').click(); 0")
        typed = round(entry * 1.002, 1)
        put("planEntry", typed)
        page.js("document.querySelector('[data-iv=\"15\"]').click(); 0")               # another candle size: same prices
        before = (val("planStop"), val("planTarget"))
        page.until("!!document.querySelector('#chartBox svg') && document.querySelector('#chartBox svg').getAttribute('aria-label').includes('15-minute')")
        assert float(page.js("document.getElementById('planEntry').value")) == typed and (val("planStop"), val("planTarget")) == before
        put("planEntry", entry / 10)                                                     # a typo doesn't flatten the chart
        page.until("document.querySelector('.ptitle').textContent.includes('entry below the scale')")
        assert page.js("!document.querySelector('.pl-entry')")
        page.js("document.getElementById('planLive').click(); 0")
        assert float(page.js("document.getElementById('planEntry').value")) == entry
        page.js("document.getElementById('planLines').click(); 0")
        assert page.js("document.querySelectorAll('.pl').length") == 0 and val("planStop") == stop
        # intraday: the square-off time, and warnings when it is too late or the target needs more time
        why = "document.getElementById('planWhy').textContent"
        assert "square off by 15:15" in page.js(why) or "before the 15:15 square-off" in page.js(why)
        page.js("fetch('/api/chart/' + encodeURIComponent('%s')).then(r => r.json()).then(d => { window.__d = d; }); 0" % syms[0])
        page.until("!!window.__d")
        page.js("__d.plan.intraday.late = true; TradePlan.setChart(__d); 0")
        assert "Too late for a new intraday trade: no entries after 14:45" in page.js(why)
        page.js("__d.plan.intraday.late = false; __d.plan.intraday.reach_atr = 0.5; TradePlan.setChart(__d); 0")
        assert "hard to reach before the 15:15 square-off" in page.js(why)
        # another stock starts from its own price; the ratio is remembered
        page.js(f"ScreenerDetail.open('{syms[1]}'); 0")
        page.until("!!document.getElementById('planStop')")
        assert page.js("document.getElementById('planRR').value") == "3" and val("planStop") != stop
    finally:
        page.close()
        server.should_exit = True
