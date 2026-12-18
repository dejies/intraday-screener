"""IntradaySignalRepository: the scanner's two tables in data/market.sqlite (created by screener/store.py, v11).

candlestick_patterns  every pattern found on a completed candle (bullish, bearish and neutral), once per
                      (symbol, pattern, timeframe, candle)
intraday_signals      every confirmed signal, once per (symbol, direction, timeframe, candle), with the
                      indicator values when it first qualified - for later backtests and hit-rate studies

Both are append-only (INSERT OR IGNORE on the unique keys): restarting or re-enabling the scanner never writes a
duplicate, and switching it off keeps every record.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

log = logging.getLogger(__name__)

SIGNAL_COLS = ("symbol", "company_name", "direction", "pattern_name", "timeframe", "ltp", "rvol", "macd",
               "macd_signal", "rsi", "adx", "plus_di", "minus_di", "vwap", "ema_alignment", "rs_nifty", "rs_sector",
               "rs_detail", "signal_score", "signal_category", "candle_timestamp", "signal_timestamp",
               "session_day", "created_at")


def _ts(x) -> str:
    return x.strftime("%Y-%m-%d %H:%M:%S") if hasattr(x, "strftime") else str(x)


class IntradaySignalRepository:
    def __init__(self, store, now_fn=None):
        self.store = store
        self.now_fn = now_fn or datetime.now
        self.writes = 0

    @property
    def available(self) -> bool:
        return self.store is not None

    def save_patterns(self, items: list[dict]) -> int:
        """[{symbol, pattern_name, direction, timeframe, candle_timestamp, reference_price, detail}] -> rows added."""
        if not items or self.store is None:
            return 0
        now = _ts(self.now_fn())
        rows = [(p["symbol"], p["pattern_name"], p["direction"], int(p["timeframe"]), _ts(p["candle_timestamp"]),
                 p.get("reference_price"), json.dumps(p.get("detail") or {}, default=str), now) for p in items]
        with self.store._lock, self.store.conn:
            before = self.store.conn.total_changes
            self.store.conn.executemany(
                "INSERT OR IGNORE INTO candlestick_patterns (symbol, pattern_name, direction, timeframe, "
                "candle_timestamp, reference_price, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
            added = self.store.conn.total_changes - before
        self.writes += 1
        return added

    def save_signal(self, s: dict) -> bool:
        """One confirmed signal; False when that (symbol, direction, timeframe, candle) is already saved."""
        if self.store is None:
            return False
        rec = dict(s)
        rec["created_at"] = _ts(self.now_fn())
        for k in ("candle_timestamp", "signal_timestamp"):
            rec[k] = _ts(rec[k])
        rec["session_day"] = str(rec["session_day"])
        if isinstance(rec.get("rs_detail"), (dict, list)):
            rec["rs_detail"] = json.dumps(rec["rs_detail"], default=str)
        vals = [rec.get(c) for c in SIGNAL_COLS]
        with self.store._lock, self.store.conn:
            cur = self.store.conn.execute(
                f"INSERT OR IGNORE INTO intraday_signals ({', '.join(SIGNAL_COLS)}) "
                f"VALUES ({', '.join('?' for _ in SIGNAL_COLS)})", vals)
            added = cur.rowcount == 1
        self.writes += 1
        return added

    def saved_keys(self, day: str) -> dict[tuple, str]:
        """{(symbol, direction, timeframe, candle_timestamp): signal_timestamp} of the signals saved for a session
        (after a restart: a signal keeps the time it first qualified, and isn't saved twice)."""
        if self.store is None:
            return set()
        with self.store._lock:
            rows = self.store.conn.execute(
                "SELECT symbol, direction, timeframe, candle_timestamp, signal_timestamp FROM intraday_signals "
                "WHERE session_day = ?", (str(day),)).fetchall()
        return {(r[0], r[1], int(r[2]), r[3]): r[4] for r in rows}

    def history(self, day: str | None = None, direction: str | None = None, symbol: str | None = None,
                limit: int = 500) -> list[dict]:
        if self.store is None:
            return []
        where, args = [], []
        if day:
            where.append("session_day = ?")
            args.append(day)
        if direction:
            where.append("direction = ?")
            args.append(direction)
        if symbol:
            where.append("symbol = ?")
            args.append(symbol.upper())
        sql = ("SELECT * FROM intraday_signals" + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY signal_timestamp DESC, id DESC LIMIT ?")
        with self.store._lock:
            rows = self.store.conn.execute(sql, (*args, int(limit))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["rs_detail"] = json.loads(d["rs_detail"]) if d.get("rs_detail") else None
            except ValueError:
                pass
            out.append(d)
        return out

    def days(self, limit: int = 30) -> list[dict]:
        if self.store is None:
            return []
        with self.store._lock:
            rows = self.store.conn.execute(
                "SELECT session_day, SUM(direction = 'bullish'), SUM(direction = 'bearish') FROM intraday_signals "
                "GROUP BY session_day ORDER BY session_day DESC LIMIT ?", (int(limit),)).fetchall()
        return [{"day": r[0], "bullish": int(r[1] or 0), "bearish": int(r[2] or 0)} for r in rows]

    def patterns(self, day: str, timeframe: int | None = None) -> list[dict]:
        if self.store is None:
            return []
        sql = "SELECT * FROM candlestick_patterns WHERE candle_timestamp >= ? AND candle_timestamp < ?"
        args: list = [f"{day} 00:00:00", f"{day} 23:59:59"]
        if timeframe:
            sql += " AND timeframe = ?"
            args.append(int(timeframe))
        with self.store._lock:
            return [dict(r) for r in self.store.conn.execute(sql + " ORDER BY candle_timestamp, symbol, timeframe, pattern_name", args)]
