"""Aave v3 chains, markets, and reserves."""

from __future__ import annotations

from typing import Any, Optional, Sequence, cast

from src.integrations.aave.graphql import (
    CORE_MARKET,
    ETHEREUM,
    address,
    as_float,
    percent,
    query,
    token_amount,
    token_usd,
)

_RESERVE_FIELDS = """
underlyingToken { symbol name address decimals }
usdExchangeRate
isFrozen
isPaused
size { amount { value } usd }
supplyInfo {
  apy { value }
  maxLTV { value }
  liquidationThreshold { value }
  liquidationBonus { value }
  canBeCollateral
  supplyCap { amount { value } usd }
  supplyCapReached
  total { value }
}
borrowInfo {
  apy { value }
  utilizationRate { value }
  availableLiquidity { amount { value } usd }
  borrowingState
  borrowCap { amount { value } usd }
  borrowCapReached
  total { amount { value } usd }
}
"""


async def chains() -> list[dict[str, Any]]:
    """Supported Aave v3 chains."""
    data = await query("query { chains { name chainId } }")
    rows = []
    for row in cast(list[dict[str, Any]], data.get("chains") or []):
        rows.append({"name": str(row["name"]), "chain_id": int(row["chainId"])})
    return rows


async def markets(
    chain_ids: Optional[Sequence[int]] = None,
    *,
    user: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Market summaries. `chain_ids` defaults to every supported chain."""
    ids = list(chain_ids) if chain_ids is not None else [row["chain_id"] for row in await chains()]
    request: dict[str, object] = {"chainIds": ids}
    if user is not None:
        request["user"] = address(user)
    data = await query(
        """
        query Markets($request: MarketsRequest!) {
          markets(request: $request) {
            name
            address
            chain { name chainId }
            totalMarketSize
            totalAvailableLiquidity
            userState {
              netWorth
              netAPY { value }
              healthFactor
              totalCollateralBase
              totalDebtBase
              availableBorrowsBase
            }
          }
        }
        """,
        {"request": request},
    )
    return [_market_row(row) for row in cast(list[dict[str, Any]], data.get("markets") or [])]


async def market(
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
    *,
    user: Optional[str] = None,
) -> dict[str, Any]:
    """One market with its reserves. Defaults to the largest market on the chain."""
    pool = await _pool(chain_id, market_address)
    request: dict[str, object] = {"chainId": chain_id, "address": pool}
    if user is not None:
        request["user"] = address(user)
    data = await query(
        f"""
        query Market($request: MarketRequest!) {{
          market(request: $request) {{
            name
            address
            chain {{ name chainId }}
            totalMarketSize
            totalAvailableLiquidity
            userState {{
              netWorth
              netAPY {{ value }}
              healthFactor
              totalCollateralBase
              totalDebtBase
              availableBorrowsBase
            }}
            reserves {{
              {_RESERVE_FIELDS}
              userState {{
                balance {{ amount {{ value }} usd }}
                canBeCollateral
                canBeBorrowed
              }}
            }}
          }}
        }}
        """,
        {"request": request},
    )
    row = data.get("market")
    if not isinstance(row, dict):
        raise KeyError(f"Aave market not found: {chain_id} {pool}")
    out = _market_row(row)
    out["reserves"] = [_reserve_row(item, out) for item in cast(list[dict[str, Any]], row.get("reserves") or [])]
    return out


async def reserves(
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
    *,
    symbol: Optional[str] = None,
    user: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Reserves on one market. `symbol` filters by underlying token."""
    rows = cast(list[dict[str, Any]], (await market(chain_id, market_address, user=user))["reserves"])
    if symbol is None:
        return rows
    want = symbol.strip().upper()
    matched = [row for row in rows if str(row["symbol"]).upper() == want]
    if not matched:
        raise KeyError(f"Aave reserve not found: {symbol}")
    return matched


async def reserve(
    symbol: str,
    chain_id: int = ETHEREUM,
    market_address: Optional[str] = None,
    *,
    user: Optional[str] = None,
) -> dict[str, Any]:
    """One reserve by underlying symbol."""
    rows = await reserves(chain_id, market_address, symbol=symbol, user=user)
    if len(rows) > 1:
        raise KeyError(f"Aave reserve is ambiguous: {symbol}")
    return rows[0]


async def user_markets(
    user: str,
    chain_ids: Optional[Sequence[int]] = None,
) -> list[dict[str, Any]]:
    """Markets where `user` has a non-zero net worth, with open reserve balances."""
    summaries = await markets(chain_ids, user=user)
    open_markets = []
    for summary in summaries:
        worth = as_float(summary.get("net_worth")) or 0.0
        debt = as_float(summary.get("total_debt")) or 0.0
        if worth == 0.0 and debt == 0.0:
            continue
        detail = await market(int(summary["chain_id"]), str(summary["address"]), user=user)
        detail["reserves"] = [
            row
            for row in cast(list[dict[str, Any]], detail["reserves"])
            if (as_float(row.get("user_balance")) or 0.0) != 0.0
        ]
        open_markets.append(detail)
    return open_markets


async def _pool(chain_id: int, market_address: Optional[str]) -> str:
    if market_address is not None:
        return address(market_address)
    rows = await markets([chain_id])
    if not rows:
        raise KeyError(f"Aave market not found on chain {chain_id}")
    if chain_id == ETHEREUM:
        for row in rows:
            if str(row["address"]).lower() == CORE_MARKET.lower():
                return str(row["address"])
    best = max(rows, key=lambda row: as_float(row.get("total_market_size")) or 0.0)
    return str(best["address"])


def _market_row(row: dict[str, Any]) -> dict[str, Any]:
    chain = cast(dict[str, Any], row.get("chain") or {})
    user = cast(dict[str, Any], row.get("userState") or {})
    return {
        "name": str(row["name"]),
        "address": str(row["address"]),
        "chain": str(chain.get("name") or ""),
        "chain_id": int(chain.get("chainId") or 0),
        "total_market_size": as_float(row.get("totalMarketSize")),
        "total_available_liquidity": as_float(row.get("totalAvailableLiquidity")),
        "net_worth": as_float(user.get("netWorth")),
        "net_apy": percent(user.get("netAPY")),
        "health_factor": as_float(user.get("healthFactor")),
        "total_collateral": as_float(user.get("totalCollateralBase")),
        "total_debt": as_float(user.get("totalDebtBase")),
        "available_borrows": as_float(user.get("availableBorrowsBase")),
    }


def _reserve_row(row: dict[str, Any], market_row: dict[str, Any]) -> dict[str, Any]:
    token = cast(dict[str, Any], row.get("underlyingToken") or {})
    supply = cast(dict[str, Any], row.get("supplyInfo") or {})
    borrow = row.get("borrowInfo")
    borrow_info = cast(dict[str, Any], borrow) if isinstance(borrow, dict) else {}
    user = cast(dict[str, Any], row.get("userState") or {})
    price = as_float(row.get("usdExchangeRate"))
    supplied = as_float((supply.get("total") or {}).get("value"))
    return {
        "symbol": str(token.get("symbol") or ""),
        "name": str(token.get("name") or ""),
        "address": str(token.get("address") or ""),
        "decimals": int(token.get("decimals") or 0),
        "chain_id": int(market_row["chain_id"]),
        "market": str(market_row["address"]),
        "market_name": str(market_row["name"]),
        "usd_price": price,
        "frozen": bool(row.get("isFrozen")),
        "paused": bool(row.get("isPaused")),
        "size": token_amount(row.get("size")),
        "size_usd": token_usd(row.get("size")),
        "supply_apy": percent(supply.get("apy")),
        "max_ltv": percent(supply.get("maxLTV")),
        "liquidation_threshold": percent(supply.get("liquidationThreshold")),
        "liquidation_bonus": percent(supply.get("liquidationBonus")),
        "can_be_collateral": bool(supply.get("canBeCollateral")),
        "supply_cap": token_amount(supply.get("supplyCap")),
        "supply_cap_usd": token_usd(supply.get("supplyCap")),
        "supply_cap_reached": bool(supply.get("supplyCapReached")),
        "supplied": supplied,
        "supplied_usd": None if supplied is None or price is None else supplied * price,
        "borrow_apy": percent(borrow_info.get("apy")),
        "utilization": percent(borrow_info.get("utilizationRate")),
        "available_liquidity": token_amount(borrow_info.get("availableLiquidity")),
        "available_liquidity_usd": token_usd(borrow_info.get("availableLiquidity")),
        "borrowing_state": None if not borrow_info else str(borrow_info.get("borrowingState") or ""),
        "borrow_cap": token_amount(borrow_info.get("borrowCap")),
        "borrow_cap_usd": token_usd(borrow_info.get("borrowCap")),
        "borrow_cap_reached": bool(borrow_info.get("borrowCapReached")) if borrow_info else None,
        "borrowed": token_amount(borrow_info.get("total")),
        "borrowed_usd": token_usd(borrow_info.get("total")),
        "user_balance": token_amount(user.get("balance")),
        "user_balance_usd": token_usd(user.get("balance")),
        "user_can_be_collateral": None if not user else bool(user.get("canBeCollateral")),
        "user_can_be_borrowed": None if not user else bool(user.get("canBeBorrowed")),
    }
