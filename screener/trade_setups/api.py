"""HTTP routes of the trade setups, added to the dashboard app by app.py.

    GET  /api/setups?since=REV          rows changed after REV, every key there is, the status
    GET  /api/setups/status
    GET  /api/setups/why/{symbol}       why it isn't a setup at the last candle, per strategy and direction
    GET  /api/setups/history?day=       saved signals with their results, and the performance per strategy
    POST /api/setups/enable | disable | restart     {} (JSON)
    POST /api/setups/config   {"changes": {"SETUPS_STRATEGIES.pullback.enabled": false}}   validated and saved like the Settings page
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..signal_scanner.api import _json

log = logging.getLogger(__name__)
PREFIX = "SETUPS_"


def router(plugin, apply_settings: Callable[[dict], dict] | None = None) -> APIRouter:
    r = APIRouter()

    def err(msg: str, code: int):
        return JSONResponse({"error": msg}, status_code=code)

    @r.get("/api/setups")
    def setups_view(since: Optional[int] = None):
        return plugin.view(since)

    @r.get("/api/setups/status")
    def setups_status():
        return plugin.get_status()

    @r.get("/api/setups/why/{symbol}")
    def setups_why(symbol: str):
        return plugin.why(symbol.upper())

    @r.get("/api/setups/history")
    def setups_history(day: Optional[str] = None):
        if day and not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            return err("day must be YYYY-MM-DD", 400)
        return plugin.history(day)

    @r.post("/api/setups/config")
    async def setups_config(request: Request):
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

    @r.post("/api/setups/{action}")
    async def setups_action(action: str, request: Request):
        if not isinstance(await _json(request), dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if action not in ("enable", "disable", "restart"):
            return err(f"unknown action {action}", 404)
        if not plugin.available and action != "disable":
            return err(plugin.get_status().get("reason"), 409)
        try:
            return await run_in_threadpool(getattr(plugin, action))
        except Exception as exc:
            log.exception("Trade setups: %s failed", action)
            return err(f"{action} failed: {type(exc).__name__}: {exc}", 500)

    return r
