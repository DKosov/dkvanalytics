"""Deribit option minute candles."""

from __future__ import annotations

from typing import Any, cast

from src.bars import MinuteBar
from src.http import request_json
from src.integrations.deribit.book import _instrument as _perp

_BASE = "https://www.deribit.com/api/v2/public"
PAGE_MINUTES = 5000

MARKETS = {
    "BTC": {"currency": "BTC"},
    "ETH": {"currency": "ETH"},
}


def _instrument(ticker: str) -> str:
    return ticker.upper().replace("_", "-")


async def liquid_option(ticker: str) -> str:
    """Highest 24h-volume live option, or `ticker` if it is already an instrument."""
    name = _instrument(ticker)
    parts = name.split("-")
    if len(parts) >= 4 and parts[-1] in {"C", "P"}:
        return name
    key = parts[0]
    if key not in MARKETS:
        raise KeyError(f"no Deribit options market mapped for {ticker}")
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"{_BASE}/get_book_summary_by_currency",
            params={"currency": MARKETS[key]["currency"], "kind": "option"},
        ),
    )
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    books = cast(list[dict[str, Any]], payload.get("result") or [])
    if not books:
        raise RuntimeError(f"no live {key} options")
    books.sort(key=lambda row: float(row.get("volume") or 0), reverse=True)
    return str(books[0]["instrument_name"])


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of minute option candles. Timestamps are unix seconds.

    Deribit returns at most 5000 bars in that window.
    `ticker` is a Deribit instrument, for example BTC-25DEC26-55000-C.
    """
    instrument = _instrument(ticker)
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            f"{_BASE}/get_tradingview_chart_data",
            params={
                "instrument_name": instrument,
                "start_timestamp": start_timestamp * 1000,
                "end_timestamp": end_timestamp * 1000,
                "resolution": "1",
            },
        ),
    )
    if payload.get("error"):
        raise RuntimeError(f"{instrument} {payload['error']}")
    result = cast(dict[str, Any], payload.get("result") or {})
    ticks = cast(list[Any], result.get("ticks") or [])
    opens = cast(list[Any], result.get("open") or [])
    highs = cast(list[Any], result.get("high") or [])
    lows = cast(list[Any], result.get("low") or [])
    closes = cast(list[Any], result.get("close") or [])
    volumes = cast(list[Any], result.get("volume") or [])
    start_ms = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    bars: list[MinuteBar] = []
    for i, tick in enumerate(ticks):
        time_ms = int(tick)
        if time_ms < start_ms or time_ms >= end_ms:
            continue
        bars.append(
            MinuteBar(
                time_ms=time_ms,
                open=float(opens[i]),
                high=float(highs[i]),
                low=float(lows[i]),
                close=float(closes[i]),
                volume=float(volumes[i]),
            )
        )
    return bars


async def download_funding(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[dict[str, Any]]:
    """Hourly perpetual funding. `funding_rate` is the 1h interest; longs pay shorts when positive."""
    instrument = _perp(ticker)
    start_ms = start_timestamp * 1000
    end_ms = end_timestamp * 1000
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = start_ms
    while cursor < end_ms:
        payload = cast(
            dict[str, Any],
            await request_json(
                "GET",
                f"{_BASE}/get_funding_rate_history",
                params={
                    "instrument_name": instrument,
                    "start_timestamp": cursor,
                    "end_timestamp": end_ms,
                },
            ),
        )
        if payload.get("error"):
            raise RuntimeError(f"{instrument} {payload['error']}")
        batch = cast(list[dict[str, Any]], payload.get("result") or [])
        fresh = [row for row in batch if int(row["timestamp"]) not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(int(row["timestamp"]) for row in fresh)
        nxt = int(fresh[-1]["timestamp"]) + 1
        if nxt <= cursor or int(fresh[-1]["timestamp"]) >= end_ms:
            break
        cursor = nxt
    out = [
        {"time_ms": int(row["timestamp"]), "funding_rate": float(row["interest_1h"])}
        for row in rows
        if start_ms <= int(row["timestamp"]) <= end_ms
    ]
    out.sort(key=lambda row: row["time_ms"])
    return out
