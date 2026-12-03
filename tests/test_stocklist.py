"""Daily stock-list update: rebuilding watchlist.csv (screener/universe.py: update_watchlist), the 08:00
scheduler (screener/stocklist.py), and switching the running screener to the new list in place."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
from screener import universe as uv
from screener.cache import CachedClient
from screener.demo_client import DemoClient
from screener.dhan_client import DhanError
from screener.live_engine import LiveScreenerEngine
from screener.live_feed import DemoFeed, DhanLiveFeed
from screener.stocklist import RETRIES, RETRY_MINUTES, StockListUpdater
from screener.store import MarketStore


def ns(**over):
    c = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    for k, v in over.items():
        setattr(c, k, v)
    return c


# --------------------------------------------------------------------------- fake NSE + Dhan sources
def stocks(n=30):
    """[(symbol, company, series, isin)]: STK00..STKnn, EQ series."""
    return [(f"STK{i:02d}", f"Stock {i:02d} Limited", "EQ", f"INE{i:03d}A01011") for i in range(n)]


class Sources:
    """Writes NSE-format files and answers like Dhan's instrument list / Company Info."""

    def __init__(self, rows, sme=(), sectors=None):
        self.rows, self.sme = list(rows), list(sme)
        self.sectors = sectors if sectors is not None else {r[0]: "Capital Goods" for r in self.rows[:10]}
        self.ids = {r[0]: str(1000 + i) for i, r in enumerate(self.rows + self.sme)}
        self.calls, self.ages, self.fail_info = [], [], set()

    def download(self, dest, max_age_days=1, force=False):
        self.ages.append(max_age_days)
        dest.mkdir(parents=True, exist_ok=True)
        main = ["SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE"]
        main += [f"{s},{c},{se},01-JAN-2020,10,1,{i},10" for s, c, se, i in self.rows]
        sme = ["SYMBOL,NAME_OF_COMPANY,SERIES,DATE_OF_LISTING,PAID_UP_VALUE,ISIN_NUMBER,FACE_VALUE,"]
        sme += [f"{s},{c},{se},01-Jan-24,10,{i},10," for s, c, se, i in self.sme]
        sec = ["Company Name,Industry,Symbol,Series,ISIN Code"]
        sec += [f"{c},{self.sectors[s]},{s},{se},{i}" for s, c, se, i in self.rows if s in self.sectors]
        out = {}
        for name, lines in (("nse_main", main), ("nse_sme", sme), ("nse_sectors", sec)):
            p = dest / f"{name}.csv"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            out[name] = p
        return out

    def list_nse_equities(self, series=None):
        return dict(self.ids)

    def company_info(self, sid):
        self.calls.append(sid)
        if sid in self.fail_info:
            raise DhanError("no data for this security", status=400)
        return {"SECTOR": "Industrials", "INDUSTRY": "Machinery"}


def run(tmp_path, src, store, now, **kw):
    return uv.update_watchlist(tmp_path / "watchlist.csv", store, src, src_dir=tmp_path / "sources",
                               info_client=kw.pop("info_client", src), now=now, download=src.download, **kw)


