"""Bybit spot minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://api.bybit.com/v5/market/kline"
PAGE_MINUTES = 1000


def _symbol(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    if name.endswith(("USDT", "USDC")):
        return name
    return f"{name}USDC"


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute spot candles. Timestamps are unix seconds.

    Bybit returns at most 1000 bars in that window, newest first.
    """
    symbol = _symbol(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={
                "category": "spot",
                "symbol": symbol,
                "interval": "1",
                "start": start_timestamp * 1000,
                "end": end_timestamp * 1000,
                "limit": PAGE_MINUTES,
            },
        ),
    )
    if int(payload.get("retCode", -1)) != 0:
        raise RuntimeError(f"{symbol} {payload.get('retCode')} {payload.get('retMsg')}")
    batch = cast(list[list[str]], (payload.get("result") or {}).get("list") or [])
    return [
        MinuteBar(
            time_ms=int(bar[0]),
            open=float(bar[1]),
            high=float(bar[2]),
            low=float(bar[3]),
            close=float(bar[4]),
            volume=float(bar[5]),
        )
        for bar in batch
    ]
