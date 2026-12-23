"""Hyperliquid minute candles, meta, and hourly funding."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://api.hyperliquid.xyz/info"


def _coin(ticker: str) -> str:
    if ":" in ticker:
        dex, name = ticker.split(":", 1)
        return f"{dex}:{name.upper()}"
    return ticker.upper()


async def asset(ticker: str) -> dict[str, Any]:
    coin = _coin(ticker)
    dex = coin.split(":", 1)[0] if ":" in coin else ""
    payload = cast(dict[str, Any], await request_json("POST", _URL, body={"type": "meta", "dex": dex}))
    for row in cast(list[dict[str, Any]], payload["universe"]):
        if row["name"] == coin or row["name"] == ticker:
            return row
    raise KeyError(f"Hyperliquid coin not found: {ticker}")


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One candle snapshot. Timestamps are unix seconds.

    The public snapshot keeps about 5,000 one-minute bars.
    """
    payload = await request_json(
        "POST",
        _URL,
        body={
            "type": "candleSnapshot",
            "req": {
                "coin": _coin(ticker),
                "interval": "1m",
                "startTime": start_timestamp * 1000,
                "endTime": end_timestamp * 1000,
            },
        },
    )
    if isinstance(payload, dict):
        raise RuntimeError(str(payload)[:400])
    return [
        MinuteBar(
            time_ms=int(bar["t"]),
            open=float(bar["o"]),
            high=float(bar["h"]),
            low=float(bar["l"]),
            close=float(bar["c"]),
            volume=float(bar["v"]),
        )
        for bar in cast(list[dict[str, Any]], payload)
    ]


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[dict[str, Any]]:
    """Hourly funding. `funding_rate` is the signed fraction longs pay shorts."""
    coin = _coin(ticker)
    rows: list[dict[str, Any]] = []
    cursor = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    while cursor < end_ms:
        batch = cast(
            list[dict[str, Any]],
            await request_json(
                "POST",
                _URL,
                body={
                    "type": "fundingHistory",
                    "coin": coin,
                    "startTime": cursor,
                    "endTime": end_ms,
                },
            ),
        )
        if not batch:
            break
        rows.extend(batch)
        next_cursor = int(batch[-1]["time"]) + 1
        if next_cursor <= cursor or len(batch) < 500:
            break
        cursor = next_cursor
    return [
        {"time_ms": int(row["time"]), "funding_rate": float(row["fundingRate"])}
        for row in rows
    ]
