"""Print optimal Hyperliquid / Lighter scale levels.

A ladder is printed only when the later window still has a positive median
unit after fees and funding. Buy is long Hyperliquid. The variable is the
Lighter market id. The listed markets are kept, and the ten pairs with the
highest current-day notional on the thinner venue are added.

    python scripts/hyper_lighter_levels.py
    python scripts/hyper_lighter_levels.py --week 2026-W42
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Optional, cast

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

import pandas as pd

from scripts.hl_lighter_spread import (
    MARKETS,
    Client,
    Market,
    fetch_hl_candles,
    fetch_hl_funding,
    fetch_lt_candles,
    fetch_lt_funding,
    hyperliquid_asset,
    lighter_markets,
)
from src.utils.spread import (
    Role,
    best_scale_ladder,
    build_panel,
    fee_quote,
    print_funding_week,
    print_ladder,
    restrict_week,
)
from scripts.top_tickers import hyperliquid_volumes, lighter_volumes, top_pairs


def load_panel(
    client: Client,
    market: Market,
    books: pd.DataFrame,
    lookback_days: int,
    week: Optional[str],
) -> tuple[pd.DataFrame, dict[str, Any], pd.Series[Any]]:
    asset = hyperliquid_asset(client, market.hl_coin)
    matches = books[(books["symbol"] == market.lt_symbol) & (books["market_type"] == "perp")]
    if matches.empty:
        raise KeyError(f"Lighter market not found: {market.lt_symbol}")
    lighter_row = matches.iloc[0]
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - lookback_days * 24 * 3600 * 1000
    hl_candles = fetch_hl_candles(client, market.hl_coin, start_ms, now_ms)
    start_s = int(hl_candles["time"].iloc[0].timestamp())
    end_s = int(datetime.now(timezone.utc).timestamp())
    panel = build_panel(
        hl_candles,
        fetch_lt_candles(client, int(lighter_row["market_id"]), start_s, end_s),
        fetch_hl_funding(client, market.hl_coin, start_s * 1000, now_ms),
        fetch_lt_funding(client, int(lighter_row["market_id"]), start_s, end_s),
    )
    return restrict_week(panel, week), asset, lighter_row


def load_markets(client: Client) -> tuple[Market, ...]:
    """Listed markets, plus today's ten most active pairs that are not already listed."""
    ranked = top_pairs(hyperliquid_volumes(client), lighter_volumes(client))
    found = {market.name for market in MARKETS}
    extra = tuple(
        Market(name, left, right) for name, left, right, _volume in ranked if name not in found
    )
    return MARKETS + extra


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Hyperliquid / Lighter scale levels.")
    parser.add_argument("--week", default=None, help="ISO week inside the download, e.g. 2026-W42")
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--staking-discount", type=float, default=0.0)
    args = parser.parse_args()

    client = Client(pause_s=0.15)
    markets = load_markets(client)
    books = lighter_markets(client)
    week = cast(Optional[str], args.week)
    lookback_days = int(args.lookback_days)
    staking_discount = float(args.staking_discount)
    for market in markets:
        panel, asset, lighter_row = load_panel(client, market, books, lookback_days, week)
        if panel.empty:
            continue
        fees: dict[Role, float] = {}
        for role in ("taker", "maker"):
            quote = fee_quote(asset, lighter_row, role, staking_discount)
            fees[role] = quote.hl_bps_per_fill + quote.lt_bps_per_fill
        print_funding_week(market.name, "Hyperliquid", "Lighter", panel)
        chosen = best_scale_ladder(panel, fees)
        if chosen is None:
            continue
        print_ladder(int(lighter_row["market_id"]), chosen)


if __name__ == "__main__":
    main()
