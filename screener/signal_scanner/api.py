"""The scanner's HTTP routes, added to the dashboard app by app.py (`app.include_router(router(plugin, ...))`).

    GET  /api/scanner/status                    state, counts, last scan, universe, errors (the header control)
    GET  /api/scanner?rev=N                     the four lists; {"unchanged": true} when N is still current
    GET  /api/scanner/history?day=&direction=&symbol=&limit=   saved confirmed signals (newest first)
    POST /api/scanner/enable | disable | start | stop | restart | refresh     {} (JSON)
    POST /api/scanner/config  {"changes": {"SIGNAL_SCANNER_TIMEFRAMES": [60, 15], ...}}   validated and saved like
                              the Settings page; only SIGNAL_SCANNER_* keys

POST bodies must be JSON, like every other POST of the dashboard (a cross-site form can't send that). A failing
scanner answers with an error; it never takes the dashboard down.
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)

ACTIONS = ("enable", "disable", "start", "stop", "restart", "refresh")
PREFIX = "SIGNAL_SCANNER_"


async def _json(request: Request):
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        return None
    try:
        return await request.json()
    except ValueError:
        return None


def router(plugin, apply_settings: Callable[[dict], dict] | None = None) -> APIRouter:
    r = APIRouter()

    def fail(exc: Exception, what: str):
        log.exception("Signal scanner: %s failed", what)
        return JSONResponse({"error": f"{what} failed: {type(exc).__name__}: {exc}"}, status_code=500)

    @r.get("/api/scanner/status")
    def scanner_status():
        try:
            return plugin.get_status()
        except Exception as exc:
            return fail(exc, "status")

    @r.get("/api/scanner")
    def scanner_view(rev: Optional[int] = None):
        try:
            return plugin.view(rev)
        except Exception as exc:
            return fail(exc, "the signal lists")

    @r.get("/api/scanner/history")
    def scanner_history(day: Optional[str] = None, direction: Optional[str] = None, symbol: Optional[str] = None,
                        limit: int = 500):
        if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return JSONResponse({"error": "day must be YYYY-MM-DD"}, status_code=400)
        if direction and direction not in ("bullish", "bearish"):
            return JSONResponse({"error": "direction must be bullish or bearish"}, status_code=400)
        if symbol and not re.fullmatch(r"[A-Za-z0-9&\-_.]{1,20}", symbol):
            return JSONResponse({"error": "symbol must be a stock symbol"}, status_code=400)
        try:
            return plugin.history(day or None, direction or None, symbol or None, max(1, min(limit, 5000)))
        except Exception as exc:
            return fail(exc, "the signal history")

    @r.post("/api/scanner/config")
    async def scanner_config(request: Request):
        body = await _json(request)
        if not isinstance(body, dict) or not isinstance(body.get("changes"), dict):
            return JSONResponse({"error": 'send JSON: {"changes": {...}}'}, status_code=415)
        changes = body["changes"]
        bad = [k for k in changes if not str(k).startswith(PREFIX)]
        if bad:
            return JSONResponse({"error": f"only {PREFIX}* settings here: {', '.join(map(str, bad))}"}, status_code=400)
        if apply_settings is None:
            return JSONResponse({"error": "settings can't be changed here"}, status_code=409)
        res = await run_in_threadpool(apply_settings, changes)
        if res.get("errors"):
            return JSONResponse(res, status_code=422)
        status = await run_in_threadpool(plugin.config_changed)
        return {**res, "status": status}

    @r.post("/api/scanner/{action}")
    async def scanner_action(action: str, request: Request):
        if await _json(request) is None:
            return JSONResponse({"error": "send JSON (Content-Type: application/json)"}, status_code=415)
        if action not in ACTIONS:
            return JSONResponse({"error": f"unknown action {action}"}, status_code=404)
        if not plugin.available and action in ("enable", "start", "restart"):
            return JSONResponse({"error": plugin.get_status().get("reason")}, status_code=409)
        try:
            return await run_in_threadpool(getattr(plugin, action))     # a stop waits for the worker: not here
        except Exception as exc:
            return fail(exc, action)

    return r
