"""News Intelligence: collecting every 5 minutes, understanding, grouping, mapping to stocks, the market check, alerts, the
switch and the window. The network is faked; the company knowledge is the real company_relationships.json."""
import copy
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
from app import create_app, load_watchlist
from screener import news as nw
from screener import settings as st
from screener.announcements import Listing
from screener.demo_client import DemoClient
from screener.engine import ScreenerEngine
from screener.news_intelligence import NewsIntelligencePlugin, market_confirmation
from screener.news_intelligence.config import NewsIntelligenceConfig
from screener.news_intelligence.processing.classifier import CATEGORIES, classify
from screener.news_intelligence.processing.entities import extract, money, quantities
from screener.news_intelligence.processing.event_extraction import extract_event
from screener.news_intelligence.repository import NewsRepository
from screener.news_intelligence.stock_mapping import relevance
from screener.news_intelligence.stock_mapping.company_relationships import RELATIONSHIPS, CompanyRelationships
from screener.news_intelligence.stock_mapping.mapping import explain, map_stocks
from screener.store import SCHEMA_VERSION, MarketStore
from tests.test_signal_lifecycle import Page, browser_binary, free_port, wait_for

NOW = datetime(2026, 12, 24, 12, 0)                       # a Thursday, market open
LISTING = Listing.from_csv(config.WATCHLIST_FILE)
DB = CompanyRelationships(config.NEWS_COMPANIES_FILE, LISTING.rows)
BUS = "Delhi government announces procurement of 6,130 electric buses"


def cfg_with(**kw):
    c = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    c.NEWS_SOURCES_FILE = None
    c.NEWS_FEEDS = [{"name": n, "group": g, "url": f"https://{n.lower()}.example/rss", "official": n == "Gov"}
                    for n, g in (("Alpha", "India"), ("Beta", "India"), ("Gov", "India"), ("World", "World"))]
    c.NEWS_SOURCES = ("Alpha", "Beta", "Gov", "World")
    c.NEWS_CONFIRM_SECONDS = 0.2
    c.NEWS_READ_POLICY = "open"
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def rss(*items):
    """(title, summary, IST time or None[, link])"""
    out = []
    for i, it in enumerate(items):
        title, text, when = it[:3]
        link = it[3] if len(it) > 3 else f"https://site.example/{abs(hash(title)) % 10**9}"
        pub = f"<pubDate>{(when - timedelta(hours=5, minutes=30)):%a, %d %b %Y %H:%M:%S} GMT</pubDate>" if when else ""
        out.append(f"<item><title>{title.replace('&', '&amp;')}</title><link>{link}</link><description>{text}</description>{pub}</item>")
    return f'<rss version="2.0"><channel>{"".join(out)}</channel></rss>'.encode()


class Web:
    """Sites by name; a value may be XML, a status code or an exception. Honours ETags."""

    def __init__(self, **sites):
        self.sites, self.calls, self.etags = sites, [], {}

    def get(self, url, headers=None, timeout=None):
        name = url.split("//")[1].split(".")[0]
        self.calls.append((name, headers))
        v = self.sites.get(name, rss())
        if isinstance(v, Exception):
            raise v
        if isinstance(v, int):
            return SimpleNamespace(status_code=v, content=b"", headers={"Retry-After": "1800"} if v == 429 else {})
        tag = str(hash(v))
        if (headers or {}).get("If-None-Match") == tag:
            return SimpleNamespace(status_code=304, content=b"", headers={})
        return SimpleNamespace(status_code=200, content=v, headers={"ETag": tag})

    def count(self, name):
        return sum(1 for n, _ in self.calls if n == name)


class World:
    """The plugin with a fake web, clock and screener rows; `run` = fetch + analyse, without threads."""

    def __init__(self, store=None, rows=(), cfg=None, **sites):
        self.t = NOW
        self.cfg, self.store, self.web = cfg or cfg_with(), store or MarketStore(":memory:"), Web(**sites)
        self.news = nw.NewsManager(self.cfg, store=self.store, http=self.web, now_fn=lambda: self.t)
        self.engine = SimpleNamespace(rows=list(rows), lock=threading.RLock(), store=self.store)
        self.plugin = NewsIntelligencePlugin(self.engine, self.cfg, self.news, listing=LISTING, store=self.store)
        self.svc = self.plugin._make_service()
        self.svc.initialize(threading.Event())
        self.news._last_tick = self.t

    def run(self, minutes=0):
        self.t += timedelta(minutes=minutes)
        self.news.tick(self.t) if minutes else self.news.fetch_all("test")
        while self.svc._queue:
            self.svc.analyse()
        return self.events()

    def events(self):
        return self.svc.snapshot()["events"]


def read(title, summary="", group="India", official=False):
    """(classification, entities, event, scope, {symbol: mapping}) of one story."""
    cls = classify(title, summary, DB.themes, group)
    ents = extract(title, summary, DB.index)
    ev = extract_event(title, summary, ents, official, any(DB.by_id[t].price for t in cls["themes"]))
    scope, stocks = map_stocks(ev, cls, ents, DB)
    return cls, ents, ev, scope, {s["symbol"]: s for s in stocks}


