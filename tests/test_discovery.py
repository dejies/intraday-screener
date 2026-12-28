"""Stock Discovery: signals, score, stages, catalysts, delivery, the worker, watchlist alerts, the API and the page in a real browser."""
import copy
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from screener import settings as st
from screener.discovery import signals as sg
from screener.discovery.catalysts import CatalystBook, order_crore, signal as cat_signal
from screener.discovery.config import DiscoveryConfig
from screener.discovery.delivery import DeliveryStore, parse_file
from screener.discovery.repository import DiscoveryRepository
from screener.discovery.scoring import score
from screener.discovery.service import DiscoveryService, day_flow, evaluate
from screener.discovery.watch_alerts import WatchAlerts, clean
from screener.mywatchlist import MyWatchlist
from screener.store import MarketStore
from tests.setups_helpers import DAY, at, frame

D = DiscoveryConfig()
FIX = Path(__file__).parent / "fixtures" / "xbrl"


def row(**kw):
    z = {"5m": .1, "15m": .3, "30m": .4, "60m": .6}
    return {"symbol": "AAA", "company": "A Ltd", "sector": "Auto", "series": "EQ", "session_day": DAY, "ltp": 101.0, "chg_pct": 1.5, "rs": 1.2, "rvol": 2.6, "candle_rvol": 3.0, "pdh": 100.6, "pdl": 97.0, "or_high": 100.4, "or_low": 99.0, "or_complete": True, "plus_di": 30.0,
            "minus_di": 12.0, "adx": 26.0, "avg_turnover_cr": 20.0, "ret": {**z, "day": 1.5}, "vs_sector": {**z, "day": .9}, "passes_filters": True, "session_bars": {"slot_rvol": [2, 1.5, .8, 3]}, **kw}


NIFTY = {"5m": 0, "15m": 0, "30m": 0, "60m": 0, "day": .2}
FLOW = {"closes": [99.5, 100.0, 100.3, 101.0], "times": ["09:15", "09:20", "09:25", "09:30"], "steady": .75, "up_share": .8}


@pytest.mark.parametrize("x, band", [(1.2, "Normal"), (1.5, "Watch"), (2.2, "Elevated"), (3, "High"), (9, "Exceptional"), (None, None)])
def test_volume_bands(x, band):
    assert sg.rvol_band(x) == band


def test_volume_uses_the_screeners_rvol_and_says_when_it_cant():
    assert sg.volume(row())["value"] > sg.volume(row(rvol=1.5, candle_rvol=1.0))["value"] > 0
    assert sg.volume(row(rvol=None, candle_rvol=None))["value"] is None and sg.volume(row(rvol=.5, candle_rvol=.5))["value"] == 0


def states(closes, price=None, **kw):
    lv = sg.levels(row(**kw), {"high20": 103.0, "low20": 95.0})
    t = [f"{9 + (15 + 5 * i) // 60:02d}:{(15 + 5 * i) % 60:02d}" for i in range(len(closes))]
    return {s["name"]: s["state"] for s in sg.breakout_states(lv, closes, t, price or closes[-1], .5)}


def test_breakout_states():
    s = states([99.5, 100, 100.5, 101])
    assert s["Previous day high"] == s["Opening range high"] == sg.UP and "20-day high" not in s
    assert states([99.5, 100, 100.3], 100.3)["Previous day high"] == sg.PRE
    assert states([99.5, 100, 100.3], 100.9)["Previous day high"] == sg.PRE                                # through it now, but no candle has closed there
    assert states([99.5, 101, 100.2])["Previous day high"] == sg.FALSE
    assert states([98, 97.2, 96.5])["Previous day low"] == sg.DOWN
    assert "Previous day high" not in states([102, 102.2, 102.1])                                          # the day opened above it: nothing was broken
    assert states([], 100.5) == {"Previous day high": sg.PRE, "Opening range high": sg.PRE}


