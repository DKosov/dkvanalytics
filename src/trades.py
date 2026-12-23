"""Shared recent-trade print and live tape."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Optional, TypedDict


class Trade(TypedDict):
    venue: str
    ticker: str
    time_ms: int
    price: float
    size: float
    side: str
    trade_id: str


def _num(value: float) -> str:
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def print_trades(rows: list[Trade]) -> None:
    if not rows:
        print("no trades")
        return
    head = rows[-1]
    stamp = datetime.fromtimestamp(head["time_ms"] / 1000, tz=timezone.utc)
    print(f"{head['venue'].title()} {head['ticker']}  {len(rows)} trades  latest {stamp:%Y-%m-%d %H:%M:%S} UTC")
    print(f"{'time':<12}  {'side':<4}  {'price':>14}  {'size':>14}  id")
    for row in rows:
        when = datetime.fromtimestamp(row["time_ms"] / 1000, tz=timezone.utc)
        print(
            f"{when:%H:%M:%S.%f}"[:-3]
            + f"  {row['side']:<4}  {_num(row['price']):>14}  {_num(row['size']):>14}  {row['trade_id']}"
        )


def print_trade(row: Trade) -> None:
    when = datetime.fromtimestamp(row["time_ms"] / 1000, tz=timezone.utc)
    print(
        f"{row['venue'].title()} {row['ticker']}  {when:%H:%M:%S.%f}"[:-3]
        + f"  {row['side']:<4}  {_num(row['price']):>14}  {_num(row['size']):>14}  {row['trade_id']}"
    )


class TradeHandler:
    """Async iterator over a live trade tape. `trade` is the latest print."""

    def __init__(
        self,
        subscribe: Callable[..., AsyncIterator[Trade]],
        ticker: str,
        **kwargs: Any,
    ) -> None:
        self.ticker = ticker
        self._subscribe = subscribe
        self._kwargs = kwargs
        self.trade: Optional[Trade] = None

    def __aiter__(self) -> AsyncIterator[Trade]:
        return self.stream()

    async def stream(self) -> AsyncIterator[Trade]:
        async for trade in self._subscribe(self.ticker, **self._kwargs):
            self.trade = trade
            yield trade


def newest(rows: list[Trade], limit: int) -> list[Trade]:
    ordered = sorted(rows, key=lambda row: (row["time_ms"], row["trade_id"]))
    if limit > 0 and len(ordered) > limit:
        return ordered[-limit:]
    return ordered
