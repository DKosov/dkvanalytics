"""Bybit linear perpetual L2 book over websocket."""

from __future__ import annotations

from typing import AsyncIterator, Optional

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, nearest, parse_levels, time_ms
from src.integrations.bybit.candles import _symbol
from src.ws import JsonSocket, StreamReset, loop_stream

_WS = "wss://stream.bybit.com/v5/public/linear"
_DEPTHS = (1, 50, 200, 1000)


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Yield the local book after each snapshot or delta."""
    name = _symbol(ticker)
    depth = nearest(max(levels, 50) if levels > 1 else 1, _DEPTHS)
    topic = f"orderbook.{depth}.{name}"

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        last_u: Optional[int] = None
        async with JsonSocket(_WS, ping={"op": "ping"}, ping_interval=20) as ws:
            await ws.send({"op": "subscribe", "args": [topic]})
            async for msg in ws:
                if msg.get("op") in {"ping", "pong", "subscribe"}:
                    continue
                if msg.get("topic") != topic:
                    continue
                data = msg.get("data") or {}
                kind = msg.get("type")
                update = data.get("u")
                bids = parse_levels(data.get("b"))
                asks = parse_levels(data.get("a"))
                book.time_ms = time_ms(msg.get("ts") or data.get("cts") or data.get("u"))
                if kind == "snapshot" or update == 1:
                    book.replace(bids, asks)
                    last_u = int(update) if update is not None else last_u
                elif kind == "delta":
                    if last_u is None:
                        raise StreamReset("bybit book delta before snapshot")
                    book.apply(bids, asks)
                    last_u = int(update) if update is not None else last_u
                else:
                    continue
                yield book.snapshot("bybit", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
