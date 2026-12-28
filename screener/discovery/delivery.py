"""Delivery percentage per stock and day, from NSE's daily file (sec_bhavdata_full), published in the evening. One download per session.
Deliverable quantity / traded quantity x 100, always of a finished day: never taken from live volume."""
from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime, timedelta

from ..announcements import FeedError, fetch_feed
from ..market_calendar import get_calendar

log = logging.getLogger(__name__)
SESSIONS = 22
READY_HOUR = 18                      # the day's file isn't asked for before this hour


def parse_file(raw: bytes) -> tuple[date | None, list[tuple]]:
    """(day, [(symbol, traded, delivered, pct, turnover_lakh, trades)]). A stock without delivery data ('-') is left out."""
    out, day = [], None
    num = lambda v: float(v.replace(",", "")) if v and v not in ("-", "") else None          # noqa: E731
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig", "replace"))):
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in r.items()}
        try:
            d = datetime.strptime(r["DATE1"], "%d-%b-%Y").date()
            traded, deliv = num(r["TTL_TRD_QNTY"]), num(r["DELIV_QTY"])
            if r["SERIES"] not in ("EQ", "SM") or not traded or deliv is None or deliv > traded:
                continue
            day = day or d
            out.append((r["SYMBOL"].upper(), int(traded), int(deliv), round(100 * deliv / traded, 2), num(r.get("TURNOVER_LACS")), int(num(r.get("NO_OF_TRADES")) or 0)))
        except (KeyError, ValueError):
            continue
    return day, out


class DeliveryStore:
    def __init__(self, cfg, store, http=None):
        self.cfg, self.store, self.http = cfg, store, http
        self.error: str | None = None
        self._retry: dict[date, datetime] = {}
        self._cache: tuple | None = None

    def missing(self, now: datetime) -> list[date]:
        with self.store._lock:
            have = {r[0] for r in self.store.conn.execute("SELECT DISTINCT day FROM delivery_daily WHERE day >= ?", (str(now.date() - timedelta(days=60)),))}
        out, d, cal = [], now.date(), get_calendar()
        seen = 0
        while seen < SESSIONS and (now.date() - d).days < 60:
            if cal.session_times(d) is not None:
                seen += 1
                if str(d) not in have and not (d == now.date() and now.hour < READY_HOUR) and self._retry.get(d, now) <= now:
                    out.append(d)
            d -= timedelta(days=1)
        return out

    def fetch(self, day: date, now: datetime) -> bool:
        try:
            got, rows = parse_file(fetch_feed(self.cfg.DELIVERY_URL.format(day=day.strftime("%d%m%Y")), self.http, timeout=30))
            if got != day or not rows:
                raise FeedError(f"the file for {day} has no usable rows")
        except FeedError as exc:
            self.error = f"{day}: {exc}"
            self._retry[day] = now + (timedelta(hours=1) if (now.date() - day).days < 2 else timedelta(days=1))
            return False
        with self.store._lock, self.store.conn as c:
            c.executemany("INSERT OR REPLACE INTO delivery_daily VALUES (?, ?, ?, ?, ?, ?, ?)", [(s, str(day), *x) for s, *x in rows])
            c.execute("DELETE FROM delivery_daily WHERE day < ?", (str(now.date() - timedelta(days=90)),))
        self.error, self._cache = None, None
        return True

    def stats(self, today: date) -> dict[str, dict]:
        """{symbol: {day, pct, avg5, avg20, qty_change}} from sessions before `today` only."""
        if self._cache and self._cache[0] == today:
            return self._cache[1]
        with self.store._lock:
            rows = self.store.conn.execute("SELECT symbol, day, delivered, pct FROM delivery_daily WHERE day < ? AND day >= ? ORDER BY day DESC", (str(today), str(today - timedelta(days=45)))).fetchall()
        by: dict[str, list] = {}
        for r in rows:
            by.setdefault(r["symbol"], []).append(r)
        avg = lambda l, n, k: sum(x[k] for x in l[1:n + 1]) / len(l[1:n + 1]) if len(l) > n * .6 else None      # noqa: E731,E741
        out = {}
        for s, l in by.items():                             # noqa: E741
            q = avg(l, 20, "delivered")
            out[s] = {"day": l[0]["day"], "pct": l[0]["pct"], "avg5": avg(l, 5, "pct"), "avg20": avg(l, 20, "pct"), "qty_change": round((l[0]["delivered"] / q - 1) * 100, 1) if q else None}
        self._cache = (today, out)
        return out

    def history(self, symbol: str) -> list[dict]:
        with self.store._lock:
            return [dict(r) for r in self.store.conn.execute("SELECT day, traded, delivered, pct FROM delivery_daily WHERE symbol = ? ORDER BY day DESC LIMIT 20", (symbol,))]
