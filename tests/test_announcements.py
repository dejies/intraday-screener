"""NSE corporate announcements: the rule engine and the shipped rules, feed parsing, filing -> stock, sessions,
duplicate folding and grouping per stock, the schedule (05:00-09:15 and 15:30-23:00 every 15 min), alert
filters, rules reload, storage and restart, settings and the API. The sample filings are real ones from
3-Dec-2026, trimmed; a fake HTTP client stands in for NSE, so nothing goes to the network."""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

import config
from screener import announcements as an
from screener import market_calendar
from screener import settings as st
from screener.store import SCHEMA_VERSION, MarketStore

NOW = datetime(2026, 12, 3, 16, 45)            # a Thursday; tests trade every weekday (empty holiday calendar)
URL = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
RULES = config.ROOT / "announcement_rules.json"
NSE = "https://nsearchives.nseindia.com/corporate/"


def item(company, link, text, subject, when):
    desc = f"{text} |SUBJECT: {subject}" if subject else text
    return (f"<item><title>{company}</title><link>{link}</link><description><![CDATA[{desc}]]></description>"
            f"<pubDate>{when}</pubDate></item>")


KSH_PDF = item("KSH International Limited", NSE + "KSHINTL_03122026161228_KSHIntimation_signed.pdf",
               "KSH International Limited has informed the Exchange about securing order for supply of specialized magnet winding wires.",
               "Bagging/Receiving of orders/contracts", "03-Dec-2026 16:18:06")
KSH_XBRL = item("KSH International Limited", NSE + "xbrl/REG30_PARA_B_26116_WebXMLFile_20261203_162006957.xml",
                "KSH International Limited has informed the Exchange about Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)",
                "Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)", "03-Dec-2026 16:20:07")
ALPHA_XBRL = item("ALPHAGEO (INDIA) LIMITED", NSE + "xbrl/REG30_PARA_B_2590_WebXMLFile_20261203_160918172.xml",
                  "ALPHAGEO (INDIA) LIMITED has informed the Exchange about Pendency of any litigation(s) or dispute(s)-(Sub-para 8-Para B)",
                  "Pendency of any litigation(s) or dispute(s)-(Sub-para 8-Para B)", "03-Dec-2026 16:09:19")
ALPHA_PDF = item("Alphageo (India) Limited", NSE + "ALPHAGEO_03122026161814_Reg_30-Intimation03122026.pdf",
                 "Alphageo (India) Limited has informed the Exchange about Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company",
                 "Pendency of Litigation(s)/dispute(s) or the outcome impacting the Company", "03-Dec-2026 16:18:48")
RADIO = [
    item("Music Broadcast Limited", NSE + "RADIOCITY_03122026124400_resign.pdf",
         "Resignation of Ms. Anita Nayyar as Non- Executive Independent Director of the company w.e.f. December 03, 2026.",
         "Resignation", "03-Dec-2026 12:44:10"),
    item("Music Broadcast Limited", NSE + "RADIOCITY_03122026124900_mgmt.pdf",
         "Resignation of Non-Executive Independent Director of the Company - Ms. Anita Nayyar", "Change in Management",
         "03-Dec-2026 12:49:30"),
    item("Music Broadcast Limited", NSE + "xbrl/CIM_1234_WebXMLFile_20261203_130400000.xml",
         "Music Broadcast Limited has informed the Exchange about Resignation of Director/KMP/SMP", "Resignation of Director/KMP/SMP",
         "03-Dec-2026 13:04:00"),
]
PANAMA = item("PANAMA PETROCHEM LIMITED", NSE + "xbrl/BM_555_WebXMLFile_20261203_113800000.xml",
              "PANAMA PETROCHEM LIMITED has informed the Exchange regarding Outcome of Board Meeting held on 03-Dec-2026 for Buy-back",
              "Outcome of Board Meeting-XBRL", "03-Dec-2026 11:38:00")
CYIENT = item("Cyient Limited", NSE + "CYIENT_03122026072600_order.pdf",
              "Cyient Limited has informed the Exchange about Bagging/Receiving of orders/contracts",
              "Bagging/Receiving of orders/contracts", "03-Dec-2026 07:26:00")
VOLTAS = item("Voltas Limited", NSE + "VOLTAS_03122026154100_tax.pdf",
              "Voltas Limited has informed the Exchange about receipt of a GST demand order. There is no material impact on the "
              "financials or operations of the Company.", "Action(s) initiated or orders passed", "03-Dec-2026 15:41:00")
