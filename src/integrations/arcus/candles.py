"""Arcus minute oracle candles, markets, and hourly funding."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_BASE = "https://api.arcus.xyz/v1"

PAGE_MINUTES = 1500

MARKETS = {
    "BTC": {"market_id": 1, "market": "BTC-USD"},
    "ETH": {"market_id": 2, "market": "ETH-USD"},
    "SOL": {"market_id": 3, "market": "SOL-USD"},
    "QQQ": {"market_id": 24, "market": "QQQ-USD"},
}


def _market(ticker: str) -> str:
    key = ticker.upper()
    if key in MARKETS:
        return str(MARKETS[key]["market"])
    if "-" in key:
        return key
    return f"{key}-USD"


async def markets() -> dict[str, dict[str, Any]]:
    payload = cast(dict[str, Any], await request_json("GET", f"{_BASE}/markets", params={}))
    rows = cast(list[dict[str, Any]], payload["markets"])
    return {str(row["marketDisplayName"]): row for row in rows}


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute candles ending at `end_timestamp`. Timestamps are unix seconds.

    Arcus takes the end of the window and a bar count, at most 1500.
    """
    span = max(1, (end_timestamp - start_timestamp) // 60)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"{_BASE}/candles",
            params={
                "market": _market(ticker),
                "timeframe": "1m",
                "to": end_timestamp * 1_000_000,
                "countback": min(PAGE_MINUTES, span),
            },
        ),
    )
    candles = cast(list[dict[str, Any]], payload.get("candles") or [])
    return [
        MinuteBar(
            time_ms=int(bar["openTime"]) // 1000,
            open=float(bar["open"]),
            high=float(bar["high"]),
            low=float(bar["low"]),
            close=float(bar["close"]),
            volume=float(bar["volume"]),
        )
        for bar in candles
    ]


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[dict[str, Any]]:
    """Hourly funding. A positive rate means longs pay shorts."""
    market = _market(ticker)
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = end_timestamp * 1_000_000
    start_us = start_timestamp * 1_000_000
    while cursor > start_us:
        payload = cast(
            dict[str, Any],
            await request_json(
                "GET",
                f"{_BASE}/fundingRates",
                params={"market": market, "limit": 1000, "from": start_us, "to": cursor},
            ),
        )
        batch = cast(list[dict[str, Any]], payload.get("fundingRates") or [])
        fresh = [row for row in batch if int(row["time"]) not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(int(row["time"]) for row in fresh)
        oldest = min(int(row["time"]) for row in fresh)
        if oldest <= start_us or len(batch) < 1000:
            break
        nxt = oldest - 1
        if nxt >= cursor:
            break
        cursor = nxt
    return [
        {"time_ms": int(row["time"]) // 1000, "funding_rate": float(row["fundingRate"])}
        for row in rows
    ]