# ---------------------------------------------------------------- 1-6, 23: collecting
def test_polls_every_five_minutes_and_only_downloads_changes():
    w = World(alpha=rss((BUS, "", NOW)))
    assert w.cfg.NEWS_POLL_MINUTES == 5
    w.news.on_start(w.t)
    assert w.web.count("alpha") == 1
    w.run(2)
    w.run(2)
    assert w.web.count("alpha") == 1                        # not due yet
    w.run(1)
    assert w.web.count("alpha") == 2 and w.web.calls[-1][1].get("If-None-Match")      # asked only for changes: 304
    src = w.store.load_news_sources()["Alpha"]
    assert src["status"] == "unchanged" and src["last_success_at"] == "2026-12-24T06:35:00Z" and src["failures"] == 0
    w.cfg.NEWS_POLL_MINUTES = 10                            # the interval is a setting, used at once
    w.run(5)
    assert w.web.count("alpha") == 2
    w.run(5)
    assert w.web.count("alpha") == 3


def test_a_failing_source_waits_longer_each_time_and_never_stops_the_others():
    w = World(alpha=503, beta=429, gov=OSError("down"), world=rss(("Fed holds rates steady", "", NOW)))
    ev = w.run()
    assert len(ev) == 1 and {n for n, s in w.news.status.items() if not s["ok"]} == {"Alpha", "Beta", "Gov"}
    for _ in range(12):
        w.run(5)                                            # an hour
    assert w.web.count("world") == 13 and w.web.count("alpha") in (4, 5)                # 5, 10, 20, 40 min waits
    assert w.web.count("beta") == 3                         # the site asked for 30 minutes
    w.web.sites["alpha"] = rss((BUS, "", w.t))
    w.t += timedelta(hours=2)
    assert any("electric buses" in e["title"] for e in w.run()) and w.news.sources["Alpha"]["failures"] == 0


def test_own_feeds_come_from_a_file_without_code_changes(tmp_path):
    f = tmp_path / "news_sources.json"
    w = World(cfg=cfg_with(NEWS_SOURCES_FILE=f), mine=rss((BUS, "", NOW)))
    f.write_text(json.dumps({"feeds": [{"name": "Mine", "url": "https://mine.example/rss"}, {"name": "bad"}]}), encoding="utf-8")
    assert len(w.run()) == 1 and "skipped bad" in w.news.file_error
    f.write_text("{oops", encoding="utf-8")
    assert "can't be read" in (w.news.all_feeds() and w.news.file_error)


def test_times_are_stored_in_utc_and_never_invented():
    w = World(alpha=rss((BUS, "", datetime(2026, 12, 24, 9, 15)), ("Cabinet approves new solar scheme", "", None)))
    ev = {e["title"][:5]: e for e in w.run()}
    row = w.store.conn.execute("SELECT * FROM news WHERE title = ?", (BUS,)).fetchone()
    assert row["published_utc"] == "2026-12-24T03:45:00Z" and row["published_at"] == "2026-12-24 09:15:00"
    assert ev["Delhi"]["published"] == "2026-12-24 09:15:00" and ev["Delhi"]["articles"][0]["dated"]
    assert ev["Cabin"]["articles"][0]["dated"] is False     # shown as "no time given, seen ..."
    assert w.store.conn.execute("SELECT event_date FROM news_events WHERE event_title = ?", (BUS,)).fetchone()[0].endswith("03:45:00Z")


# ---------------------------------------------------------------- duplicates
def test_one_event_for_the_same_news_from_several_papers_with_every_link_kept():
    w = World(alpha=rss((BUS, "", NOW - timedelta(minutes=50))), beta=rss((BUS, "", NOW - timedelta(minutes=30), "https://site.example/copy"), ("Delhi to procure 6,130 electric buses, says government", "", NOW)),
              gov=rss(("Delhi Government announces procurement of 6130 electric buses for DTC", "", NOW)))
    (e,) = w.run()
    assert len(e["articles"]) == 4 and {a["source"] for a in e["articles"]} == {"Alpha", "Beta", "Gov"}
    assert len({a["link"] for a in e["articles"]}) == 4
    assert w.plugin.repo.unread() == 1 and e["published"].endswith("11:10:00") and e["evidence"] == "official"
    w.run(5)
    assert len(w.events()) == 1 and w.plugin.repo.unread() == 1


@pytest.mark.parametrize("a,b,same", [
    ("NCC bags Rs 500 crore road order", "NCC wins ₹500 crore highway order from NHAI", True),
    ("NCC bags Rs 500 crore road order", "KNR Constructions bags Rs 500 crore road order", False),
    ("Oil prices fall 3% as Iran fears ease", "Brent crude falls after Trump rules out Iran strike", True),
    ("Cabinet approves Rs 10,000 crore EV scheme", "Cabinet approves Rs 24,000 crore solar scheme", False)])
def test_grouping_by_company_kind_and_numbers(a, b, same):
    w = World(alpha=rss((a, "", NOW - timedelta(hours=1))), beta=rss((b, "", NOW)))
    assert len(w.run()) == (1 if same else 2)


