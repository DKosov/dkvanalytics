"""Optimal Hyperliquid–Lighter scale ladder for each pair in a ticker file.

Same fit as `notebooks/hl_lighter_stocks.ipynb` and `src.backtest`: 60% train / 40% test,
maker vs taker, funding on every open unit, rungs shifted by short-first-venue
carry. Prints the chosen ladder and week profit after fees and funding.

Hyperliquid only keeps about 5,000 one-minute bars, so a 14-day request is
still that snapshot on the HL leg.

    python scripts/hl_lighter_ladders.py
    python scripts/hl_lighter_ladders.py --file hyperliquid_lighter.txt --lookback-days 14
    python scripts/hl_lighter_ladders.py --only WTI
    python scripts/hl_lighter_ladders.py --min-hl-volume
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import warnings
from typing import Optional, Tuple

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.backtest.forecast import Forecast, forecast_pair, print_forecast
from src.backtest.pairs import Pair
from src.integrations.hyperliquid.volumes import volumes
from scripts._path import project_file
from scripts.top_tickers import PRICE_SCALE, _key

DEFAULT_FILE = "hyperliquid_lighter.txt"


def load_pairs(path: str) -> list[Pair]:
    rows: list[Pair] = []
    with project_file(path).open() as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            hl_ticker, lt_ticker = [part.strip() for part in line.split(",", 1)]
            rows.append(
                Pair(
                    name=_key(hl_ticker),
                    first_venue="hyperliquid",
                    second_venue="lighter",
                    first_ticker=hl_ticker,
                    second_ticker=lt_ticker,
                    first_price_scale=PRICE_SCALE.get(hl_ticker, 1.0),
                )
            )
    return rows


async def sort_by_volume(pairs: list[Pair], min_volume: float) -> list[Pair]:
    hl = {symbol: volume for symbol, volume, _price in await volumes()}
    ranked = sorted(pairs, key=lambda pair: hl.get(pair.first_ticker, 0.0), reverse=True)
    if min_volume <= 0:
        return ranked
    kept = [pair for pair in ranked if hl.get(pair.first_ticker, 0.0) >= min_volume]
    skipped = len(ranked) - len(kept)
    if skipped:
        print(f"# skip {skipped} tickers with Hyperliquid 24h volume < ${min_volume:,.0f}")
    return kept


def _keep(pair: Pair, only: Optional[str]) -> bool:
    if only is None:
        return True
    needle = only.upper()
    return needle in {
        pair.name.upper(),
        pair.first_ticker.upper(),
        pair.second_ticker.upper(),
    }


def _usd(value: float) -> str:
    return f"-${abs(value):,.2f}" if value < 0 else f"${value:,.2f}"


def print_summary(forecasts: list[Forecast]) -> None:
    print("# summary  closed net after fees and funding / 1 unit")
    ranked = sorted(forecasts, key=lambda row: row.profit.closed_net_bps, reverse=True)
    day_min = 24 * 60
    for row in ranked:
        flag = "confirmed" if row.confirmed else "unconfirmed"
        print(
            f"{row.pair.name:16} {row.role:6} {flag:12}  "
            f"{row.profit.closed_net_bps:+8.2f} bps  "
            f"{_usd(row.profit.usd_closed):>12}  "
            f"funding {row.profit.funding_bps:+6.2f}  "
            f"{row.profit.closes:4} closes  "
            f"{row.minutes:5} min  "
            f"hl {_usd(row.mean_first_notional * day_min):>14}  "
            f"lt {_usd(row.mean_second_notional * day_min):>14}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fit a Hyperliquid–Lighter ladder for every pair in a file."
    )
    parser.add_argument("--file", default=DEFAULT_FILE)
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--staking-discount", type=float, default=0.0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--min-hl-volume",
        nargs="?",
        const=5_000_000.0,
        default=0.0,
        type=float,
        help="Skip tickers with Hyperliquid 24h notional below this USD amount. "
        "Bare flag uses 5,000,000.",
    )
    parser.add_argument("--only", default=None, help="Name or ticker substring filter.")
    args = parser.parse_args()
    pairs = [pair for pair in load_pairs(args.file) if _keep(pair, args.only)]
    if not pairs:
        raise SystemExit("no pairs to run")

    asyncio.run(
        run(
            pairs,
            lookback_days=int(args.lookback_days),
            staking_discount=float(args.staking_discount),
            limit=int(args.limit),
            min_hl_volume=float(args.min_hl_volume),
        )
    )


async def _forecast(
    pair: Pair,
    lookback_days: int,
    staking_discount: float,
) -> Tuple[Pair, Optional[Forecast], Optional[str]]:
    print(f"fetching {pair.name}  {pair.first_ticker} / {pair.second_ticker}...")
    try:
        forecast = await forecast_pair(
            pair,
            lookback_days=lookback_days,
            staking_discount=staking_discount,
            use_funding=True,
        )
    except (KeyError, RuntimeError) as exc:
        return pair, None, str(exc)
    return pair, forecast, None


async def run(
    pairs: list[Pair],
    *,
    lookback_days: int,
    staking_discount: float,
    limit: int,
    min_hl_volume: float,
) -> None:
    pairs = await sort_by_volume(pairs, min_hl_volume)
    if limit > 0:
        pairs = pairs[:limit]
    if not pairs:
        raise SystemExit("no pairs to run")
    forecasts: list[Forecast] = []
    failures: list[str] = []
    for pair in pairs:
        _, forecast, error = await _forecast(pair, lookback_days, staking_discount)
        if error is not None or forecast is None:
            print(f"# skip {pair.name}: {error}")
            failures.append(f"{pair.name}: {error}")
            continue
        print_forecast(forecast)
        print()
        forecasts.append(forecast)
    if forecasts:
        print_summary(forecasts)
    if failures:
        print(f"# failed {len(failures)} / {len(pairs)}")
        for line in failures:
            print(f"#   {line}")


if __name__ == "__main__":
    main()
