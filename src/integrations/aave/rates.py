"""Aave v3 current APY and APY history."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Sequence, cast

from src.integrations.aave.borrow import asset
from src.integrations.aave.graphql import ETHEREUM, address, percent, query
from src.integrations.aave.markets import reserve, reserves

WINDOWS = {
    "1d": "LAST_DAY",
    "7d": "LAST_WEEK",
    "30d": "LAST_MONTH",
    "180d": "LAST_SIX_MONTHS",
    "1y": "LAST_YEAR",
    "LAST_DAY": "LAST_DAY",
    "LAST_WEEK": "LAST_WEEK",
    "LAST_MONTH": "LAST_MONTH",
    "LAST_SIX_MONTHS": "LAST_SIX_MONTHS",
    "LAST_YEAR": "LAST_YEAR",
}


def _stamp(value: Any) -> int:
    text = str(value or "")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


async def current_rates(
    assets: Optional[Sequence[str]] = None,
    *,
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Live reserve APY from the current market snapshot.

    `supply_apy` and `borrow_apy` are annual fractions; 0.035 is 3.5%.
    """
    rows = await reserves(chain_id, market_address)
    want = None if assets is None else {asset(name) for name in assets}
    out: list[dict[str, Any]] = []
    for row in rows:
        name = str(row["symbol"])
        if want is not None and name.upper() not in want:
            continue
        out.append(
            {
                "symbol": name,
                "supply_apy": row.get("supply_apy"),
                "borrow_apy": row.get("borrow_apy"),
                "utilization": row.get("utilization"),
                "available_liquidity": row.get("available_liquidity"),
                "borrowing_state": row.get("borrowing_state"),
                "chain_id": int(row["chain_id"]),
                "market": str(row["market"]),
                "market_name": str(row["market_name"]),
            }
        )
    out.sort(key=lambda item: str(item["symbol"]))
    return out


async def current_rate(
    symbol: str,
    *,
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
) -> dict[str, Any]:
    """Live supply and borrow APY for one reserve."""
    rows = await current_rates([symbol], chain_id=chain_id, market_address=market_address)
    if not rows:
        raise KeyError(f"Aave reserve not found: {symbol}")
    if len(rows) > 1:
        raise KeyError(f"Aave reserve is ambiguous: {symbol}")
    return rows[0]


def _window(window: str) -> str:
    key = window.strip()
    mapped = WINDOWS.get(key) or WINDOWS.get(key.lower()) or WINDOWS.get(key.upper())
    if mapped is None:
        raise KeyError(f"unknown Aave APY window: {window}")
    return mapped


async def apy_history(
    symbol: str,
    *,
    side: str = "supply",
    window: str = "7d",
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
    underlying: Optional[str] = None,
) -> list[dict[str, Any]]:
    """APY samples, oldest first. `apy` is a fraction; 0.035 is 3.5%.

    `side` is `supply` or `borrow`. `window` is `1d`, `7d`, `30d`, `180d`, or `1y`.
    """
    kind = side.strip().lower()
    if kind not in {"supply", "borrow"}:
        raise ValueError(f"side must be supply or borrow, got {side}")
    row = await reserve(symbol, chain_id, market_address)
    token = address(underlying) if underlying is not None else str(row["address"])
    field = "supplyAPYHistory" if kind == "supply" else "borrowAPYHistory"
    request_type = "SupplyAPYHistoryRequest" if kind == "supply" else "BorrowAPYHistoryRequest"
    data = await query(
        f"""
        query History($request: {request_type}!) {{
          history: {field}(request: $request) {{
            date
            avgRate {{ value }}
          }}
        }}
        """,
        {
            "request": {
                "chainId": chain_id,
                "underlyingToken": token,
                "market": str(row["market"]),
                "window": _window(window),
            }
        },
    )
    samples = []
    for item in cast(list[dict[str, Any]], data.get("history") or []):
        samples.append(
            {
                "time_ms": _stamp(item.get("date")),
                "apy": percent(item.get("avgRate")),
                "symbol": str(row["symbol"]),
                "side": kind,
                "chain_id": chain_id,
                "market": str(row["market"]),
            }
        )
    samples.sort(key=lambda sample: int(cast(int, sample["time_ms"])))
    return samples
