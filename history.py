#!/usr/bin/env python3
"""Manage the local SQLite history of Dhan candles (data/market.sqlite).

    python history.py backfill                  # 1 year of 5-min + 5 years of daily candles for the watchlist
    python history.py backfill --days 730 --interval 5 15
    python history.py backfill --universe nse --daily-only   # all ~3,200 NSE stocks, before 09:00 (~14 min first time)
    python history.py backfill --workers 2 --full-speed       # the app is not running: use its share of the limits
    python history.py status                    # what is stored, per symbol
    python history.py export RELIANCE --interval 5 --from 2026-01-01 --out reliance_5m.csv
    python history.py alerts --days 5           # alerts the dashboard saved (all types)
    python history.py alerts --severity HIGH CRITICAL --unacked
    python history.py watch-report              # do the Breakout watch signals beat chance? (an HTML report)
    python history.py watch-report --from 2026-12-01 --to 2026-12-19 --no-open
    python history.py model-test                # breakout model step 1: does it predict more than the obvious? (HTML)

Backfills are incremental and resumable: re-running only downloads what is missing. While the app runs it
does this by itself every night (BACKFILL_START, 21:00). Requests are counted in the shared Dhan request
budget (data/dhan_usage.sqlite) with the app, as background work, so a backfill never pushes the account
over Dhan's limits or takes the room the live screener needs.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

import config
from screener.cache import CachedClient
from screener.engine import load_overrides, load_watchlist
from screener.store import DAILY, MarketStore


_SAVED_SETTINGS = 0


def _load_settings() -> None:
    """The settings saved on the app's /settings page (data/settings.json) over config.py, so a backfill
    uses the same request rate and Dhan request budget as the app (and its saved worker count)."""
    global _SAVED_SETTINGS
    from screener import settings as settings_mod
    res = settings_mod.load(config, config.DATA_DIR / "settings.json", settings_mod.capture_defaults(config))
    _SAVED_SETTINGS = len(res["applied"]) + len(res["restart"])


def _dhan(background: bool = True):
    """A Dhan client counting its requests in the shared request budget (data/dhan_usage.sqlite), with the
    app and any other tool. background=True: a smaller share of Dhan's limits, so the screener keeps room."""
    from screener import dhan_budget
    from screener.dhan_client import DhanClient
    try:
        return DhanClient(config.DHAN_CLIENT_ID, config.DHAN_ACCESS_TOKEN,
                          data_per_second=config.DATA_API_MAX_PER_SECOND, cache_dir=config.DATA_DIR,
                          budget=dhan_budget.shared(config), background=background)
    except ValueError as exc:
        sys.exit(str(exc))


def _db_size(path: str) -> str:
    total = sum(Path(p).stat().st_size for p in (path, path + "-wal") if Path(p).exists())
    return f"{total / 1e6:,.1f} MB"


