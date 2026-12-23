"""JSON API for prices, margin checks, and alert rules."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from alerts.margin import fetch_address, normalize_address
from alerts.prices import resolve_key
from alerts.runtime import runtime

RULE_ID_RE = re.compile(r"^[a-f0-9]{10}$")
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}

router = APIRouter()


def parse_rule_id(value: str) -> str:
    if not RULE_ID_RE.match(value):
        raise HTTPException(status_code=404, detail="unknown rule")
    return value


async def read_body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="JSON object required") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="JSON object required")
    return payload


async def loaded_engine():
    engine = runtime.engine()
    await engine.load()
    return engine


@router.get("/api/state")
async def api_state() -> dict[str, Any]:
    return await runtime.state_or_prices()


@router.get("/api/prices")
async def api_prices(ticker: str = "") -> dict[str, Any]:
    await runtime.refresh()
    key = resolve_key(runtime.book, ticker)
    if key is None:
        raise HTTPException(status_code=404, detail=f"unknown ticker {ticker}")
    return {"key": key, "venues": runtime.book.quotes.get(key, {})}


@router.get("/api/margin")
async def api_margin_get(address: str = "") -> dict[str, Any]:
    try:
        watched = normalize_address(address)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cached = runtime.margins.snapshot(watched)
    if cached["venues"]:
        return cached
    fetched = await fetch_address(watched)
    runtime.margins.rows[watched] = fetched
    runtime.margins.updated_ms = int(time.time() * 1000)
    return runtime.margins.snapshot(watched)


@router.post("/api/margin")
async def api_margin_post(request: Request) -> dict[str, Any]:
    payload = await read_body(request)
    engine = await loaded_engine()
    try:
        watched = await engine.watch(str(payload.get("address") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await engine.save()
    return await api_margin_get(watched)


@router.get("/api/stream")
async def api_stream() -> StreamingResponse:
    async def events() -> Any:
        last = ""
        while True:
            await runtime.refresh()
            payload = json.dumps(runtime.state(), separators=(",", ":"))
            if payload != last:
                yield f"data: {payload}\n\n"
                last = payload
            await asyncio.sleep(0.5)

    return StreamingResponse(events(), media_type="text/event-stream", headers=PRIVATE_HEADERS)


@router.get("/api/rules/export")
async def api_export() -> Response:
    engine = await loaded_engine()
    data = json.dumps(engine.export_rules(), indent=2).encode("utf-8")
    return Response(
        content=data,
        media_type="application/json",
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": 'attachment; filename="alert-rules.json"',
        },
    )


@router.post("/api/stop")
async def api_stop() -> dict[str, bool]:
    await (await loaded_engine()).stop()
    return {"ok": True}


@router.post("/api/activate")
async def api_activate() -> dict[str, bool]:
    await runtime.refresh(force=True)
    engine = runtime.engine()
    await engine.activate()
    await engine.save()
    return {"ok": True}


@router.post("/api/rules/import")
async def api_import(request: Request) -> dict[str, Any]:
    payload = await read_body(request)
    await runtime.refresh()
    try:
        engine = runtime.engine()
        imported = await engine.import_rules(payload, replace=bool(payload.get("replace", True)))
        engine.evaluate()
        await engine.save()
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "count": len(imported), "rules": [dict(rule) for rule in imported]}


@router.post("/api/rules/{rule_id}/stop")
async def api_rule_stop(rule_id: str) -> dict[str, bool]:
    engine = await loaded_engine()
    try:
        await engine.stop(parse_rule_id(rule_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}


@router.post("/api/rules/{rule_id}/activate")
async def api_rule_activate(rule_id: str) -> dict[str, bool]:
    await runtime.refresh(force=True)
    try:
        engine = runtime.engine()
        await engine.activate(parse_rule_id(rule_id))
        await engine.save()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}


@router.post("/api/rules")
async def api_add_rule(request: Request) -> dict[str, Any]:
    payload = await read_body(request)
    await runtime.refresh()
    try:
        engine = runtime.engine()
        rule = await engine.add(payload)
        engine.evaluate()
        await engine.save()
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return dict(rule)


@router.delete("/api/rules/{rule_id}")
async def api_delete_rule(rule_id: str) -> dict[str, bool]:
    engine = await loaded_engine()
    try:
        await engine.remove(parse_rule_id(rule_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown rule") from exc
    return {"ok": True}
