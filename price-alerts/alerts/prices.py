"""Live marks from Arcus, Hyperliquid, xyz, and Lighter."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional, TypedDict, cast

from alerts.http import request_json

VENUES = ("arcus", "hyperliquid", "xyz", "lighter")
VENUE_LABELS = {
    "arcus": "Arcus",
    "hyperliquid": "Hyperliquid",
    "xyz": "Hyperliquid xyz",
    "lighter": "Lighter",
}

_HL = "https://api.hyperliquid.xyz/info"
_ARCUS = "https://api.arcus.xyz/v1/markets"
_LIGHTER = "https://mainnet.zklighter.elliot.ai/api/v1/orderBookDetails"

# Venue ticker -> shared key. Same pairs as scripts.top_tickers.
TICKER_ALIASES = {
    "xyz:CL": "WTI",
    "xyz:GOLD": "XAU",
    "GLD-USD": "XAU",
    "GLD": "XAU",
    "xyz:SILVER": "XAG",
    "xyz:COPPER": "XCU",
    "xyz:PLATINUM": "XPT",
    "xyz:PALLADIUM": "XPD",
    "xyz:XYZ100": "US100",
    "xyz:SP500": "US500",
    "mkts:US500": "SPY",
    "mkts:USTECH": "QQQ",
    "mkts:SMALL2000": "IWM",
    "xyz:EUR": "EURUSD",
    "xyz:GBP": "GBPUSD",
    "xyz:JPY": "USDJPY",
    "xyz:SKHX": "SKHYNIXUSD",
    "xyz:SMSN": "SAMSUNGUSD",
    "xyz:HYUNDAI": "HYUNDAIUSD",
    "xyz:NATGAS": "NATGAS",
    "io:TCNT": "TENCENT",
    "io:OAI": "OPENAI",
    "io:ANTH": "ANTHROPIC",
    "kPEPE": "1000PEPE",
    "kSHIB": "1000SHIB",
    "kBONK": "1000BONK",
    "kFLOKI": "1000FLOKI",
    "KBONK-USD": "1000BONK",
    "NOT": "1000NOT",
    "SAMSUNG": "SAMSUNGUSD",
    "SMSN": "SAMSUNGUSD",
}


class Quote(TypedDict):
    venue: str
    symbol: str
    key: str
    mark: Optional[float]
    last: Optional[float]
    mid: Optional[float]


class PriceBook:
    """Latest quotes keyed by shared ticker, then venue."""

    def __init__(self) -> None:
        self.quotes: dict[str, dict[str, Quote]] = {}
        self.updated_ms = 0
        self.error = ""

    def catalog(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key in sorted(self.quotes):
            venues = self.quotes[key]
            rows.append(
                {
                    "key": key,
                    "venues": {
                        venue: {
                            "symbol": quote["symbol"],
                            "mark": quote["mark"],
                            "last": quote["last"],
                            "mid": quote["mid"],
                        }
                        for venue, quote in venues.items()
                    },
                }
            )
        return rows

    def quote(self, key: str, venue: str) -> Optional[Quote]:
        return self.quotes.get(key, {}).get(venue)

    def price(self, key: str, venue: str, field: str) -> Optional[float]:
        quote = self.quote(key, venue)
        if quote is None:
            return None
        value: Optional[float]
        if field == "mark":
            value = quote["mark"]
        elif field == "last":
            value = quote["last"]
        elif field == "mid":
            value = quote["mid"] if quote["mid"] is not None else quote["mark"]
        else:
            return None
        if value is None:
            return None
        price = float(value)
        return price if price > 0.0 else None


def shared_key(symbol: str) -> str:
    raw = symbol.strip()
    if raw in TICKER_ALIASES:
        return TICKER_ALIASES[raw]
    upper = raw.upper()
    if upper in TICKER_ALIASES:
        return TICKER_ALIASES[upper]
    if ":" in raw:
        dex, name = raw.split(":", 1)
        tagged = f"{dex}:{name.upper()}"
        if tagged in TICKER_ALIASES:
            return TICKER_ALIASES[tagged]
        return name.upper()
    if upper.endswith("-USD"):
        return upper[:-4]
    return upper


def resolve_key(book: PriceBook, ticker: str) -> Optional[str]:
    key = shared_key(ticker)
    if key in book.quotes:
        return key
    needle = ticker.strip().upper()
    for candidate, venues in book.quotes.items():
        if needle == candidate or needle in candidate:
            return candidate
        for quote in venues.values():
            symbol = quote["symbol"].upper()
            if needle == symbol or needle in symbol:
                return candidate
    return None


def _float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price > 0.0 else None


def _put(book: dict[str, dict[str, Quote]], quote: Quote) -> None:
    book.setdefault(quote["key"], {})[quote["venue"]] = quote


async def _arcus() -> list[Quote]:
    payload = cast(dict[str, Any], await request_json("GET", _ARCUS, params={}))
    rows: list[Quote] = []
    for row in cast(list[dict[str, Any]], payload.get("markets") or []):
        if str(row.get("status")) != "ONLINE" or str(row.get("type")) != "PERPETUAL":
            continue
        symbol = str(row["marketDisplayName"])
        rows.append(
            {
                "venue": "arcus",
                "symbol": symbol,
                "key": shared_key(symbol),
                "mark": _float(row.get("markPrice")),
                "last": _float(row.get("lastTradePrice")),
                "mid": _float(row.get("markPrice")),
            }
        )
    return rows


async def _hyperliquid(venue: str, dex: str) -> list[Quote]:
    body: dict[str, Any] = {"type": "metaAndAssetCtxs"}
    if dex:
        body["dex"] = dex
    meta, ctxs = cast(
        tuple[dict[str, Any], list[dict[str, Any]]],
        await request_json("POST", _HL, body=body),
    )
    universe = cast(list[dict[str, Any]], meta["universe"])
    if len(universe) != len(ctxs):
        raise RuntimeError(f"Hyperliquid meta/context length mismatch for {dex or 'main'}")
    rows: list[Quote] = []
    for asset, ctx in zip(universe, ctxs):
        if asset.get("isDelisted"):
            continue
        symbol = str(asset["name"])
        rows.append(
            {
                "venue": venue,
                "symbol": symbol,
                "key": shared_key(symbol),
                "mark": _float(ctx.get("markPx")),
                "last": None,
                "mid": _float(ctx.get("midPx")),
            }
        )
    return rows


async def _lighter() -> list[Quote]:
    payload = cast(dict[str, Any], await request_json("GET", _LIGHTER, params={}))
    rows: list[Quote] = []
    for row in cast(list[dict[str, Any]], payload.get("order_book_details") or []):
        if str(row.get("status")) != "active" or str(row.get("market_type")) != "perp":
            continue
        symbol = str(row["symbol"])
        mark = _float(row.get("mark_price"))
        rows.append(
            {
                "venue": "lighter",
                "symbol": symbol,
                "key": shared_key(symbol),
                "mark": mark,
                "last": _float(row.get("last_trade_price")),
                "mid": mark,
            }
        )
    return rows


async def refresh(book: PriceBook) -> None:
    groups = await asyncio.gather(
        _arcus(),
        _hyperliquid("hyperliquid", ""),
        _hyperliquid("xyz", "xyz"),
        _lighter(),
        return_exceptions=True,
    )
    nxt: dict[str, dict[str, Quote]] = {}
    errors: list[str] = []
    for group in groups:
        if isinstance(group, BaseException):
            errors.append(str(group)[:200])
            continue
        for quote in group:
            _put(nxt, quote)
    if nxt:
        book.quotes = nxt
        book.updated_ms = int(time.time() * 1000)
    book.error = "; ".join(errors)
