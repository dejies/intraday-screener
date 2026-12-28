"""DiscoveryPlugin: what app.py creates and the API calls. Lifecycle: signal_scanner's controller, as for the other plugins."""
from __future__ import annotations

import threading
from datetime import date, datetime
from pathlib import Path

from ..engine import _clean
from ..signal_scanner.controller import IntradayScannerController
from ..signal_scanner.service import MarketData
from .catalysts import CatalystBook
from .config import SIGNALS, STAGES, UNIVERSES, DiscoveryConfig
from .delivery import DeliveryStore
from .repository import DiscoveryRepository
from .service import DiscoveryService
from .watch_alerts import DEFAULTS, RULES


class FeedData(MarketData):
    """The rows with the feed's waiting buy / sell quantities, where there is a live feed."""

    def rows(self) -> dict[str, dict]:
        rows, feed = super().rows(), getattr(self.engine, "feed", None)
        if feed is None or not hasattr(feed, "snapshot"):
            return rows
        q, ids = feed.snapshot(), self.ids()
        for s, r in rows.items():
            x = q.get(("NSE_EQ", ids.get(s)))
            if x and x.get("buy_qty"):
                rows[s] = {**r, "buy_qty": x["buy_qty"], "sell_qty": x.get("sell_qty")}
        return rows