PAPER = item("HeidelbergCement India Limited", NSE + "HEIDELBERG_03122026160821_HCILNewspaperAdvetisement.pdf",
             "HeidelbergCement India Limited has informed the Exchange about Copy of Newspaper Publication",
             "Copy of Newspaper Publication", "03-Dec-2026 16:11:11")
NAV = item("Nippon India ETF Nifty 50 BeES", "https://nsearchives.nseindia.com/content/mf/nav.pdf",
           "Declaration of NAV |SUBJECT: Declaration of NAV", "", "03-Dec-2026 16:30:00")
DEBT = item("Clix Capital Services Private Limited", "https://nsearchives.nseindia.com/content/debt/WDM/CLIX_03122026.pdf",
            "Confirmation of Redemption/Payment of Interest and Principal", "Confirmation of Redemption/Payment of Interest and Principal",
            "03-Dec-2026 15:50:00")
BAD = item("Voltas Limited", "javascript:alert(1)", "x", "Updates", "03-Dec-2026 15:00:00")

FEED_ITEMS = [KSH_PDF, KSH_XBRL, ALPHA_XBRL, ALPHA_PDF, *RADIO, PANAMA, CYIENT, VOLTAS, PAPER, NAV, DEBT, BAD]


def feed(*items) -> bytes:
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>NSE News - Latest Announcements</title>'
            + "".join(items) + "</channel></rss>").encode()


LISTING = an.Listing({
    "KSHINTL": {"company": "KSH International Limited", "series": "EQ", "sector": "Capital Goods"},
    "ALPHAGEO": {"company": "Alphageo (India) Limited", "series": "EQ", "sector": "Oil, Gas & Consumable Fuels"},
    "RADIOCITY": {"company": "Music Broadcast Limited", "series": "EQ", "sector": "Media"},
    "PANAMAPET": {"company": "Panama Petrochem Limited", "series": "EQ", "sector": "Chemicals"},
    "CYIENT": {"company": "Cyient Limited", "series": "EQ", "sector": "Information Technology"},
    "VOLTAS": {"company": "Voltas Limited", "series": "EQ", "sector": "Consumer Durables"},
    "HEIDELBERG": {"company": "HeidelbergCement India Limited", "series": "EQ", "sector": "Construction Materials"},
})


class FakeHTTP:
    def __init__(self, body: bytes, code: int = 200):
        self.body, self.code, self.calls = body, code, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        return SimpleNamespace(status_code=self.code, content=self.body)


@pytest.fixture
def cfg():
    c = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    c.MIN_PRICE, c.MAX_PRICE = 0, 0
    return c


def manager(cfg, body=None, store=None, now=NOW, price=None, rules=RULES):
    clock = {"t": now}
    http = FakeHTTP(feed(*FEED_ITEMS) if body is None else body)
    m = an.AnnouncementManager(cfg, store=store, http=http, now_fn=lambda: clock["t"], listing=LISTING,
                               price_fn=price, rules_path=rules)
    return m, clock, http


def card(m, sym, day="2026-12-04"):
    return next((c for c in m.cards(day)[0] if c["symbol"] == sym), None)


# ----------------------------------------------------------------------------- the rule engine
def test_phrases_whole_words_endings_hyphens_and_gaps():
    rx = lambda p: __import__("re").compile(an.phrase_regex(p), __import__("re").I)  # noqa: E731
    assert all(rx("buy back").search(t) for t in ("Buy-back of shares", "buyback offer", "BUY BACK"))
    assert rx("resign*").search("resignation of director") and not rx("resign*").search("designated")
    assert rx("resign* ~ auditor*").search("Resignation of M/s ABC & Co., Statutory Auditors")
    assert not rx("secur* ~4 order*").search("Share India Securities Limited has informed the Exchange about actions taken or orders")
    assert rx("secur* ~4 order*").search("securing a new order")
    assert rx("74(5)").search("Certificate under Regulation 74(5)") and rx("fire").search("a fire broke out")
    assert not rx("fire").search("fired the auditor") and rx("re:hon.?ble").search("Hon'ble court")
    with pytest.raises(ValueError):
        an.phrase_regex("re:(")
    with pytest.raises(ValueError):
        an.phrase_regex("a ~ ")


