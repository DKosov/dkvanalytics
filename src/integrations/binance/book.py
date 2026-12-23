"""Binance USD-M futures L2 book over websocket."""

from __future__ import annotations

from typing import AsyncIterator

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, nearest, parse_levels, time_ms
from src.integrations.binance.candles import symbol
from src.ws import JsonSocket, loop_stream

_WS = "wss://fstream.binance.com/ws/{stream}"
_DEPTHS = (5, 10, 20)


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Yield a full top-of-book snapshot on every partial-depth push."""
    name = symbol(ticker)
    depth = nearest(levels, _DEPTHS)
    stream = f"{name.lower()}@depth{depth}@100ms"

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        async with JsonSocket(_WS.format(stream=stream)) as ws:
            async for msg in ws:
                bids = parse_levels(msg.get("b") or msg.get("bids"))
                asks = parse_levels(msg.get("a") or msg.get("asks"))
                if not bids and not asks:
                    continue
                book.time_ms = time_ms(msg.get("E") or msg.get("T"))
                book.replace(bids, asks)
                yield book.snapshot("binance", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
