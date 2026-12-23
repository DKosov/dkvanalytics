"""Print Lighter L2 book levels.

    python scripts/lighter_levels.py
    python scripts/lighter_levels.py ETH
    python scripts/lighter_levels.py BTC --levels 10
    python scripts/lighter_levels.py BTC --follow
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
from typing import Optional

from src.book import print_book
from src.integrations.lighter.book import subscribe_orderbook


async def run(ticker: str, levels: int, follow: bool, market_id: Optional[int]) -> None:
    async for book in subscribe_orderbook(ticker, levels=levels, market_id=market_id):
        if follow:
            print("\033[H\033[J", end="")
        print_book(book)
        if not follow:
            break
    await asyncio.sleep(0.05)


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Lighter L2 book levels.")
    parser.add_argument("ticker", nargs="?", default="BTC")
    parser.add_argument("--levels", type=int, default=20)
    parser.add_argument("--market-id", type=int, default=None)
    parser.add_argument("--follow", action="store_true", help="keep printing live updates")
    args = parser.parse_args()
    try:
        asyncio.run(run(args.ticker, args.levels, args.follow, args.market_id))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
