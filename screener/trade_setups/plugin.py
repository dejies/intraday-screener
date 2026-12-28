"""TradeSetupsPlugin: what app.py creates and the API calls. Lifecycle: signal_scanner's controller, as for the other plugins."""
from __future__ import annotations

import threading
from datetime import datetime

from ..engine import _clean
from ..signal_scanner.controller import IntradayScannerController
from ..signal_scanner.service import MarketData
from ..ticks import TickSizes
from .config import STRATEGIES, SetupsConfig
from .repository import SetupRepository
from .service import SetupService


class TradeSetupsPlugin:
    def __init__(self, engine, cfg, service_factory=None):
        self.engine, self.cfg = engine, cfg
        self.scfg = SetupsConfig.from_cfg(cfg)
        self._on_setting = self.scfg.enabled
        self.data = MarketData(engine)
        self.repo = SetupRepository(self.data.store) if self.available else None
        self._ops = threading.RLock()
        self.controller = IntradayScannerController(service_factory or self._make_service, clock=self._now, label="Trade setups", worker_name="trade-setups")

    def _now(self) -> datetime:
        try:
            return self.engine.client.now()
        except Exception:
            return datetime.now()

    def _make_service(self) -> SetupService:
        bt = getattr(self.cfg, "BACKTEST", {}) or {}
        return SetupService(self.data, self.cfg, self.scfg, self.repo, getattr(self.engine, "ticks", None) or TickSizes(None), bt.get("costs"), bt.get("capital_per_trade", 100_000))

    @property
    def available(self) -> bool:
        return getattr(self.engine, "store", None) is not None

    def persist_with(self, fn) -> None:
        self.controller._persist = fn

    def _synced(self) -> dict:
        self._on_setting = bool(getattr(self.cfg, "SETUPS_ENABLED", self.controller.enabled))
        return self.get_status()

    def enable(self, persist: bool = True) -> dict:
        with self._ops:
            self.scfg = SetupsConfig.from_cfg(self.cfg)
            self.controller.enable(persist=persist)
            return self._synced()

    def disable(self, persist: bool = True) -> dict:
        with self._ops:
            self.controller.disable(persist=persist)
            return self._synced()

    def restart(self) -> dict:
        with self._ops:
            self.scfg = SetupsConfig.from_cfg(self.cfg)
            self.controller.restart()
            return self._synced()

    def start_if_enabled(self) -> None:
        if self.scfg.enabled and self.available:
            self.enable(persist=False)

    def shutdown(self) -> None:
        self.controller.shutdown()

    def config_changed(self) -> dict:
        with self._ops:
            old, self.scfg = self.scfg, SetupsConfig.from_cfg(self.cfg)
            if self.scfg.enabled != self._on_setting:
                self._on_setting = self.scfg.enabled
                if self.scfg.enabled != self.controller.enabled:
                    return self.enable(persist=False) if self.scfg.enabled else self.disable(persist=False)
            svc = self.controller.service
            if svc is not None and self.scfg != old:
                svc.apply_config(self.scfg)
            return self.get_status()

    # ---------------------------------------------------------------- reading
    def get_status(self) -> dict:
        st = self.controller.get_status()
        st["available"] = self.available
        if not self.available:
            st["reason"] = "the trade setups need the candle database (the app was started with --no-db)"
        st["strategies"] = {k: {"name": n, "enabled": self.scfg.strategies[k].enabled, "rvol_min": self.scfg.strategies[k].rvol_min, "direction": self.scfg.strategies[k].direction} for k, n in STRATEGIES.items()}
        return _clean(st)

    def view(self, since: int | None = None) -> dict:
        """The rows changed after `since` (all without it) and the keys that exist."""
        snap = self.controller.view() if self.controller.service is not None else None
        snap = snap or {"rev": 0, "rows": {}}
        return _clean({"rev": snap["rev"], "rows": {k: r for k, r in snap["rows"].items() if since is None or r["rev"] > since}, "keys": list(snap["rows"]), "status": self.get_status()})

    def why(self, symbol: str) -> dict:
        svc = self.controller.service
        return _clean({"symbol": symbol, **(svc.why(symbol) if svc is not None else {})})

    def history(self, day: str | None = None) -> dict:
        return _clean({"rows": self.repo.history(day) if self.repo else [], "performance": self.repo.performance() if self.repo else []})
