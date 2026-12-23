"""Deribit L2 book over websocket."""

from __future__ import annotations

from typing import Any, AsyncIterator, Optional

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, nearest, time_ms
from src.ws import JsonSocket, StreamReset, loop_stream

_WS = "wss://www.deribit.com/ws/api/v2"
_DEPTHS = (1, 10, 20, 50, 100, 1000)


def _instrument(ticker: str) -> str:
    name = ticker.upper().replace("_", "-")
    parts = name.split("-")
    if len(parts) >= 4 and parts[-1] in {"C", "P"}:
        return name
    if "PERPETUAL" in name or "PERP" in name:
        return name
    if parts[0] in {"BTC", "ETH", "USDC"} and len(parts) == 1:
        return f"{parts[0]}-PERPETUAL"
    return name


def _levels(rows: Any) -> list[tuple[str, float]]:
    levels: list[tuple[str, float]] = []
    for row in rows or []:
        if len(row) >= 3:
            action, price, amount = row[0], row[1], row[2]
            size = 0.0 if action == "delete" else float(amount)
            levels.append((str(price), size))
        else:
            levels.append((str(row[0]), float(row[1])))
    return levels


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Grouped snapshot feed `book.{instrument}.none.{depth}.100ms`."""
    instrument = _instrument(ticker)
    depth = nearest(levels, _DEPTHS)
    channel = f"book.{instrument}.none.{depth}.100ms"

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        last_change: Optional[int] = None
        async with JsonSocket(
            _WS,
            ping={"jsonrpc": "2.0", "id": 42, "method": "public/test", "params": {}},
            ping_interval=30,
        ) as ws:
            await ws.send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "public/subscribe",
                    "params": {"channels": [channel]},
                }
            )
            async for msg in ws:
                if msg.get("error"):
                    raise RuntimeError(str(msg["error"])[:400])
                if msg.get("method") != "subscription":
                    continue
                params = msg.get("params") or {}
                if params.get("channel") != channel:
                    continue
                data = params.get("data") or {}
                change_id = data.get("change_id")
                prev = data.get("prev_change_id")
                kind = data.get("type")
                if last_change is not None and prev is not None and int(prev) != last_change:
                    raise StreamReset("deribit book change_id gap")
                book.time_ms = time_ms(data.get("timestamp"))
                bids = _levels(data.get("bids"))
                asks = _levels(data.get("asks"))
                if kind == "snapshot" or last_change is None:
                    book.replace(bids, asks)
                else:
                    book.apply(bids, asks)
                if change_id is not None:
                    last_change = int(change_id)
                yield book.snapshot("deribit", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
