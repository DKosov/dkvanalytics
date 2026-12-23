"""Print Arcus L2 book levels.

    python scripts/arcus_levels.py
    python scripts/arcus_levels.py ETH-USD
    python scripts/arcus_levels.py BTC --levels 10
    python scripts/arcus_levels.py BTC --follow
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio

from src.book import print_book
from src.integrations.arcus.book import subscribe_orderbook


async def run(ticker: str, levels: int, follow: bool) -> None:
    async for book in subscribe_orderbook(ticker, levels=levels):
        if follow:
            print("\033[H\033[J", end="")
        print_book(book)
        if not follow:
            break
    await asyncio.sleep(0.05)


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Arcus L2 book levels.")
    parser.add_argument("ticker", nargs="?", default="BTC")
    parser.add_argument("--levels", type=int, default=20)
    parser.add_argument("--follow", action="store_true", help="keep printing live updates")
    args = parser.parse_args()
    try:
        asyncio.run(run(args.ticker, args.levels, args.follow))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
