"""Trades you marked as entered: their levels are frozen, and the stop can only ever move towards the price.

A note you make in the dashboard - not a broker position, and nothing is sent to the exchange. Kept for the day in a
small JSON file, so a restart doesn't forget a stop.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import fields, replace
from datetime import date
from pathlib import Path

from ..models import Side, TradeLevels, TradeStatus, tighten_only

log = logging.getLogger(__name__)


class TradeBook:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._day: date | None = None
        self._trades: dict[str, TradeLevels] = {}

    def roll(self, day: date) -> None:
        """Start of the day's work: load today's entries, drop another day's."""
        with self._lock:
            if day == self._day:
                return
            self._day, self._trades = day, {}
            if self.path is None or not self.path.exists():
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("day") == day.isoformat():
                    known = {f.name for f in fields(TradeLevels)}
                    for d in data["trades"]:
                        d = {k: v for k, v in d.items() if k in known}
                        d.update(status=TradeStatus(d["status"]), explanation=tuple(d.get("explanation") or ()))
                        self._trades[d["symbol"]] = TradeLevels(**d)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log.warning("Risk levels: %s could not be read: %s", self.path, exc)

    def all(self) -> dict[str, TradeLevels]:
        with self._lock:
            return dict(self._trades)

    def enter(self, lv: TradeLevels, price: float | None = None) -> TradeLevels:
        if lv.status is not TradeStatus.VALID:
            raise ValueError("only a stock with VALID levels can be marked as entered")
        side, entry = Side(lv.side), float(price or lv.entry)
        risk, reward = (entry - lv.stop) * side.sign, (lv.target1 - entry) * side.sign
        if risk <= 0 or reward <= 0:
            raise ValueError(f"the entry must lie between the stop {lv.stop:.2f} and the target {lv.target1:.2f}")
        t = replace(lv, entry=entry, risk=round(risk, 4), reward=round(reward, 4), rrr=round(reward / risk, 2),
                    net_rrr=None if price else lv.net_rrr, sl_distance_pct=round(risk / entry * 100, 3), entered=True,
                    explanation=(*lv.explanation, "Marked as entered: these levels are frozen and the stop never moves away"))
        with self._lock:
            self._trades[lv.symbol] = t
            self._save()
        return t

    def exit(self, symbol: str) -> bool:
        with self._lock:
            found = self._trades.pop(symbol, None) is not None
            if found:
                self._save()
            return found

    def trail(self, symbol: str, proposed: float) -> TradeLevels | None:
        """A newly calculated stop for an entered trade: taken only if it is tighter."""
        with self._lock:
            t = self._trades.get(symbol)
            if t is None:
                return None
            side = Side(t.side)
            stop = tighten_only(side, t.stop, proposed)
            if stop != t.stop:
                risk = (t.entry - stop) * side.sign
                t = replace(t, stop=stop, risk=round(max(0.0, risk), 4), sl_distance_pct=round(risk / t.entry * 100, 3),
                            rrr=round(t.reward / risk, 2) if risk > 1e-9 else None, net_rrr=None)
                self._trades[symbol] = t
                self._save()
            return t

    def _save(self) -> None:
        if self.path is None or self._day is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"day": self._day.isoformat(), "trades": [t.as_dict() for t in self._trades.values()]}),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.exception("Risk levels: the entered trades could not be saved")
