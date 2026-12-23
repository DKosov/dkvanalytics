"""Binance spot minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://api.binance.com/api/v3/klines"
PAGE_MINUTES = 1000


def _symbol(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    if name.endswith(("USDT", "USDC", "BUSD")):
        return name
    return f"{name}USDC"


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute spot candles. Timestamps are unix seconds.

    Binance spot returns at most 1000 bars in that window.
    """
    symbol = _symbol(ticker)
    payload = await request_json(
        "GET",
        _URL,
        params={
            "symbol": symbol,
            "interval": "1m",
            "startTime": start_timestamp * 1000,
            "endTime": end_timestamp * 1000,
            "limit": PAGE_MINUTES,
        },
    )
    if isinstance(payload, dict):
        raise RuntimeError(f"{symbol} {payload.get('code')} {payload.get('msg')}")
    return [
        MinuteBar(
            time_ms=int(bar[0]),
            open=float(bar[1]),
            high=float(bar[2]),
            low=float(bar[3]),
            close=float(bar[4]),
            volume=float(bar[5]),
        )
        for bar in cast(list[list[Any]], payload)
    ]