def test_rule_file_problems_are_reported():
    good = {"rules": [{"id": "a", "label": "A", "sentiment": "bullish", "weight": 2, "text": ["order win"]}]}
    rs, errs = an.RuleSet.parse(good)
    assert errs == [] and rs.classify("", "An order win today") == {"sentiment": "bullish", "score": 2, "rules": ["a"], "kind": ["a"]}
    bad = {"rules": [{"id": "a", "sentiment": "great", "text": ["x"]}, {"id": "a", "sentiment": "ignore"},
                     {"id": "b c", "sentiment": "bullish", "text": "x"}, {"id": "d", "sentiment": "bearish", "weight": 9, "text": ["x"]},
                     {"id": "e", "sentiment": "watch", "text": ["re:("]}, {"id": "f", "sentiment": "watch", "text": ["x"], "colour": 1}]}
    rs, errs = an.RuleSet.parse(bad)
    assert rs is None and len(errs) == 6
    assert "sentiment must be" in errs[0] and "needs subject or text" in errs[1] and "letters, digits" in errs[2]
    assert "weight" in errs[3] and "regular expression" in errs[4] and "unknown field" in errs[5]
    assert an.RuleSet.parse([])[1] == ['the file needs a "rules" list']


def test_scoring_stop_unless_and_cancelling_rules():
    rs, _ = an.RuleSet.parse({"rules": [
        {"id": "paper", "sentiment": "ignore", "text": ["newspaper"], "stop": True},
        {"id": "buy", "sentiment": "bullish", "weight": 3, "text": ["buy back"], "unless": ["extinguish*"]},
        {"id": "sell", "sentiment": "bearish", "weight": 3, "text": ["offer for sale"]},
        {"id": "res", "sentiment": "watch", "subject": ["financial results"]},
    ]})
    assert rs.classify("Copy of Newspaper Publication", "buyback advertisement")["sentiment"] == "ignore"
    assert rs.classify("Updates", "Board approved a buyback")["score"] == 3
    assert rs.classify("Updates", "Extinguishment of shares bought back under the buy-back")["sentiment"] == "other"
    assert rs.classify("Updates", "buyback, and the promoter's offer for sale")["sentiment"] == "watch"   # +3 -3
    assert rs.classify("Financial Results", "Q2 results")["sentiment"] == "watch"
    # 'unless' reads the company's own words, not NSE's category name repeated in an XBRL copy
    rs2, _ = an.RuleSet.parse({"rules": [{"id": "cap", "sentiment": "bullish", "weight": 1, "text": ["commenc* ~ production"],
                                          "unless": ["postpone*"]}]})
    assert rs2.classify("Commencement or postponement", "commencement of commercial production at Unit 2")["score"] == 1


SHIPPED = [   # (subject, the company's text, expected sentiment, a rule it must match)
    ("Bagging/Receiving of orders/contracts", "securing order for supply of specialized magnet winding wires.", "bullish", "order_win"),
    ("Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)",
     "X Limited has informed the Exchange about Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)", "bullish", "order_win"),
    ("Press Release", 'a press release titled "Receipt of Order from a State Government"', "bullish", "order_win"),
    ("Outcome of Board Meeting-XBRL", "Outcome of Board Meeting held on 03-Dec-2026 for Buy-back", "bullish", "buyback"),
    ("Board Meeting Intimation", "Board Meeting to be held on 10-Dec-2026 to consider bonus issue of equity shares", "bullish", "bonus"),
    ("General Updates", "receipt of Establishment Inspection Report (EIR) from US FDA for its unit", "bullish", "fda_ok"),
    ("General Updates", "Successful closure of US FDA Inspection at its manufacturing facility", "bullish", "fda_ok"),
    ("Public Announcement-Open Offer", "public Announcement-Open Offer", "bullish", "open_offer"),
    ("Credit Rating", "CRISIL has upgraded the long term rating to AA from AA-", "bullish", "rating_up"),
    ("Credit Rating", "ICRA has downgraded the rating to BBB with a negative outlook", "bearish", "rating_down"),
    ("Change in Auditors", "Resignation of M/s ABC & Co., Statutory Auditors of the Company", "bearish", "auditor_exit"),
    ("Corporate Insolvency Resolution Process", "admission of the company into CIRP by the NCLT", "bearish", "insolvency"),
    ("Updates", "a fire broke out at the Dahej plant; production is suspended", "bearish", "disruption"),
    ("Updates", "Invocation of pledge on shares held by the promoter", "bearish", "pledge_invoked"),
    ("Updates", "delay in payment of interest on term loans from banks", "bearish", "default"),
    ("Outcome of Board Meeting", "the financial results for the quarter ended September 30, 2026", "watch", "results"),
    ("Spurt in Volume", "Significant increase in volume has been observed in X Limited", "watch", "clarification"),
    ("Copy of Newspaper Publication", "newspaper advertisement of the buyback", "ignore", "newspaper"),
    ("Declaration of NAV", "Declaration of NAV", "ignore", "nav"),
    ("Trading Window", "Closure of trading window for the quarter", "ignore", "trading_window"),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", "Schedule of meet", "ignore", "investor_meets"),
    ("Confirmation of Redemption/Payment of Interest and Principal", "Confirmation of Redemption", "ignore", "debt"),
]


