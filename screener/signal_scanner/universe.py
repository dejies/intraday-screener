"""The scanner's stock universe: the constituents of the chosen NSE indices, from NSE's own files.

The lists are NSE Indices' official constituent CSVs (the same site and downloader the daily stock-list update
uses for the Nifty Total Market file, screener/universe.py), refreshed once a day into data/sources/. If a
download fails, the last saved copy is used (and the status says how old it is); with no copy at all that index
is skipped. Nothing is hard-coded: the index names are a setting (SIGNAL_SCANNER_UNIVERSE).

A symbol is scanned when it is in at least one chosen index (duplicates removed - Midcap 150 and Smallcap 250
are both inside Nifty 500), has a Dhan security ID in the screener's instrument mapping (so it is a real, listed
share the feed follows) and trades in an intraday series (EQ by default; never an index or an ETF: the index
files list only company shares). The price limit is applied live, each check.
"""
from __future__ import annotations

import csv
import logging
import time as _time
from pathlib import Path

log = logging.getLogger(__name__)

BASE_URL = "https://www.niftyindices.com/IndexConstituent/"
INDEX_FILES = {
    "NIFTY 50": "ind_nifty50list.csv",
    "NIFTY 100": "ind_nifty100list.csv",
    "NIFTY 200": "ind_nifty200list.csv",
    "NIFTY 500": "ind_nifty500list.csv",
    "NIFTY MIDCAP 150": "ind_niftymidcap150list.csv",
    "NIFTY SMALLCAP 250": "ind_niftysmallcap250list.csv",
    "NIFTY TOTAL MARKET": "ind_niftytotalmarket_list.csv",
}


def read_constituents(path: Path) -> list[dict]:
    """[{symbol, company, industry, series, isin}] from an NSE Indices constituents file."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            r = {str(k).strip().lower(): (v or "").strip() for k, v in r.items() if k}
            sym = r.get("symbol", "").upper()
            if sym:
                out.append({"symbol": sym, "company": r.get("company name") or None, "industry": r.get("industry") or None,
                            "series": (r.get("series") or "EQ").upper(), "isin": r.get("isin code") or None})
    return out


def load_indices(names, dest: Path, downloader=None, max_age_days: float = 1) -> tuple[dict[str, list[dict]], list[str]]:
    """({index name: constituents}, notes). `downloader(dest, sources)` downloads {name: (url, file)}; default is
    screener.universe.download_sources (official files, an honest User-Agent, a fresh copy is kept a day)."""
    if downloader is None:
        from ..universe import download_sources

        def downloader(d, sources):
            return download_sources(d, max_age_days=max_age_days, sources=sources)
    found, notes = {}, []
    for name in names:
        fname = INDEX_FILES.get(name)
        if fname is None:
            notes.append(f"{name}: unknown index (choose from {', '.join(INDEX_FILES)})")
            continue
        path = Path(dest) / fname
        try:
            path = Path(downloader(Path(dest), {f"scanner:{name}": (BASE_URL + fname, fname)})[f"scanner:{name}"])
        except Exception as exc:
            if path.exists():
                age = (_time.time() - path.stat().st_mtime) / 86400
                notes.append(f"{name}: download failed ({exc}); using the copy saved {age:.0f} day(s) ago")
                log.warning("Signal scanner: %s list download failed (%s); using the saved copy", name, exc)
            else:
                notes.append(f"{name}: download failed ({exc}) and there is no saved copy: skipped")
                log.warning("Signal scanner: %s list download failed (%s), no saved copy", name, exc)
                continue
        try:
            found[name] = read_constituents(path)
        except (OSError, ValueError, csv.Error) as exc:
            notes.append(f"{name}: unreadable list ({exc}): skipped")
    return found, notes


def build_universe(lists: dict[str, list[dict]], ids: dict[str, str], series: dict[str, str] | None,
                   intraday_series=("EQ",)) -> tuple[list[tuple[str, str]], dict[str, dict], dict]:
    """Deduplicated [(symbol, security id)], {symbol: {company, industry, indices}} and counts of what was left out."""
    series = series or {}
    allowed = set(intraday_series)
    meta: dict[str, dict] = {}
    for name, rows in lists.items():
        for r in rows:
            m = meta.setdefault(r["symbol"], {"company": r.get("company"), "industry": r.get("industry"),
                                              "series": r.get("series"), "indices": []})
            m["indices"].append(name)
    out, skipped = [], {"no_security_id": 0, "series": 0}
    for sym in sorted(meta):
        sid = ids.get(sym)
        if sid is None:
            skipped["no_security_id"] += 1
            continue
        ser = series.get(sym) or meta[sym].get("series") or "EQ"
        if ser not in allowed:
            skipped["series"] += 1
            continue
        out.append((sym, str(sid)))
    return out, {s: meta[s] for s, _ in out}, {"listed": len(meta), **skipped}
