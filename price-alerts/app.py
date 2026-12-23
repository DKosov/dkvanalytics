"""Hosted price-alert app: live venue prices, rules, and margin checks."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from alerts.engine import AlertEngine
from alerts.identity import IdentityError, require_identity
from alerts.margin import MarginBook, fetch_address, normalize_address
from alerts.margin import refresh as refresh_margins
from alerts.prices import VENUE_LABELS, VENUES, PriceBook, refresh, resolve_key
from alerts.store import reset_preview, set_preview

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
PRICE_TTL_S = 2.0
RULE_ID_RE = re.compile(r"^[a-f0-9]{10}$")
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}

app = FastAPI(title="Price alerts")
book = PriceBook()
margins = MarginBook()
_engine: AlertEngine | None = None
_store_error = ""
_lock = asyncio.Lock()
_last_refresh = 0.0


def alert_engine() -> AlertEngine:
    global _engine
    if _engine is None:
        _engine = AlertEngine(book, margins)
    return _engine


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


async def _refresh(force: bool = False) -> None:
    global _last_refresh, _store_error
    async with _lock:
        engine = alert_engine()
        try:
            engine.load()
            _store_error = ""
        except Exception as exc:
            _store_error = str(exc)[:200] or "could not load saved alerts"
        now = time.monotonic()
        if force or now - _last_refresh >= PRICE_TTL_S or not book.quotes:
            await refresh(book)
            addresses = engine.watched_addresses()
            if addresses:
                await refresh_margins(margins, addresses)
            if not _store_error:
                engine.evaluate()
                engine.save()
            _last_refresh = time.monotonic()


def _state() -> dict[str, Any]:
    payload = alert_engine().snapshot()
    payload["venues"] = [{"id": venue, "label": VENUE_LABELS[venue]} for venue in VENUES]
    payload["catalog"] = book.catalog()
    if _store_error:
        payload["error"] = "; ".join(part for part in (payload.get("error"), _store_error) if part)
    return payload


def _rule_id(rule_id: str) -> str:
    if not RULE_ID_RE.match(rule_id):
        raise HTTPException(status_code=404, detail="unknown rule")
    return rule_id


@app.get("/api/state")
async def api_state() -> dict[str, Any]:
    try:
        await _refresh()
        return _state()
    except Exception as exc:
        await refresh(book)
        return {
            "updated_ms": book.updated_ms,
            "error": str(exc)[:200] or book.error or "could not load saved alerts",
            "address": "",
            "margin": None,
            "rules": [],
            "alerts": [],
            "venues": [{"id": venue, "label": VENUE_LABELS[venue]} for venue in VENUES],
            "catalog": book.catalog(),
        }


@app.get("/api/prices")
async def api_prices(ticker: str = "") -> dict[str, Any]:
    await _refresh()
    key = resolve_key(book, ticker)
    if key is None:
        raise HTTPException(status_code=404, detail=f"unknown ticker {ticker}")
    return {"key": key, "venues": book.quotes.get(key, {})}


@app.get("/api/margin")
async def api_margin_get(address: str = "") -> dict[str, Any]:
    try:
        watched = normalize_address(address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cached = margins.snapshot(watched)
    if cached["venues"]:
        return cached
    fetched = await fetch_address(watched)
    margins.rows[watched] = fetched
    margins.updated_ms = int(time.time() * 1000)
    return margins.snapshot(watched)


@app.post("/api/margin")
async def api_margin_post(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    alert_engine().load()
    try:
        watched = alert_engine().watch(str(payload.get("address") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    alert_engine().save()
    return await api_margin_get(watched)


@app.get("/api/stream")
async def api_stream() -> StreamingResponse:
    async def events() -> Any:
        last = ""
        while True:
            await _refresh()
            payload = json.dumps(_state(), separators=(",", ":"))
            if payload != last:
                yield f"data: {payload}\n\n"
                last = payload
            await asyncio.sleep(0.5)

    return StreamingResponse(events(), media_type="text/event-stream", headers=PRIVATE_HEADERS)


@app.get("/api/rules/export")
async def api_export() -> Response:
    engine = alert_engine()
    engine.load()
    data = json.dumps(engine.export_rules(), indent=2).encode("utf-8")
    return Response(
        content=data,
        media_type="application/json",
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": 'attachment; filename="alert-rules.json"',
        },
    )


@app.post("/api/stop")
async def api_stop() -> dict[str, bool]:
    engine = alert_engine()
    engine.load()
    engine.stop()
    return {"ok": True}


@app.post("/api/activate")
async def api_activate() -> dict[str, bool]:
    await _refresh(force=True)
    engine = alert_engine()
    engine.activate()
    engine.save()
    return {"ok": True}


@app.post("/api/rules/import")
async def api_import(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    await _refresh()
    try:
        engine = alert_engine()
        imported = engine.import_rules(payload, replace=bool(payload.get("replace", True)))
        engine.evaluate()
        engine.save()
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "count": len(imported), "rules": [dict(rule) for rule in imported]}


@app.post("/api/rules/{rule_id}/stop")
async def api_rule_stop(rule_id: str) -> dict[str, bool]:
    engine = alert_engine()
    engine.load()
    try:
        engine.stop(_rule_id(rule_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}


@app.post("/api/rules/{rule_id}/activate")
async def api_rule_activate(rule_id: str) -> dict[str, bool]:
    await _refresh(force=True)
    try:
        engine = alert_engine()
        engine.activate(_rule_id(rule_id))
        engine.save()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}


@app.post("/api/rules")
async def api_add_rule(request: Request) -> dict[str, Any]:
    payload = await _body(request)
    await _refresh()
    try:
        engine = alert_engine()
        rule = engine.add(payload)
        engine.evaluate()
        engine.save()
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return dict(rule)


@app.delete("/api/rules/{rule_id}")
async def api_delete_rule(rule_id: str) -> dict[str, bool]:
    engine = alert_engine()
    engine.load()
    try:
        engine.remove(_rule_id(rule_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}


@app.get("/favicon.ico")
async def favicon() -> Response:
    return Response(status_code=204)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(PUBLIC / "index.html")


@app.get("/{name}")
async def static_file(name: str) -> FileResponse:
    if name not in {"app.js", "style.css", "index.html"}:
        raise HTTPException(status_code=404, detail="not found")
    target = (PUBLIC / name).resolve()
    if PUBLIC not in target.parents and target != PUBLIC:
        raise HTTPException(status_code=403, detail="forbidden")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target)


async def _body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON object required") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    return payload


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "request failed"
    return JSONResponse(status_code=exc.status_code, content={"error": detail}, headers=PRIVATE_HEADERS)


@app.exception_handler(Exception)
async def unhandled_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": str(exc)[:200] or "request failed"}, headers=PRIVATE_HEADERS)