@pytest.mark.parametrize("subject,text,sentiment,rule", SHIPPED)
def test_shipped_rules_label_real_filings(subject, text, sentiment, rule):
    rs, errs = an.RuleSet.load(RULES)
    assert errs == []
    c = rs.classify(subject, text)
    assert c["sentiment"] == sentiment and rule in c["rules"], c


def test_shipped_rules_avoid_known_traps():
    rs, _ = an.RuleSet.load(RULES)
    assert len({r.id for r in rs.rules}) == len(rs.rules) > 40
    trap = rs.classify("Action(s) taken or orders passed",
                       "Share India Securities Limited has informed the Exchange about Action(s) taken or orders passed.")
    assert "order_win" not in trap["rules"] and trap["sentiment"] == "bearish"                    # 'Securities ... orders'
    tax = rs.classify("Action(s) initiated or orders passed", "receipt of a GST demand order. There is no material impact on the company.")
    assert tax["sentiment"] != "bearish"
    motion = rs.classify("Amalgamation/Merger", "Receipt of First Motion Order in the Scheme of Amalgamation")
    assert "order_win" not in motion["rules"] and motion["sentiment"] == "watch"
    court = rs.classify("General Updates", "Receipt of order dated December 2, 2026 passed by the Hon'ble High Court")
    assert "order_win" not in court["rules"]
    assert rs.classify("Updates", "Mock drill on fire safety at the plant")["sentiment"] != "bearish"
    assert rs.classify("Resignation", "Resignation of Mr X as Company Secretary and Compliance Officer")["sentiment"] != "bearish"
    ceo = rs.classify("Resignation", "Resignation of Mr X from the position of Chief Executive Officer")
    assert ceo["sentiment"] == "bearish" and ceo["score"] == -2