def test_old_news_is_not_grouped_with_the_same_headline_days_later():
    w = World(alpha=rss(("NCC bags Rs 500 crore road order", "", NOW - timedelta(hours=60))), beta=rss(("NCC bags Rs 510 crore road order", "", NOW)))
    assert len(w.run()) == 2


def test_an_updated_article_is_read_again_and_a_confirmation_alerts_again():
    link = "https://site.example/bus"
    w = World(alpha=rss(("JBM Auto may win electric bus order from Delhi", "", NOW, link)))
    (e,) = w.run()
    assert e["status"] == "speculation" and e["impact"] == "Uncertain"
    w.plugin.mark_read()
    w.web.sites["alpha"] = rss(("JBM Auto wins Rs 1,500 crore electric bus order from Delhi", "", NOW, link))
    (e,) = w.run(5)
    assert e["status"] == "confirmed" and e["priority"] == "critical" and e["articles"][0]["updated_at"] and w.plugin.repo.unread() == 1
    before = w.svc.rev
    w.run(5)
    assert w.svc.rev == before                               # unchanged: not read again


# ---------------------------------------------------------------- 7-14: understanding and mapping
def test_the_electric_bus_example():
    cls, ents, ev, scope, stocks = read(BUS)
    assert "Electric Vehicles" in cls["categories"] and ents["quantities"] == ["6,130 buses"] and "Delhi" in ents["places"] and not ents["companies"]
    assert ev["type"] == "tender_announced" and ev["status"] == "proposed" and "Nothing has been awarded" in explain(stocks["JBMA"], ev)
    assert set(stocks) == {"JBMA", "OLECTRA", "ASHOKLEY", "TMCV", "EICHERMOT"} and scope == "sector"
    assert stocks["JBMA"]["direct"] and stocks["JBMA"]["relationship"] == "direct_manufacturer"
    assert not stocks["ASHOKLEY"]["direct"] and stocks["ASHOKLEY"]["relationship"] == "parent" and "Switch Mobility" in stocks["ASHOKLEY"]["why"]
    assert stocks["EICHERMOT"]["relationship"] == "joint_venture" and not any(s["named"] for s in stocks.values())
    text = explain(stocks["JBMA"], {**ev, "status": "proposed"})
    assert "Nothing has been awarded" in text and "order" not in text.lower().replace("nothing", "")


@pytest.mark.parametrize("title,kind,status", [
    ("Government plans to procure 6,130 electric buses", "tender_announced", "proposed"), ("JBM Auto bags order for 6,130 electric buses", "order_received", "confirmed"),
    ("JBM Auto emerges as lowest bidder for 6,130 electric buses", None, "expected"), ("Railways invites bids for 200 Vande Bharat trains", "tender_announced", "proposed"),
    ("NHAI cancels Rs 800 crore highway contract", "order_cancelled", "confirmed"), ("Lupin gets USFDA approval for generic drug", "approval", "confirmed"),
    ("Tata Steel to set up new plant in Odisha", "capacity", "proposed"), ("Adani Ports in talks to acquire port in Vietnam", "acquisition", "speculation"),
    ("Sun Pharma to buy US firm, sources say", None, "rumour"), ("Infosys Q3 net profit rises 8%", "results", "confirmed"), ("RBI cuts repo rate by 25 bps", "rate_decision", "confirmed"),
    ("Brokerages raise target price on ITC", None, "analyst"), ("Zomato denies report on stake sale", None, "denied"), ("Wipro signs partnership with Google Cloud", "partnership", "confirmed"),
    ("Copper prices hit record high", "price_move", "confirmed"), ("Centre defers UPI MDR rollout", "policy_delay", "confirmed"), ("Five years ago: how Vande Bharat changed railways", None, "historical")])
def test_event_types_and_certainty(title, kind, status):
    ev = read(title)[2]
    assert ev["status"] == status and (kind is None or ev["type"] == kind), (ev["type"], ev["status"])


@pytest.mark.parametrize("title,symbols", [
    ("L&T wins order; M&M and Bajaj Auto gain", {"LT", "M&M", "BAJAJ-AUTO"}), ("Hindustan Zinc raises output", {"HINDZINC"}), ("Swan Defence secures order to build four vessels", {"SWANDEF"}),
    ("Reserve Bank of India holds rates", set()), ("Bank of Korea relocates", set()), ("State Bank of India and Bank of India cut rates", {"SBIN", "BANKINDIA"}), ("SBI General Insurance launches plan", set()),
    ("HDFC Bank raises funds", {"HDFCBANK"}), ("Zomato and Blinkit expand", {"ETERNAL"}), ("the page you want is a trident of ideas", set()), ("Adani Group plans airline", set()), ("NBCC bags orders", {"NBCC"})])
def test_company_names_are_found_exactly(title, symbols):
    assert {c["symbol"] for c in DB.index.find(title)} == symbols


def test_amounts_and_quantities():
    assert money("order worth Rs 1,250 crore")[0]["crore"] == 1250 and money("₹1.1 lakh crore plan")[0]["crore"] == 110000 and money("$2 billion deal")[0]["crore"] == 18000
    assert money("₹50 lakh")[0]["crore"] == .5 and money("price of Rs 450") == [] and quantities("adds 500 MW and 6,130 electric buses") == ["500 mw", "6,130 buses"]


