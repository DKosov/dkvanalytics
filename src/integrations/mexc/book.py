"""MEXC USDT-M futures L2 book over websocket."""

from __future__ import annotations

import time
from typing import Any, AsyncIterator, Optional, cast

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, parse_levels, time_ms
from src.http import request_json
from src.integrations.mexc.candles import _symbol
from src.ws import JsonSocket, StreamReset, loop_stream

_WS = "wss://contract.mexc.com/edge"
_REST = "https://contract.mexc.com/api/v1/contract/depth/{symbol}"


async def _rest_snapshot(symbol: str, book: LocalBook) -> Optional[int]:
    payload = cast(dict[str, Any], await request_json("GET", _REST.format(symbol=symbol), params={}))
    data = cast(dict[str, Any], payload.get("data") or payload)
    book.replace(parse_levels(data.get("bids")), parse_levels(data.get("asks")))
    version = data.get("version") or data.get("end")
    return int(version) if version is not None else None


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Seed from REST, then apply incremental `push.depth` updates."""
    name = _symbol(ticker)

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        last = await _rest_snapshot(name, book)
        if not book.time_ms:
            book.time_ms = int(time.time() * 1000)
        yield book.snapshot("mexc", ticker, levels)
        async with JsonSocket(_WS, ping={"method": "ping"}, ping_interval=15) as ws:
            await ws.send({"method": "sub.depth", "param": {"symbol": name}})
            async for msg in ws:
                if msg.get("channel") in {"pong", "rs.sub.depth"}:
                    continue
                if msg.get("channel") != "push.depth":
                    continue
                data = msg.get("data") or {}
                begin = data.get("begin")
                end = data.get("end") or data.get("version")
                if last is not None and begin is not None and int(begin) > last + 1:
                    raise StreamReset("mexc depth version gap")
                book.time_ms = time_ms(data.get("cts") or msg.get("ts"))
                book.apply(parse_levels(data.get("bids")), parse_levels(data.get("asks")))
                if end is not None:
                    last = int(end)
                yield book.snapshot("mexc", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