# ----------------------------------------------------------------- backfill
def cmd_backfill(args) -> None:
    from screener.backfill import MAX_INTRADAY_DAYS, estimate_requests, index_series, run_backfill, stock_series

    if _SAVED_SETTINGS:
        print(f"Using {_SAVED_SETTINGS} saved setting(s) from data/settings.json")
    full_speed = bool(getattr(args, "full_speed", False))
    days = min(args.days, MAX_INTRADAY_DAYS)
    store = MarketStore(args.db)
    client = CachedClient(_dhan(background=not full_speed), store)
    if args.universe == "nse" and not args.symbols:
        ids = client.list_nse_equities(series=config.NSE_STOCK_SERIES)
        symbols = list(ids)
    else:
        symbols = [s.upper() for s in args.symbols] if args.symbols else load_watchlist(args.watchlist)
        ids = client.resolve_security_ids(symbols, series=config.NSE_STOCK_SERIES)
    ids.update({s: v for s, v in load_overrides(config.SECURITY_ID_OVERRIDES).items() if s in symbols})
    missing = [s for s in symbols if s not in ids]
    if missing:
        print(f"Skipping (not in Dhan instrument list): {', '.join(missing)}")

    series = stock_series(ids) + index_series(config, store, benchmark=not args.no_benchmark,
                                              sector_indices=not args.no_sector_indices)
    now = client.now()
    daily_days = args.daily_days or (config.DAILY_HISTORY_DAYS if args.universe == "nse" else 5 * 365)
    intervals = [] if args.daily_only else args.interval
    calls = estimate_requests(len(series), days, intervals)
    # Each request waits about a second for Dhan's answer, so the speed is min(workers, the rate limit) a
    # second; the shared request budget may slow it further (Dhan's hourly limit, the app's share).
    per_s = min(max(1, args.workers), config.DATA_API_MAX_PER_SECOND)
    print(f"Backfilling {len(series)} series into {args.db}: daily since {(now - timedelta(days=daily_days)).date()}"
          + (f", {'/'.join(map(str, intervals))}-min since {(now - timedelta(days=days)).date()}" if intervals else "")
          + f". Up to ~{calls:,} requests (~{calls / per_s / 60:,.0f} min at ~{per_s:g} a second) on a first run;"
          " re-runs only fetch what is missing.")
    budget = getattr(client.inner, "budget", None)
    if budget is not None:
        caps = budget.caps(background=not full_speed)
        print(f"Dhan request budget (data/{budget.status().get('file')}, shared with the app): at most "
              f"{caps['second']}/s, {caps['minute']:,}/min, {caps['hour']:,}/hour"
              + ("" if full_speed else f", {budget.background_day_max:,} a day as background work")
              + "; requests wait for room instead of being refused.")

    def progress(e):
        if "note" in e:
            print(f"  ... {e['note']}", flush=True)
        elif e.get("refused"):
            print(f"[{e['done']:>4}/{e['total']}] {e['name']:<12} refused for Dhan's rate limit: queued again", flush=True)
        elif e.get("error"):
            print(f"[{e['done']:>4}/{e['total']}] {e['name']:<12} FAILED: {e['error']}", flush=True)
        else:
            print(f"[{e['done']:>4}/{e['total']}] {e['name']:<12} {'  '.join(e['parts'])}", flush=True)

    try:
        res = run_backfill(client, series, days=days, daily_days=daily_days, intervals=intervals,
                           workers=max(1, args.workers), now=now, progress=progress)
    except KeyboardInterrupt:
        sys.exit("\nStopped (progress so far is saved; re-run to continue).")
    if res["auth"]:
        sys.exit("Credentials rejected - generate a new token and re-run (progress so far is saved).")
    print(f"\nDone in {res['seconds']:,.0f}s: {res['bars']:,} bars written, {res['calls']} API calls, "
          f"database {_db_size(args.db)}.")
    if res["failed"]:
        print(f"Failed: {', '.join(res['failed'])} - re-run to retry just those ranges.")


# ------------------------------------------------------------------- status
def cmd_status(args) -> None:
    """From the coverage table, so it's instant on a multi-GB database. Exact candle counts per series with
    --symbol (an index lookup each); --all-rows counts every candle (scans the whole table: minutes when big)."""
    store = MarketStore(args.db)
    if args.all_rows:
        rows = store.summary()
    else:
        rows = store.coverage_summary(args.symbol, rows=bool(args.symbol))
    if not rows:
        print(f"Nothing stored for {args.symbol}." if args.symbol else
              f"{args.db} has no candles yet. Run: python history.py backfill")
        return
    df = pd.DataFrame(rows)
    if args.all_rows and args.symbol:
        df = df[df["symbol"].str.upper() == args.symbol.upper()]
    df = df[[c for c in ("symbol", "interval", "rows", "first", "last") if c in df.columns]]
    df["interval"] = df["interval"].map(lambda v: "daily" if v == DAILY else f"{v}-min")
    pd.set_option("display.width", 160)
    print(df.to_string(index=False))
    counts = f"{df['rows'].sum():,} candles, " if "rows" in df.columns else ""
    print(f"\n{len(df)} series, {counts}{len(store.recent_alerts(date(2000, 1, 1)))} saved alerts, "
          f"database {_db_size(args.db)}" + ("" if counts else "  (exact counts: --symbol X, or --all-rows)"))


# ------------------------------------------------------------------- export
def cmd_export(args) -> None:
    store = MarketStore(args.db)
    sym = args.symbol.upper()
    seg, sid = "NSE_EQ", store.instruments("NSE_EQ").get(sym)
    if sid is None:
        idx = {k.upper(): v for k, v in store.instruments(config.BENCHMARK["segment"]).items()}
        seg, sid = config.BENCHMARK["segment"], idx.get(sym)
    if sid is None:
        sys.exit(f"{sym} is not in the database. Run a backfill first (python history.py status lists symbols).")
    interval = DAILY if str(args.interval).upper() in ("D", "DAILY") else str(args.interval)
    start = pd.Timestamp(args.date_from or "1990-01-01")
    end = pd.Timestamp(args.date_to or "2100-01-01") + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    df = store.load_candles(seg, sid, interval, start, end)
    df["volume"] = df["volume"].round().astype("Int64")
    out = args.out or f"{sym}_{'daily' if interval == DAILY else interval + 'min'}.csv"
    df.to_csv(out, index_label="ts_ist")
    span = f"{df.index[0]} -> {df.index[-1]}" if len(df) else "no rows in that range"
    print(f"Wrote {len(df):,} rows to {out} ({span})")