def test_a_subsidiary_a_customer_and_a_rival_are_told_apart():
    s = read("Switch Mobility bags order for 500 electric buses")[4]
    assert s["ASHOKLEY"]["named"] and s["ASHOKLEY"]["relationship"] == "parent" and s["JBMA"]["relationship"] == "competitor" and s["JBMA"]["impact"] == "Uncertain"
    s = read("KEC International wins Rs 900 crore order from Power Grid Corporation")[4]
    assert s["KEC"]["impact"] == "Positive" and s["POWERGRID"]["relationship"] == "customer" and s["POWERGRID"]["impact"] == "Uncertain"
    s = read("PMI Electro bags order for 1,000 electric buses from Pune")[4]                  # an unlisted winner
    assert s and all(x["relationship"] == "competitor" and x["impact"] == "Uncertain" for x in s.values())


@pytest.mark.parametrize("title,want", [
    ("Crude oil jumps 5% on OPEC cut", {"ONGC": "Positive", "BPCL": "Negative", "INDIGO": "Negative", "ASIANPAINT": "Negative"}), ("Crude oil falls 5% as demand weakens", {"ONGC": "Negative", "BPCL": "Positive"}),
    ("RBI cuts repo rate by 25 bps", {"BAJFINANCE": "Positive", "DLF": "Positive"}), ("US imposes 50% tariff on Indian goods", {"GOKEX": "Negative"}), ("Govt launches Rs 500 crore solar pump subsidy scheme", {"SHAKTIPUMP": "Positive"}),
    ("NHAI cancels highway contract", {"IRB": "Negative"}), ("Govt hikes excise duty on cigarettes", {"ITC": "Negative"})])
def test_who_gains_and_who_loses(title, want):
    s = read(title)[4]
    assert {k: s[k]["impact"].replace("Strongly ", "") for k in want} == want


def test_foreign_news_and_crime_do_not_reach_indian_companies():
    assert not read("Brazil orders 500 electric buses from BYD", group="World")[4]
    assert not read("Customs seizes 40 drones at Kolkata airport")[4]
    assert read("OPEC cuts output, Brent crude jumps", group="World")[4]                      # a commodity is global


@pytest.mark.parametrize("title,cat", [
    ("Cabinet approves PLI scheme for textiles", "Government and Policy"), ("NHAI awards highway project", "Infrastructure"), ("Ola Electric launches electric scooter", "Electric Vehicles"),
    ("BEL gets radar system order", "Defence"), ("RBI tightens NBFC rules", "Banking and Finance"), ("New solar park in Rajasthan", "Energy"), ("Semiconductor plant opens in Gujarat", "Manufacturing"),
    ("TCS acquires stake in startup", "Corporate Developments"), ("China announces new sanctions on US firms", "Global and Geopolitical")])
def test_all_nine_categories(title, cat):
    assert cat in read(title)[0]["categories"] and cat in CATEGORIES


def test_several_categories_and_noise():
    assert len(read("Cabinet approves Rs 10,000 crore subsidy for electric buses")[0]["categories"]) >= 2
    for t in ("Stocks to watch: ITC, TCS, Infosys", "Stock market live updates: Sensex falls", "Top 5 stock picks for 2027", "Gold rate today in Patna: check prices"):
        assert classify(t, "", DB.themes, "India")["noise"], t


def test_missing_relationships_and_a_broken_file(tmp_path):
    assert read("Government announces new policy for lighthouse tourism")[4] == {}                # nobody known: nobody guessed
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"themes": [{"id": "x", "name": "X", "category": "Energy", "phrases": ["kites"], "companies": [{"symbol": "ITC", "relationship": "supplier"}, {"symbol": "NOPE1", "relationship": "supplier"}]},
                                        {"id": "bad", "category": "Nope", "phrases": ["y"]}]}), encoding="utf-8")
    db = CompanyRelationships(f, LISTING.rows)
    assert [t.id for t in db.themes] == ["x"] and [c.symbol for c in db.themes[0].companies] == ["ITC"] and len(db.errors) == 2
    time.sleep(0.01)
    f.write_text("{", encoding="utf-8")
    assert not db.reload() and db.themes and db.errors                                          # the last good version stays


def test_the_shipped_knowledge_is_valid_and_saved_to_sqlite():
    assert DB.errors == [] and len(DB.themes) > 50 and all(c.note for t in DB.themes for c in t.companies)
    store = MarketStore(":memory:")
    CompanyRelationships(config.NEWS_COMPANIES_FILE, LISTING.rows, NewsRepository(store))
    n, direct = store.conn.execute("SELECT COUNT(*), SUM(direct) FROM company_relationships").fetchone()
    assert n == sum(len(t.companies) for t in DB.themes) and 0 < direct < n and store.conn.execute("SELECT COUNT(*) FROM company_profiles").fetchone()[0] > 100
    assert {c.relationship for t in DB.themes for c in t.companies} <= set(RELATIONSHIPS) and "OLECTRA" in DB.related("JBMA")


