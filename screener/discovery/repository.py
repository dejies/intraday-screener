"""SQL for the discovery events (with what followed) and the history of readings."""
from __future__ import annotations

import json
from datetime import datetime, timedelta

EV = ("day", "symbol", "direction", "stage", "at", "price", "score", "reasons", "parts", "last_price", "best_pct", "worst_pct")


class DiscoveryRepository:
    def __init__(self, store):
        self.store = store

    def save_events(self, events: list[dict]) -> None:
        if events:
            with self.store._lock, self.store.conn as c:
                c.executemany(f"INSERT INTO discovery_events ({', '.join(EV)}) VALUES ({', '.join('?' * len(EV))}) ON CONFLICT(day, symbol, direction, stage) DO UPDATE SET "
                              "last_price=excluded.last_price, best_pct=excluded.best_pct, worst_pct=excluded.worst_pct",
                              [tuple(json.dumps(e[k]) if k in ("reasons", "parts") else e[k] for k in EV) for e in events])

    def events(self, day: str) -> list[dict]:
        with self.store._lock:
            rows = self.store.conn.execute("SELECT * FROM discovery_events WHERE day = ? ORDER BY at", (day,)).fetchall()
        return [{**dict(r), "reasons": json.loads(r["reasons"] or "[]"), "parts": json.loads(r["parts"] or "{}")} for r in rows]

    def outcomes(self, today: str, days: int = 60) -> list[dict]:
        """How the finished days' finds went, per stage and direction, from the first price at that stage. (Moves in the direction are positive.)"""
        with self.store._lock:
            return [dict(r) for r in self.store.conn.execute(
                "SELECT stage, direction, COUNT(*) AS n, COUNT(DISTINCT day) AS days, AVG(best_pct) AS best, AVG(worst_pct) AS worst, AVG((last_price / price - 1) * 100 * CASE direction WHEN 'bullish' THEN 1 ELSE -1 END) AS close_pct, "
                "AVG(best_pct >= 2) * 100 AS reached_2 FROM discovery_events WHERE day < ? AND day >= date(?, ?) AND last_price > 0 GROUP BY stage, direction", (today, today, f"-{days} day"))]

    def save_history(self, rows: list[tuple]) -> None:
        with self.store._lock, self.store.conn as c:
            c.executemany("INSERT OR REPLACE INTO discovery_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)

    def history(self, symbol: str, limit: int = 160) -> list[dict]:
        with self.store._lock:
            rows = self.store.conn.execute("SELECT * FROM discovery_history WHERE symbol = ? ORDER BY ts DESC LIMIT ?", (symbol, limit)).fetchall()
        return [{k: r[k] for k in r.keys() if k != "parts"} for r in reversed(rows)]

    def prune(self, now: datetime) -> None:
        with self.store._lock, self.store.conn as c:
            c.execute("DELETE FROM discovery_history WHERE ts < ?", ((now - timedelta(days=30)).strftime("%Y-%m-%d"),))
            c.execute("DELETE FROM discovery_events WHERE day < ?", ((now - timedelta(days=365)).strftime("%Y-%m-%d"),))
