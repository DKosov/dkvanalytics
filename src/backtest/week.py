"""Last-week minute panel for a venue pair."""

from __future__ import annotations

import asyncio
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

import pandas as pd

from scripts.hl_lighter_spread import build_panel
from src.bars import MinuteBar
from src.backtest.pairs import Pair
from src.integrations.arcus.candles import PAGE_MINUTES as ARCUS_PAGE
from src.integrations.arcus.candles import download_funding as arcus_funding
from src.integrations.arcus.candles import download_minutes as arcus_minutes
from src.integrations.arcus.candles import markets as arcus_markets
from src.integrations.binance.candles import PAGE_MINUTES as BINANCE_PAGE
from src.integrations.binance.candles import download_funding as binance_funding
from src.integrations.binance.candles import download_minutes as binance_minutes
from src.integrations.binance.candles import symbol as binance_symbol
from src.integrations.hyperliquid.candles import asset as hyperliquid_asset
from src.integrations.hyperliquid.candles import download_funding as hyperliquid_funding
from src.integrations.hyperliquid.candles import download_minutes as hyperliquid_minutes
from src.integrations.lighter.candles import PAGE_MINUTES as LIGHTER_PAGE
from src.integrations.lighter.candles import download_funding as lighter_funding
from src.integrations.lighter.candles import download_minutes as lighter_minutes
from src.integrations.lighter.candles import markets as lighter_markets
from src.integrations.store import load_or_download

Download = Callable[..., Awaitable[list[MinuteBar]]]


def _candle_frame(
    rows: list[MinuteBar],
    start_s: Optional[int] = None,
    scale: float = 1.0,
) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time_ms"], unit="ms", utc=True)
    if start_s is not None:
        frame = frame[frame["time"] >= pd.to_datetime(start_s, unit="s", utc=True)]
    if scale != 1.0:
        frame["close"] = frame["close"] * scale
        frame["volume"] = frame["volume"] / scale
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def _funding_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time_ms"], unit="ms", utc=True).dt.floor("h")
    return frame[["time", "funding_rate"]].drop_duplicates("time").sort_values("time")


