"""HTTP routes of Stock Discovery and the quarterly results.

    GET  /api/discovery?since=REV            rows changed after REV, every key there is, the status
    GET  /api/discovery/news | outcomes?day= | stock/{symbol} | watchlist | watchlist.csv
    POST /api/discovery/enable | disable | restart        {} (JSON)
    POST /api/discovery/config    {"changes": {"DISCOVERY_WEIGHTS.volume": 30}}      DISCOVERY_* only, validated and saved like the Settings page
    POST /api/discovery/watch     {"symbol", "notes", "tags", "alerts"}              your notes on a watchlist stock
    GET  /api/results?nature=standalone      the latest quarter of every company      GET /api/results/{symbol}?nature=
    POST /api/results/refresh                {}          POST /api/results/import      {"text": "<the CSV exported from NSE>"}
"""
from __future__ import annotations

import csv
import io
import logging
import re
from typing import Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ..signal_scanner.api import _json
from .plugin import valid_day

log = logging.getLogger(__name__)
PREFIX = "DISCOVERY_"
SYMBOL = re.compile(r"[A-Z0-9&\-]{1,20}")
IMPORT_BYTES = 12_000_000


def _cell(v) -> str:
    """A CSV cell a spreadsheet won't run as a formula."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t") and not re.fullmatch(r"[+-]?\d+(\.\d+)?", s) else s


def router(plugin, apply_settings: Callable[[dict], dict] | None = None) -> APIRouter:
    r = APIRouter()

    def err(msg: str, code: int):
        return JSONResponse({"error": msg}, status_code=code)

    @r.get("/api/discovery")
    def view(since: Optional[int] = None):
        return plugin.view(since)

    @r.get("/api/discovery/news")
    def news():
        return {"items": plugin.news()}

    @r.get("/api/discovery/outcomes")
    def outcomes(day: Optional[str] = None):
        return plugin.outcomes(day) if valid_day(day) else err("day must be YYYY-MM-DD", 400)

    @r.get("/api/discovery/watchlist")
    def watchlist():
        return {"rows": plugin.watchlist(), "rules": plugin.alert_rules()}

    @r.get("/api/discovery/watchlist.csv")
    def watchlist_csv():
        cols = ("symbol", "company", "sector", "added", "ltp", "chg_pct", "score", "direction", "stage", "rvol", "rs_nifty", "rs_sector", "adx", "breakout", "result", "revenue_yoy", "pat_yoy", "catalyst", "tags", "notes")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for x in plugin.watchlist():
            flat = {**x, "tags": ", ".join(x.get("tags") or []), "catalyst": (x.get("catalyst") or {}).get("category"), **{k: (x.get(k) or {}).get("pct") for k in ("revenue_yoy", "pat_yoy")}}
            w.writerow([_cell(round(flat[k], 2) if isinstance(flat.get(k), float) else flat.get(k)) for k in cols])
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="my-watchlist.csv"'})

    @r.get("/api/discovery/stock/{symbol}")
    def stock(symbol: str):
        s = symbol.upper()
        return plugin.stock(s) if SYMBOL.fullmatch(s) else err("not a stock symbol", 400)

    @r.post("/api/discovery/config")
    async def config(request: Request):
        body = await _json(request)
        if not isinstance(body, dict) or not isinstance(body.get("changes"), dict):
            return err('send JSON: {"changes": {...}}', 415)
        bad = [str(k) for k in body["changes"] if not str(k).startswith(PREFIX)]
        if bad:
            return err(f"only {PREFIX}* settings here: {', '.join(bad)}", 400)
        if apply_settings is None:
            return err("settings can't be changed here", 409)
        res = await run_in_threadpool(apply_settings, body["changes"])
        if res.get("errors"):
            return JSONResponse(res, status_code=422)
        return {**res, "status": await run_in_threadpool(plugin.config_changed)}

    @r.post("/api/discovery/watch")
    async def watch(request: Request):
        body = await _json(request)
        if not isinstance(body, dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if plugin.watch is None:
            return err("My watchlist isn't available", 409)
        try:
            return await run_in_threadpool(plugin.watch.set_extras, str(body.get("symbol") or ""), {k: body[k] for k in ("notes", "tags", "alerts") if k in body})
        except ValueError as exc:
            return err(str(exc), 400)

    @r.post("/api/discovery/{action}")
    async def act(action: str, request: Request):
        if not isinstance(await _json(request), dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if action not in ("enable", "disable", "restart"):
            return err(f"unknown action {action}", 404)
        if not plugin.available and action != "disable":
            return err(plugin.get_status().get("reason"), 409)
        try:
            return await run_in_threadpool(getattr(plugin, action))
        except Exception as exc:
            log.exception("Stock Discovery: %s failed", action)
            return err(f"{action} failed: {type(exc).__name__}: {exc}", 500)

    # ---------------------------------------------------------------- quarterly results
    def _nature(x):
        return x if x in ("standalone", "consolidated") else None

    @r.get("/api/results")
    def results(nature: Optional[str] = None):
        m = plugin.results
        if m is None:
            return {"rows": [], "status": None}
        return {"rows": m.rows_of(nature) if _nature(nature) else m.table(), "status": m.status()}

    @r.get("/api/results/{symbol}")
    def result(symbol: str, nature: Optional[str] = None):
        m, s = plugin.results, symbol.upper()
        x = m.detail(s, _nature(nature)) if m is not None and SYMBOL.fullmatch(s) else None
        return x or err(f"no results saved for {s[:20]}", 404)

    @r.post("/api/results/{action}")
    async def results_action(action: str, request: Request):
        m = plugin.results
        if m is None:
            return err("the results need the database", 409)
        if int(request.headers.get("content-length") or 0) > IMPORT_BYTES:
            return err("the file is larger than 12 MB", 413)
        body = await _json(request)
        if not isinstance(body, dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if action == "refresh":
            m.refresh()
            return m.status()
        if action != "import":
            return err(f"unknown action {action}", 404)
        try:
            return {**await run_in_threadpool(m.import_text, str(body.get("text") or "")), "status": m.status()}
        except ValueError as exc:
            return err(str(exc), 400)

    return r
