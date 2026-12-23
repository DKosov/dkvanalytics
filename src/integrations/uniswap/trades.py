"""Uniswap v3 pool trades from GeckoTerminal and Swap logs."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional, cast

from src.http import request_json
from src.integrations.uniswap.book import _SWAP, _WS, _human_price, _pool
from src.integrations.uniswap.candles import MARKETS, _base
from src.trades import Trade, TradeHandler as TradeStream, newest
from src.ws import JsonSocket, loop_stream

_URL = "https://api.geckoterminal.com/api/v2/networks/{network}/pools/{pool}/trades"


def _stamp(value: Any) -> int:
    text = str(value or "")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


async def last_trades(ticker: str, *, limit: int = 50) -> list[Trade]:
    """Newest pool swaps, oldest first. `side` is the base-token taker."""
    key = _base(ticker)
    market = MARKETS[key]
    payload = cast(
        dict[str, Any],
        await request_json(
            "GET",
            _URL.format(network=market["network"], pool=market["pool"]),
            params={},
        ),
    )
    rows: list[Trade] = []
    for item in cast(list[dict[str, Any]], payload.get("data") or []):
        attrs = cast(dict[str, Any], item.get("attributes") or {})
        side = str(attrs.get("kind") or "").lower()
        if side == "sell":
            size = float(attrs["from_token_amount"])
            price = float(attrs["price_from_in_usd"])
        else:
            size = float(attrs["to_token_amount"])
            price = float(attrs["price_to_in_usd"])
        rows.append(
            Trade(
                venue="uniswap",
                ticker=ticker,
                time_ms=_stamp(attrs.get("block_timestamp")),
                price=price,
                size=size,
                side=side,
                trade_id=str(item.get("id") or attrs.get("tx_hash")),
            )
        )
    return newest(rows, limit)


def _signed(word: int) -> int:
    if word >= 1 << 255:
        return word - (1 << 256)
    return word


def _swap(ticker: str, log: dict[str, Any], pool: dict[str, Any]) -> Optional[Trade]:
    data = str(log.get("data") or "")
    if len(data) < 2 + 64 * 3:
        return None
    raw = bytes.fromhex(data[2:])
    amount0 = _signed(int.from_bytes(raw[0:32], "big"))
    amount1 = _signed(int.from_bytes(raw[32:64], "big"))
    sqrt_p = int.from_bytes(raw[64:96], "big")
    decimals0 = int(pool["decimals0"])
    decimals1 = int(pool["decimals1"])
    base_is_token0 = bool(pool["base_is_token0"])
    base = amount0 if base_is_token0 else amount1
    if base == 0 or sqrt_p == 0:
        return None
    decimals = decimals0 if base_is_token0 else decimals1
    tx = str(log.get("transactionHash") or "")
    index = log.get("logIndex")
    return Trade(
        venue="uniswap",
        ticker=ticker,
        time_ms=int(time.time() * 1000),
        price=_human_price(sqrt_p, decimals0, decimals1, base_is_token0),
        size=abs(base) / (10 ** decimals),
        side="sell" if base > 0 else "buy",
        trade_id=f"{tx}:{index}",
    )


async def subscribe_trades(ticker: str) -> AsyncIterator[Trade]:
    """Yield each v3 Swap log. `side` is the base-token taker."""
    pool = _pool(ticker)
    address = str(pool["address"])

    async def session() -> AsyncIterator[Trade]:
        req_id = 1
        async with JsonSocket(_WS) as ws:
            await ws.send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "eth_subscribe",
                    "params": ["logs", {"address": address, "topics": [_SWAP]}],
                }
            )
            async for msg in ws:
                if msg.get("error"):
                    raise RuntimeError(str(msg["error"])[:400])
                if msg.get("method") != "eth_subscription":
                    continue
                log = (msg.get("params") or {}).get("result") or {}
                trade = _swap(ticker, log, pool)
                if trade is not None:
                    yield trade

    async for trade in loop_stream(session):
        yield trade


class TradeHandler(TradeStream):
    def __init__(self, ticker: str) -> None:
        super().__init__(subscribe_trades, ticker)