def test_relative_strength_both_ways():
    up, down = sg.relative_strength(row(), NIFTY, 1), sg.relative_strength(row(), NIFTY, -1)
    assert up["value"] > .4 and down["value"] == 0 and up["nifty"]["day"] == pytest.approx(1.3) and sg.improving(up, 1) and not sg.improving(down, -1)
    assert sg.relative_strength(row(ret={}), NIFTY, 1)["value"] is None


def test_participation_and_delivery_from_finished_days():
    d = {"day": "2026-12-21", "pct": 60, "avg20": 40}
    a, b = sg.participation(row(), FLOW, d, 1), sg.participation(row(), FLOW, d, -1)
    assert a["value"] > b["value"] and any("delivery 60% on 21-12" in w for w in a["why"]) and sg.participation(row(), None, None, 1)["value"] is None
    f = day_flow(frame([(at("09:15"), 1, 2, 1, 2, 300), (at("09:20"), 2, 2, 1, 1, 100), (at("09:25"), 1, 1, 1, 1, 0)]), row())
    assert f["up_share"] == .75 and f["steady"] == .75 and f["closes"] == [2, 1, 1]


P = lambda **v: {k: {"value": v.get(k), "why": []} for k in ("catalyst", "volume", "breakout", "relative_strength", "participation")}      # noqa: E731


def test_score_leaves_out_what_isnt_known():
    full = score(P(catalyst=1, volume=1, breakout=1, relative_strength=1, participation=1), D)
    assert full["score"] == 100 and full["label"] == "Priority" and full["points"]["volume"][:2] == [25, 25]
    no_news = score(P(volume=.5, breakout=.5, relative_strength=.5, participation=.5), D)
    assert no_news["score"] == 50 and no_news["of"] == 80 and no_news["points"]["catalyst"][0] is None
    assert score(P(volume=1), D) is None                                                                   # one signal is no score
    small = P(catalyst=.2, volume=.5, breakout=.5, relative_strength=.5, participation=.5)
    small["catalyst"]["agrees"] = True
    assert score(small, D)["score"] == 50                                                                  # small good news never lowers it ...
    against = P(catalyst=0, volume=.5, breakout=.5, relative_strength=.5, participation=.5)
    assert score(against, D)["score"] == 40                                                                # ... news against it does
    off = DiscoveryConfig(signals={**D.signals, "volume": False})
    assert "volume" not in score(P(volume=0, breakout=1, relative_strength=1, participation=1), off)["points"]


def ev(r=None, flow=FLOW, news=None, setups=None, c=D):
    return evaluate(r or row(), NIFTY, flow, {}, news, None, setups, c)


def test_stages_in_order():
    calm = {**FLOW, "closes": [99.5, 99.8, 100.0, 100.0]}
    assert ev()["stage"] == "momentum" and ev()["direction"] == "bullish"
    assert ev(row(ltp=100.0), calm)["stage"] == "early"
    assert ev(row(ltp=100.0, chg_pct=6.0), calm)["stage"] is None                                          # it has already run
    assert ev(row(rvol=1.2))["stage"] is None and ev(row(plus_di=5.0))["stage"] is None                    # a break without volume or direction
    s = {"direction": "LONG", "group": "pending", "strategy_name": "X", "trigger": 102, "entry": None, "stop": 99}
    assert ev(setups=[s])["stage"] == "ready" and ev(setups=[{**s, "group": "active", "entry": 102}])["stage"] == "trade"
    down = ev(row(chg_pct=-1.5, ltp=96.0, ret={k: -v for k, v in row()["ret"].items()}, vs_sector={k: -v for k, v in row()["vs_sector"].items()}, plus_di=12.0, minus_di=30.0), {**FLOW, "closes": [98, 97.5, 96.5, 96.0], "up_share": .2})
    assert down["direction"] == "bearish" and down["stage"] == "momentum"


