"""Quarterly results: NSE's real XBRL filings (tests/fixtures/xbrl), growth, revisions, the feed and the import."""
import gzip
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from screener.financial_results import metrics as m
from screener.financial_results.service import ResultsManager, published_in
from screener.financial_results.xbrl import FilingError, derive_first_quarter, parse, quarter_before, quarter_name
from screener.store import MarketStore

DIR = Path(__file__).parent / "fixtures" / "xbrl"
URL = "https://nsearchives.nseindia.com/corporate/xbrl/"
IND, NON, NBFC, CON, STA = ("INTEGRATED_FILING_INDAS_1769550_28122026065513_WEB.xml", "INTEGRATED_FILING_NONINDAS_1769431_28122026054020_WEB.xml", "INTEGRATED_FILING_NBFC_INDAS_1768208_24122026034220_WEB.xml",
                            "INTEGRATED_FILING_INDAS_1769526_28122026063330_WEB.xml", "INTEGRATED_FILING_INDAS_1769527_28122026063336_WEB.xml")


def raw(name):
    return gzip.decompress((DIR / (name + ".gz")).read_bytes())


def test_reads_a_real_filing_in_rupees():
    f = parse(raw(IND))
    q = f["quarter"]
    assert (f["symbol"], f["nature"], f["audited"], f["end"], f["months"], f["rounding"]) == ("BHANDARI", "standalone", False, date(2026, 9, 30), 3, "Lakhs")
    assert (q["revenue"], q["pat"], q["eps"], q["finance_costs"], q["pbt"]) == (784582000, 15315000, 0.05, 23425000, 20836000)
    assert q["ebitda"] == 20836000 + 23425000 + 17753000 - 0 and m.margin(q) == pytest.approx(7.9, abs=.01)
    assert f["ytd"]["revenue"] == 1293053000 and quarter_name(f["end"], 3) == "Q2 FY27"


def test_the_other_formats():
    sme, nbfc, con = parse(raw(NON)), parse(raw(NBFC)), parse(raw(CON))
    assert (sme["symbol"], sme["months"], sme["quarter"]["pat"], quarter_name(sme["end"], 6)) == ("BMISL", 6, 11242000, "H1 FY27") and derive_first_quarter(sme) is None
    assert (nbfc["quarter"]["revenue"], nbfc["quarter"]["exceptional"], nbfc["format"]) == (143367000, 238000, "NBFC")
    assert con["nature"] == "consolidated" and con["quarter"]["pat"] == -280750000 and parse(raw(STA))["nature"] == "standalone"


def bank(**over):
    f = {"Symbol": "ABANK", "NatureOfReportStandaloneConsolidated": "Standalone", "WhetherResultsAreAuditedOrUnaudited": "Audited", "DateOfStartOfReportingPeriod": "2026-01-01", "DateOfEndOfReportingPeriod": "2026-03-31",
         "InterestEarned": "900", "OtherIncome": "100", "Income": "1000", "InterestExpended": "500", "ProfitLossForThePeriod": "120", **over}
    return ("<x xmlns:a='u'>" + "".join(f"<a:{k} contextRef='OneD'>{v}</a:{k}>" for k, v in f.items()) + "</x>").encode()


def test_a_bank_and_bad_files():
    b = parse(bank())
    assert b["bank"] and b["quarter"]["revenue"] == 900 and b["quarter"]["ebitda"] is None and b["audited"] is True and quarter_name(b["end"], 3) == "Q4 FY26"
    for bad in (b"<x", b"<!DOCTYPE a [<!ENTITY b 'c'>]><x/>", bank(DateOfEndOfReportingPeriod="soon"), bank(Symbol="NOTLISTED"), b"<x/>"):
        with pytest.raises(FilingError):
            parse(bad)
    assert parse(bank(InterestEarned="abc", ProfitLossForThePeriod="nan", RevenueFromOperations="5"))["quarter"]["pat"] is None       # never a made-up number


def test_first_quarter_from_the_half_year():
    d = derive_first_quarter(parse(raw(IND)))
    assert d["revenue"] == 1293053000 - 784582000 and d["pat"] == 28281000 - 15315000 and d["end"] == date(2026, 6, 30) and d["eps"] is None


