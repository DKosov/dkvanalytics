"""Serve the dashboard files from public/."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "public"
STATIC_NAMES = {"app.js", "style.css", "index.html", "format.js", "api.js", "poll-worker.js"}


def mount_pages(app: FastAPI) -> None:
    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(PUBLIC / "index.html")

    @app.get("/{name}")
    async def static_file(name: str) -> FileResponse:
        if name not in STATIC_NAMES:
            raise HTTPException(status_code=404, detail="not found")
        target = (PUBLIC / name).resolve()
        if PUBLIC not in target.parents and target != PUBLIC:
            raise HTTPException(status_code=403, detail="forbidden")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(target)
