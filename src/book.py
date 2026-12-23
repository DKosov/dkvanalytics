"""Shared live L2 book types."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Iterable, Optional, TypedDict


class Level(TypedDict):
    price: float
    size: float


class OrderBook(TypedDict):
    venue: str
    ticker: str
    time_ms: int
    bids: list[Level]
    asks: list[Level]


def time_ms(value: Any) -> int:
    if value is None:
        return 0
    stamp = int(value)
    if stamp < 10**12:
        return stamp * 1000
    if stamp < 10**15:
        return stamp
    return stamp // 1000


def parse_levels(rows: Any) -> list[tuple[str, float]]:
    levels: list[tuple[str, float]] = []
    for row in rows or []:
        if isinstance(row, dict):
            price = row.get("price", row.get("px"))
            size = row.get("size", row.get("sz", row.get("qty")))
        else:
            price, size = row[0], row[1]
        if price is None or size is None:
            continue
        levels.append((str(price), float(size)))
    return levels


def nearest(value: int, choices: tuple[int, ...]) -> int:
    for choice in choices:
        if value <= choice:
            return choice
    return choices[-1]


class LocalBook:
    """Price-keyed bids/asks. Size 0 deletes a level."""

    def __init__(self) -> None:
        self.bids: dict[str, float] = {}
        self.asks: dict[str, float] = {}
        self.time_ms: int = 0

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()

    def replace(
        self,
        bids: Iterable[tuple[str, float]],
        asks: Iterable[tuple[str, float]],
    ) -> None:
        self.clear()
        self.apply(bids, asks)

    def apply(
        self,
        bids: Iterable[tuple[str, float]],
        asks: Iterable[tuple[str, float]],
    ) -> None:
        _apply_side(self.bids, bids)
        _apply_side(self.asks, asks)

    def snapshot(self, venue: str, ticker: str, levels: int) -> OrderBook:
        bids = sorted(self.bids.items(), key=lambda item: float(item[0]), reverse=True)
        asks = sorted(self.asks.items(), key=lambda item: float(item[0]))
        return OrderBook(
            venue=venue,
            ticker=ticker,
            time_ms=self.time_ms,
            bids=[Level(price=float(price), size=size) for price, size in bids[:levels]],
            asks=[Level(price=float(price), size=size) for price, size in asks[:levels]],
        )


def _apply_side(side: dict[str, float], rows: Iterable[tuple[str, float]]) -> None:
    for price, size in rows:
        if size <= 0:
            side.pop(price, None)
        else:
            side[price] = size


class OrderBookHandler:
    """Async iterator over a live L2 book. `book` is the latest snapshot."""

    def __init__(
        self,
        subscribe: Callable[..., AsyncIterator[OrderBook]],
        ticker: str,
        **kwargs: Any,
    ) -> None:
        self.ticker = ticker
        self._subscribe = subscribe
        self._kwargs = kwargs
        self.book: Optional[OrderBook] = None

    def __aiter__(self) -> AsyncIterator[OrderBook]:
        return self.stream()

    async def stream(self) -> AsyncIterator[OrderBook]:
        async for book in self._subscribe(self.ticker, **self._kwargs):
            self.book = book
            yield book


def _num(value: float) -> str:
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def _row(bid: Optional[Level], ask: Optional[Level]) -> str:
    left = f"{_num(bid['size']):>14}  {_num(bid['price']):>14}" if bid else f"{'':>14}  {'':>14}"
    right = f"{_num(ask['price']):<14}  {_num(ask['size']):<14}" if ask else ""
    return f"{left}    {right}"


def print_book(book: OrderBook) -> None:
    bids = book["bids"]
    asks = book["asks"]
    stamp = datetime.fromtimestamp(book["time_ms"] / 1000, tz=timezone.utc)
    best_bid = bids[0]["price"] if bids else None
    best_ask = asks[0]["price"] if asks else None
    extra = ""
    if best_bid is not None and best_ask is not None and best_bid + best_ask:
        mid = 0.5 * (best_bid + best_ask)
        extra = f"  spread {_num(best_ask - best_bid)}  ({(best_ask - best_bid) / mid * 1e4:.2f} bps)"
    venue = book["venue"].title()
    print(f"{venue} {book['ticker']}  {stamp:%Y-%m-%d %H:%M:%S} UTC{extra}")
    print(f"{'size':>14}  {'bid':>14}    {'ask':<14}  {'size':<14}")
    for i in range(max(len(bids), len(asks))):
        print(_row(bids[i] if i < len(bids) else None, asks[i] if i < len(asks) else None))
