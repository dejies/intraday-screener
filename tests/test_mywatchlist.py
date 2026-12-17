"""My watchlist: the saved list (add / remove / words / limits), the company-name words and the headline matcher,
the filings and headlines it collects, what counts as new, the API and the dashboard hooks. NSE is the fake feed
from test_announcements and the news feeds are a stand-in, so nothing goes to the network."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from screener import mywatchlist as mw
from tests.test_announcements import LISTING, NOW, cfg, manager  # noqa: F401  (cfg is a fixture)


class FakeNews:
    """The bits of NewsManager that My watchlist reads."""

    def __init__(self, stories=()):
        self._data = threading.Lock()
        self.items = {s["link"]: s for s in stories}
        self.last_fetch = None

    def add(self, **s):
        s.setdefault("summary", "")
        s.setdefault("source", "ET Markets")
        self.items[s["link"]] = s
        self.last_fetch = datetime.now()


def story(n, title, published="2026-12-03 15:00:00", fetched="2026-12-03 15:05:00", summary=""):
    return {"link": f"https://news.example/{n}", "title": title, "summary": summary, "source": "Mint Markets",
            "published": published, "fetched_at": fetched}


def watchlist(cfg, tmp_path, announce=None, news=None, now=NOW, price=None):
    clock = {"t": now}
    w = mw.MyWatchlist(cfg, tmp_path / "my_watchlist.json", listing=LISTING, announce=announce, news=news,
                       price_fn=price, now_fn=lambda: clock["t"])
    return w, clock


def test_company_names_as_headlines_write_them():
    assert mw.default_words("Tata Motors Limited") == ["Tata Motors"]
    assert mw.default_words("Larsen & Toubro Ltd.") == ["Larsen & Toubro"]
    assert mw.default_words("Maruti Suzuki India Limited") == ["Maruti Suzuki India", "Maruti Suzuki"]
    assert mw.default_words("Bank of India") == ["Bank of India"]                   # not "Bank of"
    assert mw.default_words("") == [] and mw.default_words(None) == []
    assert mw.clean_words(" TCS, tcs , Tata  Consultancy,x") == ["TCS", "Tata Consultancy"]   # trimmed, no repeats, 2+ chars
    assert len(mw.clean_words([f"w{i}" for i in range(20)])) == mw.MAX_WORDS


def test_headline_matcher_whole_words_and_the_symbol_in_capitals():
    m = mw.news_matcher("TATAMOTORS", ["Tata Motors"])
    assert m.search("Tata Motors shares jump 5% on EV order")
    assert m.search("why TATA MOTORS fell")                     # the name in any case
    assert m.search("TATAMOTORS: block deal")                   # the symbol, in capitals
    assert not m.search("tatamotors is trending")               # the symbol only in capitals
    assert not m.search("Tata Motorsport league")               # whole words only
    itc = mw.news_matcher("ITC", [])
    assert itc.search("ITC Q3 profit rises") and not itc.search("ITCH is not ITCS")
    assert mw.news_matcher("LT", []) is None                    # a 2-letter symbol alone never matches ordinary text
    assert mw.news_matcher("LT", ["L&T"]).search("L&T wins order")


def test_add_remove_words_limits_and_the_saved_file(cfg, tmp_path):
    w, clock = watchlist(cfg, tmp_path)
    v = w.add("cyient")
    assert [s["symbol"] for s in v["stocks"]] == ["CYIENT"] and v["stocks"][0]["words"] == ["Cyient"]
    w.add("CYIENT")                                              # twice: still once
    assert w.symbols() == ["CYIENT"]
    with pytest.raises(ValueError, match="not a listed NSE stock"):
        w.add("NOTASTOCK")
    with pytest.raises(ValueError):
        w.add("drop table;")
    w.set_words("CYIENT", "Cyient DLM, Cyient")
    assert w.words("CYIENT") == ["Cyient DLM", "Cyient"]
    saved = json.loads((tmp_path / "my_watchlist.json").read_text())
    assert saved["stocks"][0]["symbol"] == "CYIENT" and saved["stocks"][0]["words"] == ["Cyient DLM", "Cyient"]
    again, _ = watchlist(cfg, tmp_path)                          # a restart reads it back
    assert again.symbols() == ["CYIENT"] and again.words("CYIENT") == ["Cyient DLM", "Cyient"]
    w.set_words("CYIENT", [])                                    # empty = the company name again
    assert w.words("CYIENT") == ["Cyient"] and w.view()["stocks"][0]["custom_words"] is False
    with pytest.raises(ValueError, match="not on My watchlist"):
        w.set_words("VOLTAS", "x")
    cfg.MY_WATCHLIST_MAX = 2
    w.add("VOLTAS")
    with pytest.raises(ValueError, match="full"):
        w.add("KSHINTL")
    assert w.remove("CYIENT")["stocks"][0]["symbol"] == "VOLTAS" and w.symbols() == ["VOLTAS"]
    (tmp_path / "my_watchlist.json").write_text("{broken")
    assert watchlist(cfg, tmp_path)[0].symbols() == []          # a damaged file is ignored, not a crash


def test_find_for_the_add_box(cfg, tmp_path):
    w, _ = watchlist(cfg, tmp_path)
    w.add("VOLTAS")
    assert [h["symbol"] for h in w.find("cy")] == ["CYIENT"]
    assert w.find("volt")[0] == {"symbol": "VOLTAS", "company": "Voltas Limited", "watched": True}
    assert [h["symbol"] for h in w.find("broadcast")] == ["RADIOCITY"]      # by company name
    assert w.find("") == []


def test_every_filing_of_a_watched_stock_any_sentiment_or_strength(cfg, tmp_path):
    a, clock, _ = manager(cfg)
    w, wclock = watchlist(cfg, tmp_path, announce=a)
    wclock["t"] = NOW - timedelta(hours=8)
    for s in ("VOLTAS", "RADIOCITY", "HEIDELBERG", "KSHINTL"):
        w.add(s)
    wclock["t"] = NOW
    a.fetch_all("manual")
    items = w.items()
    by = {}
    for i in items:
        by.setdefault(i["symbol"], []).append(i)
    # KSH: an order win (bullish) with its XBRL copy folded into one item; Voltas: a GST demand, not an alert in
    # the Announcements window but news about your stock; the resignation (three filings) is one item
    assert len(by["KSHINTL"]) == 1 and by["KSHINTL"][0]["sentiment"] == "bullish" and by["KSHINTL"][0]["copies"] == 1
    assert len(by["VOLTAS"]) == 1 and by["VOLTAS"][0]["title"]
    assert len(by["RADIOCITY"]) == 1
    assert "HEIDELBERG" not in by                                  # a newspaper ad is routine: left out
    assert all(i["kind"] == "filing" and i["fresh"] and i["unread"] for i in items)
    assert [i["published"] for i in items] == sorted((i["published"] for i in items), reverse=True)
    assert w.brief()["unread"] == len(items) and w.brief()["latest"] == NOW.strftime(mw.TS)


def test_headlines_that_name_a_watched_stock(cfg, tmp_path):
    news = FakeNews([story(1, "Voltas shares rise after strong AC sales"),
                     story(2, "Cyient wins a $50 mn engineering deal"),
                     story(3, "Markets end flat; Nifty at 26,000"),
                     story(4, "VOLTAS, Blue Star: what analysts say", published="2026-11-20 10:00:00")])   # too old
    w, _ = watchlist(cfg, tmp_path, news=news, now=NOW)
    w.add("VOLTAS")
    w.set_words("VOLTAS", "Voltas, Blue Star")
    items = w.items()
    assert [(i["kind"], i["symbol"], i["matched"]) for i in items] == [("news", "VOLTAS", "Voltas")]
    w.add("CYIENT")
    assert {i["symbol"] for i in w.items()} == {"VOLTAS", "CYIENT"}
    assert len({i["id"] for i in w.items()}) == 2                  # stable, distinct ids


def test_what_counts_as_new(cfg, tmp_path):
    news = FakeNews([story(1, "Voltas shares rise", fetched="2026-12-03 15:05:00")])
    w, clock = watchlist(cfg, tmp_path, news=news, now=NOW)        # NOW = 16:45
    w.add("VOLTAS")                                                # added at 16:45: the 15:05 headline was already there
    b = w.brief()
    assert b["symbols"] == ["VOLTAS"] and b["items"] == 1 and b["unread"] == 0 and b["latest"] == ""
    assert w.items()[0]["fresh"] is False
    clock["t"] = NOW + timedelta(minutes=30)
    news.add(link="https://news.example/2", title="Voltas board approves a buyback", published="2026-12-03 17:00:00",
             fetched_at="2026-12-03 17:10:00")
    b = w.brief()
    assert b["unread"] == 1 and b["latest"] == "2026-12-03 17:10:00"
    w.mark_read()
    assert w.brief()["unread"] == 0 and w.brief()["latest"] == "2026-12-03 17:10:00"   # read, still the newest


def test_one_stocks_news_marked_read(cfg, tmp_path):
    """Closing a stock's news window marks only its news read."""
    news = FakeNews()
    w, clock = watchlist(cfg, tmp_path, news=news, now=NOW)
    w.add("VOLTAS"); w.add("CYIENT")
    clock["t"] = NOW + timedelta(minutes=30)
    news.add(link="https://news.example/v", title="Voltas board approves a buyback", published="2026-12-03 17:00:00",
             fetched_at="2026-12-03 17:10:00")
    news.add(link="https://news.example/c", title="Cyient wins a rail deal", published="2026-12-03 17:01:00",
             fetched_at="2026-12-03 17:10:00")
    v = w.view()
    assert {s["symbol"]: (s["items"], s["unread"]) for s in v["stocks"]} == {"VOLTAS": (1, 1), "CYIENT": (1, 1)}
    assert w.mark_read("VOLTAS")["unread"] == 1
    assert {s["symbol"]: s["unread"] for s in w.view()["stocks"]} == {"VOLTAS": 0, "CYIENT": 1}
    again, _ = watchlist(cfg, tmp_path, news=news, now=NOW + timedelta(minutes=30))   # kept across a restart
    assert {s["symbol"]: s["unread"] for s in again.view()["stocks"]} == {"VOLTAS": 0, "CYIENT": 1}
    with pytest.raises(ValueError):
        w.mark_read("INFY")