async def _page_end(
    download: Download,
    ticker: str,
    start_s: int,
    end_s: int,
    page_minutes: int,
    **kwargs: Any,
) -> list[MinuteBar]:
    rows: list[MinuteBar] = []
    seen: set[int] = set()
    cursor_end = end_s
    step = page_minutes * 60
    while cursor_end > start_s:
        page = await download(
            ticker,
            max(0, cursor_end - step),
            cursor_end,
            **kwargs,
        )
        fresh = [bar for bar in page if bar["time_ms"] not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(bar["time_ms"] for bar in fresh)
        earliest = min(bar["time_ms"] for bar in fresh) // 1000
        if earliest <= start_s:
            break
        next_end = earliest - 60
        if next_end >= cursor_end:
            break
        cursor_end = next_end
    return rows


async def _cached_minutes(
    venue: str,
    ticker: str,
    start_s: int,
    end_s: int,
    download: Download,
    page_minutes: Optional[int] = None,
    **kwargs: Any,
) -> list[MinuteBar]:
    async def fetch(start: int, end: int) -> list[MinuteBar]:
        if page_minutes is None:
            return await download(ticker, start, end, **kwargs)
        return await _page_end(download, ticker, start, end, page_minutes, **kwargs)

    return await load_or_download(venue, ticker, start_s, end_s, fetch)


_lt_books: Optional[list[dict[str, Any]]] = None
_ar_books: Optional[dict[str, dict[str, Any]]] = None


async def _lighter_row(pair: Pair) -> dict[str, Any]:
    global _lt_books
    if _lt_books is None:
        _lt_books = await lighter_markets()
    books = _lt_books
    matches = [
        row
        for row in books
        if row.get("symbol") == pair.second_ticker and row.get("market_type") == "perp"
    ]
    if not matches:
        raise KeyError(f"Lighter market not found: {pair.second_ticker}")
    row = matches[0]
    if pair.second_market_id is not None and int(row["market_id"]) != pair.second_market_id:
        raise RuntimeError(
            f"{pair.second_ticker} market_id is {int(row['market_id'])}, "
            f"registry has {pair.second_market_id}"
        )
    return row


async def _arcus_row(pair: Pair) -> dict[str, Any]:
    global _ar_books
    if _ar_books is None:
        _ar_books = await arcus_markets()
    books = _ar_books
    if pair.first_ticker not in books:
        raise KeyError(f"Arcus market not found: {pair.first_ticker}")
    row = books[pair.first_ticker]
    if pair.first_market_id is not None and int(row["marketId"]) != pair.first_market_id:
        raise RuntimeError(
            f"{pair.first_ticker} marketId is {int(row['marketId'])}, "
            f"registry has {pair.first_market_id}"
        )
    return row


async def load_week(
    pair: Pair,
    *,
    lookback_days: int = 7,
) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    """Aligned minute closes and hourly funding for the last `lookback_days`.

    Hyperliquid keeps about 5,000 one-minute bars, so that leg can be shorter
    than seven days.
    """
    lighter_row = await _lighter_row(pair)
    market_id = int(lighter_row["market_id"])
    venues = (pair.first_venue, pair.second_venue)
    if venues == ("hyperliquid", "lighter"):
        now_s = int(time.time())
        start_s = now_s - lookback_days * 24 * 3600
        asset, hl_rows = await asyncio.gather(
            hyperliquid_asset(pair.first_ticker),
            _cached_minutes(
                "hyperliquid",
                pair.first_ticker,
                start_s,
                now_s,
                hyperliquid_minutes,
            ),
        )
        hl_candles = _candle_frame(hl_rows, scale=pair.first_price_scale)
        if hl_candles.empty:
            raise RuntimeError(f"no Hyperliquid candles for {pair.first_ticker}")
        overlap_s = int(hl_candles["time"].iloc[0].timestamp())
        end_s = int(datetime.now(timezone.utc).timestamp())
        lt_rows, hl_funding, lt_funding = await asyncio.gather(
            _cached_minutes(
                "lighter",
                pair.second_ticker,
                overlap_s,
                end_s,
                lighter_minutes,
                LIGHTER_PAGE,
                market_id=market_id,
            ),
            hyperliquid_funding(pair.first_ticker, overlap_s, now_s),
            lighter_funding(pair.second_ticker, overlap_s, end_s, market_id=market_id),
        )
        panel = build_panel(
            hl_candles,
            _candle_frame(lt_rows, overlap_s),
            _funding_frame(hl_funding),
            _funding_frame(lt_funding),
        )
        first_meta = asset
    elif venues == ("arcus", "lighter"):
        first_meta = await _arcus_row(pair)
        now_s = int(datetime.now(timezone.utc).timestamp())
        start_s = now_s - lookback_days * 24 * 3600
        ar_rows, lt_rows, ar_funding, lt_funding = await asyncio.gather(
            _cached_minutes(
                "arcus",
                pair.first_ticker,
                start_s,
                now_s,
                arcus_minutes,
                ARCUS_PAGE,
            ),
            _cached_minutes(
                "lighter",
                pair.second_ticker,
                start_s,
                now_s,
                lighter_minutes,
                LIGHTER_PAGE,
                market_id=market_id,
            ),
            arcus_funding(pair.first_ticker, start_s, now_s),
            lighter_funding(pair.second_ticker, start_s, now_s, market_id=market_id),
        )
        panel = build_panel(
            _candle_frame(ar_rows, start_s, scale=pair.first_price_scale),
            _candle_frame(lt_rows, start_s),
            _funding_frame(ar_funding),
            _funding_frame(lt_funding),
        )
    elif venues == ("binance", "lighter"):
        first_meta = {"symbol": binance_symbol(pair.first_ticker)}
        now_s = int(datetime.now(timezone.utc).timestamp())
        start_s = now_s - lookback_days * 24 * 3600
        bn_rows, lt_rows, bn_funding, lt_funding = await asyncio.gather(
            _cached_minutes(
                "binance",
                pair.first_ticker,
                start_s,
                now_s,
                binance_minutes,
                BINANCE_PAGE,
            ),
            _cached_minutes(
                "lighter",
                pair.second_ticker,
                start_s,
                now_s,
                lighter_minutes,
                LIGHTER_PAGE,
                market_id=market_id,
            ),
            binance_funding(pair.first_ticker, start_s, now_s),
            lighter_funding(pair.second_ticker, start_s, now_s, market_id=market_id),
        )
        panel = build_panel(
            _candle_frame(bn_rows, start_s, scale=pair.first_price_scale),
            _candle_frame(lt_rows, start_s),
            _funding_frame(bn_funding),
            _funding_frame(lt_funding),
        )
    else:
        raise NotImplementedError(f"{pair.first_venue}-{pair.second_venue} is not wired yet")
    if panel.empty:
        raise RuntimeError(f"no overlapping minutes for {pair.name}")
    return panel, first_meta, lighter_row
