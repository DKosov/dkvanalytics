"""Arcus L2 book over websocket."""

from __future__ import annotations

from typing import AsyncIterator

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, parse_levels, time_ms
from src.integrations.arcus.candles import _market
from src.ws import JsonSocket, loop_stream

_WS = "wss://api.arcus.xyz/v1/ws"


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Yield each periodic full l2Orderbook snapshot."""
    market = _market(ticker)
    depth = min(max(levels, 1), 100)

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        async with JsonSocket(_WS) as ws:
            await ws.send(
                {
                    "type": "subscribe",
                    "channel": "l2Orderbook",
                    "id": market,
                    "nLevels": depth,
                }
            )
            async for msg in ws:
                if msg.get("channel") != "l2Orderbook":
                    continue
                if msg.get("id") not in {None, market}:
                    continue
                if msg.get("type") not in {"subscribed", "channel_data"}:
                    continue
                contents = msg.get("contents") or {}
                bids = parse_levels(contents.get("bids"))
                asks = parse_levels(contents.get("asks"))
                if not bids and not asks and msg.get("type") != "subscribed":
                    continue
                book.time_ms = time_ms(contents.get("timestamp"))
                book.replace(bids, asks)
                yield book.snapshot("arcus", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