# ----------------------------------------------------------------------------- the feed
def test_parse_feed_nse_dates_subjects_xbrl_and_unsafe_input():
    items = an.parse_feed(feed(*FEED_ITEMS), NOW)
    assert len(items) == len(FEED_ITEMS) - 1                       # the javascript: link is dropped
    ksh = items[0]
    assert ksh["company"] == "KSH International Limited" and ksh["published"] == "2026-12-03 16:18:06"
    assert ksh["subject"] == "Bagging/Receiving of orders/contracts" and not ksh["xbrl"]
    assert ksh["text"].startswith("KSH International Limited has informed") and "SUBJECT" not in ksh["text"]
    assert items[1]["xbrl"] and an.display_subject(items[1]["subject"]) == "Bagging/Receiving of orders/contracts"
    assert an.display_subject("Analyst/Investor Meet Para A-XBRL") == "Analyst/Investor Meet"
    with pytest.raises(an.FeedError):
        an.parse_feed(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>', NOW)
    with pytest.raises(an.FeedError):
        an.parse_feed(b"not xml", NOW)
    with pytest.raises(an.FeedError):
        an.parse_feed(b" " * (an.MAX_BYTES + 1), NOW)
    future = an.parse_feed(feed(item("Cyient Limited", NSE + "CYIENT_1_x.pdf", "x", "Updates", "03-Dec-2027 10:00:00")), NOW)
    assert future[0]["published"] == "2026-12-03 16:45:00"         # dated in the future: first seen now


def test_filings_matched_to_listed_stocks():
    assert LISTING.resolve("KSH INTERNATIONAL LIMITED", "https://x/y.pdf") == "KSHINTL"
    assert LISTING.resolve("Alphageo (India) Ltd.", "https://x/y.pdf") == "ALPHAGEO"
    assert LISTING.resolve("Some other name", NSE + "CYIENT_03122026072600_order.pdf") == "CYIENT"   # the file name's symbol
    assert LISTING.resolve("Clix Capital Services Private Limited", "https://x/CLIX_03122026.pdf") is None
    twins = an.Listing({"AB1": {"company": "Alpha Beta Limited"}, "AB2": {"company": "Alpha-Beta Ltd"}})
    assert twins.resolve("Alpha Beta Limited", "https://x/y.pdf") is None                             # ambiguous: skipped
    assert twins.resolve("Alpha Beta Limited", NSE + "AB2_03122026_x.pdf") == "AB2"
    real = an.Listing.from_csv(config.WATCHLIST_FILE)
    assert len(real.rows) > 3000 and real.resolve("Balkrishna Industries Limited", "https://x") == "BALKRISIND"


def test_sessions_a_filing_is_for():
    t = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M")  # noqa: E731
    assert an.session_for(t("2026-12-03 07:26")) == date(2026, 12, 3)    # before the open: today's session
    assert an.session_for(t("2026-12-03 09:20")) == date(2026, 12, 4)    # after the open: the next one
    assert an.session_for(t("2026-12-03 16:00")) == date(2026, 12, 4)
    assert an.session_for(t("2026-12-04 17:00")) == date(2026, 12, 7)    # Friday evening -> Monday
    assert an.session_for(t("2026-12-05 11:00")) == date(2026, 12, 7)    # Saturday -> Monday
    assert an.view_day(t("2026-12-03 10:00")) == date(2026, 12, 3)       # during the session: this morning's filings
    assert an.view_day(t("2026-12-03 15:30")) == date(2026, 12, 4)
    market_calendar.set_calendar(market_calendar.Calendar(holidays={date(2026, 12, 4): "test holiday"}))
    assert an.session_for(t("2026-12-03 16:00")) == date(2026, 12, 7)


# ----------------------------------------------------------------------------- duplicates and grouping
def test_check_folds_duplicates_and_groups_per_stock(cfg):
    m, clock, http = manager(cfg)
    r = m.fetch_all("test")
    assert r["ok"] and r["items"] == 13 and r["not_listed"] == 2                  # NAV + an unlisted debt issuer
    assert http.calls[0][0] == cfg.ANNOUNCE_URL and "intraday-screener" in http.calls[0][1]["User-Agent"]
    ksh = card(m, "KSHINTL")
    assert ksh["sentiment"] == "bullish" and ksh["score"] == 2 and ksh["alert"] and ksh["unseen"]
    assert len(ksh["events"]) == 1                                               # the PDF, with its XBRL copy folded in
    ev = ksh["events"][0]
    assert ev["text"].endswith("magnet winding wires.") and not ev["xbrl"] and [c["xbrl"] for c in ev["copies"]] == [True]
    alpha = card(m, "ALPHAGEO")                                                 # XBRL first, then the PDF: the PDF is shown
    assert len(alpha["events"]) == 1 and not alpha["events"][0]["xbrl"] and alpha["events"][0]["copies"][0]["xbrl"]
    radio = card(m, "RADIOCITY")                                                # one resignation filed three ways
    assert len(radio["events"]) == 1 and len(radio["events"][0]["copies"]) == 2 and radio["score"] == -1
    assert not radio["alert"]                                                    # weak (1) < ANNOUNCE_MIN_WEIGHT 2
    assert card(m, "PANAMAPET")["score"] == 3 and card(m, "PANAMAPET")["alert"]
    assert card(m, "CYIENT") is None and card(m, "CYIENT", "2026-12-03")["alert"]   # 07:26: today's session
    voltas = card(m, "VOLTAS")                                                  # a tax demand with no material impact
    assert voltas["sentiment"] == "other" and not voltas["alert"]
    assert card(m, "HEIDELBERG") is None                                         # a newspaper ad: routine, not shown
    # a second check of the same feed adds nothing
    assert m.fetch_all("again")["new"] == 0
    # a new filing for KSH: the same card, two events, a new alert
    before = m.brief()["latest"]
    m.http.body = feed(*FEED_ITEMS, item("KSH International Limited", NSE + "KSHINTL_03122026170000_bonus.pdf",
                                         "Board Meeting to be held on 10-Dec-2026 to consider issue of bonus shares",
                                         "Board Meeting Intimation", "03-Dec-2026 17:00:00"))
    clock["t"] = NOW + timedelta(minutes=20)
    r = m.fetch_all("later")
    assert r["new"] == 1 and r["events"] == 1
    ksh = card(m, "KSHINTL")
    assert [e["rules"][0]["id"] for e in ksh["events"]] == ["bonus", "order_win"] and ksh["score"] == 4
    b = m.brief()
    assert b["latest"] > before and b["latest"] == ksh["notify_id"]


def test_a_late_xbrl_copy_or_refiling_is_not_a_new_alert(cfg):
    m, clock, _ = manager(cfg, body=feed(KSH_PDF))
    m.fetch_all("first")
    first = card(m, "KSHINTL")["notify_id"]
    m.mark_seen(ids=card(m, "KSHINTL")["ids"])
    refiled = item("KSH International Limited", NSE + "KSHINTL_03122026163000_again.pdf",
                   "KSH International Limited has informed the Exchange about securing order for supply of specialized magnet winding wires.",
                   "Bagging/Receiving of orders/contracts", "03-Dec-2026 16:30:00")
    m.http.body = feed(KSH_PDF, KSH_XBRL, refiled)
    r = m.fetch_all("second")
    assert r["new"] == 2 and r["events"] == 0 and r["copies"] == 2
    c = card(m, "KSHINTL")
    assert len(c["events"]) == 1 and len(c["events"][0]["copies"]) == 2
    assert c["notify_id"] == first and not c["unseen"]                           # nothing new to alert about


# ----------------------------------------------------------------------------- alert filters
def test_alert_filters_weight_sentiment_and_price_band(cfg):
    prices = {"KSHINTL": 1450.0, "PANAMAPET": 310.0}
    m, _, _ = manager(cfg, price=lambda s: {"ltp": prices.get(s), "pdc": None, "chg_pct": None, "in_scan": s == "PANAMAPET"})
    m.fetch_all("t")
    cfg.MIN_PRICE, cfg.MAX_PRICE = 50, 1000
    v = m.view()
    ksh = next(c for c in v["cards"] if c["symbol"] == "KSHINTL")
    assert ksh["in_band"] is False and not ksh["alert"] and "above your price band" in ksh["band_note"]
    pan = next(c for c in v["cards"] if c["symbol"] == "PANAMAPET")
    assert pan["alert"] and pan["in_band"] is True and pan["in_scan"] and pan["price"]["ltp"] == 310.0
    assert v["counts"]["outside_band"] == 1
    cfg.ANNOUNCE_PRICE_BAND = False
    assert card(m, "KSHINTL")["alert"]
    cfg.ANNOUNCE_MIN_WEIGHT = 1
    assert card(m, "RADIOCITY")["alert"]
    cfg.ANNOUNCE_ALERT_ON = ("bullish",)
    assert not card(m, "RADIOCITY")["alert"] and card(m, "KSHINTL")["alert"]
    cfg.ANNOUNCE_ALERT_ON = ("watch",)
    assert not card(m, "KSHINTL")["alert"]


def test_mark_seen(cfg):
    m, _, _ = manager(cfg)
    m.fetch_all("t")
    assert m.brief()["unseen"] == 2                                              # KSH and Panama (Cyient is today's session)
    assert m.mark_seen(ids=card(m, "KSHINTL")["ids"]) == 2 and m.brief()["unseen"] == 1
    assert m.mark_seen(day="2026-12-04") > 0 and m.brief()["unseen"] == 0
    assert m.mark_seen(day="2026-12-04") == 0


# ----------------------------------------------------------------------------- the schedule
def test_checks_every_15_min_only_inside_the_windows(cfg):
    assert cfg.ANNOUNCE_WINDOWS == ("05:00-09:15", "15:30-23:00") and cfg.ANNOUNCE_INTERVAL_MIN == 15
    t0 = datetime(2026, 12, 3, 4, 50)
    m, clock, http = manager(cfg, body=feed(), now=t0)
    assert m.on_start() is None and http.calls == []                             # 04:50: outside, no check at startup
    fetched = []
    t = t0
    while t < datetime(2026, 12, 4, 0, 30):
        t += timedelta(seconds=20)
        clock["t"] = t
        if m.tick(t):
            fetched.append(t.strftime("%H:%M"))
    assert fetched[0] == "05:00" and fetched[17] == "09:15" and fetched[18] == "15:30" and fetched[-1] == "23:00"
    assert len(fetched) == 18 + 31 and not any("09:16" <= f < "15:30" for f in fetched)
    assert len(http.calls) == 49


def test_startup_sleep_and_late_checks(cfg):
    m, clock, http = manager(cfg, body=feed(), now=datetime(2026, 12, 3, 16, 2))
    assert m.on_start() is not None                                               # inside a window: check at once
    m.tick(datetime(2026, 12, 3, 16, 40))                                         # asleep 16:02-16:40, still inside: catch up once
    assert len(http.calls) == 2
    m.tick(datetime(2026, 12, 3, 16, 41))
    assert len(http.calls) == 2
    m._last_tick = datetime(2026, 12, 3, 9, 0)
    assert m.tick(datetime(2026, 12, 3, 10, 30)) is None                          # missed 09:15, now in market hours: skipped
    m._last_tick = datetime(2026, 12, 3, 22, 59, 50)
    assert m.tick(datetime(2026, 12, 3, 23, 0, 10)) is not None                   # the 23:00 check, a few seconds late
    sch = m.schedule(datetime(2026, 12, 3, 11, 0))
    assert sch["paused"] == "market hours" and sch["next"] == "15:30" and not sch["active"]
    sch = m.schedule(datetime(2026, 12, 3, 23, 30))
    assert sch["paused"] == "night" and sch["next"] == "Fri 05:00"
    cfg.ANNOUNCE_INTERVAL_MIN, cfg.ANNOUNCE_WINDOWS = 30, ("06:00-07:00",)
    assert [s.strftime("%H:%M") for s in m.slots_on(date(2026, 12, 3))] == ["06:00", "06:30", "07:00"]
    cfg.ANNOUNCE_ENABLED = False
    m._last_tick = datetime(2026, 12, 3, 5, 59)
    assert m.tick(datetime(2026, 12, 3, 6, 0, 5)) is None


def test_a_failed_check_is_reported(cfg):
    m, _, _ = manager(cfg, body=b"")
    m.http.code = 403
    r = m.fetch_all("t")
    assert not r["ok"] and "HTTP 403" in r["message"]
    assert m.view()["last"]["error"] == "HTTP 403" and m.brief()["problem"]


def test_gap_warning_when_the_feed_no_longer_reaches_the_last_check(cfg):
    m, clock, _ = manager(cfg, body=feed(CYIENT))
    m.fetch_all("t")
    clock["t"] = NOW + timedelta(minutes=15)
    m.http.body = feed(item("Cyient Limited", NSE + "CYIENT_03122026165500_x.pdf", "x", "Updates", "03-Dec-2026 16:55:00"))
    m.fetch_all("t2")
    assert "may have been missed" in m.view()["last"]["gap"]


# ----------------------------------------------------------------------------- rules reload
def test_rules_file_reload_relabels_and_a_broken_file_keeps_the_last_good_rules(cfg, tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"rules": [{"id": "orders", "sentiment": "bullish", "weight": 1, "text": ["bagg*"]}]}), encoding="utf-8")
    m, _, _ = manager(cfg, rules=path)
    m.fetch_all("t")
    assert card(m, "KSHINTL")["score"] == 1 and card(m, "PANAMAPET")["sentiment"] == "other"
    path.write_text(json.dumps({"rules": [{"id": "orders", "sentiment": "bearish", "weight": 2, "text": ["bagg*"]}]}), encoding="utf-8")
    import os
    os.utime(path, ns=(1, 2))                                                     # a new mtime, whatever the clock's resolution
    v = m.view()
    assert v["rules"]["errors"] == [] and card(m, "KSHINTL")["sentiment"] == "bearish"
    path.write_text("{ not json", encoding="utf-8")
    os.utime(path, ns=(3, 4))
    v = m.view()
    assert "isn't valid JSON" in v["rules"]["errors"][0] and "still using" in v["rules"]["errors"][-1]
    assert card(m, "KSHINTL")["sentiment"] == "bearish" and m.brief()["problem"]
    missing = an.AnnouncementManager(cfg, http=FakeHTTP(feed()), now_fn=lambda: NOW, listing=LISTING, rules_path=tmp_path / "none.json")
    assert "not found" in missing.view()["rules"]["errors"][0] and missing.rules.rules == []


