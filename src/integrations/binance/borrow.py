"""Binance cross-margin borrow rates. VIP 0 daily rate, no API key."""

from __future__ import annotations

from typing import Any, Optional, Sequence, cast

from src.http import request_json

_URL = "https://www.binance.com/bapi/margin/v1/friendly/margin/vip/spec/list-all"
_DAYS = 365.0


def asset(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    for quote in ("USDT", "USDC", "BUSD", "FDUSD"):
        if name.endswith(quote) and name != quote:
            return name[: -len(quote)]
    return name


async def borrow_rates(
    assets: Optional[Sequence[str]] = None,
    *,
    vip_level: int = 0,
) -> list[dict[str, Any]]:
    """Current cross-margin borrow rates. `borrow_apy` is a simple annual fraction."""
    payload = cast(dict[str, Any], await request_json("GET", _URL, params={}))
    if str(payload.get("code")) not in {"000000", "0"}:
        raise RuntimeError(str(payload)[:400])
    want = None if assets is None else {asset(name) for name in assets}
    level = str(vip_level)
    rows: list[dict[str, Any]] = []
    for item in cast(list[dict[str, Any]], payload.get("data") or []):
        name = str(item.get("assetName") or "")
        if want is not None and name not in want:
            continue
        spec = next(
            (
                row
                for row in cast(list[dict[str, Any]], item.get("specs") or [])
                if str(row.get("vipLevel")) == level
            ),
            None,
        )
        if spec is None:
            continue
        daily = float(spec["dailyInterestRate"])
        rows.append(
            {
                "venue": "binance",
                "asset": name,
                "borrow_apy": daily * _DAYS,
                "native_rate": daily,
                "native_period": "1d",
                "borrow_limit": float(spec["borrowLimit"]) if spec.get("borrowLimit") not in (None, "") else None,
                "borrowable": True,
                "vip_level": vip_level,
            }
        )
    rows.sort(key=lambda row: str(row["asset"]))
    return rows
