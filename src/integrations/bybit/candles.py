"""Bybit linear perpetual minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json

_URL = "https://api.bybit.com/v5/market/kline"
_FUNDING_URL = "https://api.bybit.com/v5/market/funding/history"
_FUNDING_LIMIT = 200

# The linear BTC/USDC perpetual is listed as BTCPERP, not BTCUSDC.
MARKETS = {
    "BTC_USDC": "BTCPERP",
}


def _symbol(ticker: str) -> str:
    key = ticker.upper().replace("-", "_")
    if key in MARKETS:
        return MARKETS[key]
    name = key.replace("_", "")
    if name.endswith(("USDT", "USDC")):
        return name
    return f"{name}USDT"


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute linear-perp candles. Timestamps are unix seconds.

    Bybit returns at most 1000 bars in that window, newest first.
    """
    symbol = _symbol(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL,
            params={
                "category": "linear",
                "symbol": symbol,
                "interval": "1",
                "start": start_timestamp * 1000,
                "end": end_timestamp * 1000,
                "limit": 1000,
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


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[dict[str, Any]]:
    """Funding prints. A positive rate means longs pay shorts."""
    symbol = _symbol(ticker)
    start_ms = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor_end = end_ms
    while cursor_end > start_ms:
        payload = cast(
            dict[str, Any],
            await request_json(
                "GET",
                _FUNDING_URL,
                params={
                    "category": "linear",
                    "symbol": symbol,
                    "startTime": start_ms,
                    "endTime": cursor_end,
                    "limit": _FUNDING_LIMIT,
                },
            ),
        )
        if int(payload.get("retCode", -1)) != 0:
            raise RuntimeError(f"{symbol} {payload.get('retCode')} {payload.get('retMsg')}")
        batch = cast(list[dict[str, Any]], (payload.get("result") or {}).get("list") or [])
        fresh = []
        for row in batch:
            stamp = int(row["fundingRateTimestamp"])
            if stamp in seen:
                continue
            seen.add(stamp)
            fresh.append(row)
        if not fresh:
            break
        rows.extend(fresh)
        oldest = min(int(row["fundingRateTimestamp"]) for row in fresh)
        if oldest <= start_ms or len(batch) < _FUNDING_LIMIT:
            break
        nxt = oldest - 1
        if nxt >= cursor_end:
            break
        cursor_end = nxt
    out = [
        {"time_ms": int(row["fundingRateTimestamp"]), "funding_rate": float(row["fundingRate"])}
        for row in rows
        if start_ms <= int(row["fundingRateTimestamp"]) <= end_ms
    ]
    out.sort(key=lambda row: row["time_ms"])
    return out