# ----------------------------------------------------------------------------- storage
def test_saved_and_restored_after_a_restart(cfg, tmp_path):
    store = MarketStore(tmp_path / "m.sqlite")
    assert store.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION)
    m, _, _ = manager(cfg, store=store)
    m.fetch_all("t")
    ksh_ids = card(m, "KSHINTL")["ids"]
    m.mark_seen(ids=ksh_ids)
    n = len(m.items)
    m2, _, http2 = manager(cfg, store=MarketStore(tmp_path / "m.sqlite"))
    assert len(m2.items) == n and m2.brief()["unseen"] == 1                    # KSH read, Panama not
    assert m2.fetch_all("after restart")["new"] == 0                            # no repeat alerts
    c = card(m2, "KSHINTL")
    assert c["ids"] == ksh_ids and not c["unseen"] and len(c["events"][0]["copies"]) == 1
    m2.cfg.ANNOUNCE_KEEP_DAYS = 1
    m2._prune(NOW + timedelta(days=5))
    assert m2.items == {} and store.load_announcements("2000-01-01") == []


# ----------------------------------------------------------------------------- settings, API, page
def test_settings_windows_type_and_group():
    f = st.BY_KEY["ANNOUNCE_WINDOWS"]
    assert st.coerce(f, "5:00-9:15, 15:30 - 23:00") == ["05:00-09:15", "15:30-23:00"]
    assert st.coerce(f, ["15:30–23:00", "05:00 to 09:15"]) == ["05:00-09:15", "15:30-23:00"]
    for bad in ("9:15-5:00", "25:00-26:00", "05:00", "morning"):
        with pytest.raises(ValueError):
            st.coerce(f, bad)
    assert "Announcements" in st.GROUPS and st.BY_KEY["ANNOUNCE_ENABLED"]["restart"]
    c = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    r = st.apply(c, {"ANNOUNCE_WINDOWS": "06:00-09:00", "ANNOUNCE_ALERT_ON": ["bearish"], "ANNOUNCE_MIN_WEIGHT": 3},
                 st.capture_defaults(c))
    assert r["errors"] == {} and c.ANNOUNCE_WINDOWS == ("06:00-09:00",) and c.ANNOUNCE_ALERT_ON == ("bearish",)


