"""NSE price steps (tick sizes), for the chart's stop / target calculator and the stop-loss / target levels plugin.

Each stock's step comes from Dhan's daily instrument list (data/scrip_master.csv, which the app downloads anyway);
NSE's price bands are used when the list or the stock is missing.
"""
from __future__ import annotations

import logging
import math
import threading
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

TICK_BANDS = ((250, 0.01), (1000, 0.05), (5000, 0.10), (10000, 0.50), (20000, 1.00))
TOP_TICK = 5.00


def nse_tick(price: float) -> float:
    for limit, tick in TICK_BANDS:
        if price < limit:
            return tick
    return TOP_TICK


def round_to_tick(price: float, tick: float, mode: str = "nearest") -> float:
    """A multiple of `tick`: "down", "up" or "nearest". (The epsilon keeps 100.05 / 0.05 = 2000.9999 a multiple.)"""
    if not (tick and tick > 0) or not math.isfinite(price):
        return price
    q = price / tick
    n = math.floor(q + 1e-6) if mode == "down" else math.ceil(q - 1e-6) if mode == "up" else math.floor(q + 0.5)
    return round(n * tick, 4)


class TickSizes:
    _cache: dict[tuple, dict[str, float]] = {}             # (path, mtime) -> ticks: the 27 MB list is read once a day
    _lock = threading.Lock()

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self._ticks: dict[str, float] = {}
        self._warned = False

    def load(self) -> None:
        """(Re)read the list when the file changed."""
        try:
            if self.path is None:
                return
            key = (str(self.path), self.path.stat().st_mtime)
            with self._lock:
                if key not in self._cache:
                    ticks = self._read(self.path)
                    for old in [k for k in self._cache if k[0] == key[0]]:
                        del self._cache[old]
                    self._cache[key] = ticks
                self._ticks = self._cache[key]
        except (OSError, ValueError) as exc:
            if not self._warned:
                self._warned = True
                log.warning("No tick sizes from %s (%s); using NSE's price bands", self.path, exc)

    @staticmethod
    def _read(path: Path) -> dict[str, float]:
        cols = ["SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_TRADING_SYMBOL", "SEM_TICK_SIZE", "SEM_INSTRUMENT_NAME"]
        df = pd.read_csv(path, usecols=cols, dtype=str)
        df = df[(df["SEM_EXM_EXCH_ID"] == "NSE") & (df["SEM_SEGMENT"] == "E") & (df["SEM_INSTRUMENT_NAME"] == "EQUITY")]
        paise = pd.to_numeric(df["SEM_TICK_SIZE"], errors="coerce")
        return {s: t / 100 for s, t in zip(df["SEM_TRADING_SYMBOL"], paise) if t and t > 0}

    def listed(self, symbol: str) -> float | None:
        return self._ticks.get(symbol)

    def tick(self, symbol: str, price: float) -> float:
        return self._ticks.get(symbol) or nse_tick(price)
