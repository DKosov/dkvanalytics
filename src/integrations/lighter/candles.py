"""Lighter minute candles, order books, and hourly funding."""

from __future__ import annotations

from typing import Any, Optional, cast

from src.bars import MinuteBar
from src.http import request_json

_BASE = "https://mainnet.zklighter.elliot.ai/api/v1"

PAGE_MINUTES = 500

MARKETS = {
    "BTC": {"market_id": 1},
    "WTI": {"market_id": 145},
    "QQQ": {"market_id": 129},
}


def _market_id(ticker: str, market_id: Optional[int]) -> int:
    if market_id is not None:
        return int(market_id)
    return int(MARKETS[ticker.upper()]["market_id"])


async def markets() -> list[dict[str, Any]]:
    payload = cast(dict[str, Any], await request_json("GET", f"{_BASE}/orderBooks", params={}))
    return cast(list[dict[str, Any]], payload["order_books"])


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
    *,
    market_id: Optional[int] = None,
) -> list[MinuteBar]:
    """One page of minute perp candles. Timestamps are unix seconds.

    Lighter returns at most 500 bars in that window.
    """
    resolved = _market_id(ticker, market_id)
    span = max(1, (end_timestamp - start_timestamp) // 60)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"{_BASE}/candles",
            params={
                "market_id": resolved,
                "resolution": "1m",
                "start_timestamp": start_timestamp,
                "end_timestamp": end_timestamp,
                "count_back": min(PAGE_MINUTES, span),
            },
        ),
    )
    candles = cast(list[dict[str, Any]], payload.get("c") or [])
    return [
        MinuteBar(
            time_ms=int(bar["t"]),
            open=float(bar["o"]),
            high=float(bar["h"]),
            low=float(bar["l"]),
            close=float(bar["c"]),
            volume=float(bar["v"]),
        )
        for bar in candles
    ]


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
    *,
    market_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Hourly funding. `rate` is a positive percent; `direction` says who pays."""
    resolved = _market_id(ticker, market_id)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"{_BASE}/fundings",
            params={
                "market_id": resolved,
                "resolution": "1h",
                "start_timestamp": start_timestamp,
                "end_timestamp": end_timestamp,
                "count_back": 0,
            },
        ),
    )
    rows: list[dict[str, Any]] = []
    for row in cast(list[dict[str, Any]], payload.get("fundings") or []):
        rate_pct = float(row["rate"])
        signed_pct = rate_pct if row["direction"] == "long" else -rate_pct
        rows.append(
            {
                "time_ms": int(row["timestamp"]) * 1000,
                "funding_rate": signed_pct / 100.0,
            }
        )
    return rows
