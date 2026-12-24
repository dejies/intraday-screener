"""HTTP routes of the News window, added to the dashboard app by app.py.

    GET  /api/news-intel?rev=N             events with their stocks, alerts, articles; {"unchanged": true} for the same N
    GET  /api/news-intel/status
    POST /api/news-intel/enable | disable | restart          {} (JSON)
    POST /api/news-intel/read   {"ids": [event ids]}  or {"all": true}
    POST /api/news-intel/clear                               read and expired alerts leave the Alerts tab
    POST /api/news-intel/config {"changes": {"NEWS_POLL_MINUTES": 5}}      only NEWS_* keys, saved like the Settings page
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..signal_scanner.api import _json

log = logging.getLogger(__name__)


def router(plugin, apply_settings: Callable[[dict], dict] | None = None) -> APIRouter:
    r = APIRouter()

    def err(msg: str, code: int):
        return JSONResponse({"error": msg}, status_code=code)

    @r.get("/api/news-intel")
    def news_view(rev: Optional[int] = None):
        return plugin.view(rev)

    @r.get("/api/news-intel/status")
    def news_status():
        return plugin.get_status()

    @r.post("/api/news-intel/{action}")
    async def news_action(action: str, request: Request):
        body = await _json(request)
        if not isinstance(body, dict):
            return err("send JSON (Content-Type: application/json)", 415)
        if action == "read":
            ids = body.get("ids")
            if body.get("all") is True:
                return await run_in_threadpool(plugin.mark_read, None)
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids) or len(ids) > 1000:
                return err('send {"ids": [numbers]} or {"all": true}', 400)
            return await run_in_threadpool(plugin.mark_read, ids)
        if action == "clear":
            return await run_in_threadpool(plugin.clear_old)
        if action == "config":
            changes = body.get("changes")
            if not isinstance(changes, dict) or any(not str(k).startswith("NEWS_") for k in changes):
                return err('send {"changes": {...}} with NEWS_* settings only', 400)
            if apply_settings is None:
                return err("settings can't be changed here", 409)
            res = await run_in_threadpool(apply_settings, changes)
            if res.get("errors"):
                return JSONResponse(res, status_code=422)
            return {**res, "status": await run_in_threadpool(plugin.config_changed)}
        if action not in ("enable", "disable", "restart"):
            return err(f"unknown action {action}", 404)
        try:
            return await run_in_threadpool(getattr(plugin, action))
        except Exception as exc:
            log.exception("News intelligence: %s failed", action)
            return err(f"{action} failed: {type(exc).__name__}: {exc}", 500)

    return r