def test_api_engine_hook_and_page(cfg):
    from fastapi.testclient import TestClient
    from app import create_app
    from screener.demo_client import DemoClient
    from screener.engine import ScreenerEngine, load_watchlist
    syms = load_watchlist(config.NIFTY50_FILE)[:3]
    eng = ScreenerEngine(DemoClient(syms, speed=0, start="11:00", benchmark=cfg.BENCHMARK), syms, cfg)
    eng.bootstrap()
    eng.refresh_candles()
    eng.refresh_ltp()
    info = eng.price_info(syms[0])
    assert info["in_scan"] and info["pdc"] and info["ltp"] and info["chg_pct"] is not None
    assert set(info) == {"ltp", "pdc", "chg_pct", "in_scan"}
    assert eng.price_info("NOTASTOCK")["in_scan"] is False
    off = TestClient(create_app(eng, cfg, None, st.capture_defaults(cfg)))
    assert off.get("/api/announcements").json()["available"] is False
    assert off.post("/api/announcements/refresh", json={}).status_code == 409
    m, _, _ = manager(cfg)
    eng.announce_status = m.brief
    cl = TestClient(create_app(eng, cfg, None, st.capture_defaults(cfg), announce=m))
    assert cl.get("/api/announcements").json()["cards"] == []
    assert cl.get("/api/announcements?day=tomorrow").status_code == 400
    assert cl.post("/api/announcements/refresh", content="x", headers={"content-type": "text/plain"}).status_code == 415
    r = cl.post("/api/announcements/refresh", json={}).json()
    assert r["ok"] and r["new"] == 11
    v = cl.get("/api/announcements?day=2026-12-04").json()
    assert v["day"] == "2026-12-04" and {c["symbol"] for c in v["cards"] if c["alert"]} == {"KSHINTL", "PANAMAPET"}
    assert v["schedule"]["windows"] == ["05:00-09:15", "15:30-23:00"] and v["rules"]["count"] > 40
    state = cl.get("/api/state").json()["announce"]
    assert state["unseen"] == 2 and state["bullish"] == 2 and state["bearish"] == 0
    assert cl.post("/api/announcements/seen", json={"ids": "x"}).status_code == 400
    assert cl.post("/api/announcements/seen", json={"day": "3 Dec"}).status_code == 400
    assert cl.post("/api/announcements/seen", json={}).status_code == 400
    assert cl.post("/api/announcements/seen", json={"day": "2026-12-04"}).json()["marked"] > 0
    assert cl.get("/api/state").json()["announce"]["unseen"] == 0
    assert 'src="/static/js/announce.js"' in cl.get("/").text
    js = cl.get("/static/js/announce.js").text
    assert "window.AnnounceWindow" in js and "/api/announcements/seen" in js
