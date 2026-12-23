"""Print this week's optimal ladder and potential profit.

    python -m src.backtest
    python -m src.backtest --pair WTI --first hyperliquid --second lighter
"""

from __future__ import annotations

import argparse
import asyncio
import warnings

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.backtest.forecast import forecast_week, print_forecast


def main() -> None:
    parser = argparse.ArgumentParser(description="Week spread ladder for a venue pair.")
    parser.add_argument("--pair", default="WTI")
    parser.add_argument("--first", default="hyperliquid")
    parser.add_argument("--second", default="lighter")
    parser.add_argument("--lookback-days", type=int, default=7)
    parser.add_argument("--staking-discount", type=float, default=0.0)
    args = parser.parse_args()
    forecast = asyncio.run(
        forecast_week(
            args.pair,
            first_venue=args.first,
            second_venue=args.second,
            lookback_days=int(args.lookback_days),
            staking_discount=float(args.staking_discount),
            use_funding=True,
        )
    )
    print_forecast(forecast)


if __name__ == "__main__":
    main()
