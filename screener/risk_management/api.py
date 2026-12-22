"""HTTP routes of the stop-loss / target levels, added to the dashboard app by app.py.

    GET  /api/risk/status                   state, counts, the methods selected
    GET  /api/risk?since=REV                the levels changed after REV + every symbol that has levels
    POST /api/risk/enable | disable | restart | refresh        {} (JSON)
    POST /api/risk/config   {"changes": {"RISK_STOP_METHOD": "atr"}}     validated and saved like the Settings page
    POST /api/risk/entered  {"symbol": "ITC", "price": 300.5}    freeze its levels (price optional). NOT an order
    POST /api/risk/exited   {"symbol": "ITC"}
"""
from __future__ import annotations

import logging
import math
import re
from typing import Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..signal_scanner.api import _json

log = logging.getLogger(__name__)
ACTIONS = ("enable", "disable", "restart", "refresh")
PREFIX = "RISK_"


def router(plugin, apply_settings: Callable[[dict], dict] | None = None) -> APIRouter:
    r = APIRouter()

    def err(msg: str, code: int):
        return JSONResponse({"error": msg}, status_code=code)

    @r.get("/api/risk/status")
    def risk_status():
        return plugin.get_status()

    @r.get("/api/risk")
    def risk_view(since: Optional[int] = None):
        return plugin.view(since)

    @r.post("/api/risk/config")
    async def risk_config(request: Request):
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

    @r.post("/api/risk/{action}")
    async def risk_action(action: str, request: Request):
        body = await _json(request)
        if not isinstance(body, dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if action in ("entered", "exited"):
            sym, price = str(body.get("symbol") or "").upper(), body.get("price")
            if not re.fullmatch(r"[A-Z0-9&\-_.]{1,20}", sym):
                return err("symbol must be a stock symbol", 400)
            if price is not None and (isinstance(price, bool) or not isinstance(price, (int, float))
                                      or not math.isfinite(price) or price <= 0):
                return err("price must be a number above 0", 400)
            try:
                return await run_in_threadpool(*((plugin.enter, sym, price) if action == "entered" else (plugin.exit, sym)))
            except ValueError as exc:
                return err(str(exc), 409)
        if action not in ACTIONS:
            return err(f"unknown action {action}", 404)
        if not plugin.available and action in ("enable", "restart"):
            return err(plugin.get_status().get("reason"), 409)
        try:
            return await run_in_threadpool(getattr(plugin, action))
        except Exception as exc:
            log.exception("Risk levels: %s failed", action)
            return err(f"{action} failed: {type(exc).__name__}: {exc}", 500)

    return r