# --------------------------------------------------------------------------- update_watchlist
def test_update_writes_only_real_changes_and_keeps_old_dates(tmp_path):
    store = MarketStore(":memory:")
    src = Sources(stocks(30))
    day1, day2 = datetime(2026, 12, 3, 8, 0), datetime(2026, 12, 4, 8, 0)
    first = run(tmp_path, src, store, day1)
    path = tmp_path / "watchlist.csv"
    assert first["ok"] and first["changed"] and first["count"] == 30 and first["backup"] is None
    assert {"nse_main": 0, "nse_sme": 0, "nse_sectors": 7} == src.ages[0]                # lists always fresh
    assert len(src.calls) == 30                                                           # every new stock's sector
    before = path.read_bytes()

    again = run(tmp_path, src, store, day2)
    assert again["ok"] and not again["changed"] and again["message"] == "no changes"
    assert path.read_bytes() == before and len(src.calls) == 30                          # untouched, no new lookups

    # Next day: one new listing, one delisted, one rename (same ISIN), one EQ -> BE move (new Dhan ID)
    src.rows.append(("NEWIPO", "New Ipo Limited", "EQ", "INE999A01011"))
    src.rows = [r for r in src.rows if r[0] != "STK05"]
    src.rows = [("STK07NEW", *r[1:]) if r[0] == "STK07" else r for r in src.rows]
    src.rows = [(r[0], r[1], "BE", r[3]) if r[0] == "STK09" else r for r in src.rows]
    src.ids = {r[0]: str(1000 + i) for i, r in enumerate(src.rows)}
    src.ids["STK09"] = "7777"
    res = run(tmp_path, src, store, day2)
    d = res["diff"]
    assert res["ok"] and res["changed"] and Path(res["backup"]).read_bytes() == before
    assert d["added"] == ["NEWIPO"] and d["removed"] == ["STK05"] and d["renamed"] == [("STK07", "STK07NEW")]
    assert [s for s, _, _ in d["series"]] == ["STK09"] and ("STK09", "1009", "7777") in d["ids"]
    assert "1 new (NEWIPO)" in res["message"] and "1 removed (STK05)" in res["message"]
    df = uv.read_watchlist_text(path)
    dates = dict(zip(df["symbol"], df["as_of"]))
    assert dates["STK00"] == "2026-12-03" and dates["NEWIPO"] == "2026-12-04" and dates["STK09"] == "2026-12-04"
    # STK09's sector answer was saved under its old ID: reused by symbol, no new request for it
    assert "7777" not in src.calls and df.set_index("symbol").at["STK09", "dhan_industry"] == "Machinery"


def test_update_refuses_a_list_that_lost_many_stocks(tmp_path):
    store = MarketStore(":memory:")
    src = Sources(stocks(30))
    run(tmp_path, src, store, datetime(2026, 12, 3, 8, 0))
    path = tmp_path / "watchlist.csv"
    before = path.read_bytes()
    src.rows = src.rows[:19]                                                              # 11 gone: limit is 10
    res = run(tmp_path, src, store, datetime(2026, 12, 4, 8, 0))
    assert not res["ok"] and res["refused"] and not res["changed"] and "kept the old list" in res["message"]
    assert path.read_bytes() == before and not (tmp_path / "sources" / "backups").exists()
    src.rows = stocks(30)[:21]                                                            # 9 gone: fine
    assert run(tmp_path, src, store, datetime(2026, 12, 4, 8, 0))["changed"]


def test_company_info_limit_missing_first_and_failures_remembered(tmp_path):
    store = MarketStore(":memory:")
    src = Sources(stocks(12))
    src.fail_info = {"1003"}
    res = run(tmp_path, src, store, datetime(2026, 12, 3, 8, 0), info_limit=5)
    assert res["info"]["requested"] == 5 and src.calls == ["1000", "1001", "1002", "1003", "1004"]
    run(tmp_path, src, store, datetime(2026, 12, 3, 9, 0), info_limit=100)
    assert "1003" not in src.calls[5:] and len(src.calls) == 12                           # a failure isn't re-asked daily
    src.calls.clear()
    run(tmp_path, src, store, datetime(2026, 12, 3, 9, 30), info_limit=0)
    assert src.calls == []                                                                # 0 = saved answers only


def test_empty_sector_answers_are_asked_again_after_a_week(tmp_path):
    store = MarketStore(":memory:")
    src = Sources(stocks(3))
    src.company_info = lambda sid: src.calls.append(sid) or ({} if sid == "1001" else {"SECTOR": "Industrials"})
    run(tmp_path, src, store, datetime(2026, 12, 3, 8, 0))
    assert src.calls == ["1000", "1001", "1002"]
    old = (datetime.now() - timedelta(days=8)).strftime("%Y-%m-%d %H:%M:%S")
    store.conn.execute("UPDATE company_info SET fetched_at = ?", (old,))                   # 8 days later
    src.calls.clear()
    run(tmp_path, src, store, datetime(2026, 12, 11, 8, 0))
    assert src.calls == ["1001"]                                                          # only the empty one


def test_update_survives_rejected_credentials(tmp_path):
    store = MarketStore(":memory:")
    src = Sources(stocks(12))
    bad = SimpleNamespace(company_info=lambda sid: (_ for _ in ()).throw(DhanError("token expired", status=401)))
    res = run(tmp_path, src, store, datetime(2026, 12, 3, 8, 0), info_client=bad)
    assert res["ok"] and res["changed"] and "token expired" in res["info"]["skipped"]     # built from saved answers


