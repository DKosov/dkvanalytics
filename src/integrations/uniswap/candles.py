"""Uniswap pool minute candles via GeckoTerminal OHLCV."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://api.geckoterminal.com/api/v2/networks/{network}/pools/{pool}/ohlcv/minute"
PAGE_MINUTES = 1000

# Deepest Uniswap v3 USDC pools on Ethereum.
MARKETS = {
    "BTC": {
        "network": "eth",
        "pool": "0x99ac8ca7087fa4a2a1fb6357269965a2014abc35",
    },
    "ETH": {
        "network": "eth",
        "pool": "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640",
    },
}


def _base(ticker: str) -> str:
    key = ticker.upper().replace("-", "_")
    if key in MARKETS:
        return key
    name = key.replace("_", "")
    for quote in ("USDC", "USDT", "USD"):
        if name.endswith(quote):
            name = name[: -len(quote)]
            break
    if name in MARKETS:
        return name
    raise KeyError(f"no Uniswap pool mapped for {ticker}")


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute pool candles. Timestamps are unix seconds.

    GeckoTerminal returns at most 1000 bars ending at `end_timestamp`.
    """
    market = MARKETS[_base(ticker)]
    span = max(1, (end_timestamp - start_timestamp) // 60)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL.format(network=market["network"], pool=market["pool"]),
            params={
                "aggregate": 1,
                "before_timestamp": end_timestamp,
                "limit": min(PAGE_MINUTES, span),
                "currency": "usd",
            },
        ),
    )
    attrs = cast(dict[str, Any], (payload.get("data") or {}).get("attributes") or {})
    batch = cast(list[list[Any]], attrs.get("ohlcv_list") or [])
    start_ms = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    bars: list[MinuteBar] = []
    for row in batch:
        time_ms = int(row[0])
        if time_ms < 10**12:
            time_ms *= 1000
        if time_ms < start_ms or time_ms >= end_ms:
            continue
        bars.append(
            MinuteBar(
                time_ms=time_ms,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            )
        )
    return bars
