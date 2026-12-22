"""Each stock's price step, from Dhan's daily instrument list (data/scrip_master.csv, which the app downloads anyway);
NSE's price bands when the list or the stock is missing."""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from ..models import nse_tick

log = logging.getLogger(__name__)


class TickSizes:
    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self._ticks: dict[str, float] = {}
        self._mtime = None

    def load(self) -> None:
        """(Re)read the list when the file changed. Called on the worker thread."""
        try:
            mtime = self.path.stat().st_mtime if self.path else None
            if mtime is None or mtime == self._mtime:
                return
            cols = ["SEM_EXM_EXCH_ID", "SEM_SEGMENT", "SEM_TRADING_SYMBOL", "SEM_TICK_SIZE", "SEM_INSTRUMENT_NAME"]
            df = pd.read_csv(self.path, usecols=cols, dtype=str)
            df = df[(df["SEM_EXM_EXCH_ID"] == "NSE") & (df["SEM_SEGMENT"] == "E") & (df["SEM_INSTRUMENT_NAME"] == "EQUITY")]
            paise = pd.to_numeric(df["SEM_TICK_SIZE"], errors="coerce")
            self._ticks = {s: t / 100 for s, t in zip(df["SEM_TRADING_SYMBOL"], paise) if t and t > 0}
            self._mtime = mtime
        except (OSError, ValueError) as exc:
            log.warning("Risk levels: no tick sizes from %s (%s); using NSE's price bands", self.path, exc)
            self._mtime = None

    def tick(self, symbol: str, price: float) -> float:
        return self._ticks.get(symbol) or nse_tick(price)
