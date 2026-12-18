"""RelativeStrengthEngine: each stock against NIFTY 50 and against its NSE sector, over 1 hour, the day and 5 days.

    RS vs Nifty  = stock % return - NIFTY 50 % return
    RS vs sector = stock % return - sector % return          (same start time and end time for both)
    sector RS    = sector % return - NIFTY 50 % return       (is the sector itself strong?)

60m and day come straight from the screener (screener/relative_strength.py, computed for every row it shows):
the return from the 5-minute grid point an hour ago (or the previous close) to the live price, with the
sector's NSE index or, where NSE has none, the median of the sector's liquid stocks. 5d is added here: from the
close five sessions ago (daily candles in the database) to the live price, for the stock, NIFTY 50 and the
sector index; a sector without an index uses the median of the scanned stocks of that sector (at least
SECTOR_COMPOSITE_MIN_MEMBERS). Anything missing stays None - never counted as strength.

Quadrant (on the period the rules use): Strong / Weak stock (RS vs Nifty above / below 0) x Strong / Weak
sector (sector RS above / below 0).
"""
from __future__ import annotations

import threading
from datetime import date, datetime, time, timedelta
from statistics import median

from .config import RS_PERIODS

QUADRANTS = {(True, True): "Strong Stock / Strong Sector", (True, False): "Strong Stock / Weak Sector",
             (False, True): "Weak Stock / Strong Sector", (False, False): "Weak Stock / Weak Sector"}
QUADRANT_RANK = {"Strong Stock / Strong Sector": 0, "Strong Stock / Weak Sector": 1,
                 "Weak Stock / Strong Sector": 2, "Weak Stock / Weak Sector": 3}


def _ret(price, base):
    return (price / base - 1) * 100 if price and base else None


def _sub(a, b):
    return None if a is None or b is None else a - b


class RelativeStrengthEngine:
    def __init__(self, store, sector_map: dict, benchmark_sid: str, min_members: int = 3):
        self.store = store
        self.sector_map = sector_map or {}
        self.nifty_sid = str(benchmark_sid)
        self.min_members = min_members
        self._lock = threading.Lock()
        self._bases: dict[tuple, float | None] = {}        # (segment, sid, day) -> close 5 sessions before day

    def clear(self) -> None:
        with self._lock:
            self._bases.clear()

    def base_5d(self, segment: str, sid: str, day: date) -> float | None:
        key = (segment, str(sid), day)
        with self._lock:
            if key in self._bases:
                return self._bases[key]
        v = None
        if self.store is not None:
            d = self.store.load_candles(segment, str(sid), "D", datetime.combine(day - timedelta(days=20), time(0)),
                                        datetime.combine(day - timedelta(days=1), time(0)))
            if d is not None and len(d) >= 5:
                v = float(d["close"].iloc[-5])          # today is session 0: the 5th close back = 5 sessions ago
        with self._lock:
            self._bases[key] = v
        return v

    def compute(self, universe: list[tuple[str, str]], rows: dict[str, dict], day: date, nifty_ret: dict,
                nifty_ltp: float | None, index_ltp: dict[str, float]) -> dict[str, dict]:
        """{symbol: {"periods": {60m/day/5d: {...}}, "sector", "benchmark"}} for the scanned stocks."""
        nb = self.base_5d("IDX_I", self.nifty_sid, day)
        nifty5 = _ret(nifty_ltp, nb)
        stock5 = {}
        for sym, sid in universe:
            row = rows.get(sym)
            if row:
                stock5[sym] = _ret(row.get("ltp"), self.base_5d("NSE_EQ", sid, day))
        sector5: dict[str, tuple] = {}
        by_sector: dict[str, list[float]] = {}
        for sym, _ in universe:
            sec = (rows.get(sym) or {}).get("sector")
            if sec and stock5.get(sym) is not None:
                by_sector.setdefault(sec, []).append(stock5[sym])
        for sec in {(rows.get(s) or {}).get("sector") for s, _ in universe} - {None}:
            bm = self.sector_map.get(sec)
            if bm is not None and bm.kind == "index":
                sector5[sec] = (_ret(index_ltp.get(bm.security_id), self.base_5d("IDX_I", bm.security_id, day)), bm.name)
            else:
                vals = by_sector.get(sec, [])
                sector5[sec] = ((median(vals) if len(vals) >= self.min_members else None),
                                f"median of {len(vals)} scanned stock{'' if len(vals) == 1 else 's'}")
        out = {}
        for sym, _ in universe:
            row = rows.get(sym)
            if not row:
                continue
            sec = row.get("sector")
            periods = {}
            for k in ("60m", "day"):
                st = (row.get("ret") or {}).get(k)
                sr = (row.get("sector_ret") or {}).get(k) if sec else None
                n = (nifty_ret or {}).get(k)
                periods[k] = {"stock": st, "nifty": n, "sector": sr, "vs_nifty": _sub(st, n),
                              "vs_sector": (row.get("vs_sector") or {}).get(k) if sec else None,
                              "sector_vs_nifty": (row.get("sector_rs") or {}).get(k) if sec else None}
            s5 = stock5.get(sym)
            sec5, basis5 = sector5.get(sec, (None, None)) if sec else (None, None)
            periods["5d"] = {"stock": s5, "nifty": nifty5, "sector": sec5, "vs_nifty": _sub(s5, nifty5),
                             "vs_sector": _sub(s5, sec5), "sector_vs_nifty": _sub(sec5, nifty5)}
            bm = self.sector_map.get(sec) if sec else None
            out[sym] = {"periods": periods, "sector": sec,
                        "benchmark": (bm.name if bm is not None and bm.kind == "index" else
                                      ("median of the sector's stocks" if sec else None)),
                        "benchmark_5d": basis5}
        return out


def quadrant(rs: dict | None, period: str) -> str | None:
    p = ((rs or {}).get("periods") or {}).get("day" if period == "all" else period) or {}
    a, b = p.get("vs_nifty"), p.get("sector_vs_nifty")
    if a is None or b is None:
        return None
    return QUADRANTS[(a > 0, b > 0)]


def rs_values(rs: dict | None, period: str, key: str) -> list[float | None]:
    """The RS values the rules look at: one period, or all three for "all"."""
    per = (rs or {}).get("periods") or {}
    keys = RS_PERIODS if period == "all" else (period,)
    return [(per.get(k) or {}).get(key) for k in keys]
