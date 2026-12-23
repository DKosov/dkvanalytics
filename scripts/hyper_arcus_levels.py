"""Print optimal Hyperliquid / Arcus scale levels.

A ladder is printed only when the later window still has a positive median
unit after fees and funding. Buy is long Hyperliquid. The variable is the
Arcus market id. The listed markets are kept, and the ten pairs with the
highest current-day notional on the thinner venue are added.

    python scripts/hyper_arcus_levels.py
    python scripts/hyper_arcus_levels.py --week 2026-W42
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
    fetch_hl_candles,
    fetch_hl_funding,
    hyperliquid_asset,
)
from src.utils.spread import (
    Role,
    arcus_fee_bps,
    best_scale_ladder,
    build_panel,
    hl_fee_rate,
    print_funding_week,
    print_ladder,
    restrict_week,
)
from scripts.top_tickers import arcus_volumes, hyperliquid_volumes, top_pairs


@dataclass(frozen=True)
class Market:
    name: str
    hl_coin: str
    arcus_symbol: str


MARKETS = (Market("BTC", "BTC", "BTC-USD"),)


def load_markets(client: Client) -> tuple[Market, ...]:
    """Listed markets, plus today's ten most active pairs that are not already listed."""
    ranked = top_pairs(hyperliquid_volumes(client), arcus_volumes(client))
    found = {market.name for market in MARKETS}
    extra = tuple(
        Market(name, left, right) for name, left, right, _volume in ranked if name not in found
    )
    return MARKETS + extra


def main() -> None:
    parser = argparse.ArgumentParser(description="Print Hyperliquid / Arcus scale levels.")
    parser.add_argument("--week", default=None, help="ISO week inside the download, e.g. 2026-W42")
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--staking-discount", type=float, default=0.0)
    args = parser.parse_args()

    week = cast(Optional[str], args.week)
    lookback_days = int(args.lookback_days)
    staking_discount = float(args.staking_discount)
    now_s = int(datetime.now(timezone.utc).timestamp())
    now_ms = now_s * 1000
    now_us = now_s * 1_000_000
    start_ms = now_ms - lookback_days * 24 * 3600 * 1000

    client = Client(pause_s=0.2)
    markets = load_markets(client)
    arcus = fetch_arcus_markets(client)
    for market in markets:
        if market.arcus_symbol not in arcus:
            raise KeyError(f"Arcus market not found: {market.arcus_symbol}")
        arcus_row = arcus[market.arcus_symbol]
        if str(arcus_row.get("status")) != "ONLINE":
            continue
        asset = hyperliquid_asset(client, market.hl_coin)
        hl_candles = fetch_hl_candles(client, market.hl_coin, start_ms, now_ms)
        if hl_candles.empty:
            raise RuntimeError(f"no Hyperliquid candles for {market.hl_coin}")
        start_s = int(hl_candles["time"].iloc[0].timestamp())
        start_us = start_s * 1_000_000
        panel = restrict_week(
            build_panel(
                hl_candles,
                fetch_arcus_candles(client, market.arcus_symbol, start_us, now_us),
                fetch_hl_funding(client, market.hl_coin, start_ms, now_ms),
                fetch_arcus_funding(client, market.arcus_symbol, start_us, now_us),
            ),
            week,
        )
        if panel.empty:
            continue
        fees: dict[Role, float] = {}
        for role in ("taker", "maker"):
            scale = asset.get("deployerFeeScale")
            scale_f = None if scale is None else float(scale)
            growth = str(asset.get("growthMode", "")).lower() == "enabled"
            hl_bps = hl_fee_rate(scale_f, growth, role, staking_discount) * 1e4
            fees[role] = hl_bps + arcus_fee_bps(arcus_row, role)
        print_funding_week(market.name, "Hyperliquid", "Arcus", panel)
        chosen = best_scale_ladder(panel, fees)
        if chosen is None:
            continue
        print_ladder(int(arcus_row["marketId"]), chosen)


if __name__ == "__main__":
    main()
