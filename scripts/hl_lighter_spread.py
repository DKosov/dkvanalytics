"""Cross-venue perp spread between Hyperliquid and Lighter.

Minute closes from both venues, hourly funding, and Hyperliquid's published
fee schedule. Suggests an entry spread and an exit spread for a
mean-reverting long/short of the same perp.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional, cast

import numpy as np
import pandas as pd
import requests

HL_INFO = "https://api.hyperliquid.xyz/info"
LT_BASE = "https://mainnet.zklighter.elliot.ai/api/v1"
ARCUS_BASE = "https://api.arcus.xyz/v1"

# Lighter publishes `rate` in percent (0.0009 -> 0.0009% per hour).
LT_RATE_IS_PERCENT = True


@dataclass(frozen=True)
class Market:
    name: str
    hl_coin: str
    lt_symbol: str


MARKETS = (
    Market("BTC", "BTC", "BTC"),
    Market("WTI", "xyz:CL", "WTI"),  # trade.xyz WTI crude; UI name WTIOIL
)


class Client:
    def __init__(self, pause_s: float = 0.2, timeout: float = 30.0):
        self.pause_s = pause_s
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "hl-lighter-spread/1.0"

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        last_error: Optional[BaseException] = None
        for attempt in range(5):
            try:
                response = self.session.request(method, url, timeout=self.timeout, **kwargs)
                if response.status_code in (429, 500, 502, 503, 504):
                    time.sleep(self.pause_s * (attempt + 1))
                    last_error = RuntimeError(f"{response.status_code} {url}")
                    continue
                if response.status_code >= 400:
                    raise RuntimeError(f"{response.status_code} {url}: {response.text[:400]}")
                return cast(Any, response.json())
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(self.pause_s * (attempt + 1))
        raise RuntimeError(f"request failed: {url}") from last_error

    def hl(self, body: dict[str, Any]) -> Any:
        return self._request("POST", HL_INFO, json=body)

    def lt(
        self,
        path: str,
        params: Mapping[str, object],
        headers: Optional[Mapping[str, str]] = None,
    ) -> Any:
        kwargs: dict[str, Any] = {"params": params}
        if headers:
            kwargs["headers"] = dict(headers)
        payload = self._request("GET", f"{LT_BASE}/{path}", **kwargs)
        time.sleep(self.pause_s)
        return payload

    def ar(self, path: str, params: Mapping[str, object]) -> Any:
        payload = self._request("GET", f"{ARCUS_BASE}/{path}", params=params)
        time.sleep(self.pause_s)
        return payload


def lighter_markets(client: Client) -> pd.DataFrame:
    payload = cast(dict[str, Any], client.lt("orderBooks", {}))
    frame = pd.DataFrame(payload["order_books"])
    frame["market_id"] = frame["market_id"].astype(int)
    return frame


def hyperliquid_asset(client: Client, coin: str) -> dict[str, Any]:
    dex = ""
    if ":" in coin:
        dex = coin.split(":", 1)[0]
    payload = cast(dict[str, Any], client.hl({"type": "meta", "dex": dex}))
    universe = cast(list[dict[str, Any]], payload["universe"])
    for asset in universe:
        if asset["name"] == coin:
            return asset
    raise KeyError(f"Hyperliquid coin not found: {coin}")


def fetch_hl_candles(client: Client, coin: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    """Most recent minute candles. The API keeps only ~5000 of them."""
    raw = cast(list[dict[str, Any]], client.hl(
        {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": "1m",
                "startTime": start_ms,
                "endTime": end_ms,
            },
        }
            ),
        )
    frame = pd.DataFrame(raw)
    if frame.empty:
        return frame
    for col in ("o", "h", "l", "c", "v"):
        frame[col] = frame[col].astype(float)
    frame["time"] = pd.to_datetime(frame["t"], unit="ms", utc=True)
    frame = frame.rename(columns={"c": "close", "v": "volume"})
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_hl_funding(client: Client, coin: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    """Hourly funding. `fundingRate` is the signed fraction longs pay shorts."""
    rows: list[dict[str, Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        batch = cast(
            list[dict[str, Any]],
            client.hl(
                {
                    "type": "fundingHistory",
                    "coin": coin,
                    "startTime": cursor,
                    "endTime": end_ms,
                }
            ),
        )
        if not batch:
            break
        rows.extend(batch)
        next_cursor = int(batch[-1]["time"]) + 1
        if next_cursor <= cursor or len(batch) < 500:
            break
        cursor = next_cursor
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["funding_rate"] = pd.to_numeric(frame["fundingRate"])
    frame["time"] = pd.to_datetime(frame["time"].astype(np.int64), unit="ms", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]


def fetch_lt_candles(client: Client, market_id: int, start_s: int, end_s: int) -> pd.DataFrame:
    """Walk backward. A call returns at most 500 minute bars, ending at end_timestamp."""
    rows: list[dict[str, Any]] = []
    cursor_end = end_s
    seen: set[int] = set()
    while cursor_end > start_s:
        payload = cast(
            dict[str, Any],
            client.lt(
                "candles",
                {
                    "market_id": market_id,
                    "resolution": "1m",
                    "start_timestamp": max(0, cursor_end - 500 * 60),
                    "end_timestamp": cursor_end,
                    "count_back": 500,
                },
            ),
        )
        candles = cast(list[dict[str, Any]], payload.get("c") or [])
        if not candles:
            break
        fresh = [bar for bar in candles if bar["t"] not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(bar["t"] for bar in fresh)
        earliest = min(bar["t"] for bar in fresh) // 1000
        if earliest <= start_s:
            break
        next_end = earliest - 60
        if next_end >= cursor_end:
            break
        cursor_end = next_end
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["t"], unit="ms", utc=True)
    frame["close"] = frame["c"].astype(float)
    frame["volume"] = frame["v"].astype(float)
    frame = frame[(frame["time"] >= pd.to_datetime(start_s, unit="s", utc=True))]
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_lt_funding(client: Client, market_id: int, start_s: int, end_s: int) -> pd.DataFrame:
    """Hourly funding. `rate` is a positive percent; `direction` says who pays."""
    payload = cast(
        dict[str, Any],
        client.lt(
            "fundings",
            {
                "market_id": market_id,
                "resolution": "1h",
                "start_timestamp": start_s,
                "end_timestamp": end_s,
                "count_back": 0,
            },
        ),
    )
    frame = pd.DataFrame(cast(list[dict[str, Any]], payload.get("fundings") or []))
    if frame.empty:
        return frame
    rate_pct = frame["rate"].astype(float)
    signed_pct = np.where(frame["direction"].eq("long"), rate_pct, -rate_pct)
    # percent -> fraction. 0.0009% per hour == 0.000009.
    frame["funding_rate"] = signed_pct / 100.0
    frame["time"] = pd.to_datetime(frame["timestamp"].astype(np.int64), unit="s", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]


def fetch_arcus_markets(client: Client) -> dict[str, dict[str, Any]]:
    payload = cast(dict[str, Any], client.ar("markets", {}))
    markets = cast(list[dict[str, Any]], payload["markets"])
    return {str(row["marketDisplayName"]): row for row in markets}


def fetch_arcus_candles(client: Client, market: str, start_us: int, end_us: int) -> pd.DataFrame:
    """Minute oracle candles. `to` is unix microseconds; a page is at most 1500 bars."""
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = end_us
    while cursor > start_us:
        payload = cast(
            dict[str, Any],
            client.ar(
                "candles",
                {"market": market, "timeframe": "1m", "to": cursor, "countback": 1500},
            ),
        )
        candles = cast(list[dict[str, Any]], payload.get("candles") or [])
        fresh = [bar for bar in candles if int(bar["openTime"]) not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(int(bar["openTime"]) for bar in fresh)
        earliest = min(int(bar["openTime"]) for bar in fresh)
        if earliest <= start_us:
            break
        nxt = earliest - 1
        if nxt >= cursor:
            break
        cursor = nxt
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["openTime"].astype("int64"), unit="us", utc=True)
    frame["close"] = frame["close"].astype(float)
    frame["volume"] = frame["volume"].astype(float)
    start = pd.to_datetime(start_us, unit="us", utc=True)
    frame = frame[frame["time"] >= start]
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_arcus_funding(client: Client, market: str, start_us: int, end_us: int) -> pd.DataFrame:
    """Hourly funding. A positive rate means longs pay shorts."""
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = end_us
    while cursor > start_us:
        payload = cast(
            dict[str, Any],
            client.ar(
                "fundingRates",
                {"market": market, "limit": 1000, "from": start_us, "to": cursor},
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
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["funding_rate"] = frame["fundingRate"].astype(float)
    frame["time"] = pd.to_datetime(frame["time"].astype("int64"), unit="us", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]

