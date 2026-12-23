"""Arcus 24h perp notionals."""

from __future__ import annotations

from src.integrations.arcus.candles import markets


async def volumes() -> list[tuple[str, float, float]]:
    """Each row is `(ticker, day_notional_usd, mark)`. Online perps only."""
    rows: list[tuple[str, float, float]] = []
    for name, market in (await markets()).items():
        if str(market.get("status")) != "ONLINE":
            continue
        if str(market.get("type")) != "PERPETUAL":
            continue
        rows.append(
            (
                name,
                float(market["volume24hNotional"]),
                float(market.get("markPrice") or 0.0),
            )
        )
    return rows