def test_api_snapshot_and_page(cfg, tmp_path):
    from fastapi.testclient import TestClient
    from app import create_app
    from screener import settings as st
    from screener.demo_client import DemoClient
    from screener.engine import ScreenerEngine
    syms = ["VOLTAS", "CYIENT"]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="11:00", benchmark=cfg.BENCHMARK), syms, cfg)
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    off = TestClient(create_app(eng, cfg, None, st.capture_defaults(cfg)))
    assert off.get("/api/mywatchlist").json()["available"] is False
    assert off.post("/api/mywatchlist/add", json={"symbol": "VOLTAS"}).status_code == 409
    assert off.get("/api/state").json().get("mywatch") is None

    a, _, _ = manager(cfg)
    w, wclock = watchlist(cfg, tmp_path, announce=a, news=FakeNews(), price=eng.price_info, now=NOW - timedelta(hours=1))
    eng.mywatch_status = w.brief
    cl = TestClient(create_app(eng, cfg, None, st.capture_defaults(cfg), announce=a, mywatch=w))
    assert cl.post("/api/mywatchlist/add", content="x", headers={"content-type": "text/plain"}).status_code == 415
    assert cl.post("/api/mywatchlist/add", json={"symbol": 5}).status_code == 400
    assert cl.post("/api/mywatchlist/add", json={"symbol": "NOTASTOCK"}).status_code == 400
    assert cl.post("/api/mywatchlist/explode", json={}).status_code == 404
    v = cl.post("/api/mywatchlist/add", json={"symbol": "voltas"}).json()
    assert v["stocks"][0]["symbol"] == "VOLTAS" and v["stocks"][0]["in_scan"] is True and v["stocks"][0]["price"]["ltp"]
    assert cl.post("/api/mywatchlist/words", json={"symbol": "VOLTAS", "words": {"x": 1}}).status_code == 400
    assert cl.post("/api/mywatchlist/words", json={"symbol": "VOLTAS", "words": "Voltas, Blue Star"}).json()["stocks"][0]["words"] == ["Voltas", "Blue Star"]
    assert cl.get("/api/mywatchlist/find?q=cyi").json()["results"][0]["symbol"] == "CYIENT"
    wclock["t"] = NOW                                            # an hour after adding it, a check finds its filing
    cl.post("/api/announcements/refresh", json={})
    view = cl.get("/api/mywatchlist").json()
    assert view["available"] and [i["symbol"] for i in view["items"]] == ["VOLTAS"] and view["stocks"][0]["items"] == 1
    full = cl.get("/api/state").json()
    state = full["mywatch"]
    assert state["symbols"] == ["VOLTAS"] and state["unread"] == 1
    # the window's rows: the screener's own row for each watched stock it scans (CYIENT isn't on the list)
    assert [r["symbol"] for r in full["mywatch_rows"]] == ["VOLTAS"]
    assert {"ltp", "chg_pct", "rsi", "macd_hist", "setup_score", "vwap_dist_pct"} <= set(full["mywatch_rows"][0])
    from screener import push
    keyed = push.normalise(full)
    assert keyed["lists"]["mywatch_rows"] == ["VOLTAS"] and "VOLTAS" in keyed["rows"] and "mywatch_rows" not in keyed["meta"]
    assert cl.post("/api/mywatchlist/read", json={"symbol": 7}).status_code == 400
    assert cl.post("/api/mywatchlist/read", json={"symbol": "CYIENT"}).status_code == 400     # not on the list
    assert cl.post("/api/mywatchlist/read", json={}).json()["unread"] == 0
    assert cl.post("/api/mywatchlist/remove", json={"symbol": "VOLTAS"}).json()["stocks"] == []
    page = cl.get("/").text
    assert 'src="/static/js/mywatchlist.js"' in page and 'id="detailStar"' in page
    assert page.index('src="/static/js/floatwin.js"') < page.index('src="/static/js/announce.js"')
    js = cl.get("/static/js/mywatchlist.js").text
    assert "window.MyWatchlist" in js and "/api/mywatchlist" in js
    app_js = cl.get("/static/js/app.js").text
    assert "window.MyWatchlist.updated(s.mywatch" in app_js and "window.ScreenerTable" in app_js and "mywatch_rows" in app_js
    fw = cl.get("/static/js/floatwin.js").text
    assert "window.FloatWin" in fw and "fw-front" in fw                       # top-half anchoring, bring to front
    assert ".fw-front" in cl.get("/static/css/app.css").text
