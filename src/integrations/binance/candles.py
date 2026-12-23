"""Binance USD-M minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://fapi.binance.com/fapi/v1/klines"
_FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"

PAGE_MINUTES = 1500
_FUNDING_LIMIT = 1000


def symbol(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    if name.endswith(("USDT", "USDC", "BUSD", "FDUSD")):
        return name
    return f"{name}USDT"


def _symbol(ticker: str) -> str:
    return symbol(ticker)


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute perpetual candles. Timestamps are unix seconds.

    Binance returns at most 1500 bars in that window.
    """
    resolved = symbol(ticker)
    payload = await request_json(
        "GET",
        _URL,
        params={
            "symbol": resolved,
            "interval": "1m",
            "startTime": start_timestamp * 1000,
            "endTime": end_timestamp * 1000,
            "limit": PAGE_MINUTES,
        },
    )
    if isinstance(payload, dict):
        raise RuntimeError(f"{resolved} {payload.get('code')} {payload.get('msg')}")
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


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[dict[str, Any]]:
    """Funding prints. A positive rate means longs pay shorts."""
    resolved = symbol(ticker)
    rows: list[dict[str, Any]] = []
    cursor = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    while cursor < end_ms:
        payload = await request_json(
            "GET",
            _FUNDING_URL,
            params={
                "symbol": resolved,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": _FUNDING_LIMIT,
            },
        )
        if isinstance(payload, dict):
            raise RuntimeError(f"{resolved} {payload.get('code')} {payload.get('msg')}")
        batch = cast(list[dict[str, Any]], payload)
        if not batch:
            break
        rows.extend(batch)
        nxt = int(batch[-1]["fundingTime"]) + 1
        if nxt <= cursor or len(batch) < _FUNDING_LIMIT:
            break
        cursor = nxt
    return [
        {"time_ms": int(row["fundingTime"]), "funding_rate": float(row["fundingRate"])}
        for row in rows
    ]