def test_growth_only_where_it_means_something():
    assert m.growth(120, 100) == {"pct": 20.0, "note": ""} and m.growth(80, 100)["pct"] == -20
    for cur, prev, note in ((5, None, "no figure to compare with"), (5, 0, "the earlier figure is zero"), (5, -5, "loss to profit"), (-5, 5, "profit to loss"), (-2, -5, "loss narrowed"), (-9, -5, "loss widened")):
        assert m.growth(cur, prev) == {"pct": None, "note": note}
    assert quarter_before(date(2026, 3, 31), 3) == date(2025, 12, 31) and quarter_before(date(2026, 9, 30), 12) == date(2025, 9, 30) and quarter_before(date(2026, 5, 31), 3) == date(2026, 2, 28)


def q(end, revenue, pat, ebitda=None, months=3, exceptional=0):
    return {"end": end, "months": months, "revenue": revenue, "pat": pat, "ebitda": ebitda, "exceptional": exceptional, "pbt": pat}


def test_more_revenue_or_profit_alone_is_not_bullish():
    now, ago = date(2026, 9, 30), date(2025, 9, 30)
    v = lambda a, b: m.verdict(a, m.compare({now: a, ago: b}, now))["direction"]                              # noqa: E731
    assert v(q(now, 150, 15, 30), q(ago, 100, 10, 20)) == "bullish"
    assert v(q(now, 150, 10, 20), q(ago, 100, 10, 20)) == "neutral"                                         # revenue only, thinner margin
    assert v(q(now, 150, 30, 30, exceptional=20), q(ago, 100, 10, 20)) == "neutral"                         # a one-off gain
    assert v(q(now, 80, 5, 8), q(ago, 100, 10, 20)) == "bearish" and v(q(now, 150, 5, 30), q(ago, 100, -5, 20)) == "bullish"
    assert m.compare({now: q(now, 1, 1), ago: q(ago, 1, 1, months=6)}, now)["year_ago"] is None             # a quarter isn't compared with a half-year


class Web:
    """NSE's archive, from the fixtures."""

    def __init__(self):
        self.calls, self.down = [], False

    def get(self, url, **kw):
        self.calls.append(url)
        assert "@" not in kw["headers"]["User-Agent"]
        name = url.rsplit("/", 1)[-1]
        if self.down:
            return SimpleNamespace(status_code=503, content=b"")
        if name.endswith("Financials.xml"):
            return SimpleNamespace(status_code=200, content=(DIR / "feed.xml").read_bytes())
        return SimpleNamespace(status_code=200, content=raw(name)) if (DIR / (name + ".gz")).exists() else SimpleNamespace(status_code=404, content=b"")


@pytest.fixture
def world(tmp_path):
    web, clock = Web(), [datetime(2026, 12, 28, 20, 0)]
    cfg = SimpleNamespace(RESULTS_ENABLED=True, RESULTS_FEED_URL=config.RESULTS_FEED_URL, RESULTS_STRONG_GROWTH=20)
    listing = SimpleNamespace(rows={s: {"company": s, "sector": "X"} for s in ("BHANDARI", "BMISL", "INVENTURE", "VIVIMEDLAB")})
    make = lambda: ResultsManager(cfg, MarketStore(tmp_path / "r.sqlite"), listing, web, lambda: clock[0], sleep=lambda s: None)                  # noqa: E731
    return make, web, clock


def test_feed_to_table_once_each_and_after_a_restart(world):
    make, web, _ = world
    r = make()
    assert r.check() == {"ok": True, "at": datetime(2026, 12, 28, 20, 0), "new": 20}
    r.read_waiting()
    t = {x["symbol"]: x for x in r.table()}
    assert set(t) == {"BHANDARI", "BMISL", "INVENTURE", "VIVIMEDLAB"} and t["BHANDARI"]["published"] == "2026-12-28 18:55" and t["BHANDARI"]["revision"] and t["VIVIMEDLAB"]["nature"] == "consolidated"
    assert t["BHANDARI"]["revenue_qoq"]["pct"] == pytest.approx(54.3) and t["BHANDARI"]["revenue_yoy"]["pct"] is None
    assert r.rows_of("standalone") and r.detail("VIVIMEDLAB", "standalone")["nature"] == "standalone"
    n = len(web.calls)
    assert r.check()["new"] == 0 and r.read_waiting() == 0 and len(web.calls) == n + 1
    assert make().by_symbol["BHANDARI"][0]["board_date"] == date(2026, 11, 14)
    assert {x["symbol"] for x in make().table()} == set(t) and r.status()["failed"] == 15                   # (the filings that aren't in the fixtures)


