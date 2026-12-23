"""Deribit recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.deribit.book import _instrument
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://www.deribit.com/api/v2/public/get_last_trades_by_instrument"
_WS = "wss://www.deribit.com/ws/api/v2"


def _size(instrument: str, amount: float, price: float) -> float:
    name = instrument.upper()
    inverse = name.endswith("-PERPETUAL") and "USDC" not in name and "USDT" not in name
    if inverse and price:
        return amount / price
    return amount


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. Size is base coin. `side` is the taker."""
    instrument = _instrument(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={
                "instrument_name": instrument,
                "count": max(1, min(limit, 1000)),
                "sorting": "desc",
            },
        ),
    )
    if payload.get("error"):
        raise RuntimeError(str(payload["error"])[:400])
    raw = cast(list[dict[str, Any]], ((payload.get("result") or {}).get("trades") or []))
    rows = [
        Trade(
            venue="deribit",
            ticker=ticker,
            time_ms=time_ms(row.get("timestamp")),
            price=float(row["price"]),
            size=_size(instrument, float(row["amount"]), float(row["price"])),
            side=str(row.get("direction") or "").lower(),
            trade_id=str(row.get("trade_id")),
        )
        for row in raw
    ]
    return newest(rows, limit)


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print, batched at 100ms. Size is base coin."""
    instrument = _instrument(ticker)
    channel = f"trades.{instrument}.100ms"

    async def session() -> AsyncIterator[Trade]:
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
                for row in params.get("data") or []:
                    price = float(row["price"])
                    yield Trade(
                        venue="deribit",
                        ticker=ticker,
                        time_ms=time_ms(row.get("timestamp")),
                        price=price,
                        size=_size(instrument, float(row["amount"]), price),
                        side=str(row.get("direction") or "").lower(),
                        trade_id=str(row.get("trade_id")),
                    )

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