def test_download_sources_per_file_age(tmp_path, monkeypatch):
    got = []

    class R:
        content = b"SYMBOL,X\nA,1\n"
        def raise_for_status(self):
            pass
    monkeypatch.setattr(uv.requests, "get", lambda url, **kw: got.append(url) or R())
    uv.download_sources(tmp_path, max_age_days={"nse_main": 0, "nse_sme": 0, "nse_sectors": 7})
    assert len(got) == 3
    uv.download_sources(tmp_path, max_age_days={"nse_main": 0, "nse_sme": 0, "nse_sectors": 7})
    assert len(got) == 5 and "niftytotalmarket" not in got[-1] and "niftytotalmarket" not in got[-2]


# --------------------------------------------------------------------------- the scheduler
class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Alerts:
    session_day = "2026-12-04"

    def __init__(self):
        self.got = []

    def emit(self, a, now):
        self.got.append(a)
        return a


def updater(tmp_path, results, now, **kw):
    """A StockListUpdater with a fake update: `results` is a list of summaries (or exceptions) to return."""
    calls, applied = [], []

    def fake_update(reason):
        calls.append(reason)
        r = results.pop(0) if results else {"ok": True, "changed": False, "message": "no changes"}
        if isinstance(r, Exception):
            raise r
        return r
    cfg = ns(DATA_DIR=tmp_path, STOCKLIST_UPDATE_ENABLED=True, STOCKLIST_UPDATE_TIMES=("08:00",))
    wl = tmp_path / "watchlist.csv"
    if not wl.exists():
        wl.write_text("symbol\nA\n", encoding="utf-8")
    eng = SimpleNamespace(alerts=Alerts())
    up = StockListUpdater(cfg, update_fn=fake_update, apply=kw.pop("apply", lambda res: applied.append(res) or {"stocks": 1}),
                          engine=eng, now_fn=now, path=wl, ready_fn=kw.pop("ready_fn", lambda: True), **kw)
    up.state.setdefault("last_ok", "2026-12-03 08:00:05")
    return up, calls, applied, eng.alerts.got


def test_schedule_runs_at_8_once_a_day(tmp_path):
    now = Clock(datetime(2026, 12, 4, 7, 59, 30))
    changed = {"ok": True, "changed": True, "message": "1 new (NEWIPO)", "diff": {"added": ["NEWIPO"]}}
    up, calls, applied, alerts = updater(tmp_path, [changed], now)
    assert up.tick() is None and calls == []                                              # 07:59: yesterday's run counts
    now.t = datetime(2026, 12, 4, 8, 0, 10)
    last = up.tick()
    assert calls == ["scheduled 08:00"] and last["added"] == ["NEWIPO"] and len(applied) == 1
    assert alerts[-1]["kind"] == "stocklist" and alerts[-1]["severity"] == "LOW" and "NEWIPO" in alerts[-1]["text"]
    now.t = datetime(2026, 12, 4, 15, 0)
    up.tick()
    assert calls == ["scheduled 08:00"]                                                   # once a day
    assert up.status()["next"] == "05 Dec 08:00" and up.status()["last_ok"] == "2026-12-04 08:00:10"
    saved = json.loads((tmp_path / "stocklist_update.json").read_text())
    assert saved["last_ok"] == "2026-12-04 08:00:10"                                       # survives a restart


def test_missed_time_runs_when_the_app_starts(tmp_path):
    now = Clock(datetime(2026, 12, 4, 10, 30))                                            # app started late
    up, calls, *_ = updater(tmp_path, [], now)
    up.tick()
    assert calls == ["catch-up (missed 04 Dec 08:00)"]
    up2, calls2, *_ = updater(tmp_path, [], Clock(datetime(2026, 12, 5, 7, 0)))             # before today's 08:00
    up2.tick()
    assert calls2 == []


def test_first_start_runs_once(tmp_path):
    up, calls, *_ = updater(tmp_path, [], Clock(datetime(2026, 12, 4, 22, 30)))
    up.state.pop("last_ok")                                                               # never updated before
    up.tick()
    up.tick()
    assert calls == ["first run"]


