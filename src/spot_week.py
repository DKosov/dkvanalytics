"""Last-week spot minute candles for Binance, Bybit, MEXC, and Uniswap.

    python -m src.spot_week
    python -m src.spot_week --ticker BTC_USDC
"""

from __future__ import annotations

import argparse
import asyncio
import time
from typing import Awaitable, Callable, Dict

import pandas as pd

from src.bars import MinuteBar
from src.integrations.binance.spot import PAGE_MINUTES as BINANCE_PAGE
from src.integrations.binance.spot import download_minutes as binance_spot
from src.integrations.bybit.spot import PAGE_MINUTES as BYBIT_PAGE
from src.integrations.bybit.spot import download_minutes as bybit_spot
from src.integrations.mexc.spot import PAGE_MINUTES as MEXC_PAGE
from src.integrations.mexc.spot import download_minutes as mexc_spot
from src.integrations.uniswap.candles import download_minutes as uniswap_spot

Download = Callable[[str, int, int], Awaitable[list[MinuteBar]]]


def _to_frame(rows: list[MinuteBar]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time_ms"], unit="ms", utc=True)
    return frame.drop_duplicates("time_ms").sort_values("time_ms").reset_index(drop=True)


async def fetch_week(
    download: Download,
    ticker: str,
    page_minutes: int,
    start: int,
    end: int,
) -> pd.DataFrame:
    """Page a start/end venue across [start, end)."""
    rows: list[MinuteBar] = []
    cursor = start
    while cursor < end:
        page_end = min(end, cursor + page_minutes * 60)
        rows.extend(await download(ticker, cursor, page_end))
        cursor = page_end
    return _to_frame(rows)


async def fetch_uniswap_week(
    ticker: str,
    start: int,
    end: int,
    pause_s: float = 6.0,
) -> pd.DataFrame:
    """Walk Uniswap backward by candle pages until `start`.

    GeckoTerminal takes an end time and a bar count, so clock-sized windows
    burn rate limit on a sparse AMM book.
    """
    rows: list[MinuteBar] = []
    seen: set[int] = set()
    cursor = end
    while cursor > start:
        if rows:
            await asyncio.sleep(pause_s)
        page = await uniswap_spot(ticker, start, cursor)
        fresh = [bar for bar in page if bar["time_ms"] not in seen]
        if not fresh:
            break
        for bar in fresh:
            seen.add(bar["time_ms"])
        rows.extend(fresh)
        oldest = min(bar["time_ms"] for bar in fresh) // 1000
        if oldest >= cursor:
            break
        cursor = oldest
    return _to_frame(rows)


async def load_week(
    ticker: str = "BTC_USDC",
    lookback_days: int = 7,
) -> Dict[str, pd.DataFrame]:
    end = int(time.time())
    start = end - lookback_days * 24 * 60 * 60
    binance, bybit, mexc, uniswap = await asyncio.gather(
        fetch_week(binance_spot, ticker, BINANCE_PAGE, start, end),
        fetch_week(bybit_spot, ticker, BYBIT_PAGE, start, end),
        fetch_week(mexc_spot, ticker, MEXC_PAGE, start, end),
        fetch_uniswap_week(ticker, start, end),
    )
    return {"binance": binance, "bybit": bybit, "mexc": mexc, "uniswap": uniswap}


def _print(frames: Dict[str, pd.DataFrame]) -> None:
    for name, frame in frames.items():
        if frame.empty:
            print(f"{name:12} no bars")
            continue
        gaps = int((frame["time"].diff().dt.total_seconds().dropna() != 60).sum())
        print(
            f"{name:12} {len(frame):6}  {frame['time'].iloc[0]:%Y-%m-%d %H:%M} .. "
            f"{frame['time'].iloc[-1]:%Y-%m-%d %H:%M}  gaps {gaps}  "
            f"close {frame['close'].iloc[-1]:.1f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch last-week spot minutes.")
    parser.add_argument("--ticker", default="BTC_USDC")
    parser.add_argument("--lookback-days", type=int, default=7)
    args = parser.parse_args()
    frames = asyncio.run(load_week(args.ticker, lookback_days=int(args.lookback_days)))
    _print(frames)


if __name__ == "__main__":
    main()
