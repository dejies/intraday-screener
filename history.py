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

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