class DiscoveryPlugin:
    def __init__(self, engine, cfg, announce=None, newsintel=None, results=None, watch=None, setups=None, http=None, service_factory=None):
        self.engine, self.cfg, self.newsintel, self.results, self.watch, self.setups = engine, cfg, newsintel, results, watch, setups
        self.dcfg = DiscoveryConfig.from_cfg(cfg)
        self._on_setting = self.dcfg.enabled
        self.data = FeedData(engine)
        self.repo = DiscoveryRepository(self.data.store) if self.available else None
        self.delivery = DeliveryStore(cfg, self.data.store, http) if self.available and getattr(cfg, "DELIVERY_ENABLED", True) else None
        self.catalysts = CatalystBook(self.dcfg, announce, self._news, results)
        self._ops = threading.RLock()
        self.controller = IntradayScannerController(service_factory or self._make_service, clock=self._now, label="Stock Discovery", worker_name="stock-discovery")

    def _now(self) -> datetime:
        try:
            return self.engine.client.now()
        except Exception:
            return datetime.now()

    def _news(self) -> dict | None:
        svc = self.newsintel.controller.service if self.newsintel is not None else None
        return svc.snapshot() if svc is not None else None

    def _setup_rows(self) -> dict:
        svc = self.setups.controller.service if self.setups is not None else None
        return svc.snapshot()["rows"] if svc is not None else {}

    def _indices(self, names):
        from ..signal_scanner.universe import load_indices
        return load_indices(names, Path(getattr(self.cfg, "DATA_DIR", "data")) / "sources")

    def _make_service(self) -> DiscoveryService:
        return DiscoveryService(self.data, self.cfg, self.dcfg, self.repo, self.catalysts, self.results, self.delivery, self.watch, self._setup_rows, self._indices)

    @property
    def available(self) -> bool:
        return getattr(self.engine, "store", None) is not None

    def persist_with(self, fn) -> None:
        self.controller._persist = fn

    def _synced(self) -> dict:
        self._on_setting = bool(getattr(self.cfg, "DISCOVERY_ENABLED", self.controller.enabled))
        return self.get_status()

    def enable(self, persist: bool = True) -> dict:
        with self._ops:
            self.dcfg = self.catalysts.cfg = DiscoveryConfig.from_cfg(self.cfg)
            self.controller.enable(persist=persist)
            return self._synced()

    def disable(self, persist: bool = True) -> dict:
        with self._ops:
            self.controller.disable(persist=persist)
            return self._synced()

    def restart(self) -> dict:
        with self._ops:
            self.dcfg = self.catalysts.cfg = DiscoveryConfig.from_cfg(self.cfg)
            self.controller.restart()
            return self._synced()

    def start_if_enabled(self) -> None:
        if self.dcfg.enabled and self.available:
            self.enable(persist=False)

    def shutdown(self) -> None:
        self.controller.shutdown()

    def config_changed(self) -> dict:
        with self._ops:
            old, self.dcfg = self.dcfg, DiscoveryConfig.from_cfg(self.cfg)
            if self.dcfg.enabled != self._on_setting:
                self._on_setting = self.dcfg.enabled
                if self.dcfg.enabled != self.controller.enabled:
                    return self.enable(persist=False) if self.dcfg.enabled else self.disable(persist=False)
            svc = self.controller.service
            if svc is not None and self.dcfg != old:
                svc.apply_config(self.dcfg)
            return self.get_status()

    # ---------------------------------------------------------------- reading
    def get_status(self) -> dict:
        st = self.controller.get_status()
        st["available"] = self.available
        if not self.available:
            st["reason"] = "Stock Discovery needs the candle database (the app was started with --no-db)"
        st.update(signals={k: {"name": n, "enabled": self.dcfg.signals[k], "weight": self.dcfg.weights[k]} for k, n in SIGNALS.items()}, stages=STAGES, universe=self.dcfg.universe, universes=list(UNIVERSES),
                  setups_on=bool(self.setups is not None and self.setups.controller.service is not None), news_on=bool(self.newsintel is not None and self.newsintel.controller.service is not None),
                  results=self.results.status() if self.results else None)
        return _clean(st)

    def view(self, since: int | None = None) -> dict:
        svc = self.controller.service
        snap = svc.snapshot() if svc is not None else {"rev": 0, "rows": {}}
        return _clean({"rev": snap["rev"], "rows": {k: r for k, r in snap["rows"].items() if since is None or r["rev"] > since}, "keys": list(snap["rows"]), "status": self.get_status()})

    @staticmethod
    def _public(c: dict) -> dict:
        return {**{k: v for k, v in c.items() if k != "filing"}, "published": c["published"].strftime("%Y-%m-%d %H:%M")}

    def news(self) -> list[dict]:
        svc = self.controller.service
        with (svc._lock if svc is not None else threading.Lock()):
            items = [c for l in (svc.news if svc is not None else {}).values() for c in l]      # noqa: E741
        rows = getattr(getattr(self.watch, "listing", None), "rows", None) or {}
        return _clean([{**self._public(c), "company": (rows.get(c["symbol"]) or {}).get("company"), "sector": (rows.get(c["symbol"]) or {}).get("sector")} for c in sorted(items, key=lambda c: c["published"], reverse=True)[:500]])

    def stock(self, sym: str) -> dict:
        svc, row = self.controller.service, self.data.rows().get(sym) or {}
        live = svc.snapshot()["rows"].get(sym) if svc is not None else None
        keep = ("ltp", "chg_pct", "vwap", "vwap_dist_pct", "macd", "macd_signal", "macd_hist", "macd_state", "rsi", "adx", "plus_di", "minus_di", "adx_rising", "rvol", "candle_rvol", "bar_rvol", "ema9", "ema20", "ema50", "ema200", "ema_stack",
                "or_high", "or_low", "pdh", "pdl", "pdc", "w52_high", "w52_low", "avg_turnover_cr", "ret", "vs_sector", "sector", "company", "industry")
        r = self.results
        return _clean({"symbol": sym, "row": {k: row.get(k) for k in keep}, "discovery": live, "catalysts": [self._public(c) for c in (svc.news.get(sym, []) if svc is not None else [])],
                       "results": r.detail(sym) if r else None, "history": self.repo.history(sym) if self.repo else [], "delivery": self.delivery.history(sym) if self.delivery else [],
                       "delivery_stats": self.delivery.stats(self._now().date()).get(sym) if self.delivery else None, "watch": self.watch.extras(sym) if self.watch else None})

    def outcomes(self, day: str | None = None) -> dict:
        today = str(self._now().date())
        return _clean({"events": self.repo.events(day or today) if self.repo else [], "summary": self.repo.outcomes(today) if self.repo else [], "day": day or today})

    def watchlist(self) -> list[dict]:
        """My watchlist with the discovery columns."""
        if self.watch is None:
            return []
        svc, rows, out = self.controller.service, self.data.rows(), []
        snap = svc.snapshot()["rows"] if svc is not None else {}
        for sym in self.watch.symbols():
            v, r = snap.get(sym) or {}, rows.get(sym) or {}
            x = self.results.latest(sym) if self.results else None
            res = self.results._row(x) if x else {}
            meta = (getattr(self.watch.listing, "rows", None) or {}).get(sym, {})
            out.append({"symbol": sym, "company": meta.get("company"), "sector": meta.get("sector"), **self.watch.extras(sym), "scanned": sym in rows, "ltp": r.get("ltp"), "chg_pct": r.get("chg_pct"), "score": v.get("score"), "label": v.get("label"),
                        "direction": v.get("direction"), "stage": v.get("stage"), "catalyst": v.get("catalyst"), "rvol": r.get("rvol"), "rs_nifty": r.get("rs"), "rs_sector": (r.get("vs_sector") or {}).get("day"), "adx": r.get("adx"),
                        "breakout": v.get("breakout") or "", "result": res.get("period"), "revenue_yoy": res.get("revenue_yoy"), "pat_yoy": res.get("pat_yoy"), "verdict": (res.get("verdict") or {}).get("direction")})
        return _clean(out)

    def alert_rules(self) -> dict:
        return {k: {"name": n, "default": DEFAULTS[k]} for k, (n, _) in RULES.items()}


def valid_day(x: str | None) -> bool:
    try:
        return x is None or bool(date.fromisoformat(x))
    except ValueError:
        return False