def test_network_trouble_is_retried_then_reported(world):
    make, web, _ = world
    r = make()
    r.check()
    web.down = True
    assert r.check()["ok"] is False and "503" in r.status()["error"]
    r.read_waiting(limit=3)
    assert r.status()["failed"] == 0 and r.status()["waiting"] == 20
    web.down = False
    r.read_waiting()
    assert len(r.table()) == 4


def filing(r, end, revenue, pat, published, nature="consolidated", link=None, revision=False, symbol="AAA"):
    f = {"symbol": symbol, "company": "A", "nature": nature, "audited": False, "end": end, "months": 3, "rounding": "Lakhs", "format": None, "bank": False, "ytd": None, "link": link or f"{URL}{end}{nature}{revision}.xml",
         "published": published, "time_known": True, "fetched": published, "revision": revision, "note": "", "quarter": {**q(end, revenue, pat), "start": end - timedelta(days=90)}}
    r.repo.save(f)
    r._add(f)


def test_latest_period_not_latest_publication_and_revisions_are_kept(world):
    r = world[0]()
    q2, q1, ago = date(2026, 9, 30), date(2026, 6, 30), date(2025, 9, 30)
    filing(r, ago, 100, 10, datetime(2025, 11, 1))
    filing(r, q2, 150, 20, datetime(2026, 11, 1))
    filing(r, q1, 90, 9, datetime(2026, 12, 1))                                                             # an old quarter filed late
    filing(r, q2, 500, 50, datetime(2026, 11, 2), nature="standalone")
    x = r.latest("AAA")
    assert x["result"]["end"] == q2 and x["nature"] == "consolidated" and x["compare"]["revenue_yoy"]["pct"] == 50 and r.latest("AAA", "standalone")["result"]["revenue"] == 500
    filing(r, q2, 140, 18, datetime(2026, 12, 20), revision=True)
    assert r.latest("AAA")["result"]["revenue"] == 140 and r.latest("AAA")["result"]["versions"] == 2 and len(r.detail("AAA")["documents"]) == 5
    assert r.latest("AAA", as_of=datetime(2026, 12, 10))["result"]["revenue"] == 150                        # what was known then
    assert r.latest("AAA", as_of=datetime(2026, 10, 1))["result"]["end"] == ago
    assert len(world[0]().by_symbol["AAA"]) == 5


def test_import_of_an_exported_list(world):
    make, _, _ = world
    r = make()
    text = f'"COMPANY","PERIOD","** XBRL","BROADCAST"\n"Bhandari","30-Sep-2026","{URL}{IND}","14-Nov-2026 17:31:05"\n"Evil","x","https://example.com/corporate/xbrl/A.xml",""\n"Vivimed","","{URL}{STA}",""'
    assert r.import_text(text) == {"found": 2, "new": 2} and r.import_text(text)["new"] == 0
    r.read_waiting()
    t = {x["symbol"]: x for x in r.table()}
    assert t["BHANDARI"]["published"] == "2026-11-14 17:31" and t["VIVIMEDLAB"]["time_known"] is False and t["VIVIMEDLAB"]["published"].endswith("23:59")   # only the day is known: the safe end of it
    with pytest.raises(ValueError):
        r.import_text("nothing here")
    assert published_in("a 01-Nov-2026 10:00:00, 02-Nov-2026 09:00") == datetime(2026, 11, 2, 9)


def test_a_full_feed_of_new_filings_is_flagged(world):
    r = world[0]()
    r.check()
    assert r.gap is False
    with r.repo.store.conn as c:
        c.execute("DELETE FROM financial_queue")
    r.check()
    assert r.status()["gap"] is True
