"""Build watchlist.csv: every NSE-listed stock with its Dhan security ID and sector.

Sources (official, downloaded as files; no website scraping):
  1. NSE equity lists: main board EQUITY_L.csv + SME (Emerge) SME_EQUITY_L.csv -> the universe
  2. NSE Indices "Nifty Total Market" constituents (Industry column)          -> NSE sector, ~750 stocks
  3. Dhan instrument list (public)                                            -> Dhan security IDs
  4. Dhan Company Info API (Data API plan, needs your token)                  -> Dhan sector + industry

The canonical `sector` column uses NSE's 22-sector names. Where NSE has no sector for a stock, a
Dhan industry (or, failing that, a Dhan sector) is translated to an NSE sector only if the stocks
that have *both* labels agree strongly (default: at least 75 % of at least 3 stocks). Anything else
stays unmapped, except that a Dhan sector spelled exactly like one of NSE's sector names is taken
as that sector (labelled as such). Nothing is guessed. `sector_source` and `sector_confidence`
record which rule applied.
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import pandas as pd
import requests

log = logging.getLogger(__name__)

SOURCES = {
    "nse_main": ("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", "EQUITY_L.csv"),
    "nse_sme": ("https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv", "SME_EQUITY_L.csv"),
    "nse_sectors": ("https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
                    "ind_niftytotalmarket_list.csv"),
}
# An honest name, nothing about you: the files are public downloads (checked 03-Dec-2026: all three answer
# 200 to it), and nothing here imitates a browser or works around NSE's protection.
USER_AGENT = "intraday-screener-stocklist/1.0 (personal stock-list update)"
RIGHTS_ENTITLEMENT = re.compile(r"-RE\d*$")
COLUMNS = ["symbol", "company", "series", "board", "isin", "listing_date", "dhan_security_id",
           "sector", "sector_source", "sector_confidence", "nse_sector", "dhan_sector", "dhan_industry", "as_of"]
SRC_NSE = "NSE index file"
SRC_DHAN_INDUSTRY = "derived from Dhan industry"
SRC_DHAN_SECTOR = "derived from Dhan sector"
SRC_DHAN_SAME_NAME = "Dhan sector (same name as NSE)"
SRC_UNMAPPED = "unmapped"


# --------------------------------------------------------------------------- #
# Downloads
# --------------------------------------------------------------------------- #
def download_sources(dest: Path, max_age_days: float | dict = 1, force: bool = False,
                     sources: dict[str, tuple[str, str]] | None = None) -> dict[str, Path]:
    """Download the NSE files into `dest` (skipping fresh copies) and record them in sources.json.
    `max_age_days` may be a {source name: days} dict (missing names: 1 day); 0 = always download.
    `sources`: {name: (url, file name)}, default SOURCES (the stock-list build); the signal scanner passes its
    NSE index constituent files."""
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / "sources.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    out = {}
    for name, (url, fname) in (SOURCES if sources is None else sources).items():
        path = dest / fname
        age = max_age_days.get(name, 1) if isinstance(max_age_days, dict) else max_age_days
        fresh = path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < age * 86400
        if not fresh or force:
            resp = requests.get(url, timeout=60, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*"})
            resp.raise_for_status()
            head = resp.content[:200].decode("utf-8", "replace").upper()
            if "SYMBOL" not in head:
                raise RuntimeError(f"{url} did not return the expected CSV (got: {head[:80]!r})")
            path.write_bytes(resp.content)
            manifest[name] = {"url": url, "file": fname, "downloaded_at": datetime.now().isoformat(timespec="seconds"),
                              "bytes": len(resp.content)}
        out[name] = path
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _norm_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.loc[:, [c for c in df.columns if not str(c).startswith("Unnamed")]]
    return df.rename(columns=lambda c: re.sub(r"[\s_]+", " ", str(c)).strip().upper())


def read_nse_lists(main_path: Path, sme_path: Path) -> pd.DataFrame:
    """NSE main-board + SME equity lists -> symbol, company, series, isin, listing_date, board.
    Rights-entitlement lines (e.g. ABC-RE1) are dropped: they are not shares."""
    frames = []
    for path, board in ((main_path, "MAIN"), (sme_path, "SME")):
        df = _norm_cols(pd.read_csv(path, dtype=str))
        frames.append(pd.DataFrame({
            "symbol": df["SYMBOL"].str.strip().str.upper(),
            "company": df["NAME OF COMPANY"].str.strip(),
            "series": df["SERIES"].str.strip().str.upper(),
            "isin": df["ISIN NUMBER"].str.strip().str.upper(),
            "listing_date": df["DATE OF LISTING"].str.strip(),
            "board": board,
        }))
    out = pd.concat(frames, ignore_index=True)
    out = out[~out["symbol"].str.contains(RIGHTS_ENTITLEMENT)]
    return out.drop_duplicates("symbol").sort_values("symbol").reset_index(drop=True)


def read_nse_sectors(path: Path) -> pd.DataFrame:
    """NSE Indices constituents file -> symbol, isin, nse_sector (its 'Industry' column = NSE sector)."""
    df = _norm_cols(pd.read_csv(path, dtype=str))
    return pd.DataFrame({"symbol": df["SYMBOL"].str.strip().str.upper(),
                         "isin": df["ISIN CODE"].str.strip().str.upper(),
                         "nse_sector": df["INDUSTRY"].str.strip()})


def attach_nse_sector(stocks: pd.DataFrame, nse: pd.DataFrame) -> pd.DataFrame:
    by_isin = dict(zip(nse["isin"], nse["nse_sector"]))
    by_sym = dict(zip(nse["symbol"], nse["nse_sector"]))
    stocks = stocks.copy()
    stocks["nse_sector"] = [by_isin.get(i) or by_sym.get(s) for i, s in zip(stocks["isin"], stocks["symbol"])]
    return stocks


# --------------------------------------------------------------------------- #
# Dhan
# --------------------------------------------------------------------------- #
def attach_dhan_ids(stocks: pd.DataFrame, ids: dict[str, str]) -> pd.DataFrame:
    stocks = stocks.copy()
    stocks["dhan_security_id"] = stocks["symbol"].map(ids)
    return stocks


def fetch_company_info(client, store, stocks: pd.DataFrame, max_age_days: int = 30,
                       progress: Callable[[str], None] = print, limit: int | None = None,
                       remember_failures: bool = False, empty_max_age_days: int | None = None) -> dict:
    """Fill the company_info cache for every stock with a Dhan ID whose entry is missing or older
    than `max_age_days`. Resumable: a re-run only fetches what is still missing.

    An answer saved for the same symbol under another security ID counts (a series change, e.g. EQ -> BE,
    gives the stock a new Dhan ID). `limit` caps the requests: missing answers first, then the oldest
    (the daily update). `remember_failures` saves an empty answer for a stock Dhan has no answer for,
    so it is asked again only after `max_age_days` instead of on every run. An answer without a sector
    (common for a stock listed days ago) is asked again after `empty_max_age_days` when that is given."""
    from .dhan_client import DhanError

    cached = store.company_info("NSE_EQ")
    by_symbol = {r["symbol"]: r for r in cached.values() if r.get("symbol")}
    missing, stale = [], []
    for sym, sid in zip(stocks["symbol"], stocks["dhan_security_id"]):
        if not isinstance(sid, str) or not sid:
            continue
        row = cached.get(sid) or by_symbol.get(sym)
        if row is None:
            missing.append((sym, sid))
            continue
        age = (datetime.now() - datetime.fromisoformat(row["fetched_at"])).days
        empty = not (row.get("sector") or row.get("industry"))
        if age >= max_age_days or (empty and empty_max_age_days is not None and age >= empty_max_age_days):
            stale.append((row["fetched_at"], sym, sid))
    todo = missing + [(sym, sid) for _, sym, sid in sorted(stale)]
    if limit is not None:
        todo = todo[:max(0, int(limit))]
    done = errors = 0
    if todo:
        progress(f"Fetching Dhan Company Info for {len(todo):,} stocks "
                 f"(~{len(todo) / 4 / 60:.0f} min at 4 requests/s; safe to stop and re-run)")
    for i, (sym, sid) in enumerate(todo, 1):
        try:
            store.upsert_company_info("NSE_EQ", sid, sym, client.company_info(sid))
            done += 1
        except DhanError as exc:
            errors += 1
            if exc.is_auth:
                raise
            log.warning("%s: company info failed: %s", sym, exc)
            if remember_failures and not exc.is_rate_limit:   # refused: ask again next time
                store.upsert_company_info("NSE_EQ", sid, sym, {})
        if i % 200 == 0 or i == len(todo):
            progress(f"  {i:,}/{len(todo):,} done ({errors} errors)")
    return {"requested": len(todo), "fetched": done, "errors": errors}


def attach_company_info(stocks: pd.DataFrame, info: dict[str, dict]) -> pd.DataFrame:
    """Dhan sector / industry by security ID, else by symbol (an answer saved under the stock's
    previous ID, before a series change)."""
    stocks = stocks.copy()
    by_symbol = {r.get("symbol"): r for r in info.values() if r.get("symbol")}
    rows = [(info.get(sid) if isinstance(sid, str) else None) or by_symbol.get(sym) or {}
            for sid, sym in zip(stocks["dhan_security_id"], stocks["symbol"])]
    stocks["dhan_sector"] = [r.get("sector") for r in rows]
    stocks["dhan_industry"] = [r.get("industry") for r in rows]
    return stocks


# --------------------------------------------------------------------------- #
# Sector assignment
# --------------------------------------------------------------------------- #
def build_crosswalk(stocks: pd.DataFrame, column: str, min_share: float = 0.75,
                    min_count: int = 3) -> dict[str, tuple[str, float, int]]:
    """Dhan label -> (NSE sector, share of overlap stocks agreeing, overlap size), learned only from
    stocks that have both labels; kept only when the agreement is strong enough."""
    counts: dict[str, Counter] = defaultdict(Counter)
    for dhan_label, nse_sector in zip(stocks[column], stocks["nse_sector"]):
        if isinstance(dhan_label, str) and dhan_label and isinstance(nse_sector, str) and nse_sector:
            counts[dhan_label][nse_sector] += 1
    out = {}
    for label, c in counts.items():
        sector, n = c.most_common(1)[0]
        total = sum(c.values())
        if total >= min_count and n / total >= min_share:
            out[label] = (sector, n / total, total)
    return out


def assign_sectors(stocks: pd.DataFrame, min_share: float = 0.75, min_count: int = 3) -> pd.DataFrame:
    by_industry = build_crosswalk(stocks, "dhan_industry", min_share, min_count)
    by_sector = build_crosswalk(stocks, "dhan_sector", min_share, min_count)
    # NSE's sector names, as they appear in the NSE file (used only for exact-name matches)
    nse_names = {s for s in stocks["nse_sector"] if isinstance(s, str) and s}
    sector, source, conf = [], [], []
    for nse_sector, ind, sec in zip(stocks["nse_sector"], stocks["dhan_industry"], stocks["dhan_sector"]):
        if isinstance(nse_sector, str) and nse_sector:
            sector.append(nse_sector); source.append(SRC_NSE); conf.append(1.0)
        elif isinstance(ind, str) and ind in by_industry:
            s, share, _ = by_industry[ind]
            sector.append(s); source.append(SRC_DHAN_INDUSTRY); conf.append(round(share, 3))
        elif isinstance(sec, str) and sec in by_sector:
            s, share, _ = by_sector[sec]
            sector.append(s); source.append(SRC_DHAN_SECTOR); conf.append(round(share, 3))
        elif isinstance(sec, str) and sec in nse_names:
            # too few overlap stocks to measure agreement, but Dhan uses NSE's exact sector name
            sector.append(sec); source.append(SRC_DHAN_SAME_NAME); conf.append(None)
        else:
            sector.append(None); source.append(SRC_UNMAPPED); conf.append(None)
    stocks = stocks.copy()
    stocks["sector"], stocks["sector_source"], stocks["sector_confidence"] = sector, source, conf
    return stocks


def build_watchlist(stocks: pd.DataFrame, nse_sectors: pd.DataFrame, ids: dict[str, str],
                    info: dict[str, dict], as_of: date | None = None, min_share: float = 0.75,
                    min_count: int = 3) -> pd.DataFrame:
    df = attach_nse_sector(stocks, nse_sectors)
    df = attach_dhan_ids(df, ids)
    df = attach_company_info(df, info)
    df = assign_sectors(df, min_share, min_count)
    df["as_of"] = (as_of or date.today()).isoformat()
    return df[COLUMNS]


def coverage_report(df: pd.DataFrame) -> str:
    n = len(df)
    lines = [f"{n:,} NSE stocks ({(df['board'] == 'MAIN').sum():,} main board, {(df['board'] == 'SME').sum():,} SME)",
             f"  with a Dhan security ID: {df['dhan_security_id'].notna().sum():,}"
             + (f"  (missing: {', '.join(df.loc[df['dhan_security_id'].isna(), 'symbol'].head(15))}"
                f"{'…' if df['dhan_security_id'].isna().sum() > 15 else ''})" if df["dhan_security_id"].isna().any() else ""),
             f"  with Dhan Company Info: {df['dhan_sector'].notna().sum():,}",
             "  sector by source:"]
    for src, cnt in df["sector_source"].value_counts().items():
        lines.append(f"    {src:<28} {cnt:>5,}  ({cnt / n:.0%})")
    lines.append(f"  distinct sectors: {df['sector'].nunique()}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Daily update (screener/stocklist.py runs it every morning; `python universe.py update` by hand)
# --------------------------------------------------------------------------- #
def as_text(df: pd.DataFrame) -> pd.DataFrame:
    """The frame as watchlist.csv holds it: every value the string the CSV file stores ("" for none)."""
    return pd.read_csv(io.StringIO(df.to_csv(index=False)), dtype=str, keep_default_na=False)


def read_watchlist_text(path: Path) -> pd.DataFrame | None:
    path = Path(path)
    if not path.exists():
        return None
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def keep_unchanged_dates(new: pd.DataFrame, old: pd.DataFrame | None) -> pd.DataFrame:
    """A row whose content didn't change keeps its old `as_of`, so a daily rebuild only touches the
    rows that really changed (and git shows only those)."""
    if old is None or old.empty or "as_of" not in old.columns:
        return new
    cols = [c for c in COLUMNS if c != "as_of" and c in old.columns]
    before = {r["symbol"]: (tuple(r[c] for c in cols), r["as_of"]) for r in old.to_dict("records")}
    new = new.copy()
    dates = []
    for r in new.to_dict("records"):
        prev = before.get(r["symbol"])
        dates.append(prev[1] if prev and prev[0] == tuple(r[c] for c in cols) else r["as_of"])
    new["as_of"] = dates
    return new


def diff_watchlists(old: pd.DataFrame | None, new: pd.DataFrame) -> dict:
    """What changed between two watchlists (both as_text): added / removed symbols, renames (same ISIN,
    new symbol), series / security-ID / name / sector changes, and how many rows differ."""
    old = old if old is not None else pd.DataFrame(columns=COLUMNS)
    o, n = old.set_index("symbol", drop=False), new.set_index("symbol", drop=False)
    added, removed = sorted(set(n.index) - set(o.index)), sorted(set(o.index) - set(n.index))
    old_isin = {o.at[s, "isin"]: s for s in removed if o.at[s, "isin"]}
    renamed = [(old_isin[n.at[s, "isin"]], s) for s in added if n.at[s, "isin"] in old_isin]
    gone_old, new_new = {a for a, _ in renamed}, {b for _, b in renamed}
    added = [s for s in added if s not in new_new]
    removed = [s for s in removed if s not in gone_old]
    both = sorted(set(o.index) & set(n.index))
    def changed(col):
        return [(s, o.at[s, col], n.at[s, col]) for s in both if col in o.columns and o.at[s, col] != n.at[s, col]]
    cols = [c for c in COLUMNS if c != "as_of"]
    rows_changed = sum(1 for s in both if any(c in o.columns and o.at[s, c] != n.at[s, c] for c in cols))
    return {"added": added, "removed": removed, "renamed": renamed, "series": changed("series"),
            "ids": changed("dhan_security_id"), "names": changed("company"), "sectors": changed("sector"),
            "rows_changed": rows_changed + len(added) + len(removed) + 2 * len(renamed),
            "count_before": len(o), "count_after": len(n)}


def write_text_atomic(path: Path, text: str) -> None:
    """Write via a temporary file and rename, so a reader never sees half a file (Windows: retry the
    rename while another program briefly holds the file)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.2)


