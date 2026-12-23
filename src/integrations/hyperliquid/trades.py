"""Hyperliquid recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.hyperliquid.book import _coin
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://api.hyperliquid.xyz/info"
_WS = "wss://api.hyperliquid.xyz/ws"


def _side(value: Any) -> str:
    text = str(value or "")
    if text == "B":
        return "buy"
    if text == "A":
        return "sell"
    return text.lower()


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. `side` is the taker (`B` buy, `A` sell)."""
    payload = cast(
        list[dict[str, Any]],
        await request_json("POST", _URL, body={"type": "recentTrades", "coin": _coin(ticker)}),
    )
    rows = [
        Trade(
            venue="hyperliquid",
            ticker=ticker,
            time_ms=time_ms(row.get("time")),
            price=float(row["px"]),
            size=float(row["sz"]),
            side=_side(row.get("side")),
            trade_id=str(row.get("tid")),
        )
        for row in payload
    ]
    return newest(rows, limit)


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print. The first frame is a recent snapshot."""
    coin = _coin(ticker)

    async def session() -> AsyncIterator[Trade]:
        async with JsonSocket(_WS, ping={"method": "ping"}, ping_interval=30) as ws:
            await ws.send({"method": "subscribe", "subscription": {"type": "trades", "coin": coin}})
            async for msg in ws:
                if msg.get("channel") != "trades":
                    continue
                for row in msg.get("data") or []:
                    if row.get("coin") not in {None, coin}:
                        continue
                    yield Trade(
                        venue="hyperliquid",
                        ticker=ticker,
                        time_ms=time_ms(row.get("time")),
                        price=float(row["px"]),
                        size=float(row["sz"]),
                        side=_side(row.get("side")),
                        trade_id=str(row.get("tid")),
                    )

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
