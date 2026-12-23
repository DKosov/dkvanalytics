"""Yahoo Finance minute and daily bars over the chart API."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional, cast

from curl_cffi.requests import AsyncSession, Response
from curl_cffi.requests.exceptions import RequestException

from src.bars import MinuteBar
from src.http import RetryableStatus, take

_CHARTS = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
    "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}",
)
_CRUMB = "https://query1.finance.yahoo.com/v1/test/getcrumb"
_COOKIE = "https://finance.yahoo.com"

# Yahoo serves at most seven days of 1-minute bars in one chart call.
PAGE_MINUTES = 7 * 24 * 60
PAGE_SECONDS = {"1m": PAGE_MINUTES * 60}


def symbol(ticker: str) -> str:
    name = ticker.strip()
    if name.startswith("^"):
        return "^" + name[1:].upper()
    return name.upper()


def _bars(payload: dict[str, Any]) -> list[MinuteBar]:
    chart = payload.get("chart") or {}
    error = chart.get("error")
    if error:
        raise RuntimeError(str(error))
    results = cast(list[dict[str, Any]], chart.get("result") or [])
    if not results:
        return []
    row = results[0]
    stamps = cast(list[Any], row.get("timestamp") or [])
    quote = cast(
        dict[str, Any],
        ((row.get("indicators") or {}).get("quote") or [{}])[0],
    )
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []
    rows: list[MinuteBar] = []
    for i, stamp in enumerate(stamps):
        if stamp is None:
            continue
        try:
            open_px = float(opens[i])
            high_px = float(highs[i])
            low_px = float(lows[i])
            close_px = float(closes[i])
        except (IndexError, TypeError, ValueError):
            continue
        try:
            volume = float(volumes[i]) if volumes[i] is not None else 0.0
        except (IndexError, TypeError, ValueError):
            volume = 0.0
        rows.append(
            MinuteBar(
                time_ms=int(stamp) * 1000,
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=volume,
            )
        )
    return rows


class _Client:
    def __init__(self) -> None:
        self._session: AsyncSession[Any] = AsyncSession(impersonate="chrome", timeout=30)
        self._crumb: Optional[str] = None
        self._seeded = False

    async def _seed(self) -> None:
        if self._seeded:
            return
        await self._session.get(_COOKIE)
        self._seeded = True

    async def _refresh_crumb(self) -> str:
        await self._seed()
        response = await self._session.get(_CRUMB)
        if response.status_code in {429, 500, 502, 503, 504}:
            raise RetryableStatus(f"{response.status_code} {_CRUMB}")
        if response.status_code >= 400:
            raise RuntimeError(f"{response.status_code} yahoo crumb: {response.text[:200]}")
        crumb = response.text.strip().strip('"')
        if not crumb or "<" in crumb:
            raise RuntimeError("yahoo crumb missing")
        self._crumb = crumb
        return str(crumb)

    async def _get(self, ticker: str, start: int, end: int, interval: str) -> Response:
        params: dict[str, object] = {
            "period1": start,
            "period2": end,
            "interval": interval,
            "includePrePost": "false",
            "events": "div,splits",
        }
        if self._crumb:
            params["crumb"] = self._crumb
        last: Optional[Response] = None
        for template in _CHARTS:
            last = await self._session.get(template.format(symbol=ticker), params=params)
            if last.status_code not in {404, 500, 502, 503, 504}:
                return last
        assert last is not None
        return last

    async def chart(self, ticker: str, start: int, end: int, interval: str) -> dict[str, Any]:
        response = await self._get(ticker, start, end, interval)
        if response.status_code in {401, 403}:
            self._crumb = None
            await self._refresh_crumb()
            response = await self._get(ticker, start, end, interval)
        if response.status_code in {429, 500, 502, 503, 504}:
            raise RetryableStatus(f"{response.status_code} yahoo chart {ticker}")
        if response.status_code >= 400:
            raise RuntimeError(f"{response.status_code} yahoo {ticker}: {response.text[:400]}")
        decode = cast(Callable[[], Any], response.json)
        return cast(dict[str, Any], decode())


_client: Optional[_Client] = None


def _yahoo() -> _Client:
    global _client
    if _client is None:
        _client = _Client()
    return _client


async def _chart(ticker: str, start: int, end: int, interval: str) -> dict[str, Any]:
    last: Optional[BaseException] = None
    for attempt in range(3):
        try:
            await take()
            return await _yahoo().chart(ticker, start, end, interval)
        except (RetryableStatus, RequestException) as exc:
            last = exc
            await asyncio.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"yahoo chart failed: {ticker}: {last}") from last


async def download_bars(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
    interval: str = "1m",
) -> list[MinuteBar]:
    """One chart page. Timestamps are unix seconds.

    `1m` is clamped to seven days. Longer windows must be paged by the caller.
    """
    resolved = symbol(ticker)
    hi = max(int(start_timestamp) + 60, int(end_timestamp))
    page = PAGE_SECONDS.get(interval)
    lo = int(start_timestamp)
    if page is not None:
        lo = max(lo, hi - page)
    return _bars(await _chart(resolved, lo, hi, interval))


async def download_minutes(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """One page of 1-minute bars. Timestamps are unix seconds.

    Yahoo returns at most seven days of 1-minute data in that window.
    """
    return await download_bars(ticker, start_timestamp, end_timestamp, "1m")


async def download_daily(
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
) -> list[MinuteBar]:
    """Daily bars in the same MinuteBar shape. Timestamps are unix seconds."""
    return await download_bars(ticker, start_timestamp, end_timestamp, "1d")
