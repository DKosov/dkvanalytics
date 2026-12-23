"""Record Binance, Hyperliquid, Arcus, and Lighter books for one minute.

Each line is a timestamped snapshot of the latest book on every venue.

    python scripts/combine_books.py
    python scripts/combine_books.py ETH --seconds 60 --levels 10
    python scripts/combine_books.py BTC --out data/books/btc.jsonl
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
from datetime import datetime, timezone
from typing import Any, Callable, Optional

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.book import OrderBook
from src.integrations.arcus.book import subscribe_orderbook as arcus_book
from src.integrations.binance.book import subscribe_orderbook as binance_book
from src.integrations.hyperliquid.book import subscribe_orderbook as hyperliquid_book
from src.integrations.lighter.book import subscribe_orderbook as lighter_book
from src.paths import BOOKS_ROOT

VENUES: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("binance", binance_book),
    ("hyperliquid", hyperliquid_book),
    ("arcus", arcus_book),
    ("lighter", lighter_book),
)

ROOT = BOOKS_ROOT


def _stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def _bbo(book: Optional[OrderBook]) -> str:
    if book is None or not book["bids"] or not book["asks"]:
        return "—"
    return f"{book['bids'][0]['price']}/{book['asks'][0]['price']}"


def _path(ticker: str, start_ms: int, out: Optional[str]) -> Path:
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    name = ticker.replace("/", "_").replace(":", "_")
    path = ROOT / name / f"{_stamp(start_ms)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def record(ticker: str, seconds: float, levels: int, out: Optional[str]) -> Path:
    start_ms = int(time.time() * 1000)
    path = _path(ticker, start_ms, out)
    latest: dict[str, OrderBook] = {}
    lock = asyncio.Lock()
    stop = asyncio.Event()
    writes = 0
    handle = path.open("w", encoding="utf-8")

    async def consume(name: str, subscribe: Callable[..., Any]) -> None:
        nonlocal writes
        try:
            async for book in subscribe(ticker, levels=levels):
                if stop.is_set():
                    break
                async with lock:
                    latest[name] = book
                    row = {
                        "time_ms": int(time.time() * 1000),
                        "binance": latest.get("binance"),
                        "hyperliquid": latest.get("hyperliquid"),
                        "arcus": latest.get("arcus"),
                        "lighter": latest.get("lighter"),
                    }
                    handle.write(json.dumps(row, separators=(",", ":")) + "\n")
                    writes += 1
                    if writes % 20 == 0:
                        handle.flush()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"{name} {type(exc).__name__}: {exc}")

    async def status() -> None:
        while not stop.is_set():
            await asyncio.sleep(1)
            async with lock:
                n = writes
                books = dict(latest)
            have = ",".join(name for name, _ in VENUES if name in books) or "none"
            print(
                f"{n:>5}  bn {_bbo(books.get('binance'))}  "
                f"hl {_bbo(books.get('hyperliquid'))}  "
                f"ar {_bbo(books.get('arcus'))}  "
                f"lt {_bbo(books.get('lighter'))}  [{have}]"
            )

    tasks = [asyncio.create_task(consume(name, subscribe)) for name, subscribe in VENUES]
    tasks.append(asyncio.create_task(status()))
    print(f"recording {ticker} for {seconds:.0f}s -> {path}")
    try:
        await asyncio.sleep(seconds)
    except asyncio.CancelledError:
        pass
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        handle.flush()
        handle.close()
    print(f"saved {writes} snapshots in {path}")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Record Binance, Hyperliquid, Arcus, and Lighter books."
    )
    parser.add_argument("ticker", nargs="?", default="BTC")
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--levels", type=int, default=20)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    try:
        asyncio.run(record(args.ticker, args.seconds, args.levels, args.out))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
