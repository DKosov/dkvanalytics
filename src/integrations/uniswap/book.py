"""Uniswap v3 pool book reconstructed from Swap logs."""

from __future__ import annotations

import math
import time
from typing import Any, AsyncIterator, Optional, cast

from src.book import Level, OrderBook, OrderBookHandler as BookStream
from src.http import request_json
from src.integrations.uniswap.candles import MARKETS, _base
from src.ws import JsonSocket, loop_stream

_RPC = "https://ethereum-rpc.publicnode.com"
_WS = "wss://ethereum-rpc.publicnode.com"
_SLOT0 = "0x3850c7bd"
_LIQUIDITY = "0x1a686502"
_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
_Q96 = 2**96
_STEP_BPS = 5.0

# token0/token1 metadata for the GeckoTerminal pools in candles.MARKETS.
_POOLS = {
    "BTC": {
        "decimals0": 8,
        "decimals1": 6,
        "base_is_token0": True,
    },
    "ETH": {
        "decimals0": 6,
        "decimals1": 18,
        "base_is_token0": False,
    },
}


def _pool(ticker: str) -> dict[str, Any]:
    key = _base(ticker)
    meta: dict[str, Any] = dict(_POOLS[key])
    market = MARKETS[key]
    meta["address"] = "0x" + str(market["pool"]).lower().replace("0x", "")
    return meta


async def _eth_call(to: str, data: str) -> str:
    payload = cast(
        dict[str, Any],
        await request_json(
            "POST",
            _RPC,
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_call",
                "params": [{"to": to, "data": data}, "latest"],
            },
        ),
    )
    if payload.get("error"):
        raise RuntimeError(str(payload["error"])[:400])
    return str(payload["result"])


def _word(result: str, index: int = 0) -> int:
    raw = bytes.fromhex(result[2:])
    return int.from_bytes(raw[index * 32 : (index + 1) * 32], "big")


def _raw_price(human: float, decimals0: int, decimals1: int, base_is_token0: bool) -> float:
    if base_is_token0:
        return float(human / (10 ** (decimals0 - decimals1)))
    return float((10 ** (decimals1 - decimals0)) / human)


def _human_price(sqrt_p: int, decimals0: int, decimals1: int, base_is_token0: bool) -> float:
    raw = (sqrt_p / _Q96) ** 2
    if base_is_token0:
        return float(raw * (10 ** (decimals0 - decimals1)))
    return float((10 ** (decimals1 - decimals0)) / raw)


def _size(
    liquidity: int,
    sqrt_a: float,
    sqrt_b: float,
    decimals0: int,
    decimals1: int,
    base_is_token0: bool,
) -> float:
    lo, hi = (sqrt_a, sqrt_b) if sqrt_a <= sqrt_b else (sqrt_b, sqrt_a)
    if hi <= 0 or lo <= 0:
        return 0.0
    if base_is_token0:
        return float(liquidity * abs(1.0 / lo - 1.0 / hi) / (10 ** decimals0))
    return float(liquidity * abs(hi - lo) / (10 ** decimals1))


def _amm_book(
    ticker: str,
    sqrt_p: int,
    liquidity: int,
    decimals0: int,
    decimals1: int,
    base_is_token0: bool,
    levels: int,
    stamp: int,
) -> OrderBook:
    mid = _human_price(sqrt_p, decimals0, decimals1, base_is_token0)
    bids: list[Level] = []
    asks: list[Level] = []
    prev_bid = mid
    prev_ask = mid
    for step in range(1, levels + 1):
        bid_px = mid * (1.0 - _STEP_BPS * step / 1e4)
        ask_px = mid * (1.0 + _STEP_BPS * step / 1e4)
        bid_sqrt = math.sqrt(_raw_price(bid_px, decimals0, decimals1, base_is_token0))
        prev_bid_sqrt = math.sqrt(_raw_price(prev_bid, decimals0, decimals1, base_is_token0))
        ask_sqrt = math.sqrt(_raw_price(ask_px, decimals0, decimals1, base_is_token0))
        prev_ask_sqrt = math.sqrt(_raw_price(prev_ask, decimals0, decimals1, base_is_token0))
        bids.append(
            Level(
                price=bid_px,
                size=_size(liquidity, bid_sqrt, prev_bid_sqrt, decimals0, decimals1, base_is_token0),
            )
        )
        asks.append(
            Level(
                price=ask_px,
                size=_size(liquidity, ask_sqrt, prev_ask_sqrt, decimals0, decimals1, base_is_token0),
            )
        )
        prev_bid = bid_px
        prev_ask = ask_px
    return OrderBook(venue="uniswap", ticker=ticker, time_ms=stamp, bids=bids, asks=asks)


def _from_log(log: dict[str, Any]) -> Optional[tuple[int, int]]:
    data = str(log.get("data") or "")
    if len(data) < 2 + 64 * 5:
        return None
    raw = bytes.fromhex(data[2:])
    sqrt_p = int.from_bytes(raw[64:96], "big")
    liquidity = int.from_bytes(raw[96:128], "big")
    return sqrt_p, liquidity


async def _slot(address: str) -> tuple[int, int]:
    slot0, liquidity = await _eth_call(address, _SLOT0), await _eth_call(address, _LIQUIDITY)
    return _word(slot0, 0), _word(liquidity, 0)


async def subscribe_orderbook(ticker: str, *, levels: int = 20) -> AsyncIterator[OrderBook]:
    """Uniswap has no CLOB. Rebuild a v3 depth ladder after each Swap log."""
    pool = _pool(ticker)
    address = str(pool["address"])
    decimals0 = int(pool["decimals0"])
    decimals1 = int(pool["decimals1"])
    base_is_token0 = bool(pool["base_is_token0"])

    async def session() -> AsyncIterator[OrderBook]:
        sqrt_p, liquidity = await _slot(address)
        yield _amm_book(
            ticker,
            sqrt_p,
            liquidity,
            decimals0,
            decimals1,
            base_is_token0,
            levels,
            int(time.time() * 1000),
        )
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
                params = msg.get("params") or {}
                log = params.get("result") or {}
                parsed = _from_log(log)
                if parsed is None:
                    continue
                sqrt_p, liquidity = parsed
                yield _amm_book(
                    ticker,
                    sqrt_p,
                    liquidity,
                    decimals0,
                    decimals1,
                    base_is_token0,
                    levels,
                    int(time.time() * 1000),
                )

    async for snapshot in loop_stream(session):
        yield snapshot


class OrderBookHandler(BookStream):
    def __init__(self, ticker: str, *, levels: int = 20) -> None:
        super().__init__(subscribe_orderbook, ticker, levels=levels)
