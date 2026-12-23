"""Hosted price-alert app: live venue prices, rules, and margin checks."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from alerts.identity import IdentityError, require_identity
from alerts.pages import mount_pages
from alerts.routes import PRIVATE_HEADERS, router
from alerts.store import reset_preview, set_preview

app = FastAPI(title="Price alerts")


@app.middleware("http")
async def bind_viewer(request: Request, call_next: Any) -> Response:
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    try:
        identity = require_identity(request.headers)
    except IdentityError as exc:
        return JSONResponse(
            status_code=exc.status,
            content={"error": "unauthorized", "reason": exc.reason},
            headers=PRIVATE_HEADERS,
        )
    token = set_preview(identity.get("stage") == "preview")
    try:
        response = await call_next(request)
    finally:
        reset_preview(token)
    response.headers.setdefault("Cache-Control", "private, no-store")
    return response


app.include_router(router)
mount_pages(app)


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "request failed"
    return JSONResponse(status_code=exc.status_code, content={"error": detail}, headers=PRIVATE_HEADERS)


@app.exception_handler(Exception)
async def unhandled_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": str(exc)[:200] or "request failed"}, headers=PRIVATE_HEADERS)