def test_failures_retry_every_10_minutes_up_to_3_times(tmp_path):
    now = Clock(datetime(2026, 12, 4, 8, 0, 5))
    up, calls, applied, alerts = updater(tmp_path, [RuntimeError("NSE timed out")] * 5, now)
    up.tick()
    assert up.state["last"]["ok"] is False and "NSE timed out" in up.state["last"]["message"]
    assert alerts[-1]["severity"] == "MEDIUM" and "Still using the list" in alerts[-1]["text"]
    now.t += timedelta(minutes=RETRY_MINUTES - 1)
    up.tick()
    assert len(calls) == 1                                                                # waits 10 min
    for _ in range(4):
        now.t += timedelta(minutes=RETRY_MINUTES)
        up.tick()
    assert len(calls) == RETRIES and calls[1] == "retry 2 of 3 (08:00)" and applied == []
    now.t = datetime(2026, 12, 5, 8, 0, 5)                                                # next day: a new slot
    up.tick()
    assert len(calls) == RETRIES + 1


def test_nothing_changed_means_no_reload_and_no_alert(tmp_path):
    up, calls, applied, alerts = updater(tmp_path, [], Clock(datetime(2026, 12, 4, 8, 0, 5)))
    up.tick()
    assert calls and applied == [] and alerts == []


def test_waits_for_the_screener_and_survives_a_failed_reload(tmp_path):
    ready = {"v": False}

    def boom(res):
        raise RuntimeError("feed is down")
    changed = {"ok": True, "changed": True, "message": "1 new (X)"}
    up, calls, applied, alerts = updater(tmp_path, [changed], Clock(datetime(2026, 12, 4, 8, 0, 5)),
                                         ready_fn=lambda: ready["v"], apply=boom)
    up.tick()
    assert calls == []                                                                    # screener not started yet
    ready["v"] = True
    last = up.tick()
    assert last["ok"] and "restart the app" in last["applied"]["error"] and "Not applied" in alerts[-1]["text"]


def test_watchlist_rewritten_by_hand_is_reloaded(tmp_path):
    up, calls, applied, alerts = updater(tmp_path, [], Clock(datetime(2026, 12, 4, 12, 0)))
    up.state["last_ok"] = "2026-12-04 08:00:05"
    wl = tmp_path / "watchlist.csv"
    assert up.tick() is None
    import os
    st = wl.stat()
    os.utime(wl, (st.st_atime, st.st_mtime + 5))                                         # python universe.py build
    got = up.tick()
    assert got["reason"] == "file changed" and len(applied) == 1 and calls == []
    assert "changed on disk" in alerts[-1]["text"]
    assert up.tick() is None and len(applied) == 1                                        # once


def test_disabled_or_no_times(tmp_path):
    up, calls, *_ = updater(tmp_path, [], Clock(datetime(2026, 12, 4, 8, 0, 5)))
    up.cfg.STOCKLIST_UPDATE_ENABLED = False
    up.tick()
    up.cfg.STOCKLIST_UPDATE_ENABLED, up.cfg.STOCKLIST_UPDATE_TIMES = True, ("bad",)
    up.tick()
    assert calls == [] and up.status()["next"] is None


# --------------------------------------------------------------------------- the running screener
def live(cfg, symbols, universe="watchlist"):
    demo = DemoClient(symbols, speed=0, start="11:00", benchmark=cfg.BENCHMARK)
    store = MarketStore(":memory:")
    client = CachedClient(demo, store)
    feed = DemoFeed(demo)
    eng = LiveScreenerEngine(client, feed, symbols[:4], cfg, store=store, universe=universe)
    eng.bootstrap()
    return eng, demo, feed


def test_engine_reload_adds_removes_and_follows_new_ids():
    cfg = ns()
    syms = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ITC", "SBIN"]
    eng, demo, feed = live(cfg, syms)
    eng.live_step()
    assert {r["symbol"] for r in eng.rows} == set(syms[:4])
    eng.daily_pending = ["RELIANCE", "TCS"]
    out = eng.reload_universe(["TCS", "INFY", "HDFCBANK", "ITC", "NOTLISTED"], {"ITC": {"sector": "FMCG"}})
    assert out == {"stocks": 4, "added": 1, "removed": 1, "new_ids": 0, "without_id": 1}
    assert set(eng.ids) == {"TCS", "INFY", "HDFCBANK", "ITC"} and eng.by_id[demo.ids["ITC"]] == "ITC"
    assert eng.daily_pending == ["TCS", "ITC"] and "RELIANCE" not in eng.live and eng.meta["ITC"]["sector"] == "FMCG"
    subscribed = {sid for seg, sid, _ in feed.instruments if seg == "NSE_EQ"}
    assert subscribed == {demo.ids[s] for s in ("TCS", "INFY", "HDFCBANK", "ITC")}
    eng.live_step()
    assert {r["symbol"] for r in eng.rows} == {"TCS", "INFY", "HDFCBANK", "ITC"}           # RELIANCE gone, ITC in
    assert eng._load_daily("RELIANCE", None, None, demo.now()) == "gone"                   # a job queued before

    # A series change gives TCS a new security ID: its old state goes, it reloads like a new stock
    eng.daily["TCS"] = "old stats"
    real = demo.resolve_security_ids
    demo.resolve_security_ids = lambda symbols, **kw: {**real(symbols), "TCS": demo.ids["SBIN"]}
    out = eng.reload_universe(["TCS", "INFY", "HDFCBANK", "ITC"])
    assert out["new_ids"] == 1 and "TCS" not in eng.daily and eng.ids["TCS"] == demo.ids["SBIN"]
    with pytest.raises(RuntimeError):
        eng.reload_universe(["NOPE1", "NOPE2"])                                           # keeps the current list
    assert set(eng.ids) == {"TCS", "INFY", "HDFCBANK", "ITC"}