# ---------------------------------------------------------------------------- catalysts
def event(status="confirmed", impact="Strongly Positive", named=True, hours=2, title="AAA bags Rs 500 crore order", now=at("11:00"), link="https://n/1", filing=None):
    return {"published": (now - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S"), "articles": [{"source": "Mint", "link": link, "fetched_at": None}], "label": "Order received", "title": title, "summary": "", "status": status, "evidence": "reported",
            "facts": {"filing": {"link": filing}} if filing else {}, "stocks": [{"symbol": "AAA", "named": named, "direct": True, "score": 90, "impact": impact}]}


def collect(*events, results=None, now=at("11:00")):
    return CatalystBook(D, None, lambda: {"events": list(events)}, results).collect(now, {"AAA": row()}).get("AAA", [])


def test_a_plan_counts_less_than_an_order_and_unknown_money_scores_nothing():
    a, b = collect(event())[0], collect(event("proposed"))[0]
    assert a["direction"] == "bullish" and a["fresh"] and a["score"] > b["score"] and a["crore"] == 500
    assert a["parts"]["financial"] == [0, 30.0, "not known"] and a["parts"]["order_value"][2] == "not known"
    rich = SimpleNamespace(latest=lambda s, as_of=None: {"result": {"revenue": 2.5e9, "months": 3}}, by_symbol={}, _lock=threading.Lock())
    assert collect(event(), results=rich)[0]["parts"]["order_value"][2] == "50% of a year's revenue"
    assert collect(event(named=False))[0]["certainty"].endswith("company inferred")
    assert order_crore("opened a plant worth Rs 500 crore") is None and order_crore("order book") is None


def test_old_future_and_repeated_news():
    assert collect(event(hours=80)) == [] and collect(event(hours=-1)) == []
    old, new = collect(event(hours=40))[0], collect(event(hours=1))[0]
    assert not old["fresh"] and old["score"] < new["score"]
    good, bad = event(), event(impact="Negative", link="https://n/2", status="rumour")
    s = cat_signal(collect(good, bad), 1)
    assert s["agrees"] and cat_signal(collect(good, bad), -1)["value"] == 0 and cat_signal(None, 1)["value"] is None and cat_signal(collect(event(impact="Uncertain")), 1)["value"] is None


def test_results_as_a_catalyst(tmp_path):
    from screener.financial_results.service import ResultsManager
    from tests.test_financial_results import filing
    r = ResultsManager(SimpleNamespace(RESULTS_ENABLED=True), MarketStore(tmp_path / "x.sqlite"), None, None, lambda: at("11:00"))
    filing(r, date(2025, 9, 30), 100, 10, datetime(2025, 11, 1))
    filing(r, date(2026, 9, 30), 160, 20, at("10:00"))
    c = collect(results=r)[0]
    assert c["kind"] == "results" and c["direction"] == "bullish" and "revenue +60% vs a year ago" in c["headline"] and c["published"] == at("10:00")
    assert collect(results=r, now=at("09:59")) == []                                                       # not known yet at that moment
    filing(r, date(2026, 6, 30), 10, 1, at("10:30"), symbol="BBB")
    filing(r, date(2026, 9, 30), 161, 21, at("10:40"), revision=True)
    assert collect(results=r) == []                                                                        # a corrected filing is not fresh news
    assert CatalystBook(D, None, None, r).collect(at("11:00"), {}).get("BBB") is None                      # a quarter filed half a year late


# ---------------------------------------------------------------------------- delivery
def test_delivery_file():
    day, rows = parse_file((FIX / "delivery.csv").read_bytes())
    assert day == date(2026, 12, 28) and rows[0][:4] == ("20MICRONS", 51394, 32209, 62.67) and all(r[0] != "21STCENMGM" for r in rows)     # '-' is not zero
    assert parse_file(b"<html>") == (None, [])


def test_delivery_is_never_todays_during_the_day(tmp_path):
    s = MarketStore(tmp_path / "d.sqlite")
    calls = []

    def get(url, **kw):
        calls.append(url)
        return SimpleNamespace(status_code=200, content=(FIX / "delivery.csv").read_bytes())
    d = DeliveryStore(SimpleNamespace(DELIVERY_URL=config.DELIVERY_URL), s, SimpleNamespace(get=get))
    now = datetime(2026, 12, 28, 11, 0)
    assert date(2026, 12, 28) not in d.missing(now) and date(2026, 12, 27) not in d.missing(now) and date(2026, 12, 24) in d.missing(now) and len(d.missing(now)) == 21
    assert d.fetch(date(2026, 12, 28), now) and "28122026" in calls[0] and not d.fetch(date(2026, 12, 24), now) and "2026-12-24" in d.error      # another day's file is refused
    assert d.stats(date(2026, 12, 28)) == {} and d.stats(date(2026, 12, 29))["20MICRONS"]["pct"] == 62.67
    with s.conn as c:
        c.executemany("INSERT INTO delivery_daily VALUES ('20MICRONS', ?, 100, 40, 40, 1, 1)", [(f"2026-12-{n:02d}",) for n in range(1, 22)])
    d._cache = None
    x = d.stats(date(2026, 12, 29))["20MICRONS"]
    assert x["avg20"] == x["avg5"] == 40 and x["qty_change"] > 0 and date(2026, 12, 28) not in d.missing(now.replace(hour=20))


# ---------------------------------------------------------------------------- the worker
class Data:
    def __init__(self, store):
        self.store, self.t, self.r, self.sent = store, at("09:35") + timedelta(seconds=8), row(), []
        self.engine = SimpleNamespace(data_state=lambda n: "live", alerts=SimpleNamespace(emit=lambda a, now: self.sent.append(a)))

    def now(self): return self.t
    def ids(self): return {"AAA": "1"}
    def rows(self): return {"AAA": self.r}
    def phase(self, now): return "open"
    def benchmark(self): return NIFTY, 1.0, {}
    def bars(self, sym): return None


def candles(store, closes):
    df = frame([(at("09:15") + timedelta(minutes=5 * i), c - .1, c + .1, c - .2, c, 1000) for i, c in enumerate(closes)])
    store.upsert_candles("NSE_EQ", "1", "5", df)
    store.extend_coverage("NSE_EQ", "1", "5", at("09:00"), at("09:15") + timedelta(minutes=5 * len(closes), seconds=8))


@pytest.fixture
def worker(tmp_path):
    store = MarketStore(tmp_path / "w.sqlite")
    candles(store, [99.5, 100, 100.3, 101])
    d = Data(store)
    listing = SimpleNamespace(rows={"AAA": {"company": "A Ltd"}, "BBB": {"company": "B Ltd"}})
    w = MyWatchlist(SimpleNamespace(), tmp_path / "w.json", listing=listing, now_fn=d.now)
    cfg = SimpleNamespace(ALERT_RULES=config.ALERT_RULES, DEEP_SETTLE_SECONDS=5)
    make = lambda c=D, **kw: DiscoveryService(d, cfg, c, DiscoveryRepository(store), CatalystBook(c), watch=w, **kw)                              # noqa: E731
    return d, w, make


def test_worker_finds_remembers_and_measures(worker):
    d, w, make = worker
    s = make()
    s.initialize(threading.Event())
    s.cycle()
    r = s.snapshot()["rows"]["AAA"]
    assert r["stage"] == "momentum" and r["breakout"] == sg.UP and s.status()["counts"]["momentum"] == 1
    rev = s.snapshot()["rev"]
    s.cycle()
    assert s.snapshot()["rev"] == rev                                                                      # nothing changed: nothing is sent
    d.r = row(ltp=103.02)
    s.cycle()
    d.r = row(ltp=99.99)
    s.cycle()
    s.close()
    e = DiscoveryRepository(d.store).events(str(DAY))[0]
    assert (e["price"], e["best_pct"], e["worst_pct"], e["last_price"]) == (101.0, 2.0, -1.0, 99.99)
    again = make()
    again.initialize(threading.Event())
    again.cycle()
    assert len(again.repo.events(str(DAY))) == 1 and again.repo.events(str(DAY))[0]["price"] == 101.0       # the first find stays
    assert again.repo.outcomes(str(DAY + timedelta(days=1)))[0]["best"] == 2.0 and again.repo.outcomes(str(DAY)) == []


def test_incomplete_candles_confirm_nothing(worker):
    d, _, make = worker
    d.t = at("09:34") + timedelta(seconds=50)                                                              # the 09:30 candle is still forming
    s = make()
    s.initialize(threading.Event())
    s.cycle()
    assert s.snapshot()["rows"]["AAA"]["breakout"] != sg.UP


def test_filters_and_settings_at_runtime(worker):
    d, w, make = worker
    s = make()
    s.initialize(threading.Event())
    s.apply_config(DiscoveryConfig(min_price=500))
    s.cycle()
    assert s.snapshot()["rows"] == {}
    w.add("AAA")
    s.cycle()
    assert "AAA" in s.snapshot()["rows"]                                                                   # your own stocks are always scored
    t = make(DiscoveryConfig(universe="nifty500"), indices_fn=lambda n: ({"NIFTY 500": [{"symbol": "ZZZ"}]}, []))
    t.initialize(threading.Event())
    w.remove("AAA")
    t.cycle()
    assert t.snapshot()["rows"] == {}


# ---------------------------------------------------------------------------- watchlist
def test_notes_tags_and_alerts_are_saved(worker, tmp_path):
    _, w, _ = worker
    w.add("AAA")
    w.add("AAA")
    x = w.set_extras("AAA", {"notes": "  look at Q3 ", "tags": "auto, ev, auto", "alerts": {"rvol": 3, "pdh": False}})
    assert x["notes"] == "look at Q3" and x["tags"] == ["auto", "ev"] and x["alerts"]["rvol"] == 3 and x["alerts"]["pdh"] is False and x["alerts"]["results"] is True
    b = MyWatchlist(SimpleNamespace(), tmp_path / "w.json", listing=w.listing)
    assert b.extras("AAA") == x and b.symbols() == ["AAA"]
    for bad in ({"alerts": {"nope": 1}}, {"alerts": {"rvol": "x"}}, {"alerts": {"adx": float("nan")}}):
        with pytest.raises(ValueError):
            w.set_extras("AAA", bad)
    with pytest.raises(ValueError):
        w.set_extras("BBB", {"notes": "x"})
    assert clean({"price_above": None}) == {"price_above": False}


def test_alerts_once_per_change():
    a, v = WatchAlerts(), {"levels": []}
    up = {"levels": [{"name": "Previous day high", "state": sg.UP, "price": 100.6}]}
    look = lambda r, view=v, news=(), res=None, rules=None: [x[0] for x in a.check("AAA", rules or {"price_above": 102.0, "adx": 30.0}, r, view, list(news), res)]       # noqa: E731
    assert look(row(rvol=9)) == []                                                                         # how it was at the start is no news
    assert look(row(rvol=1)) == [] and look(row(rvol=3)) == ["rvol"] and look(row(rvol=3.2)) == []
    assert look(row(rvol=3.2, ltp=103, adx=31)) == ["adx", "price_above"] and look(row(rvol=3.2, ltp=103, adx=31), up) == ["pdh"] and look(row(rvol=3.2, ltp=103, adx=31), up) == []
    n = {"link": "l1", "kind": "filing", "sign": 1, "category": "Order", "headline": "h"}
    assert look(row(rvol=3.2, ltp=103, adx=31), up, [n]) == ["catalyst"] and look(row(rvol=3.2, ltp=103, adx=31), up, [n]) == []
    res = {"result": {"end": "2026-12-31"}, "compare": {"revenue_yoy": {"pct": 45}, "pat_yoy": {"pct": 5}}}
    assert look(row(rvol=3.2, ltp=103, adx=31), up, [n], res) == ["revenue_growth"] and look(row(rvol=3.2, ltp=103, adx=31), up, [n], res) == []


def test_alert_reaches_the_alert_centre(worker):
    d, w, make = worker
    w.add("AAA")
    s = make(DiscoveryConfig(alert_score=0))
    s.initialize(threading.Event())
    d.r = row(rvol=1.0)
    s.cycle()
    d.r = row(rvol=4.0)
    s.cycle()
    assert [a["kind"] for a in d.sent] == ["watchlist"] and "volume is 4.0× usual" in d.sent[0]["text"]


def test_settings_are_checked():
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    dflt = st.capture_defaults(cfg)
    assert st.apply(cfg, {"DISCOVERY_WEIGHTS.volume": 40}, dflt)["applied"] and DiscoveryConfig.from_cfg(cfg).weights["volume"] == 40
    assert st.apply(cfg, {f"DISCOVERY_WEIGHTS.{k}": 0 for k in D.weights}, dflt)["errors"] and st.apply(cfg, {"DISCOVERY_MIN_PRICE": 100, "DISCOVERY_MAX_PRICE": 50}, dflt)["errors"]


def test_replay_uses_no_later_candle(monkeypatch):
    import backtest_discovery as b
    seen = []
    monkeypatch.setattr(b, "evaluate", lambda r, n, flow, *a: seen.append((flow["times"][-1], len(flow["closes"]), r["ltp"])))
    from screener import backtest as bt
    import pandas as pd
    rows = [(datetime(2026, 12, dd, 9, 15) + timedelta(minutes=5 * i), 100, 101, 99, 100 + i / 100, 10) for dd in (21, 22) for i in range(75)]
    daily = pd.DataFrame({k: [100.0] * 30 for k in ("open", "high", "low", "close", "volume")}, index=pd.date_range("2026-11-01", periods=30))
    none = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    mk = bt.Market({"AAA": {"sid": "1", "sector": None, "series": "EQ", "bars": bt.Bars.from_df(frame(rows)), "daily": daily}}, {"13": {"name": "N", "bars": bt.Bars.from_df(none), "daily": none}}, "13", [date(2026, 12, 21), DAY])
    b.replay(mk, config, D, [DAY], {})
    assert seen[0] == ("09:30", 4, 100.03) and seen[-1][0] == "14:40"


# ---------------------------------------------------------------------------- the app
def test_api_and_page_in_a_real_browser(tmp_path):
    import uvicorn
    from fastapi.testclient import TestClient

    from app import create_app
    from screener.demo_client import DemoClient
    from screener.discovery import DiscoveryPlugin
    from screener.engine import ScreenerEngine, load_watchlist_meta
    from screener.financial_results.service import ResultsManager
    from tests.test_financial_results import filing
    from tests.test_signal_lifecycle import Page, browser_binary, free_port, wait_for
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    cfg.DELIVERY_ENABLED, cfg.DISCOVERY_REFRESH_SECONDS = False, 1
    syms = ["ITC", "TCS", "INFY"]
    store = MarketStore(tmp_path / "x.sqlite")
    engine = ScreenerEngine(DemoClient(syms, speed=0, start="11:00", benchmark=cfg.BENCHMARK), syms, cfg, store=store, meta=load_watchlist_meta(config.WATCHLIST_FILE))
    engine.bootstrap(); engine.refresh_candles(); engine.refresh_ltp()                                      # noqa: E702
    listing = SimpleNamespace(rows={s: {"company": f"{s} Limited", "sector": "IT"} for s in syms})
    watch = MyWatchlist(cfg, tmp_path / "mw.json", listing=listing)
    res = ResultsManager(cfg, store, watch, SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=503, content=b"")))
    for n, (e, rev, pat) in enumerate(((date(2025, 9, 30), 1e10, 1e9), (date(2026, 6, 30), 1.2e10, 1.1e9), (date(2026, 9, 30), 1.5e10, 1.6e9))):
        filing(res, e, rev, pat, datetime(2026, 11, 1 + n), symbol="TCS", link=f"https://nsearchives.nseindia.com/corporate/xbrl/T{n}.xml")
    p = DiscoveryPlugin(engine, cfg, results=res, watch=watch)
    app = create_app(engine, cfg, tmp_path / "s.json", st.capture_defaults(cfg), discovery=p, mywatch=watch)
    http = TestClient(app)
    assert http.get("/discovery").status_code == 200 and http.get("/api/discovery").json()["rows"] == {}
    assert http.post("/api/discovery/enable", content="x").status_code == 415 and http.post("/api/discovery/buy", json={}).status_code == 404
    assert http.post("/api/discovery/config", json={"changes": {"PORT": 1}}).status_code == 400 and http.get("/api/discovery/stock/a b").status_code == 400 and http.get("/api/discovery/outcomes?day=x").status_code == 400
    assert http.post("/api/results/import", json={"text": "x"}).status_code == 400 and http.get("/api/results/NOPE").status_code == 404
    http.post("/api/discovery/enable", json={})
    http.post("/api/discovery/enable", json={})
    assert wait_for(lambda: len(http.get("/api/discovery").json()["rows"]) == 3) and sum(t.name == "stock-discovery" for t in threading.enumerate()) == 1
    http.post("/api/mywatchlist/add", json={"symbol": "TCS"})
    assert http.post("/api/discovery/watch", json={"symbol": "TCS", "notes": "=1+1"}).status_code == 200
    csv = http.get("/api/discovery/watchlist.csv").text
    assert "TCS" in csv and "'=1+1" in csv and "Q2 FY27" in csv                                             # no formula for the spreadsheet to run
    assert http.get("/api/discovery/stock/TCS").json()["results"]["revenue_yoy"]["pct"] == 50
    http.post("/api/discovery/config", json={"changes": {"DISCOVERY_SIGNALS.volume": False}})
    assert wait_for(lambda: "volume" not in http.get("/api/discovery").json()["rows"]["TCS"]["points"])
    http.post("/api/discovery/config", json={"changes": {"DISCOVERY_SIGNALS.volume": True}})
    if not browser_binary():
        p.shutdown()
        pytest.skip("no Chrome here")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=(port := free_port()), log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/discovery")
    try:
        js = page.js
        page.until("document.querySelectorAll('#dTable tbody tr').length === 3")
        assert js("document.querySelectorAll('.d-card').length") == 8
        js("window._tr = document.querySelector('tr[data-stock=ITC]'); _tr.cells[5].click(); 1")
        page.until("document.getElementById('dDetail').textContent.includes('Indicators now')")
        js("document.querySelector('tr[data-stock=ITC] [data-star]').click()")
        assert wait_for(lambda: "ITC" in watch.symbols())
        time.sleep(3.5)
        assert js("_tr.isConnected && _tr.classList.contains('sel')") is True                               # the same row after a refresh, still selected
        js("document.querySelector('[data-tab=results]').click()")
        page.until("document.querySelector('tr[data-stock=TCS]') && document.querySelector('tr[data-stock=TCS]').textContent.includes('+50.0%')")
        js("document.querySelector('tr[data-stock=TCS]').cells[3].click()")
        page.until("document.querySelectorAll('.d-chart').length >= 2")
        assert "1,500.00" in js("document.getElementById('dDetail').textContent")
        js("document.querySelector('[data-tab=watch]').click()")
        page.until("document.querySelectorAll('#dTable tbody tr').length === 2 && !!document.getElementById('dForm')")
        js("(() => { const f = document.getElementById('dForm'); f.elements.notes.value = 'good margins'; f.elements.rvol.value = '4'; f.requestSubmit(); })()")
        assert wait_for(lambda: watch.extras("TCS")["notes"] == "good margins" and watch.extras("TCS")["alerts"]["rvol"] == 4)
        for tab in ("early", "momentum", "ready", "news", "outcomes"):
            js(f"document.querySelector('[data-tab={tab}]').click()")
            page.until(f"document.getElementById('dTable').dataset.tab === '{tab}'")
        assert js("document.getElementById('dState').textContent").startswith("running")
        page.until("!document.getElementById('dOn').disabled")
        js("document.getElementById('dOn').click()")
        assert wait_for(lambda: not p.controller.enabled)
        page.until("document.getElementById('dState').textContent.startsWith('off')")
    finally:
        page.close()
        server.should_exit = True
        p.shutdown()
