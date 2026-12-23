"""Last-week Deribit option minute candles.

    python -m src.deribit_week
    python -m src.deribit_week --ticker BTC
    python -m src.deribit_week --ticker BTC-25DEC26-55000-C
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Tuple

import pandas as pd

from src.bars import MinuteBar
from src.integrations.deribit.candles import PAGE_MINUTES, download_minutes, liquid_option


def _to_frame(rows: list[MinuteBar]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time_ms"], unit="ms", utc=True)
    return frame.drop_duplicates("time_ms").sort_values("time_ms").reset_index(drop=True)


async def fetch_week(
    instrument: str,
    start: int,
    end: int,
) -> pd.DataFrame:
    rows: list[MinuteBar] = []
    cursor = start
    while cursor < end:
        page_end = min(end, cursor + PAGE_MINUTES * 60)
        rows.extend(await download_minutes(instrument, cursor, page_end))
        cursor = page_end
    return _to_frame(rows)


async def load_week(
    ticker: str = "BTC",
    lookback_days: int = 7,
) -> Tuple[pd.DataFrame, str]:
    end = int(time.time())
    start = end - lookback_days * 24 * 60 * 60
    instrument = await liquid_option(ticker)
    return await fetch_week(instrument, start, end), instrument


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch last-week Deribit option minutes.")
    parser.add_argument("--ticker", default="BTC")
    parser.add_argument("--lookback-days", type=int, default=7)
    args = parser.parse_args()
    frame, instrument = asyncio.run(
        load_week(args.ticker, lookback_days=int(args.lookback_days))
    )
    print(instrument)
    if frame.empty:
        print("deribit      no bars")
        return
    gaps = int((frame["time"].diff().dt.total_seconds().dropna() != 60).sum())
    print(
        f"deribit      {len(frame):6}  {frame['time'].iloc[0]:%Y-%m-%d %H:%M} .. "
        f"{frame['time'].iloc[-1]:%Y-%m-%d %H:%M}  gaps {gaps}  "
        f"close {frame['close'].iloc[-1]:.6f}"
    )


if __name__ == "__main__":
    main()
