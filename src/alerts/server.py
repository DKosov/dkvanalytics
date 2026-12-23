"""Local HTTP server for the price-alert page."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from src.alerts.engine import AlertEngine
from src.alerts.margin import MarginBook, fetch_address, normalize_address
from src.alerts.margin import refresh as refresh_margins
from src.alerts.prices import VENUE_LABELS, VENUES, PriceBook, refresh, resolve_key
from src.paths import PROJECT_ROOT

WEB_ROOT = PROJECT_ROOT / "web" / "price_alert"
POLL_S = 2.0


class AlertApp:
    def __init__(self) -> None:
        self.book = PriceBook()
        self.margins = MarginBook()
        self.engine = AlertEngine(self.book, self.margins)
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="price-poll", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def state(self) -> dict[str, Any]:
        with self.lock:
            payload = self.engine.snapshot()
            payload["venues"] = [{"id": venue, "label": VENUE_LABELS[venue]} for venue in VENUES]
            payload["catalog"] = self.book.catalog()
            return payload

    def prices(self, ticker: str) -> dict[str, Any]:
        with self.lock:
            key = resolve_key(self.book, ticker)
            if key is None:
                raise KeyError(ticker)
            return {"key": key, "venues": self.book.quotes.get(key, {})}

    def watch_address(self, address: str) -> dict[str, Any]:
        with self.lock:
            watched = self.engine.watch(address)
        return self.margin(watched)

    def margin(self, address: str) -> dict[str, Any]:
        watched = normalize_address(address)
        with self.lock:
            cached = self.margins.snapshot(watched)
            if cached["venues"]:
                return cached
        fetched = asyncio.run(fetch_address(watched))
        with self.lock:
            self.margins.rows[watched] = fetched
            self.margins.updated_ms = int(time.time() * 1000)
            return self.margins.snapshot(watched)

    def add_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            rule = self.engine.add(payload)
            self.engine.evaluate()
            return dict(rule)

    def delete_rule(self, rule_id: str) -> None:
        with self.lock:
            self.engine.remove(rule_id)

    def stop_rule(self, rule_id: Optional[str] = None) -> None:
        with self.lock:
            self.engine.stop(rule_id)

    def activate_rule(self, rule_id: Optional[str] = None) -> None:
        with self.lock:
            self.engine.activate(rule_id)
            self.engine.evaluate()

    def export_rules(self) -> dict[str, Any]:
        with self.lock:
            return self.engine.export_rules()

    def import_rules(self, payload: dict[str, Any]) -> dict[str, Any]:
        replace = bool(payload.get("replace", True))
        with self.lock:
            imported = self.engine.import_rules(payload, replace=replace)
            self.engine.evaluate()
            return {"ok": True, "count": len(imported), "rules": [dict(rule) for rule in imported]}

    def _run(self) -> None:
        asyncio.run(self._poll())

    async def _poll(self) -> None:
        while not self._stop.is_set():
            try:
                await refresh(self.book)
                with self.lock:
                    addresses = self.engine.watched_addresses()
                if addresses:
                    await refresh_margins(self.margins, addresses)
                with self.lock:
                    self.engine.evaluate()
            except Exception as exc:  # noqa: BLE001
                with self.lock:
                    self.book.error = str(exc)[:200]
            await asyncio.sleep(POLL_S)


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    app = AlertApp()
    app.start()
    handler = _handler(app)
    httpd = ThreadingHTTPServer((host, port), handler)
    print(f"price alerts  http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        app.stop()
        httpd.server_close()


def _handler(app: AlertApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/state":
                self._json(200, app.state())
                return
            if parsed.path == "/api/prices":
                ticker = (parse_qs(parsed.query).get("ticker") or [""])[0]
                try:
                    self._json(200, app.prices(ticker))
                except KeyError:
                    self._json(404, {"error": f"unknown ticker {ticker}"})
                return
            if parsed.path == "/api/margin":
                address = (parse_qs(parsed.query).get("address") or [""])[0]
                try:
                    self._json(200, app.margin(address))
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                return
            if parsed.path == "/api/stream":
                self._stream()
                return
            if parsed.path == "/api/rules/export":
                self._download(app.export_rules(), "alert-rules.json")
                return
            self._static(parsed.path)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/stop":
                app.stop_rule()
                self._json(200, {"ok": True})
                return
            if path == "/api/activate":
                app.activate_rule()
                self._json(200, {"ok": True})
                return
            if path == "/api/margin":
                try:
                    payload = self._body()
                    address = str(payload.get("address") or "")
                    self._json(200, app.watch_address(address))
                except ValueError as exc:
                    self._json(400, {"error": str(exc)})
                return
            if path.startswith("/api/rules/") and path.endswith("/stop"):
                rule_id = path.split("/")[3]
                try:
                    app.stop_rule(rule_id)
                    self._json(200, {"ok": True})
                except KeyError:
                    self._json(404, {"error": "unknown rule"})
                return
            if path.startswith("/api/rules/") and path.endswith("/activate"):
                rule_id = path.split("/")[3]
                try:
                    app.activate_rule(rule_id)
                    self._json(200, {"ok": True})
                except KeyError:
                    self._json(404, {"error": "unknown rule"})
                return
            if path == "/api/rules/import":
                try:
                    payload = self._body()
                    self._json(200, app.import_rules(payload))
                except (ValueError, KeyError, json.JSONDecodeError) as exc:
                    self._json(400, {"error": str(exc)})
                return
            if path != "/api/rules":
                self._json(404, {"error": "not found"})
                return
            try:
                payload = self._body()
                self._json(200, app.add_rule(payload))
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if not path.startswith("/api/rules/"):
                self._json(404, {"error": "not found"})
                return
            rule_id = path.rsplit("/", 1)[-1]
            try:
                app.delete_rule(rule_id)
                self._json(200, {"ok": True})
            except KeyError:
                self._json(404, {"error": "unknown rule"})

        def log_message(self, format: str, *args: object) -> None:
            return

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = ""
            try:
                while True:
                    payload = json.dumps(app.state(), separators=(",", ":"))
                    if payload != last:
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        last = payload
                    threading.Event().wait(0.5)
            except (BrokenPipeError, ConnectionResetError):
                return

        def _static(self, path: str) -> None:
            name = "index.html" if path in {"", "/"} else path.lstrip("/")
            target = (WEB_ROOT / name).resolve()
            if WEB_ROOT not in target.parents and target != WEB_ROOT:
                self._json(403, {"error": "forbidden"})
                return
            if not target.is_file():
                self._json(404, {"error": "not found"})
                return
            data = target.read_bytes()
            content = {
                ".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
            }.get(target.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", content)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            return payload

        def _download(self, payload: dict[str, Any], filename: str) -> None:
            data = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler
