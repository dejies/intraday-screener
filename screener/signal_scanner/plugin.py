"""IntradayScannerPlugin: what app.py creates and the API calls - the controller, the repository and the wiring.

    plugin = IntradayScannerPlugin(engine, cfg, history_client_fn=..., persist_enabled=...)
    plugin.start_if_enabled()            # at app start: ON only if it was left ON (Settings / data/settings.json)
    plugin.enable() / disable() / start() / stop() / restart() / refresh()
    plugin.get_status() / view(rev) / history(...)
    plugin.config_changed()              # after Settings changed: live, or a restart of the scanner only
    plugin.shutdown()                    # the app is closing

The plugin holds no reference into the engine's internals beyond `MarketData` (read-only), so the app works the
same with the scanner off, stopped, failed or absent.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Callable

from ..engine import _clean          # strict JSON: NaN / inf -> null, numpy and dates -> plain values
from .config import IntradayScannerConfig
from .controller import IntradayScannerController, State
from .repository import IntradaySignalRepository
from .service import LISTS, IntradayScannerService, MarketData

log = logging.getLogger(__name__)


class IntradayScannerPlugin:
    name = "Intraday signal scanner"

    def __init__(self, engine, cfg, history_client_fn: Callable[[], object] | None = None,
                 persist_enabled: Callable[[bool], None] | None = None, service_factory=None,
                 index_downloader=None, sources_dir=None):
        self.engine, self.cfg = engine, cfg
        self.scfg = IntradayScannerConfig.from_cfg(cfg)
        self._on_setting = self.scfg.enabled        # SIGNAL_SCANNER_ENABLED as last seen (config_changed acts on a change)
        self.data = MarketData(engine)
        self.repo = IntradaySignalRepository(getattr(engine, "store", None), now_fn=self._now)
        self._history_client_fn = history_client_fn
        self._history_client = None
        self._client_lock = threading.Lock()
        self.index_downloader = index_downloader
        self.sources_dir = sources_dir
        self.controller = IntradayScannerController(service_factory or self._make_service, persist_enabled,
                                                    clock=self._now)

    def persist_with(self, fn: Callable[[bool], None] | None) -> None:
        """How ON / OFF is saved (app.py: like any setting, in data/settings.json)."""
        self.controller._persist = fn

    def _synced(self, _status: dict | None = None) -> dict:
        """After a switch from the window or the header: the saved setting as it is now (persist_with saved it),
        and the full status (with the config and availability, as get_status)."""
        self._on_setting = bool(getattr(self.cfg, "SIGNAL_SCANNER_ENABLED", self.controller.enabled))
        return self.get_status()

    def _now(self) -> datetime:
        try:
            return self.engine.client.now()
        except Exception:
            return datetime.now()

    @property
    def available(self) -> bool:
        return getattr(self.engine, "store", None) is not None

    def _make_service(self) -> IntradayScannerService:
        client = None
        if self.scfg.fetch_history and self._history_client_fn is not None:
            with self._client_lock:
                if self._history_client is None:
                    self._history_client = self._history_client_fn()
                client = self._history_client
        return IntradayScannerService(self.data, self.cfg, self.scfg, self.repo, history_client=client,
                                      sources_dir=self.sources_dir, index_downloader=self.index_downloader)

    # ---------------------------------------------------------------- lifecycle (thread-safe, idempotent)
    def enable(self) -> dict:
        self.scfg = IntradayScannerConfig.from_cfg(self.cfg)
        return self._synced(self.controller.enable())

    def disable(self) -> dict:
        return self._synced(self.controller.disable())

    def start(self) -> dict:                       # on a scanner that is OFF, this switches it ON (and saves that)
        self.scfg = IntradayScannerConfig.from_cfg(self.cfg)
        return self._synced(self.controller.start())

    def stop(self) -> dict:
        self.controller.stop()
        return self.get_status()

    def restart(self) -> dict:
        self.scfg = IntradayScannerConfig.from_cfg(self.cfg)
        return self._synced(self.controller.restart())

    def refresh(self) -> dict:
        svc = self.controller.service
        if svc is not None:
            svc.request_refresh()
        return self.get_status()

    def shutdown(self) -> None:
        self.controller.shutdown()

    def start_if_enabled(self) -> None:
        if self.scfg.enabled:
            self.controller.enable(persist=False)

    def config_changed(self) -> dict:
        """Settings changed: switch on / off when that setting changed, restart the scanner for a new universe,
        timeframes or history fetch, otherwise hand the new thresholds to the running worker. The app is never
        restarted. (ON / OFF follows a *change* of the setting only, so a switch that couldn't be saved is never
        undone by an unrelated settings change.)"""
        new = IntradayScannerConfig.from_cfg(self.cfg)
        old, self.scfg = self.scfg, new
        state = self.controller.state
        if new.enabled != self._on_setting:
            self._on_setting = new.enabled
            if new.enabled != self.controller.enabled:
                if new.enabled:
                    self.controller.enable(persist=False)
                else:
                    self.controller.disable(persist=False)
                return self.get_status()
        if state in (State.RUNNING, State.INITIALIZING) and new.needs_restart(old):
            log.info("Signal scanner: %s changed, restarting the scanner", ", ".join(sorted(new.changed(old))))
            self.controller.restart()
            return self.get_status()
        svc = self.controller.service
        if svc is not None and new.changed(old):
            svc.apply_config(new)
        return self.get_status()

    # ---------------------------------------------------------------- reading
    def get_status(self) -> dict:
        st = self.controller.get_status()
        st["available"] = self.available
        if not self.available:
            st["reason"] = "the signal scanner needs the candle database (the app was started with --no-db)"
        st["config"] = self.scfg.public()
        return _clean(st)

    def brief(self) -> dict:
        st = self.controller.get_status()
        return {"state": st["state"], "enabled": st["enabled"], "counts": st.get("counts") or {},
                "error": st.get("error")}

    def view(self, rev: int | None = None) -> dict:
        status = self.get_status()
        snap = self.controller.view()
        if snap is None:
            return {"rev": 0, "status": status, "lists": {k: [] for k in LISTS}}
        if rev is not None and rev == snap.get("rev") and self.controller.service is not None:
            return {"rev": rev, "unchanged": True, "status": status}
        return _clean({**snap, "status": status, "stale": self.controller.service is None})

    def history(self, day: str | None = None, direction: str | None = None, symbol: str | None = None,
                limit: int = 500) -> dict:
        return _clean({"signals": self.repo.history(day, direction, symbol, limit), "days": self.repo.days()})
