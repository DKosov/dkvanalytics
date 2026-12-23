"""Hyperliquid borrow/lend reserve rates."""

from __future__ import annotations

from typing import Any, Optional, Sequence, cast

from src.http import request_json

_URL = "https://api.hyperliquid.xyz/info"

# Spot tickers that Hyperliquid lists under a wrapped name.
_ALIASES = {
    "BTC": "UBTC",
    "USDT": "USDT0",
}


def asset(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    for quote in ("USDC", "USDT", "USD"):
        if name.endswith(quote) and name != quote:
            name = name[: -len(quote)]
            break
    return _ALIASES.get(name, name)


async def borrow_rates(assets: Optional[Sequence[str]] = None) -> list[dict[str, Any]]:
    """Current borrow/lend rates. `borrow_apy` is the published yearly fraction."""
    meta = cast(dict[str, Any], await request_json("POST", _URL, body={"type": "spotMeta"}))
    names = {
        int(token["index"]): str(token["name"])
        for token in cast(list[dict[str, Any]], meta.get("tokens") or [])
    }
    payload = await request_json("POST", _URL, body={"type": "allBorrowLendReserveStates"})
    if not isinstance(payload, list):
        raise RuntimeError(str(payload)[:400])
    want = None if assets is None else {asset(name) for name in assets}
    rows: list[dict[str, Any]] = []
    for item in payload:
        token_id = int(item[0])
        state = cast(dict[str, Any], item[1])
        name = names.get(token_id, str(token_id))
        if want is not None and name not in want:
            continue
        yearly = float(state["borrowYearlyRate"])
        rows.append(
            {
                "venue": "hyperliquid",
                "asset": name,
                "borrow_apy": yearly,
                "native_rate": yearly,
                "native_period": "1y",
                "borrow_limit": float(state["balance"]) if state.get("balance") not in (None, "") else None,
                "borrowable": True,
                "supply_apy": float(state["supplyYearlyRate"]),
                "utilization": float(state["utilization"]),
                "token": token_id,
            }
        )
    rows.sort(key=lambda row: str(row["asset"]))
    return rows
