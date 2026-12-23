"""Arcus recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.arcus.candles import _market
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://api.arcus.xyz/v1/trades"
_WS = "wss://api.arcus.xyz/v1/ws"


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. `side` is the taker."""
    market = _market(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={"market": market, "limit": max(1, min(limit, 100))},
        ),
    )
    raw = cast(list[dict[str, Any]], payload.get("trades") or [])
    rows = [
        Trade(
            venue="arcus",
            ticker=ticker,
            time_ms=time_ms(row.get("timestamp")),
            price=float(row["price"]),
            size=float(row["size"]),
            side=str(row.get("side") or "").lower(),
            trade_id=str(row.get("tradeId")),
        )
        for row in raw
    ]
    return newest(rows, limit)


def _row(ticker: str, row: dict[str, Any]) -> Trade:
    return Trade(
        venue="arcus",
        ticker=ticker,
        time_ms=time_ms(row.get("timestamp")),
        price=float(row["price"]),
        size=float(row["size"]),
        side=str(row.get("side") or "").lower(),
        trade_id=str(row.get("tradeId")),
    )


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print. `side` is the taker."""
    market = _market(ticker)

    async def session() -> AsyncIterator[Trade]:
        async with JsonSocket(_WS) as ws:
            await ws.send({"type": "subscribe", "channel": "trades", "id": market})
            async for msg in ws:
                if msg.get("channel") != "trades":
                    continue
                if msg.get("id") not in {None, market}:
                    continue
                if msg.get("type") not in {"subscribed", "channel_data"}:
                    continue
                contents = msg.get("contents") or []
                if isinstance(contents, dict):
                    contents = contents.get("trades") or []
                for row in cast(list[dict[str, Any]], contents):
                    yield _row(ticker, row)

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