# ---------------------------------------------------------------- scoring
def test_relevance_orders_direct_before_indirect_and_follows_the_weights():
    _, _, ev, _, stocks = read(BUS)
    arts = [{"official": False, "source": "Mint"}]
    w = NewsIntelligenceConfig().relevance_weights
    sc = {k: relevance.score(m, ev, arts, 0, w)[0] for k, m in stocks.items()}
    assert sc["JBMA"] > sc["TMCV"] > sc["ASHOKLEY"] > sc["EICHERMOT"] and all(0 <= v <= 100 for v in sc.values())
    total, parts = relevance.score(stocks["JBMA"], ev, arts, 0, w)
    assert sum(parts.values()) == pytest.approx(total, abs=.6) and set(parts) == set(w) and all(parts[k] <= w[k] + .01 for k in w)
    assert relevance.score(stocks["JBMA"], ev, arts, 24, w)[1]["freshness"] == 2.5
    assert relevance.score(stocks["JBMA"], ev, [{"official": True, "source": "PIB"}], 0, w)[1]["source"] == 10
    assert relevance.score(stocks["JBMA"], ev, arts, 0, {**dict.fromkeys(w, 0), "business": 1})[0] == 100
    assert [relevance.label(x) for x in (85, 84, 70, 50, 49)] == ["Very High", "High", "High", "Moderate", "Low"]
    named = read("JBM Auto bags Rs 5,000 crore electric bus order")
    assert relevance.score(named[4]["JBMA"], named[2], arts, 0, w)[0] > total


# ---------------------------------------------------------------- 15: market confirmation
def row(sym, chg, rvol=1.0, up=True, **kw):
    g = 1 if up else -1
    return {"symbol": sym, "ltp": 100.0, "chg_pct": chg, "rvol": rvol, "vwap_dist_pct": .5 * g, "macd_hist": .2 * g, "rsi": 50 + 10 * g, "plus_di": 25 + g, "minus_di": 25, "ema9": 100 + 2 * g, "ema20": 100 + g,
            "ema50": 100.0, "rs": 1.0 * g, "vs_sector": {"day": .8 * g}, "breakout_level": None, "votes": {}, "atr_pct": 2.0, "gap_pct": .1, **kw}


C = NewsIntelligenceConfig()


@pytest.mark.parametrize("r,sign,state,label", [
    (row("A", 4, 3), 1, "positive", "Strong"), (row("A", 1.2), 1, "positive", "Moderate"), (row("A", -3, 2, up=False), 1, "negative", "Against"), (row("A", -3, 2, up=False), -1, "positive", "Strong"),
    (row("A", .1), 1, "pending", "Not reacting"), (row("A", 1, up=False), 1, "pending", "Weak"), (None, 1, "pending", "Not scanned"), (row("A", 2), 0, "pending", "Moving")])
def test_confirmation_from_the_screeners_own_readings(r, sign, state, label):
    m = market_confirmation.confirm(r, sign, NOW - timedelta(minutes=30), NOW, C)
    assert (m["state"], m["label"]) == (state, label) and m["why"]


def test_no_confirmation_from_a_move_before_the_news():
    late = datetime(2026, 12, 23, 19, 0)
    assert market_confirmation.confirm(row("A", 5, 3), 1, late, late + timedelta(hours=1), C)["label"] == "Pending"
    assert market_confirmation.confirm(row("A", 5, 3), 1, late, NOW, C)["state"] == "positive"        # the next session counts


def test_peers_are_compared_and_a_quiet_stock_is_kept():
    w = World(rows=[row("JBMA", 6, 4), row("OLECTRA", 4, 2), row("ASHOKLEY", .1), row("TMCV", -1.5, up=False)], alpha=rss((BUS, "", NOW - timedelta(minutes=20))))
    (e,) = w.run()
    m = {s["symbol"]: s["market"]["label"] for s in e["stocks"]}
    assert m == {"JBMA": "Strong", "OLECTRA": "Strong", "ASHOKLEY": "Not reacting", "TMCV": "Against", "EICHERMOT": "Not scanned"} and e["state"] == "positive"
    assert e["peers"].startswith("strongest response: JBMA +6.0%, OLECTRA +4.0%") and "not participating: ASHOKLEY" in e["peers"] and "unusual volume: JBMA, OLECTRA" in e["peers"]
    w.engine.rows = [row("JBMA", -6, 4, up=False)]
    w.svc.confirm()
    assert w.events()[0]["state"] == "negative"
    assert w.store.conn.execute("SELECT market_confirmation_status FROM news_alerts").fetchone()[0] in ("negative", "pending")
    w.t = datetime(2026, 12, 28, 15, 31)                     # after the next session's close (Friday 25 Dec is a holiday)
    assert w.events()[0]["state"] == "expired"


# ---------------------------------------------------------------- 16-20: alerts
def test_alerts_only_for_what_matters_with_a_priority():
    w = World(alpha=rss((BUS, "", NOW), ("Bharat Electronics wins Rs 2,400 crore radar order", "", NOW), ("Infosys appoints new CFO", "", NOW), ("Stocks to watch: ITC, TCS", "", NOW),
                        ("NCC bags Rs 900 crore order", "", NOW - timedelta(hours=9)), ("Infosys Q3 net profit rises 8%", "", NOW)))
    ev = {e["title"][:9]: e for e in w.run()}
    assert {k: e["priority"] for k, e in ev.items()} == {"Delhi gov": "high", "Bharat El": "critical", "Infosys a": "low", "NCC bags ": "high", "Infosys Q": "medium"}
    assert {k for k, e in ev.items() if e["alert"]} == {"Delhi gov", "Bharat El", "Infosys Q"}       # low: listed only; NCC: 9 hours old


