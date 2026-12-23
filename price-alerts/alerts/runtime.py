"""Live books, saved rules, and the refresh cycle for the hosted app."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from alerts.engine import AlertEngine
from alerts.margin import MarginBook
from alerts.margin import refresh as refresh_margins
from alerts.prices import VENUE_LABELS, VENUES, PriceBook, refresh

PRICE_TTL_S = 2.0


class Runtime:
    """Process-local price, margin, and alert state."""

    def __init__(self) -> None:
        self.book = PriceBook()
        self.margins = MarginBook()
        self.store_error = ""
        self._engine: AlertEngine | None = None
        self._lock = asyncio.Lock()
        self._last_refresh = 0.0

    def engine(self) -> AlertEngine:
        if self._engine is None:
            self._engine = AlertEngine(self.book, self.margins)
        return self._engine

    def venues(self) -> list[dict[str, str]]:
        return [{"id": venue, "label": VENUE_LABELS[venue]} for venue in VENUES]

    async def refresh(self, force: bool = False) -> None:
        async with self._lock:
            engine = self.engine()
            try:
                await engine.load()
                self.store_error = ""
            except Exception as exc:
                self.store_error = str(exc)[:200] or "could not load saved alerts"
            now = time.monotonic()
            if force or now - self._last_refresh >= PRICE_TTL_S or not self.book.quotes:
                await refresh(self.book)
                addresses = engine.watched_addresses()
                if addresses:
                    await refresh_margins(self.margins, addresses)
                if not self.store_error:
                    engine.evaluate()
                    await engine.save()
                self._last_refresh = time.monotonic()

    def state(self) -> dict[str, Any]:
        payload = self.engine().snapshot()
        payload["venues"] = self.venues()
        payload["catalog"] = self.book.catalog()
        if self.store_error:
            payload["error"] = "; ".join(
                part for part in (payload.get("error"), self.store_error) if part
            )
        return payload

    async def state_or_prices(self) -> dict[str, Any]:
        try:
            await self.refresh()
            return self.state()
        except Exception as exc:
            await refresh(self.book)
            return {
                "updated_ms": self.book.updated_ms,
                "error": str(exc)[:200] or self.book.error or "could not load saved alerts",
                "address": "",
                "margin": None,
                "rules": [],
                "alerts": [],
                "venues": self.venues(),
                "catalog": self.book.catalog(),
            }


runtime = Runtime()
