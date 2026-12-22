"""RiskManagementPlugin: what app.py creates and the API calls. Lifecycle: signal_scanner's controller (the same states,
one worker, thread-safe and idempotent), so there is one implementation of it in the app."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path

from ..engine import _clean
from ..signal_scanner.controller import IntradayScannerController, State
from ..signal_scanner.service import MarketData
from .config import RiskManagementConfig
from .engine import LevelsCalculator
from .services import RiskManagementService, TickSizes, TradeBook

log = logging.getLogger(__name__)


class RiskManagementPlugin:
    def __init__(self, engine, cfg, trades_path: Path | None = None, service_factory=None):
        self.engine, self.cfg = engine, cfg
        self.rcfg = RiskManagementConfig.from_cfg(cfg)
        self._on_setting = self.rcfg.enabled
        self.data = MarketData(engine)
        data_dir = getattr(cfg, "DATA_DIR", None)
        self.ticks = TickSizes(Path(data_dir) / "scrip_master.csv" if data_dir else None)
        self.book = TradeBook(trades_path)
        self._retained: dict | None = None                  # the last levels, shown as inactive while OFF
        self._ops = threading.RLock()
        self.controller = IntradayScannerController(service_factory or self._make_service, clock=self._now,
                                                    label="Risk levels", worker_name="risk-levels")

    def _now(self) -> datetime:
        try:
            return self.engine.client.now()
        except Exception:
            return datetime.now()

    def _make_service(self) -> RiskManagementService:
        bt = getattr(self.cfg, "BACKTEST", {}) or {}
        calc = LevelsCalculator(costs=bt.get("costs"), capital=bt.get("capital_per_trade", 100_000))
        return RiskManagementService(self.data, self.rcfg, calc, self.ticks, self.book)

    @property
    def available(self) -> bool:
        return getattr(self.engine, "store", None) is not None

    def persist_with(self, fn) -> None:
        self.controller._persist = fn

    def _synced(self) -> dict:
        self._on_setting = bool(getattr(self.cfg, "RISK_ENABLED", self.controller.enabled))
        return self.get_status()

    # ---------------------------------------------------------------- lifecycle
    def enable(self, persist: bool = True) -> dict:
        with self._ops:
            self.rcfg = RiskManagementConfig.from_cfg(self.cfg)
            self.controller.enable(persist=persist)
            return self._synced()

    def disable(self, persist: bool = True) -> dict:
        with self._ops:
            view = self.controller.view()
            if view is not None and self.controller.enabled:
                self._retained = {**view, "rev": view["rev"] + 1}
            self.controller.disable(persist=persist)
            return self._synced()

    def restart(self) -> dict:
        with self._ops:
            self.rcfg = RiskManagementConfig.from_cfg(self.cfg)
            self.controller.restart()
            return self._synced()

    def refresh(self) -> dict:
        svc = self.controller.service
        if svc is not None:
            svc.request_refresh()
        return self.get_status()

    def start_if_enabled(self) -> None:
        if self.rcfg.enabled:
            self.enable(persist=False)

    def shutdown(self) -> None:
        self.controller.shutdown()

    def config_changed(self) -> dict:
        """Settings changed: ON / OFF follows a change of that setting; everything else reaches the running worker."""
        with self._ops:
            new = RiskManagementConfig.from_cfg(self.cfg)
            old, self.rcfg = self.rcfg, new
            if new.enabled != self._on_setting:
                self._on_setting = new.enabled
                if new.enabled != self.controller.enabled:
                    return self.enable(persist=False) if new.enabled else self.disable(persist=False)
            svc = self.controller.service
            if svc is not None and new.changed(old):
                svc.apply_config(new)
            return self.get_status()

    # ---------------------------------------------------------------- entered trades
    def _running(self) -> RiskManagementService:
        svc = self.controller.service
        if svc is None or self.controller.state != State.RUNNING:
            raise ValueError("the stop-loss / target levels are off")
        return svc

    def enter(self, symbol: str, price: float | None = None) -> dict:
        return _clean(self._running().enter(symbol, price))

    def exit(self, symbol: str) -> dict:
        return {"symbol": symbol, "removed": self._running().exit(symbol)}

    # ---------------------------------------------------------------- reading
    def get_status(self) -> dict:
        st = self.controller.get_status()
        st["available"] = self.available
        if not self.available:
            st["reason"] = "the levels need the candle database (the app was started with --no-db)"
        st["config"] = self.rcfg.public()
        return _clean(st)

    def view(self, since: int | None = None) -> dict:
        """The rows changed after revision `since` (all of them without it), and the symbols that have levels.
        `active` false: the module is off or failed, so the rows are its last ones, for reference only."""
        status = self.get_status()
        live = self.controller.service is not None
        snap = self.controller.view() if live else (self._retained or self.controller.view())
        if not live and self.controller.state == State.ERROR:
            snap = self.controller.view() or self._retained
        if snap is None:
            return {"rev": 0, "active": live, "rows": {}, "symbols": [], "status": status}
        rows = {s: r for s, r in snap["rows"].items() if since is None or r["rev"] > since}
        return _clean({"rev": snap["rev"], "active": live, "rows": rows, "symbols": sorted(snap["rows"]), "status": status})
