"""Vercel entrypoint. Load the FastAPI app, or return the boot error."""

from __future__ import annotations

import json
from typing import Any

_boot_error = ""

try:
    from hosted import app
except Exception as exc:  # noqa: BLE001
    _boot_error = f"{type(exc).__name__}: {exc}"[:500]

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            return
        path = str(scope.get("path") or "/")
        if path.startswith("/api/"):
            body = json.dumps({"error": _boot_error or "app failed to start"}).encode("utf-8")
            content_type = b"application/json"
        else:
            text = (
                "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<title>Price alerts</title></head><body>"
                "<h1>Price alerts</h1>"
                f"<p>The app failed to start: {_boot_error or 'unknown error'}</p>"
                "</body></html>"
            )
            body = text.encode("utf-8")
            content_type = b"text/html; charset=utf-8"
        await send(
            {
                "type": "http.response.start",
                "status": 500,
                "headers": [
                    (b"content-type", content_type),
                    (b"cache-control", b"private, no-store"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
