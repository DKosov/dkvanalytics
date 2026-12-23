"""Binance USD-M recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.binance.candles import symbol
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://fapi.binance.com/fapi/v1/trades"
_WS = "wss://fstream.binance.com/ws/{stream}"


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. `side` is the taker."""
    name = symbol(ticker)
    payload = cast(
        list[dict[str, Any]],
        await request_json("GET", _URL, params={"symbol": name, "limit": max(1, min(limit, 1000))}),
    )
    rows = [
        Trade(
            venue="binance",
            ticker=ticker,
            time_ms=time_ms(row.get("time")),
            price=float(row["price"]),
            size=float(row["qty"]),
            side="sell" if row.get("isBuyerMaker") else "buy",
            trade_id=str(row.get("id")),
        )
        for row in payload
    ]
    return newest(rows, limit)


def _ws_trade(ticker: str, msg: dict[str, Any]) -> Trade:
    return Trade(
        venue="binance",
        ticker=ticker,
        time_ms=time_ms(msg.get("T") or msg.get("E")),
        price=float(msg["p"]),
        size=float(msg["q"]),
        side="sell" if msg.get("m") else "buy",
        trade_id=str(msg.get("t")),
    )


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print. `side` is the taker."""
    stream = f"{symbol(ticker).lower()}@trade"

    async def session() -> AsyncIterator[Trade]:
        async with JsonSocket(_WS.format(stream=stream)) as ws:
            async for msg in ws:
                if msg.get("e") != "trade":
                    continue
                yield _ws_trade(ticker, msg)

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
