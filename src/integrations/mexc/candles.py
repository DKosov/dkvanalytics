"""MEXC USDT-M futures minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json


def _symbol(ticker: str) -> str:
    raw = ticker.upper().replace("-", "_")
    if "_" in raw:
        return raw
    if raw.endswith("USDT"):
        return f"{raw[:-4]}_USDT"
    if raw.endswith("USDC"):
        return f"{raw[:-4]}_USDC"
    return f"{raw}_USDT"


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute contract candles. Timestamps are unix seconds.

    MEXC returns at most 2000 bars in that window.
    """
    symbol = _symbol(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"https://contract.mexc.com/api/v1/contract/kline/{symbol}",
            params={"interval": "Min1", "start": start_timestamp, "end": end_timestamp},
        ),
    )
    if not payload.get("success"):
        raise RuntimeError(f"{symbol} {payload.get('code')} {payload.get('message')}")
    data = cast(dict[str, list[Any]], payload.get("data") or {})
    times = data.get("time") or []
    opens = data.get("open") or []
    highs = data.get("high") or []
    lows = data.get("low") or []
    closes = data.get("close") or []
    volumes = data.get("vol") or []
    return [
        MinuteBar(
            time_ms=int(times[i]) * 1000,
            open=float(opens[i]),
            high=float(highs[i]),
            low=float(lows[i]),
            close=float(closes[i]),
            volume=float(volumes[i]),
        )
        for i in range(len(times))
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
    page = 1
    page_size = 100
    while True:
        payload = cast(
            dict[str, Any],
            await request_json(
                "GET",
                "https://contract.mexc.com/api/v1/contract/funding_rate/history",
                params={"symbol": symbol, "page_num": page, "page_size": page_size},
            ),
        )
        if not payload.get("success"):
            raise RuntimeError(f"{symbol} {payload.get('code')} {payload.get('message')}")
        data = cast(dict[str, Any], payload.get("data") or {})
        batch = cast(list[dict[str, Any]], data.get("resultList") or [])
        if not batch:
            break
        rows.extend(batch)
        oldest = min(int(row["settleTime"]) for row in batch)
        total_page = int(data.get("totalPage") or page)
        if oldest < start_ms or page >= total_page or len(batch) < page_size:
            break
        page += 1
    out = [
        {"time_ms": int(row["settleTime"]), "funding_rate": float(row["fundingRate"])}
        for row in rows
        if start_ms <= int(row["settleTime"]) <= end_ms
    ]
    out.sort(key=lambda row: row["time_ms"])
    return out