def test_live_feed_resubscribes_on_a_new_list():
    feed = DhanLiveFeed("1100000000", "tok", lambda: datetime(2026, 12, 4, 8, 0), "wss://x?t={token}&c={client_id}")
    feed._state = {("NSE_EQ", "1"): {"ltp": 1}, ("NSE_EQ", "2"): {"ltp": 2}}
    feed.set_instruments([("NSE_EQ", "2", "quote"), ("NSE_EQ", "3", "quote")])             # not started: no reconnect
    assert feed.instruments[-1] == ("NSE_EQ", "3", "quote") and set(feed._state) == {("NSE_EQ", "2")}
    closed = []
    feed._thread, feed._ws = object(), SimpleNamespace(close=lambda: closed.append(1))
    feed.set_instruments([("NSE_EQ", "4", "quote")])
    assert closed == [1] and "stock list updated" in feed.last_error                       # reconnect = new subscription
    with pytest.raises(ValueError):
        feed.set_instruments([("NSE_EQ", str(i), "quote") for i in range(feed.max_instruments + 1)])


# --------------------------------------------------------------------------- API + settings
def test_api_status_update_now_and_settings(tmp_path):
    from app import create_app
    from screener import settings as st
    from screener.engine import ScreenerEngine
    cfg = ns(DATA_DIR=tmp_path)
    demo = DemoClient(["RELIANCE", "TCS"], speed=0, start="11:00", benchmark=cfg.BENCHMARK)
    eng = ScreenerEngine(demo, ["RELIANCE", "TCS"], cfg)
    eng.bootstrap()
    up, calls, *_ = updater(tmp_path, [], Clock(datetime(2026, 12, 4, 12, 0)))
    app = create_app(eng, cfg, tmp_path / "settings.json", st.capture_defaults(cfg), stocklist=up)
    cl = TestClient(app)
    s = cl.get("/api/stocklist").json()
    assert s["available"] and s["times"] == ["08:00"] and s["file"]["rows"] == 1 and s["busy"] is False
    assert cl.post("/api/stocklist/update", content="x", headers={"content-type": "text/plain"}).status_code == 415
    up.busy = True
    assert cl.post("/api/stocklist/update", json={}).status_code == 409                    # one at a time
    up.busy = False
    r = cl.post("/api/stocklist/update", json={})
    assert r.status_code == 200 and r.json()["started"]
    for _ in range(100):
        if calls and not up.busy:
            break
        import time
        time.sleep(0.02)
    assert calls == ["manual"]
    ok = cl.post("/api/settings", json={"changes": {"STOCKLIST_UPDATE_TIMES": ["07:45", "06:30"],
                                                   "STOCKLIST_INFO_PER_RUN": 50}})
    assert ok.status_code == 200 and list(cfg.STOCKLIST_UPDATE_TIMES) == ["06:30", "07:45"] and cfg.STOCKLIST_INFO_PER_RUN == 50
    assert cl.post("/api/settings", json={"changes": {"STOCKLIST_MAX_REMOVED_PCT": 90}}).status_code == 422
    off = TestClient(create_app(eng, cfg, tmp_path / "s2.json", st.capture_defaults(cfg)))
    assert off.get("/api/stocklist").json()["available"] is False
    assert off.post("/api/stocklist/update", json={}).status_code == 409
