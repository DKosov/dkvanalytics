"""Bybit linear perpetual recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.bybit.candles import _symbol
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://api.bybit.com/v5/market/recent-trade"
_WS = "wss://stream.bybit.com/v5/public/linear"


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. `side` is the taker."""
    name = _symbol(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={"category": "linear", "symbol": name, "limit": max(1, min(limit, 1000))},
        ),
    )
    if payload.get("retCode") not in {0, "0", None}:
        raise RuntimeError(f"bybit trades {ticker}: {payload.get('retMsg') or payload}"[:400])
    raw = cast(list[dict[str, Any]], ((payload.get("result") or {}).get("list") or []))
    rows = [
        Trade(
            venue="bybit",
            ticker=ticker,
            time_ms=time_ms(row.get("time")),
            price=float(row["price"]),
            size=float(row["size"]),
            side=str(row.get("side") or "").lower(),
            trade_id=str(row.get("execId")),
        )
        for row in raw
    ]
    return newest(rows, limit)


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print. The first frame is a recent snapshot."""
    name = _symbol(ticker)
    topic = f"publicTrade.{name}"

    async def session() -> AsyncIterator[Trade]:
        async with JsonSocket(_WS, ping={"op": "ping"}, ping_interval=20) as ws:
            await ws.send({"op": "subscribe", "args": [topic]})
            async for msg in ws:
                if msg.get("topic") != topic:
                    continue
                for row in msg.get("data") or []:
                    yield Trade(
                        venue="bybit",
                        ticker=ticker,
                        time_ms=time_ms(row.get("T")),
                        price=float(row["p"]),
                        size=float(row["v"]),
                        side=str(row.get("S") or "").lower(),
                        trade_id=str(row.get("i")),
                    )

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
