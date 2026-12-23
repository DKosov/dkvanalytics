"""Bybit unified-account spot-margin borrow rates. No API key."""

from __future__ import annotations

from typing import Any, Optional, Sequence, cast

from src.http import request_json

_URL = "https://api.bybit.com/v5/spot-margin-trade/data"
_HOURS = 24.0 * 365.0


def asset(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    for quote in ("USDT", "USDC"):
        if name.endswith(quote) and name != quote:
            return name[: -len(quote)]
    return name


async def borrow_rates(
    assets: Optional[Sequence[str]] = None,
    *,
    vip_level: str = "No VIP",
) -> list[dict[str, Any]]:
    """Current spot-margin borrow rates. `borrow_apy` is a simple annual fraction."""
    payload = cast(
        dict[str, Any],
        await request_json("GET", _URL, params={"vipLevel": vip_level}),
    )
    if int(payload.get("retCode") or 0) != 0:
        raise RuntimeError(str(payload.get("retMsg") or payload)[:400])
    groups = cast(list[dict[str, Any]], (payload.get("result") or {}).get("vipCoinList") or [])
    coins: list[dict[str, Any]] = []
    for group in groups:
        if str(group.get("vipLevel")) == vip_level or not coins:
            coins = cast(list[dict[str, Any]], group.get("list") or [])
            if str(group.get("vipLevel")) == vip_level:
                break
    want = None if assets is None else {asset(name) for name in assets}
    rows: list[dict[str, Any]] = []
    for item in coins:
        name = str(item.get("currency") or "")
        if want is not None and name not in want:
            continue
        hourly = float(item["hourlyBorrowRate"]) if item.get("hourlyBorrowRate") not in (None, "") else None
        limit = item.get("maxBorrowingAmount")
        rows.append(
            {
                "venue": "bybit",
                "asset": name,
                "borrow_apy": None if hourly is None else hourly * _HOURS,
                "native_rate": hourly,
                "native_period": "1h",
                "borrow_limit": None if limit in (None, "") else float(cast(Any, limit)),
                "borrowable": bool(item.get("borrowable")),
                "vip_level": vip_level,
            }
        )
    rows.sort(key=lambda row: str(row["asset"]))
    return rows