# ------------------------------------------------------------------- alerts
def cmd_alerts(args) -> None:
    store = MarketStore(args.db)
    from screener.clock import today_ist
    rows = store.query_alerts(since=str(today_ist() - timedelta(days=args.days)), severity=args.severity,
                              category=args.category, symbol=args.symbol, unacked=args.unacked, limit=args.limit)
    if not rows:
        print("No saved alerts match. Alerts are saved while the dashboard runs with a database.")
        return
    for a in reversed(rows):                                   # oldest first, like a log
        sev = a.get("severity") or "MEDIUM"
        ack = "ack" if a.get("acknowledged") else "   "
        who = a.get("symbol") or a.get("sector") or "-"
        print(f"{a['session_day']} {a['time']}  {sev:<8} {ack} {a.get('kind', 'breakout'):<19} {who:<12} {a.get('text') or ''}")


# ------------------------------------------------------------------- breakout watch report
def cmd_watch_report(args) -> None:
    """Breakout watch signals against similar stocks without a signal, from the stored candles (no Dhan requests)."""
    from screener import watch_report
    store = MarketStore(args.db)
    start = date.fromisoformat(args.date_from) if args.date_from else None
    end = date.fromisoformat(args.date_to) if args.date_to else None
    series = _watchlist_series(args.watchlist)
    print("Reading the saved signals and 5-min candles (this takes a minute or two on a large database)...")
    report = watch_report.build(store, config, start, end, series_by_symbol=series,
                                progress=lambda i, n: print(f"  {i:,} of {n:,} stocks", flush=True))
    a, b = report["period"]
    out = Path(args.out) if args.out else config.DATA_DIR / "reports" / f"breakout-watch-{a}_{b}.html"
    watch_report.write(report, out)
    print(watch_report.text_summary(report))
    print(f"Report: {out}")
    if not args.no_open:
        import webbrowser
        webbrowser.open(out.resolve().as_uri())


# ------------------------------------------------------------------- breakout model (step 1)
def _watchlist_series(path) -> dict:
    if not Path(path).exists():
        return {}
    wl = pd.read_csv(path, dtype=str, usecols=lambda c: c in ("symbol", "series"))
    if "series" not in wl.columns:
        return {}
    return {str(r.symbol).strip().upper(): r.series for r in wl.itertuples() if isinstance(r.series, str)}


def cmd_model_test(args) -> None:
    """Train breakout models on the stored candles and test them walk-forward on unseen days (no Dhan requests)."""
    try:
        import sklearn  # noqa: F401
    except ImportError:
        raise SystemExit("The model test needs scikit-learn: .venv/bin/python -m pip install -r requirements.txt "
                         "(Windows: scripts\\run.bat -m pip install -r requirements.txt)")
    from screener import breakout_model as bm
    store = MarketStore(args.db)
    start = date.fromisoformat(args.date_from) if args.date_from else None
    end = date.fromisoformat(args.date_to) if args.date_to else None
    print("Building the dataset from the stored 5-min candles, then training one model per block of days "
          "(a few minutes on a year of history)...")
    report = bm.run(store, config, start, end, series_by_symbol=_watchlist_series(args.watchlist),
                    fold_days=args.fold_days, min_train_days=args.min_train_days, max_train_rows=args.max_train_rows,
                    progress=lambda msg: print(f"  {msg}", flush=True))
    a, b = report["data"]["period"]
    out = Path(args.out) if args.out else config.DATA_DIR / "models" / f"breakout-model-test-{a}_{b}.html"
    bm.write(report, out)
    print(bm.text_summary(report))
    print(f"Report: {out}")
    if not args.no_open:
        import webbrowser
        webbrowser.open(out.resolve().as_uri())


