"""Print optimal Arcus / Lighter scale levels.

A ladder is printed only when the later window still has a positive median
unit after fees and funding. Buy is long Arcus. The variable is the Lighter
market id. The listed markets are kept, and the ten pairs with the highest
current-day notional on the thinner venue are added.

    python scripts/arcus_lighter_levels.py
    python scripts/arcus_lighter_levels.py --week 2026-W42
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, cast

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from scripts.hl_lighter_spread import (
    Client,
    fetch_arcus_candles,
    fetch_arcus_funding,
    fetch_arcus_markets,
    fetch_lt_candles,
    fetch_lt_funding,
    lighter_markets,
)
from src.utils.spread import (
    Role,
    arcus_fee_bps,
    best_scale_ladder,
    build_panel,
    print_funding_week,
    print_ladder,
    restrict_week,
)
from scripts.top_tickers import arcus_volumes, lighter_volumes, top_pairs


@dataclass(frozen=True)
class Market:
    name: str
    arcus_symbol: str
    lt_symbol: str


MARKETS = (
    Market("BTC", "BTC-USD", "BTC"),
    Market("ETH", "ETH-USD", "ETH"),
    Market("NVDA", "NVDA-USD", "NVDA"),
    Market("QQQ", "QQQ-USD", "QQQ"),
    Market("HYPE", "HYPE-USD", "HYPE"),
)


def load_markets(client: Client) -> tuple[Market, ...]:
    """Listed markets, plus today's ten most active pairs that are not already listed."""
    ranked = top_pairs(arcus_volumes(client), lighter_volumes(client))
    found = {market.name for market in MARKETS}
    extra = tuple(
        Market(name, left, right) for name, left, right, _volume in ranked if name not in found
    )
    return MARKETS + extra


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Arcus / Lighter scale levels.")
    parser.add_argument("--week", default=None, help="ISO week inside the download, e.g. 2026-W42")
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--staking-discount", type=float, default=0.0)
    args = parser.parse_args()

    week = cast(Optional[str], args.week)
    lookback_days = int(args.lookback_days)
    now_s = int(datetime.now(timezone.utc).timestamp())
    now_us = now_s * 1_000_000
    start_s = now_s - lookback_days * 24 * 3600

    client = Client(pause_s=0.2)
    markets = load_markets(client)
    books = lighter_markets(client)
    arcus = fetch_arcus_markets(client)
    for market in markets:
        if market.arcus_symbol not in arcus:
            raise KeyError(f"Arcus market not found: {market.arcus_symbol}")
        arcus_row = arcus[market.arcus_symbol]
        if str(arcus_row.get("status")) != "ONLINE":
            continue
        matches = books[(books["symbol"] == market.lt_symbol) & (books["market_type"] == "perp")]
        if matches.empty:
            raise KeyError(f"Lighter market not found: {market.lt_symbol}")
        lighter_row = matches.iloc[0]
        market_id = int(lighter_row["market_id"])
        panel = restrict_week(
            build_panel(
                fetch_arcus_candles(client, market.arcus_symbol, start_s * 1_000_000, now_us),
                fetch_lt_candles(client, market_id, start_s, now_s),
                fetch_arcus_funding(client, market.arcus_symbol, start_s * 1_000_000, now_us),
                fetch_lt_funding(client, market_id, start_s, now_s),
            ),
            week,
        )
        if panel.empty:
            continue
        fees: dict[Role, float] = {}
        for role in ("taker", "maker"):
            lt_field = "taker_fee" if role == "taker" else "maker_fee"
            fees[role] = arcus_fee_bps(arcus_row, role) + float(lighter_row[lt_field]) * 1e4
        print_funding_week(market.name, "Arcus", "Lighter", panel)
        chosen = best_scale_ladder(panel, fees)
        if chosen is None:
            continue
        print_ladder(market_id, chosen)


if __name__ == "__main__":
    main()
