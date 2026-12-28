"""SetupRepository: the only place with SQL for the trade setups (tables created by screener/store.py, v14).

trading_signals      one row per setup, updated as it develops; the unique index refuses the same confirmed signal twice
trade_records        one row per entered trade
trade_state_history  every change of state, append-only
strategy_performance a view over the finished trades
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from .models import Setup


def _t(x) -> str | None:
    return x.strftime("%Y-%m-%d %H:%M:%S") if isinstance(x, datetime) else x


def _json(x) -> str:
    return json.dumps(x, default=lambda v: v.isoformat() if isinstance(v, datetime) else float(v) if hasattr(v, "__float__") else str(v))


class SetupRepository:
    def __init__(self, store):
        self.store = store
        self._written: dict[int, int] = {}                  # setup id -> history rows saved

    def save(self, setups: list[Setup]) -> list[Setup]:
        """Insert or update all in one transaction. Returns the ones refused as duplicates (saved before)."""
        dup, counts = [], {}
        if not setups:
            return dup
        with self.store._lock, self.store.conn as c:
            for s in setups:
                t = (list(s.targets) + [None] * 3)[:3]
                vals = [s.day, s.symbol, s.security_id, s.strategy, s.direction, _t(s.candle), s.state.value, s.reason, s.confidence, s.signal_price,
                        s.planned_entry, s.trigger, s.stop, *t, _t(s.created), _t(s.updated)]
                try:
                    if s.id is None:
                        cur = c.execute("INSERT INTO trading_signals (day, symbol, security_id, strategy, direction, candle, state, reason, confidence, "
                                        "signal_price, planned_entry, trigger_price, stop, target1, target2, target3, created_at, updated_at, data) "
                                        f"VALUES ({', '.join('?' * 19)})", [*vals, "{}"])
                        s.id = cur.lastrowid
                        c.execute("UPDATE trading_signals SET data = ? WHERE id = ?", (_json(s.data()), s.id))
                    else:
                        c.execute("UPDATE trading_signals SET day=?, symbol=?, security_id=?, strategy=?, direction=?, candle=?, state=?, reason=?, confidence=?, "
                                  "signal_price=?, planned_entry=?, trigger_price=?, stop=?, target1=?, target2=?, target3=?, created_at=?, updated_at=?, data=? WHERE id=?",
                                  [*vals, _json(s.data()), s.id])
                except sqlite3.IntegrityError:
                    dup.append(s)
                    continue
                done = self._written.get(s.id, 0)
                c.executemany("INSERT OR IGNORE INTO trade_state_history (signal_id, seq, from_state, to_state, at, reason, price) VALUES (?, ?, ?, ?, ?, ?, ?)",
                              [(s.id, n, h["from"], h["to"], _t(h["at"]), h["reason"], h["price"]) for n, h in enumerate(s.history) if n >= done])
                counts[s.id] = len(s.history)
                if s.entry is not None:
                    c.execute("INSERT OR REPLACE INTO trade_records (signal_id, day, symbol, strategy, direction, entry_kind, entry_time, entry_price, first_stop, stop, "
                              f"target1, target2, target3, exits, exit_time, exit_reason, result_r, net_pct) VALUES ({', '.join('?' * 18)})",
                              [s.id, s.day, s.symbol, s.strategy, s.direction, s.entry_kind, _t(s.entry_time), s.entry, s.first_stop, s.stop, *t,
                               _json(s.exits), _t(s.exit_time), s.exit_reason or None, s.r, s.net_pct])
        self._written.update(counts)
        return dup

    def load(self, day: str) -> list[Setup]:
        """The day's setups, and any older one that never finished (the app was closed)."""
        with self.store._lock:
            rows = self.store.conn.execute("SELECT id, data FROM trading_signals WHERE day = ? OR state NOT IN ('EXPIRED', 'MISSED', 'CANCELLED', 'CLOSED') ORDER BY id",
                                           (day,)).fetchall()
        out = []
        for r in rows:
            s = Setup.from_data(json.loads(r["data"]))
            s.id = r["id"]
            self._written[s.id] = len(s.history)
            out.append(s)
        return out

    def history(self, day: str | None = None, limit: int = 300) -> list[dict]:
        sql = "SELECT s.*, t.entry_time, t.entry_price, t.exit_time, t.exit_reason, t.result_r, t.net_pct FROM trading_signals s LEFT JOIN trade_records t ON t.signal_id = s.id WHERE s.planned_entry IS NOT NULL"
        with self.store._lock:
            rows = self.store.conn.execute(sql + (" AND s.day = ?" if day else "") + " ORDER BY s.id DESC LIMIT ?", ([day] if day else []) + [limit]).fetchall()
        return [{k: r[k] for k in r.keys() if k != "data"} for r in rows]

    def states(self, signal_id: int) -> list[dict]:
        with self.store._lock:
            return [dict(r) for r in self.store.conn.execute("SELECT * FROM trade_state_history WHERE signal_id = ? ORDER BY seq", (signal_id,))]

    def performance(self) -> list[dict]:
        with self.store._lock:
            return [dict(r) for r in self.store.conn.execute("SELECT * FROM strategy_performance ORDER BY strategy, direction")]