def main() -> None:
    _load_settings()                    # before the parser: its defaults (e.g. --workers) come from the config
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(config.DB_PATH), help="SQLite file (default: data/market.sqlite)")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backfill", help="download missing candles from Dhan")
    b.add_argument("--days", type=int, default=365, help="intraday history to keep, in days (max ~1825)")
    b.add_argument("--interval", type=int, nargs="+", default=[config.CANDLE_INTERVAL_MIN],
                   choices=[1, 5, 15, 25, 60], help="intraday candle size(s) in minutes")
    b.add_argument("--daily-days", type=int, default=None,
                   help="daily history in days (default: 5 years; the screener's 990 days for --universe nse)")
    b.add_argument("--symbols", nargs="+", help="instead of the watchlist")
    b.add_argument("--universe", choices=["watchlist", "nse"], default="watchlist",
                   help="nse = every NSE equity share (~3,200)")
    b.add_argument("--daily-only", action="store_true", help="only daily candles (what all-NSE mode needs pre-market)")
    b.add_argument("--watchlist", default=str(config.WATCHLIST_FILE))
    b.add_argument("--no-benchmark", action="store_true", help="skip the NIFTY 50 index")
    b.add_argument("--no-sector-indices", action="store_true", help="skip the NSE sector indices (needed for sector RS)")
    b.add_argument("--workers", type=int, default=config.BACKFILL_WORKERS,
                   help="series downloaded at once (default %(default)s; Dhan's per-second limit still applies)")
    b.add_argument("--full-speed", action="store_true",
                   help="use the screener's full share of Dhan's limits instead of the background share "
                        "(only when the app is not running)")
    b.set_defaults(func=cmd_backfill)

    s = sub.add_parser("status", help="show what is stored")
    s.add_argument("--symbol", help="one symbol, with exact candle counts")
    s.add_argument("--all-rows", action="store_true",
                   help="exact counts for every series (scans every candle: minutes on a large database)")
    s.set_defaults(func=cmd_status)

    e = sub.add_parser("export", help="write one symbol's candles to CSV")
    e.add_argument("symbol")
    e.add_argument("--interval", default=str(config.CANDLE_INTERVAL_MIN), help="minutes, or D for daily")
    e.add_argument("--from", dest="date_from", help="YYYY-MM-DD")
    e.add_argument("--to", dest="date_to", help="YYYY-MM-DD (inclusive)")
    e.add_argument("--out", help="CSV path (default: SYMBOL_5min.csv)")
    e.set_defaults(func=cmd_export)

    a = sub.add_parser("alerts", help="list saved alerts (strategy, indicator, breakout, feed, system)")
    a.add_argument("--days", type=int, default=7)
    a.add_argument("--severity", nargs="+", choices=["CRITICAL", "HIGH", "MEDIUM", "LOW"])
    a.add_argument("--category", choices=["setup", "system"])
    a.add_argument("--symbol")
    a.add_argument("--unacked", action="store_true", help="only alerts not acknowledged yet")
    a.add_argument("--limit", type=int, default=500)
    a.set_defaults(func=cmd_alerts)

    w = sub.add_parser("watch-report", help="Breakout watch signals vs similar stocks without a signal (HTML report)")
    w.add_argument("--from", dest="date_from", help="first session YYYY-MM-DD (default: the first day with signals)")
    w.add_argument("--to", dest="date_to", help="last session YYYY-MM-DD (default: the last day with signals)")
    w.add_argument("--out", help="HTML path (default: data/reports/breakout-watch-FROM_TO.html)")
    w.add_argument("--watchlist", default=str(config.WATCHLIST_FILE), help="for each stock's series (EQ, BE, ...)")
    w.add_argument("--no-open", action="store_true", help="don't open the report in the browser")
    w.set_defaults(func=cmd_watch_report)

    m = sub.add_parser("model-test", help="Breakout model step 1: train on the stored candles, test on unseen days (HTML report)")
    m.add_argument("--from", dest="date_from", help="first session YYYY-MM-DD (default: the oldest 5-min candles)")
    m.add_argument("--to", dest="date_to", help="last session YYYY-MM-DD (default: the newest)")
    m.add_argument("--fold-days", type=int, default=20, help="session days per test block (default 20)")
    m.add_argument("--min-train-days", type=int, default=60, help="days before the first test block (default 60)")
    m.add_argument("--max-train-rows", type=int, default=300_000, help="points sampled per training run (default 300,000)")
    m.add_argument("--out", help="HTML path (default: data/models/breakout-model-test-FROM_TO.html)")
    m.add_argument("--watchlist", default=str(config.WATCHLIST_FILE), help="for each stock's series (EQ, BE, ...)")
    m.add_argument("--no-open", action="store_true", help="don't open the report in the browser")
    m.set_defaults(func=cmd_model_test)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
