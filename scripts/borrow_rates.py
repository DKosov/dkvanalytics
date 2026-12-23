"""Fetch the current spot borrow rate on each exchange that publishes one.

    python scripts/borrow_rates.py
    python scripts/borrow_rates.py --assets BTC,ETH,SOL,USDC,USDT
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import warnings
from typing import Any, Awaitable, Callable, Optional, Sequence

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.integrations.aave.borrow import borrow_rates as aave_rates
from src.integrations.binance.borrow import borrow_rates as binance_rates
from src.integrations.bybit.borrow import borrow_rates as bybit_rates
from src.integrations.hyperliquid.borrow import borrow_rates as hyperliquid_rates

DEFAULT_ASSETS = ("BTC", "ETH", "SOL", "USDC", "USDT")

# Venues in this repo with no public current borrow rate.
NO_BORROW = (
    ("mexc", "margin borrow rate needs an API key"),
    ("lighter", "no borrow market"),
    ("arcus", "no borrow market"),
    ("uniswap", "no borrow market"),
    ("deribit", "no borrow market"),
    ("yahoo", "no borrow market"),
)

BorrowFetch = Callable[[Sequence[str]], Awaitable[list[dict[str, Any]]]]

FETCHERS: dict[str, BorrowFetch] = {
    "binance": binance_rates,
    "bybit": bybit_rates,
    "hyperliquid": hyperliquid_rates,
    "aave": aave_rates,
}


def _pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.3f}%"


async def fetch_all(assets: tuple[str, ...]) -> dict[str, list[dict[str, Any]]]:
    names = list(FETCHERS)
    results = await asyncio.gather(*(FETCHERS[name](assets) for name in names), return_exceptions=True)
    out: dict[str, list[dict[str, Any]]] = {}
    for name, result in zip(names, results):
        if isinstance(result, BaseException):
            print(f"{name}: {result}")
            out[name] = []
            continue
        out[name] = result
    return out


def print_table(assets: tuple[str, ...], fetched: dict[str, list[dict[str, Any]]]) -> None:
    venues = list(FETCHERS)
    header = f"{'asset':<8}" + "".join(f"{venue:>14}" for venue in venues)
    print(header)
    print("-" * len(header))
    for asset in assets:
        cells = []
        for venue in venues:
            match = next((row for row in fetched.get(venue, []) if _same_asset(venue, asset, str(row["asset"]))), None)
            cells.append(_pct(None if match is None else match.get("borrow_apy")))
        print(f"{asset:<8}" + "".join(f"{cell:>14}" for cell in cells))
    print()
    for venue, reason in NO_BORROW:
        print(f"{venue}: {reason}")


def _same_asset(venue: str, asked: str, listed: str) -> bool:
    asked_u = asked.upper()
    listed_u = listed.upper()
    if asked_u == listed_u:
        return True
    aliases = {
        "aave": {"BTC": "WBTC", "ETH": "WETH"},
        "hyperliquid": {"BTC": "UBTC", "USDT": "USDT0"},
    }
    return aliases.get(venue, {}).get(asked_u) == listed_u


async def _run(assets: tuple[str, ...]) -> None:
    fetched = await fetch_all(assets)
    print_table(assets, fetched)


def main() -> None:
    parser = argparse.ArgumentParser(description="Current spot borrow rate by exchange")
    parser.add_argument("--assets", default=",".join(DEFAULT_ASSETS), help="comma-separated assets")
    args = parser.parse_args()
    assets = tuple(part.strip().upper() for part in str(args.assets).split(",") if part.strip())
    if not assets:
        raise SystemExit("--assets must name at least one asset")
    asyncio.run(_run(assets))


if __name__ == "__main__":
    main()
