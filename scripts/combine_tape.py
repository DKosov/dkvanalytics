"""Record trades and 10-level books from four venues over websocket.

Each line is one event: a public trade, or a book snapshot after an order-book
update. Books keep 10 bid levels and 10 ask levels. Snapshot trades that
printed before the run are dropped. Several tickers share one clock and write
one file each.

    python scripts/combine_tape.py
    python scripts/combine_tape.py BTC --seconds 30 --levels 10
    python scripts/combine_tape.py BTC ETH SOL --seconds 30 --levels 10
    python scripts/combine_tape.py ETH --out data/tape/eth.jsonl
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import json
import time
import warnings
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Optional

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.book import OrderBook
from src.integrations.arcus.book import subscribe_orderbook as arcus_book
from src.integrations.arcus.trades import subscribe_trades as arcus_trades
from src.integrations.binance.book import subscribe_orderbook as binance_book
from src.integrations.binance.trades import subscribe_trades as binance_trades
from src.integrations.hyperliquid.book import subscribe_orderbook as hyperliquid_book
from src.integrations.hyperliquid.trades import subscribe_trades as hyperliquid_trades
from src.integrations.lighter.book import subscribe_orderbook as lighter_book
from src.integrations.lighter.trades import subscribe_trades as lighter_trades
from src.paths import TAPE_ROOT

VENUES = ("binance", "hyperliquid", "arcus", "lighter")
BOOKS: dict[str, Callable[..., Any]] = {
    "binance": binance_book,
    "hyperliquid": hyperliquid_book,
    "arcus": arcus_book,
    "lighter": lighter_book,
}
TRADES: dict[str, Callable[..., Any]] = {
    "binance": binance_trades,
    "hyperliquid": hyperliquid_trades,
    "arcus": arcus_trades,
    "lighter": lighter_trades,
}

# Venue clocks can sit a few seconds off this machine.
_TRADE_SKEW_MS = 5000


def _stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def _bbo(book: Optional[OrderBook]) -> str:
    if book is None or not book["bids"] or not book["asks"]:
        return "—"
    return f"{book['bids'][0]['price']}/{book['asks'][0]['price']}"


def _ticker_name(ticker: str) -> str:
    return ticker.replace("/", "_").replace(":", "_")


def _path(ticker: str, start_ms: int, out: Optional[str], many: bool) -> Path:
    if out and not many:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    root = Path(out) if out else TAPE_ROOT
    path = root / _ticker_name(ticker) / f"{_stamp(start_ms)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def record_ticker(
    ticker: str,
    levels: int,
    path: Path,
    start_ms: int,
    stop: asyncio.Event,
) -> Path:
    latest: dict[str, OrderBook] = {}
    counts: Counter[str] = Counter()
    lock = asyncio.Lock()
    handle = path.open("w", encoding="utf-8")

    async def write(row: dict[str, Any]) -> None:
        async with lock:
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")
            counts[f"{row['kind']}:{row['venue']}"] += 1
            total = sum(counts.values())
            if total % 20 == 0:
                handle.flush()

    async def consume_book(name: str) -> None:
        try:
            async for book in BOOKS[name](ticker, levels=levels):
                if stop.is_set():
                    break
                if not book.get("bids") or not book.get("asks"):
                    continue
                latest[name] = book
                await write(
                    {
                        "fetch_ms": int(time.time() * 1000),
                        "kind": "book",
                        "venue": name,
                        "ticker": ticker,
                        "book": book,
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"{ticker} {name} book {type(exc).__name__}: {exc}")

    async def consume_trades(name: str) -> None:
        try:
            async for trade in TRADES[name](ticker):
                if stop.is_set():
                    break
                if int(trade["time_ms"]) < start_ms - _TRADE_SKEW_MS:
                    continue
                await write(
                    {
                        "fetch_ms": int(time.time() * 1000),
                        "kind": "trade",
                        "venue": name,
                        "ticker": ticker,
                        "trade": trade,
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"{ticker} {name} trades {type(exc).__name__}: {exc}")

    async def status() -> None:
        while not stop.is_set():
            await asyncio.sleep(1)
            async with lock:
                books = dict(latest)
                snap = Counter(counts)
            bits = [ticker]
            for name in VENUES:
                bits.append(
                    f"{name[:2]} {_bbo(books.get(name))} "
                    f"b{snap[f'book:{name}']} t{snap[f'trade:{name}']}"
                )
            print("  ".join(bits))

    tasks = [asyncio.create_task(consume_book(name)) for name in VENUES]
    tasks.extend(asyncio.create_task(consume_trades(name)) for name in VENUES)
    tasks.append(asyncio.create_task(status()))
    print(f"recording {ticker} trades + {levels}-level books -> {path}")
    try:
        await stop.wait()
    except asyncio.CancelledError:
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        handle.flush()
        handle.close()
    books_n = sum(counts[f"book:{name}"] for name in VENUES)
    trades_n = sum(counts[f"trade:{name}"] for name in VENUES)
    print(f"saved {ticker} {books_n} books and {trades_n} trades in {path}")
    return path


async def record(
    tickers: list[str],
    seconds: float,
    levels: int,
    out: Optional[str],
) -> list[Path]:
    start_ms = int(time.time() * 1000)
    many = len(tickers) > 1
    stop = asyncio.Event()
    paths = [_path(ticker, start_ms, out, many) for ticker in tickers]
    print(
        f"recording {', '.join(tickers)} trades + {levels}-level books "
        f"for {seconds:.0f}s"
    )
    tasks = [
        asyncio.create_task(record_ticker(ticker, levels, path, start_ms, stop))
        for ticker, path in zip(tickers, paths)
    ]
    try:
        await asyncio.sleep(seconds)
    except asyncio.CancelledError:
        pass
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Record Binance, Hyperliquid, Arcus, and Lighter trades and 10-level books."
    )
    parser.add_argument("tickers", nargs="*", default=["BTC"])
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--levels", type=int, default=10)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    tickers = [ticker.upper() for ticker in args.tickers] or ["BTC"]
    try:
        asyncio.run(record(tickers, args.seconds, args.levels, args.out))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
