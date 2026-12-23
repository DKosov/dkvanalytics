"""Lighter L2 book over websocket."""

from __future__ import annotations

from typing import Any, AsyncIterator, Optional

from src.book import LocalBook, OrderBook, OrderBookHandler as BookStream, parse_levels, time_ms
from src.integrations.lighter.candles import MARKETS, markets
from src.ws import JsonSocket, StreamReset, loop_stream

_WS = "wss://mainnet.zklighter.elliot.ai/stream"


async def _market_id(ticker: str, market_id: Optional[int]) -> int:
    if market_id is not None:
        return int(market_id)
    key = ticker.upper()
    if key in MARKETS:
        return int(MARKETS[key]["market_id"])
    books = await markets()
    for row in books:
        if row.get("symbol") == key and row.get("market_type") == "perp":
            return int(row["market_id"])
    raise KeyError(f"Lighter market not found: {ticker}")


def _stamp(msg: dict[str, Any], payload: dict[str, Any]) -> int:
    return time_ms(
        msg.get("timestamp")
        or payload.get("last_updated_at")
        or msg.get("last_updated_at")
    )


async def subscribe_orderbook(
    ticker: str,
    *,
    levels: int = 20,
    market_id: Optional[int] = None,
) -> AsyncIterator[OrderBook]:
    """Yield the local book after the subscribe snapshot and each delta."""
    resolved = await _market_id(ticker, market_id)
    channel = f"order_book/{resolved}"

    async def session() -> AsyncIterator[OrderBook]:
        book = LocalBook()
        nonce: Optional[int] = None
        async with JsonSocket(_WS, ping={"type": "ping"}, ping_interval=60) as ws:
            async for msg in ws:
                kind = str(msg.get("type") or "")
                if kind == "connected":
                    await ws.send({"type": "subscribe", "channel": channel})
                    continue
                if kind == "pong":
                    continue
                if kind == "error" or msg.get("error"):
                    raise RuntimeError(str(msg.get("error") or msg)[:400])
                if kind == "shutdown":
                    raise StreamReset("lighter shutdown")
                if not kind.endswith("order_book"):
                    continue
                payload = msg.get("order_book") or {}
                bids = parse_levels(payload.get("bids"))
                asks = parse_levels(payload.get("asks"))
                book.time_ms = _stamp(msg, payload)
                if kind.startswith("subscribed"):
                    book.replace(bids, asks)
                    nonce = int(payload["nonce"]) if payload.get("nonce") is not None else nonce
                elif kind.startswith("update"):
                    begin = payload.get("begin_nonce")
                    if nonce is None or (begin is not None and int(begin) != nonce):
                        raise StreamReset("lighter order book nonce gap")
                    book.apply(bids, asks)
                    nonce = int(payload["nonce"]) if payload.get("nonce") is not None else nonce
                else:
                    continue
                yield book.snapshot("lighter", ticker, levels)

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20, market_id: Optional[int] = None) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels, market_id=market_id)
