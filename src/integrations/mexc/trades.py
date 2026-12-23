"""MEXC USDT-M recent trades."""

from __future__ import annotations

from typing import Any, AsyncIterator, cast

from src.book import time_ms
from src.http import request_json
from src.integrations.mexc.candles import _symbol
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_DEALS = "https://contract.mexc.com/api/v1/contract/deals/{symbol}"
_DETAIL = "https://contract.mexc.com/api/v1/contract/detail"
_WS = "wss://contract.mexc.com/edge"
_CONTRACT_SIZE: dict[str, float] = {}


async def _contract_size(symbol: str) -> float:
    cached = _CONTRACT_SIZE.get(symbol)
    if cached is not None:
        return cached
    payload = cast(
        dict[str, Any],
        await request_json("GET", _DETAIL, params={"symbol": symbol}),
    )
    data = payload.get("data")
    row = cast(dict[str, Any], data[0] if isinstance(data, list) else data)
    size = float(row["contractSize"])
    _CONTRACT_SIZE[symbol] = size
    return size


def _side(value: Any) -> str:
    if value in {1, "1"}:
        return "buy"
    if value in {2, "2"}:
        return "sell"
    return ""


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest public prints, oldest first. Size is base coin. `side` is the taker."""
    name = _symbol(ticker)
    payload = cast(
        dict[str, Any],
        await request_json("GET", _DEALS.format(symbol=name), params={"limit": max(1, min(limit, 100))}),
    )
    if payload.get("success") is False:
        raise RuntimeError(f"mexc trades {ticker}: {payload}"[:400])
    unit = await _contract_size(name)
    raw = cast(list[dict[str, Any]], payload.get("data") or [])
    rows: list[Trade] = []
    for row in raw:
        contracts = float(row["v"])
        rows.append(
            Trade(
                venue="mexc",
                ticker=ticker,
                time_ms=time_ms(row.get("t")),
                price=float(row["p"]),
                size=contracts * unit,
                side=_side(row.get("T")),
                trade_id=str(row.get("i")),
            )
        )
    return newest(rows, limit)


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each public print. Size is base coin. `side` is the taker."""
    name = _symbol(ticker)
    unit = await _contract_size(name)

    async def session() -> AsyncIterator[Trade]:
        async with JsonSocket(_WS, ping={"method": "ping"}, ping_interval=15) as ws:
            await ws.send({"method": "sub.deal", "param": {"symbol": name}})
            async for msg in ws:
                if msg.get("channel") != "push.deal":
                    continue
                for row in msg.get("data") or []:
                    yield Trade(
                        venue="mexc",
                        ticker=ticker,
                        time_ms=time_ms(row.get("t")),
                        price=float(row["p"]),
                        size=float(row["v"]) * unit,
                        side=_side(row.get("T")),
                        trade_id=str(row.get("i")),
                    )

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
