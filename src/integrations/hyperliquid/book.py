"""Hyperliquid L2 book over websocket."""

from __future__ import annotations

from typing import Any, AsyncIterator

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, parse_levels, time_ms
from src.ws import JsonSocket, loop_stream

_WS = "wss://api.hyperliquid.xyz/ws"


def _coin(ticker: str) -> str:
    if ":" in ticker:
        dex, name = ticker.split(":", 1)
        return f"{dex}:{name.upper()}"
    return ticker.upper()


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Yield a full l2Book snapshot. `levels` <= 5 uses the fast 5-level feed."""
    coin = _coin(ticker)
    subscription: dict[str, Any] = {"type": "l2Book", "coin": coin}
    if levels <= 5:
        subscription["fast"] = True

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        async with JsonSocket(_WS, ping={"method": "ping"}, ping_interval=30) as ws:
            await ws.send({"method": "subscribe", "subscription": subscription})
            async for msg in ws:
                if msg.get("channel") != "l2Book":
                    continue
                data = msg.get("data") or {}
                sides = data.get("levels") or []
                if len(sides) < 2:
                    continue
                book.time_ms = time_ms(data.get("time"))
                book.replace(parse_levels(sides[0]), parse_levels(sides[1]))
                yield book.snapshot("hyperliquid", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
