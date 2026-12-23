"""Aave v3 current borrow APY."""

from __future__ import annotations

from typing import Any, Optional, Sequence

from src.integrations.aave.graphql import ETHEREUM
from src.integrations.aave.markets import reserves

_ALIASES = {
    "ETH": "WETH",
    "BTC": "WBTC",
}


def asset(ticker: str) -> str:
    name = ticker.upper().replace("-", "").replace("_", "")
    for quote in ("USDC", "USDT", "USD"):
        if name.endswith(quote) and name != quote:
            name = name[: -len(quote)]
            break
    return _ALIASES.get(name, name)


async def borrow_rates(
    assets: Optional[Sequence[str]] = None,
    *,
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Current reserve borrow APY. `borrow_apy` is the published annual fraction."""
    rows = await reserves(chain_id, market_address)
    want = None if assets is None else {asset(name) for name in assets}
    out: list[dict[str, Any]] = []
    for row in rows:
        name = str(row["symbol"])
        if want is not None and name.upper() not in want:
            continue
        apy = row.get("borrow_apy")
        out.append(
            {
                "venue": "aave",
                "asset": name,
                "borrow_apy": None if apy is None else float(apy),
                "native_rate": None if apy is None else float(apy),
                "native_period": "1y",
                "borrow_limit": row.get("available_liquidity"),
                "borrowable": str(row.get("borrowing_state") or "") == "ENABLED",
                "supply_apy": row.get("supply_apy"),
                "utilization": row.get("utilization"),
                "chain_id": int(row["chain_id"]),
                "market": str(row["market"]),
            }
        )
    out.sort(key=lambda item: str(item["asset"]))
    return out
