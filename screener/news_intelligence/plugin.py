"""NewsIntelligencePlugin: what app.py creates and the API calls. One switch (NEWS_ENABLED) for collecting, analysing and
alerting; the lifecycle is the signal scanner's controller (one worker, thread-safe, idempotent)."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path

from ..engine import _clean
from ..signal_scanner.controller import IntradayScannerController
from ..store import MarketStore
from .config import NewsIntelligenceConfig
from .repository import NewsRepository
from .service import NewsIntelligenceService
from .stock_mapping.company_relationships import CompanyRelationships

log = logging.getLogger(__name__)


class NewsIntelligencePlugin:
    def __init__(self, engine, cfg, news, listing=None, announce=None, store=None):
        self.engine, self.cfg, self.news, self.announce = engine, cfg, news, announce
        self.ncfg = NewsIntelligenceConfig.from_cfg(cfg)
        self._on_setting = self.ncfg.enabled
        self.repo = NewsRepository(store or getattr(engine, "store", None) or MarketStore(":memory:"))
        self.db = CompanyRelationships(getattr(cfg, "NEWS_COMPANIES_FILE", None), listing.rows if listing else {}, self.repo)
        self._ops = threading.RLock()
        self._last: NewsIntelligenceService | None = None    # the last service: its events stay readable while OFF
        self.controller = IntradayScannerController(self._make_service, clock=self._now, label="News intelligence", worker_name="news-intelligence")

    def _now(self) -> datetime:
        return self.news.now()

    def set_listing(self, listing) -> None:
        self.db.set_listing(listing.rows)

    def persist_with(self, fn) -> None:
        self.controller._persist = fn

    def _rows(self) -> dict[str, dict]:
        with self.engine.lock:
            return {r["symbol"]: r for r in self.engine.rows}

    def _filings(self, symbol: str) -> list[dict]:
        a = self.announce
        if a is None:
            return []
        with a._data:
            return [dict(x) for x in a.items.values() if x["symbol"] == symbol]

    def _make_service(self) -> NewsIntelligenceService:
        self._last = NewsIntelligenceService(self.ncfg, self.news, self.repo, self.db, self._rows, self._now, self._filings)
        return self._last

    # ---------------------------------------------------------------- lifecycle
    def _synced(self) -> dict:
        self._on_setting = bool(getattr(self.cfg, "NEWS_ENABLED", self.controller.enabled))
        return self.get_status()

    def enable(self, persist: bool = True) -> dict:
        with self._ops:
            self.ncfg = NewsIntelligenceConfig.from_cfg(self.cfg)
            self.controller.enable(persist=persist)
            return self._synced()

    def disable(self, persist: bool = True) -> dict:
        with self._ops:
            self.controller.disable(persist=persist)
            return self._synced()

    def restart(self) -> dict:
        with self._ops:
            self.ncfg = NewsIntelligenceConfig.from_cfg(self.cfg)
            self.controller.restart()
            return self._synced()

    def start_if_enabled(self) -> None:
        if self.ncfg.enabled:
            self.enable(persist=False)

    def shutdown(self) -> None:
        self.controller.shutdown()

    def config_changed(self) -> dict:
        with self._ops:
            old, self.ncfg = self.ncfg, NewsIntelligenceConfig.from_cfg(self.cfg)
            if self.ncfg.enabled != self._on_setting:
                self._on_setting = self.ncfg.enabled
                if self.ncfg.enabled != self.controller.enabled:
                    return self.enable(persist=False) if self.ncfg.enabled else self.disable(persist=False)
            svc = self.controller.service
            if svc is not None and self.ncfg != old:
                svc.apply_config(self.ncfg)
            return self.get_status()

    # ---------------------------------------------------------------- actions of the page
    def _reader(self) -> NewsIntelligenceService:
        """The running service; while OFF the last one, or one made only to read what is stored."""
        svc = self.controller.service or self._last
        if svc is None:
            with self._ops:
                if self._last is None:
                    svc = self._make_service()
                    svc.initialize(threading.Event())
                    svc.close()
                svc = self._last
        return svc

    def mark_read(self, ids: list[int] | None = None) -> dict:
        return {"marked": self._reader().mark(ids), "unread": self.repo.unread()}

    def clear_old(self) -> dict:
        return {"cleared": self._reader().clear_old(), "unread": self.repo.unread()}

    # ---------------------------------------------------------------- reading
    def get_status(self) -> dict:
        st = self.controller.get_status()
        st.update(unread=self.repo.unread(), read_policy=self.ncfg.read_policy, icon_place=self.ncfg.icon_place, poll_minutes=self.news.poll_minutes(),
                  last_fetch=self.news.last_fetch.strftime("%Y-%m-%d %H:%M:%S") if self.news.last_fetch else None, sources_error=self.news.file_error,
                  config={"alert_min_priority": self.ncfg.alert_min_priority, "alert_min_relevance": self.ncfg.alert_min_relevance},
                  errors_in_file=list(self.db.errors))
        return _clean(st)

    def view(self, rev: int | None = None) -> dict:
        svc, status = self._reader(), self.get_status()
        if rev is not None and rev == svc.rev:
            return {"rev": rev, "unchanged": True, "status": status}
        return _clean({**svc.snapshot(), "now": self._now().strftime("%Y-%m-%d %H:%M:%S"), "status": status})

    def brief(self) -> dict:
        """In every dashboard snapshot: the icon's badge."""
        svc = self.controller.service
        return {**self.news.brief(), "unread": self.repo.unread(), "on": self.controller.enabled, "rev": svc.rev if svc else 0,
                "place": self.ncfg.icon_place, "latest": max((int(a["updated"].timestamp()) for a in (svc.alerts.values() if svc else ()) if not a["read"]), default=0)}
