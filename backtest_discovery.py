#!/usr/bin/env python3
"""Did Stock Discovery's finds move more than chance? Replays saved 5-min candles through the live scoring code. No network, no orders.

    python backtest_discovery.py                                  # NIFTY 50, every stored session
    python backtest_discovery.py --watchlist watchlist.csv --from 2026-11-02 --to 2026-11-23
For the first time a day each stock reaches a stage (early, momentum) or a score, it measures the move from that candle's close to 15:15, and the best and
worst price on the way. "Any stock" is the same measure for every stock and direction at the same times: the finds must beat it to be worth anything.
News, results and delivery aren't stored for the past, so only volume, breakout, relative strength and the steadiness of trading are tested.
"""
from __future__ import annotations

import argparse
import copy
import logging
import sys
import time as _time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

import config
from backtest import parse_value
from screener import backtest as bt
from screener import relative_strength as rsmod
from screener import settings as settings_mod
from screener.clock import today_ist
from screener.discovery.config import DiscoveryConfig
from screener.discovery.service import day_flow, evaluate
from screener.engine import load_watchlist, load_watchlist_meta
from screener.relative_strength import load_sector_map
from screener.store import MarketStore

LAST = "14:45"


def replay(market, cfg, dcfg, sessions, smap, log=None) -> tuple[list[dict], list[dict]]:
    """(finds, baseline): each {stage, direction, day, time, close_pct, best, worst} with moves in the find's direction."""
    prev, cache, finds, base, test = {}, {}, [], [], set(sessions)

    def index(sid, T):
        if (sid, T) not in cache:
            cache[sid, T] = bt.index_returns(market, sid, T, prev)
        return cache[sid, T]
    for n, (sym, info) in enumerate(market.stocks.items(), 1):
        ft, b, d = bt.Features(info["bars"], cfg), info["bars"], info["daily"]
        sec = smap.get(info["sector"])
        for day in (x for x in b.days if x in test):
            a, e = b.days[day]
            h = d[d.index.normalize() < pd.Timestamp(day)] if d is not None else None
            if h is None or len(h) < 21 or e - a < 60:
                continue
            last = h.iloc[-1]
            daily = SimpleNamespace(pdc=float(last["close"]), pdh=float(last["high"]), pdl=float(last["low"]), atr_pct=None, avg_turnover_cr=None, daily_bars=len(h))
            extra = {"high20": float(h["high"].iloc[-20:].max()), "low20": float(h["low"].iloc[-20:].min())}
            stop = next((i for i in range(a, e) if pd.Timestamp(b.ts[i]).strftime("%H:%M") >= "15:15"), e) - 1
            seen = set()
            df = pd.DataFrame({k: getattr(b, k)[a:e] for k in ("open", "high", "low", "close", "volume")}, index=pd.DatetimeIndex(b.ts[a:e]))

            def outcome(i, g):
                p = b.close[i]
                hi, lo = (b.high[i + 1:stop + 1].max() / p - 1) * 100, (b.low[i + 1:stop + 1].min() / p - 1) * 100
                return {"day": str(day), "time": f"{pd.Timestamp(b.ts[i]):%H:%M}", "close_pct": (b.close[stop] / p - 1) * 100 * g, "best": max(0, hi if g > 0 else -lo), "worst": min(0, lo if g > 0 else -hi)}
            for i in range(a + 3, stop):
                T = pd.Timestamp(b.ts[i]).to_pydatetime() + timedelta(minutes=5)
                if f"{T:%H:%M}" > LAST:
                    break
                nifty = index(market.benchmark, T)
                row = bt.stock_row(sym, info, ft, i, a, T, daily, cfg, nifty.get("day"))
                row["vs_sector"] = rsmod.diff(row["ret"], index(str(sec.security_id), T)) if sec is not None and sec.kind == "index" else {}
                if (i - a) % 12 == 3:
                    base += [{"stage": "Any stock", "direction": "", **outcome(i, g)} for g in (1, -1)]
                v = evaluate(row, nifty, day_flow(df.iloc[: i - a + 1], row), extra, None, None, None, dcfg)
                if v is None:
                    continue
                for k in [v["stage"]] * bool(v["stage"]) + [f"score {lim}+" for lim in (70, 85) if v["score"] >= lim]:
                    if (k, v["direction"]) not in seen:
                        seen.add((k, v["direction"]))
                        finds.append({"symbol": sym, "stage": k, "direction": v["direction"], **outcome(i, 1 if v["direction"] == "bullish" else -1)})
        if log and n % 25 == 0:
            log(f"  replayed {n}/{len(market.stocks)} stocks")
    return finds, base