def test_unread_count_mark_read_all_read_clear_and_restart(tmp_path):
    path = tmp_path / "m.sqlite"
    items = [(f"{c} wins Rs {n},000 crore order", "", NOW) for n, c in enumerate(("NCC", "KEC International", "Bharat Electronics"), 2)]
    w = World(store=MarketStore(path), alpha=rss(*items))
    ids = [e["id"] for e in w.run()]
    assert w.plugin.brief()["unread"] == 3 == w.plugin.get_status()["unread"]
    assert w.plugin.mark_read([ids[0]]) == {"marked": 1, "unread": 2} and w.plugin.mark_read([ids[0], 999])["marked"] == 0
    w.store.close()
    again = World(store=MarketStore(path), alpha=rss(*items))                                          # the app restarted
    assert again.plugin.repo.unread() == 2 and len(again.run()) == 3 and again.plugin.repo.unread() == 2   # and nothing is alerted twice
    assert again.plugin.clear_old() == {"cleared": 1, "unread": 2}
    assert again.plugin.mark_read() == {"marked": 2, "unread": 0}
    assert again.plugin.clear_old()["cleared"] == 2 and [e["alert"] for e in again.events()] == [None] * 3


def test_a_database_of_the_previous_version_is_upgraded_and_keeps_its_news(tmp_path):
    import sqlite3
    p = tmp_path / "old.sqlite"
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES ('schema_version', '11'); CREATE TABLE news (link TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT, source TEXT, "
                    "feed TEXT, grp TEXT, published_at TEXT NOT NULL, fetched_at TEXT, themes TEXT, regions TEXT, official INTEGER NOT NULL DEFAULT 0);"
                    f"INSERT INTO news VALUES ('https://a.example/1', '{BUS}', '', 'Mint', 'Mint', 'India', '2026-12-24 11:00:00', NULL, '[]', '[]', 0);")
    c.commit(), c.close()
    w = World(store=MarketStore(p))
    assert w.store.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
    assert [e["title"] for e in w.run()] == [BUS]


def test_unread_alerts_leave_with_their_articles_so_the_badge_never_counts_what_cannot_be_shown(tmp_path):
    path = tmp_path / "m.sqlite"
    w = World(store=MarketStore(path), alpha=rss((BUS, "", NOW)))
    w.run()
    w.web.sites["alpha"] = rss(("NCC wins Rs 2,000 crore order", "", NOW + timedelta(days=4)))
    w.t += timedelta(days=4)
    w.run()
    assert w.plugin.repo.unread() == 1 == sum(bool(e["alert"]) for e in w.events())
    w.store.conn.execute("INSERT INTO news_alerts (event_id, is_read, created_at) VALUES (999, 0, '2026-12-20T00:00:00Z')")      # left by an older version
    w.store.conn.commit()
    w.svc.initialize(threading.Event())
    assert w.plugin.repo.unread() == 1


def test_an_upgraded_alert_is_announced_like_a_new_one():
    link = "https://site.example/bus"
    w = World(alpha=rss(("JBM Auto may win electric bus order from Delhi", "", NOW, link)))
    w.run()
    w.plugin.controller._service = w.svc
    first = w.plugin.brief()["latest"]
    w.plugin.mark_read()
    w.web.sites["alpha"] = rss(("JBM Auto wins Rs 1,500 crore electric bus order from Delhi", "", NOW, link))
    w.run(5)
    assert w.plugin.brief()["latest"] > first > 0


def test_companies_called_the_and_one_name_for_two_companies():
    for r in LISTING.rows.items():
        name = r[1]["company"]
        if name.lower().startswith("the "):
            assert r[0] in {c["symbol"] for c in DB.index.find(name[4:].replace(" Limited", ""))}, name
    find = lambda t: {c["symbol"] for c in DB.index.find(t)}                                        # noqa: E731
    assert find("Tata Motors shares fall") == {"TMCV", "TMPV"} and find("Tata Motors launches new SUV") == {"TMPV"} and find("Tata Motors wins electric bus order") == {"TMCV"}
    assert "doesn't say which" in read("Tata Motors shares fall")[4]["TMPV"]["why"]


def test_an_exchange_filing_confirms_a_company_event():
    w = World(alpha=rss(("NCC bags Rs 900 crore order", "", NOW)))
    w.svc.filings_fn = lambda s: [{"subject": "Bagging/Receiving of orders/contracts", "text": "", "link": "https://nsearchives.example/x.pdf", "published": "2026-12-24 11:30:00", "symbol": s}]
    (e,) = w.run()
    assert e["evidence"] == "official" and e["facts"]["filing"]["symbol"] == "NCC"


# ---------------------------------------------------------------- 22, 24: threads
def threads():
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("news-") and t.is_alive())


