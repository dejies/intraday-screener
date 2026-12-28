#!/usr/bin/env python3
"""Backtest the Trade setups strategies on your saved candles: the same code as the live scan. Simulation only: no orders.

    python backtest_setups.py                                   # NIFTY 50, every stored session
    python backtest_setups.py --from 2026-09-01 --to 2026-11-23 --watchlist watchlist.csv
    python backtest_setups.py --symbols OLECTRA BEL --set SETUPS_STRATEGIES.pullback.rvol_min=1.2
Reports: data/backtests/setups/<run id>.md and .json. No network and no Dhan requests.
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import sys
import time as _time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import config
from backtest import parse_value
from screener import backtest as bt
from screener import settings as settings_mod
from screener.clock import today_ist
from screener.engine import load_watchlist, load_watchlist_meta
from screener.relative_strength import load_sector_map
from screener.store import MarketStore
from screener.ticks import TickSizes
from screener.trade_setups import backtest as sb
from screener.trade_setups.config import SetupsConfig


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--watchlist", default=str(config.NIFTY50_FILE))
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.add_argument("--db", default=str(config.DB_PATH))
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="a setting for this run only")
    p.add_argument("--no-settings", action="store_true", help="ignore data/settings.json")
    p.add_argument("--no-save", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    defaults = settings_mod.capture_defaults(cfg)
    if not args.no_settings:
        settings_mod.load(cfg, config.DATA_DIR / "settings.json", defaults)
    changes = {k.strip(): parse_value(v) for k, _, v in (x.partition("=") for x in args.set)}
    if changes:
        res = settings_mod.apply(cfg, changes, defaults)
        if res["errors"]:
            sys.exit(f"--set: {res['errors']}")
    scfg = SetupsConfig.from_cfg(cfg)
    symbols = [s.upper() for s in args.symbols] if args.symbols else load_watchlist(Path(args.watchlist))
    smap = load_sector_map(Path(cfg.SECTOR_INDEX_FILE))
    store = MarketStore(args.db)
    t0 = _time.perf_counter()
    end = date.fromisoformat(args.date_to) if args.date_to else today_ist()
    start = date.fromisoformat(args.date_from) if args.date_from else end - timedelta(days=400)
    market = bt.load_market(bt.StoreClient(store), symbols, load_watchlist_meta(config.WATCHLIST_FILE), smap, cfg, start, end)
    tests = sb.regular(bt.pick_test_sessions(market, cfg, start, end))
    if not tests:
        sys.exit("No testable sessions: load more history first (python history.py backfill).")
    ticks = TickSizes(cfg.DATA_DIR / "scrip_master.csv")
    ticks.load()
    res = sb.simulate(market, cfg, scfg, tests, smap, sb.minutes_from(store), ticks, print)
    rep = sb.report(res, scfg, tests, cfg.BACKTEST["starting_equity"])
    md = sb.markdown(rep)
    print("\n" + md)
    if not args.no_save:
        folder = cfg.BACKTEST_DIR / "setups"                    # apart from backtest.py's, which the /backtests page lists
        folder.mkdir(parents=True, exist_ok=True)
        base = folder / bt.run_id()
        base.with_suffix(".md").write_text(md, encoding="utf-8")
        base.with_suffix(".json").write_text(json.dumps({**rep, "settings": changes}, default=str), encoding="utf-8")
        print(f"\nSaved {base}.md and .json")
    print(f"Done in {_time.perf_counter() - t0:.0f}s.")


if __name__ == "__main__":
    main()
