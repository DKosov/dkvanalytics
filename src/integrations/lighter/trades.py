"""Lighter recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, Optional, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.lighter.book import _market_id
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, StreamReset, loop_stream

_URL = "https://mainnet.zklighter.elliot.ai/api/v1/recentTrades"
_WS = "wss://mainnet.zklighter.elliot.ai/stream"


def _side(row: dict[str, Any]) -> str:
    maker_ask = row.get("is_maker_ask")
    if maker_ask is True:
        return "buy"
    if maker_ask is False:
        return "sell"
    return ""


async def last_trades(
    ticker: str,
    *,
    limit: int = 50,
    market_id: Optional[int] = None,
) -> list[Trade]:
    """Newest public prints, oldest first. `side` is the taker."""
    resolved = await _market_id(ticker, market_id)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={"market_id": resolved, "limit": max(1, min(limit, 100))},
        ),
    )
    raw = cast(list[dict[str, Any]], payload.get("trades") or [])
    rows = [
        Trade(
            venue="lighter",
            ticker=ticker,
            time_ms=time_ms(row.get("timestamp")),
            price=float(row["price"]),
            size=float(row["size"]),
            side=_side(row),
            trade_id=str(row.get("trade_id")),
        )
        for row in raw
    ]
    return newest(rows, limit)


def _row(ticker: str, row: dict[str, Any]) -> Trade:
    return Trade(
        venue="lighter",
        ticker=ticker,
        time_ms=time_ms(row.get("timestamp")),
        price=float(row["price"]),
        size=float(row["size"]),
        side=_side(row),
        trade_id=str(row.get("trade_id")),
    )


async def subscribe_trades(
    ticker: str,
    *,
    market_id: Optional[int] = None,
) -> AsyncIterator[Trade]:
    """Yield the subscribe snapshot, then each new print. `side` is the taker."""
    resolved = await _market_id(ticker, market_id)
    channel = f"trade/{resolved}"

    async def session() -> AsyncIterator[Trade]:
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
                if not kind.endswith("trade"):
                    continue
                batch = cast(list[dict[str, Any]], msg.get("trades") or [])
                for row in sorted(batch, key=lambda item: int(item.get("timestamp") or 0)):
                    yield _row(ticker, row)

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str, *, market_id: Optional[int] = None) -> None:
        super().__init__(subscribe_trades, ticker, market_id=market_id)