def test_switching_on_and_off_leaves_no_second_scheduler():
    w = World(alpha=rss((BUS, "", NOW)))
    ts = [threading.Thread(target=w.plugin.enable) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert wait_for(lambda: w.plugin.repo.unread() == 1, timeout=10) and threads() == ["news-collector", "news-confirm", "news-intelligence"]
    assert w.plugin.disable()["state"] == "DISABLED" and wait_for(lambda: not threads(), timeout=10)
    w.web.sites["alpha"] = rss((BUS, "", NOW), ("NCC wins Rs 2,000 crore order", "", NOW))
    calls = len(w.web.calls)
    w.t += timedelta(minutes=30)
    time.sleep(.6)
    assert len(w.web.calls) == calls and w.plugin.repo.unread() == 1 and len(w.plugin.view()["events"]) == 1      # nothing new, the unread alert stays
    w.plugin.enable()
    assert wait_for(lambda: w.plugin.repo.unread() == 2, timeout=10)
    w.plugin.shutdown()
    assert wait_for(lambda: not threads(), timeout=10)


def test_reading_writing_and_marking_from_many_threads():
    w = World(alpha=rss(*[(f"NCC bags Rs {900 + i} crore order number {i} from state {i}", "", NOW - timedelta(minutes=i)) for i in range(40)]))
    errors = []

    def safe(fn):
        def go():
            for _ in range(15):
                try:
                    fn()
                except Exception as exc:
                    errors.append(exc)
        return go
    ts = [threading.Thread(target=safe(f)) for f in (w.run, w.svc.confirm, w.plugin.view, w.plugin.mark_read, w.plugin.clear_old, w.plugin.brief)]
    [t.start() for t in ts], [t.join(60) for t in ts]
    assert errors == [] and w.svc.stats["errors"] == 0
    assert w.store.conn.execute("SELECT COUNT(*) - COUNT(DISTINCT event_id) FROM news_alerts").fetchone()[0] == 0


def test_one_bad_story_never_stops_the_rest():
    w = World(alpha=rss((BUS, "", NOW), ("NCC wins Rs 2,000 crore order", "", NOW)))
    real = w.svc.read
    w.svc.read = lambda a: 1 / 0 if "NCC" in a["title"] else real(a)
    assert len(w.run()) == 1 and w.svc.stats["errors"] == 1


# ---------------------------------------------------------------- 25: the app
@pytest.fixture()
def site(tmp_path):
    cfg = cfg_with(PUSH_INTERVAL_SECONDS=.2, DATA_DIR=tmp_path)
    syms = load_watchlist(config.NIFTY50_FILE)[:4]
    store = MarketStore(":memory:")
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="13:20", benchmark=cfg.BENCHMARK), syms, cfg, store=store)
    eng.bootstrap(); eng.refresh_candles(); eng.refresh_ltp()
    w = World.__new__(World)
    w.t, w.cfg, w.store, w.engine = nw.clock.now_ist().replace(microsecond=0), cfg, store, eng
    t = w.t - timedelta(minutes=5)
    w.web = Web(alpha=rss((BUS, "The buses will be bought in phases.", t), (f"{syms[0]} news", "", t)), beta=rss(("NCC bags Rs 2,000 crore order", "", t)), world=rss(("US and China agree new trade deal", "", t)))
    w.news = nw.NewsManager(cfg, store=store, http=w.web, now_fn=lambda: w.t)
    w.plugin = NewsIntelligencePlugin(eng, cfg, w.news, listing=LISTING, store=store)
    eng.news_status = w.plugin.brief
    w.app = create_app(eng, cfg, tmp_path / "s.json", st.capture_defaults(cfg), news=w.news, newsintel=w.plugin)
    w.api, w.path = TestClient(w.app), tmp_path / "s.json"
    yield w
    w.plugin.shutdown()


def test_api_switch_settings_and_common_alerts_untouched(site):
    api = site.api
    site.engine.alerts.emit({"kind": "breakout", "severity": "HIGH", "symbol": "ITC", "direction": "bullish", "level_name": "PDH", "alert_key": "k1", "text": "ITC broke out"}, site.engine.client.now())
    assert api.post("/api/news-intel/enable", json={}).json()["enabled"]
    assert wait_for(lambda: api.get("/api/news-intel/status").json()["unread"] >= 2, timeout=10)
    v = api.get("/api/news-intel").json()
    assert api.get(f"/api/news-intel?rev={v['rev']}").json().get("unchanged") or api.get("/api/news-intel").json()["rev"] > v["rev"]
    state = api.get("/api/state").json()
    assert state["news"]["unread"] >= 2 and [a["kind"] for a in state["alerts"]] == ["breakout"]      # news is not in the common alerts, the others are
    assert not any("news" in k for k in state["alert_meta"]["kinds"])
    assert api.post("/api/news-intel/config", json={"changes": {"NEWS_POLL_MINUTES": 7}}).json()["status"]["poll_minutes"] == 7 and '"NEWS_POLL_MINUTES": 7' in site.path.read_text()
    for path, body, code in (("config", {"changes": {"MIN_PRICE": 1}}, 400), ("config", {"changes": {"NEWS_POLL_MINUTES": -1}}, 422), ("read", {"ids": "x"}, 400), ("nope", {}, 404)):
        assert api.post(f"/api/news-intel/{path}", json=body).status_code == code
    assert api.post("/api/news-intel/read", content="x").status_code == 415
    api.post("/api/settings", json={"changes": {"NEWS_ENABLED": False}})
    st_ = api.get("/api/news-intel/status").json()
    assert st_["state"] == "DISABLED" and st_["unread"] >= 2 and api.get("/api/state").status_code == 200 and '"NEWS_ENABLED": false' in site.path.read_text()


