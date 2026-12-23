"""Binance USD-M 24h perp notionals."""

from __future__ import annotations

from typing import Any, cast

from src.http import request_json
from src.integrations.binance.candles import symbol

_URL = "https://fapi.binance.com/fapi/v1/ticker/24hr"


async def volumes() -> list[tuple[str, float, float]]:
    """Each row is `(ticker, day_notional_usd, mark)`."""
    payload = await request_json("GET", _URL, params={})
    if isinstance(payload, dict):
        raise RuntimeError(f"{payload.get('code')} {payload.get('msg')}")
    rows: list[tuple[str, float, float]] = []
    for row in cast(list[dict[str, Any]], payload):
        ticker = str(row["symbol"])
        if "_" in ticker:
            continue
        if not ticker.endswith(("USDT", "USDC", "BUSD", "FDUSD")):
            continue
        rows.append(
            (
                symbol(ticker),
                float(row.get("quoteVolume") or 0.0),
                float(row.get("lastPrice") or 0.0),
            )
        )
    return rows