def report(finds, base, sessions) -> str:
    df = pd.DataFrame(finds + base)
    out = [f"# Stock Discovery replay: {sessions[0]} to {sessions[-1]} ({len(sessions)} sessions)", "", "Moves in the find's direction, from the close of the candle that found it to 15:15, before any costs.", "",
           "| Find | Direction | Finds | Average to 15:15 | Better than 0 | Best on the way | Worst on the way | Reached +2% |", "|---|---|---|---|---|---|---|---|"]
    for (s, d), g in df.groupby(["stage", "direction"], sort=False):
        out.append(f"| {s} | {d or 'both'} | {len(g):,} | {g.close_pct.mean():+.2f}% | {100 * (g.close_pct > 0).mean():.0f}% | {g.best.mean():+.2f}% | {g.worst.mean():+.2f}% | {100 * (g.best >= 2).mean():.0f}% |")
    return "\n".join(out)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--watchlist", default=str(config.NIFTY50_FILE))
    p.add_argument("--symbols", nargs="+")
    p.add_argument("--from", dest="date_from")
    p.add_argument("--to", dest="date_to")
    p.add_argument("--db", default=str(config.DB_PATH))
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    p.add_argument("--no-settings", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.WARNING)
    cfg = SimpleNamespace(**{k: copy.deepcopy(getattr(config, k)) for k in dir(config) if k.isupper()})
    dflt = settings_mod.capture_defaults(cfg)
    if not args.no_settings:
        settings_mod.load(cfg, config.DATA_DIR / "settings.json", dflt)
    if args.set:
        res = settings_mod.apply(cfg, {k.strip(): parse_value(v) for k, _, v in (x.partition("=") for x in args.set)}, dflt)
        if res["errors"]:
            sys.exit(f"--set: {res['errors']}")
    t0, smap = _time.perf_counter(), load_sector_map(Path(cfg.SECTOR_INDEX_FILE))
    end = date.fromisoformat(args.date_to) if args.date_to else today_ist()
    start = date.fromisoformat(args.date_from) if args.date_from else end - timedelta(days=400)
    symbols = [s.upper() for s in args.symbols] if args.symbols else load_watchlist(Path(args.watchlist))
    market = bt.load_market(bt.StoreClient(MarketStore(args.db)), symbols, load_watchlist_meta(config.WATCHLIST_FILE), smap, cfg, start, end)
    market.stocks = {k: v for k, v in market.stocks.items() if len(v["bars"].ts)}
    tests = bt.pick_test_sessions(market, cfg, start, end)
    if not tests:
        sys.exit("No testable sessions: load more history first (python history.py backfill).")
    finds, base = replay(market, cfg, DiscoveryConfig.from_cfg(cfg), tests, smap, print)
    md = report(finds, base, tests)
    folder = cfg.BACKTEST_DIR / "discovery"
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{datetime.now():%Y%m%d-%H%M%S}.md"
    f.write_text(md, encoding="utf-8")
    print(f"\n{md}\n\nSaved {f}\nDone in {_time.perf_counter() - t0:.0f}s.")


if __name__ == "__main__":
    np.seterr(all="ignore")
    main()