@pytest.mark.skipif(browser_binary() is None, reason="no Chrome / Edge / Chromium")
def test_the_icon_and_the_window(site):
    import uvicorn
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(site.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    assert wait_for(lambda: server.started, timeout=10)
    page = Page(browser_binary(), f"http://127.0.0.1:{port}/")
    q = lambda s: page.js(f"document.querySelector({json.dumps(s)})?.textContent ?? null")                # noqa: E731
    try:
        page.until("!!window.NewsWindow && !document.getElementById('newsIcon').hidden")
        assert q("#newsBadge") == "0" and page.js("document.getElementById('niWin').hidden")
        page.until("document.querySelectorAll('#tabs button').length > 3")
        assert "World news" not in q("#tabs") and page.js("!document.getElementById('newsTab')")            # moved out of the common tabs
        site.plugin.enable()
        page.until("Number(document.getElementById('newsBadge').textContent) >= 2", timeout=15)               # without a reload
        n = int(q("#newsBadge"))
        page.js("document.getElementById('newsIcon').click(); window.__win = document.getElementById('niWin'); 0")
        page.until("document.querySelectorAll('.ni-card').length > 0")
        assert page.js("document.querySelectorAll('.ni-card').length") == n
        page.until("document.getElementById('newsBadge').textContent === '0'")                                # the "open" policy: seen = read
        assert page.js("document.querySelectorAll('.ni-card.unread').length") == n                            # still highlighted while it is open
        assert [t for t in page.js("[...document.querySelectorAll('#niTabs button')].map(b => b.dataset.ni)")] == ["alerts", "stocks", "detail", "high", "india", "global", "company", "sector", "headlines", "settings"]
        page.js("document.querySelector('[data-ni=stocks]').click(); 0")
        page.until("!!document.querySelector('tr[data-stock=JBMA]')")
        assert "Direct manufacturer" in q("tr[data-stock=JBMA]") and "indirect" in q("tr[data-stock=ASHOKLEY]") and "Named in the news" in q("tr[data-stock=NCC]")
        page.js("[...document.querySelectorAll('tr[data-stock=JBMA] [data-detail]')][0].click(); 0")
        page.until("!!document.querySelector('.ni-detail h3')")
        assert "electric buses" in q(".ni-detail h3") and "6,130 buses" in q(".ni-kv") and page.js("document.querySelector('.ni-src a').href.startsWith('https://site.example/')")
        assert page.js("document.querySelector('.ni-src a').target") == "_blank"
        page.js("document.querySelector('[data-ni=headlines]').click(); 0")
        page.until("document.querySelectorAll('#niNews .nitem').length >= 3")                                 # World and India news live here now
        page.js("document.getElementById('niClose').click(); 0")
        assert page.js("document.getElementById('niWin').hidden && document.getElementById('niWin') === window.__win")
        page.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'e'})); 0")
        assert page.js("!document.getElementById('niWin').hidden") and page.js("NewsWindow.state.tab") == "headlines"      # reopens as it was
        # "manual" policy: only Mark read counts
        page.js("document.querySelector('[data-ni=settings]').click(); 0")
        page.until("!!document.getElementById('niPolicy')")
        page.js("{ const s = document.getElementById('niPolicy'); s.value = 'manual'; s.dispatchEvent(new Event('change', {bubbles: true})); } 0")
        page.until("NewsWindow.state.status.read_policy === 'manual'")
        site.web.sites["beta"] = rss(("KEC International wins Rs 3,000 crore order", "", site.t))
        site.t += timedelta(minutes=6)
        site.news.fetch_all("test")
        page.js("document.querySelector('[data-ni=alerts]').click(); 0")
        page.until("document.getElementById('newsBadge').textContent === '1' && !!document.querySelector('[data-read]')", timeout=15)
        page.js("document.querySelector('[data-read]').click(); 0")
        page.until("document.getElementById('newsBadge').textContent === '0'")
        # the icon at the edge of the screen, and OFF from the window
        page.js("document.querySelector('[data-ni=settings]').click(); { const s = document.getElementById('niPlace'); s.value = 'right'; s.dispatchEvent(new Event('change', {bubbles: true})); } 0")
        page.until("document.getElementById('newsIcon').dataset.place === 'right' && getComputedStyle(document.getElementById('newsIcon')).position === 'fixed'")
        page.js("document.getElementById('niOn').click(); 0")
        page.until("document.getElementById('newsIcon').classList.contains('off')")
        assert wait_for(lambda: not threads(), timeout=10)
    finally:
        page.close()
        server.should_exit = True