def _backup(path: Path, backup_dir: Path, keep: int, now: datetime) -> Path | None:
    if not path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{path.stem}-{now:%Y%m%d-%H%M%S}{path.suffix}"
    dest.write_bytes(path.read_bytes())
    old = sorted(backup_dir.glob(f"{path.stem}-*{path.suffix}"))
    for extra in old[:max(0, len(old) - max(1, keep))]:
        try:
            extra.unlink()
        except OSError:
            pass
    return dest


def update_watchlist(path: Path, store, instruments, *, src_dir: Path, info_client=None, info_limit: int = 100,
                     info_max_age: int = 30, max_removed_pct: float = 2.0, keep_backups: int = 14,
                     series: tuple[str, ...] | None = None, dry_run: bool = False, now: datetime | None = None,
                     download: Callable = download_sources, progress: Callable[[str], None] = lambda _m: None) -> dict:
    """Rebuild watchlist.csv from fresh NSE lists + today's Dhan instrument list and replace it if it
    changed. NSE's two stock lists are always downloaded; the sector file when a week old. Dhan Company
    Info is asked for at most `info_limit` stocks (new ones first). Refuses (keeps the old file) when the
    new list is far smaller or drops more than `max_removed_pct` % of the stocks: that is a bad download,
    not a market event. Returns a summary; raises on a failed download."""
    t0 = time.monotonic()
    now = now or datetime.now()
    path = Path(path)
    progress("Downloading NSE's stock lists")
    files = download(Path(src_dir), max_age_days={"nse_main": 0, "nse_sme": 0, "nse_sectors": 7})
    stocks = read_nse_lists(files["nse_main"], files["nse_sme"])
    nse_sectors = read_nse_sectors(files["nse_sectors"])
    progress("Matching Dhan security IDs")
    ids = instruments.list_nse_equities(series=series) if series else instruments.list_nse_equities()
    info = {"requested": 0, "fetched": 0, "errors": 0, "skipped": None}
    if info_client is not None and info_limit > 0:
        from .dhan_client import DhanError
        try:
            info = {**fetch_company_info(info_client, store, attach_dhan_ids(stocks, ids), info_max_age,
                                         progress=progress, limit=info_limit, remember_failures=True,
                                         empty_max_age_days=min(7, info_max_age)), "skipped": None}
        except DhanError as exc:                    # rejected credentials: build from the saved answers
            info["skipped"] = f"Dhan Company Info stopped: {exc}"
            log.warning("Stock-list update: %s", info["skipped"])
    else:
        info["skipped"] = "no Dhan Company Info requests (limit 0 or no credentials)"
    new = as_text(build_watchlist(stocks, nse_sectors, ids, store.company_info("NSE_EQ"), as_of=now.date()))
    old = read_watchlist_text(path)
    new = keep_unchanged_dates(new, old)
    d = diff_watchlists(old, new)
    out = {"ok": True, "changed": d["rows_changed"] > 0, "refused": False, "dry_run": dry_run, "file": str(path),
           "count": len(new), "with_id": int((new["dhan_security_id"] != "").sum()), "info": info,
           "diff": d, "backup": None, "message": ""}
    limit = max(10, math.ceil(d["count_before"] * max_removed_pct / 100))
    if old is not None and len(old) >= 1000 and len(new) < len(old) * 0.5:
        out.update(ok=False, refused=True, changed=False,
                   message=f"the new list has {len(new):,} stocks against {len(old):,}: kept the old list")
    elif old is not None and len(d["removed"]) > limit:
        out.update(ok=False, refused=True, changed=False,
                   message=f"{len(d['removed']):,} stocks would be removed (more than {limit}): kept the old list")
    elif out["changed"] and not dry_run:
        out["backup"] = str(_backup(path, Path(src_dir) / "backups", keep_backups, now) or "") or None
        write_text_atomic(path, new.to_csv(index=False))
    out["seconds"] = round(time.monotonic() - t0, 1)
    if not out["message"]:
        out["message"] = summarise_diff(d) if out["changed"] else "no changes"
    return out


def summarise_diff(d: dict, names: int = 6) -> str:
    """One line: "3 new (A, B, C), 1 removed (X), 1 renamed (OLD -> NEW), 35 series changes"."""
    def some(items):
        shown = ", ".join(items[:names])
        return f" ({shown}{', …' if len(items) > names else ''})" if items else ""
    parts = []
    if d["added"]:
        parts.append(f"{len(d['added'])} new{some(d['added'])}")
    if d["removed"]:
        parts.append(f"{len(d['removed'])} removed{some(d['removed'])}")
    if d["renamed"]:
        parts.append(f"{len(d['renamed'])} renamed{some([f'{a} → {b}' for a, b in d['renamed']])}")
    if d["series"]:
        parts.append(f"{len(d['series'])} series change{'s' if len(d['series']) != 1 else ''}"
                     f"{some([f'{s} {a}→{b}' for s, a, b in d['series']])}")
    if d["names"]:
        parts.append(f"{len(d['names'])} name change{'s' if len(d['names']) != 1 else ''}")
    if d["sectors"]:
        parts.append(f"{len(d['sectors'])} sector change{'s' if len(d['sectors']) != 1 else ''}")
    return ", ".join(parts) or f"{d['rows_changed']} row(s) updated"
