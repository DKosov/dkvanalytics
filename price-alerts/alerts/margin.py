"""Portfolio margin usage for Hyperliquid and Lighter addresses."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional, TypedDict, cast

from alerts.http import request_json

MARGIN_VENUES = ("hyperliquid", "lighter")
MARGIN_VENUE_LABELS = {
    "hyperliquid": "Hyperliquid",
    "lighter": "Lighter",
}

_HL = "https://api.hyperliquid.xyz/info"
_LIGHTER = "https://mainnet.zklighter.elliot.ai/api/v1/account"


class MarginView(TypedDict):
    venue: str
    address: str
    mode: str
    equity: Optional[float]
    margin_used: Optional[float]
    maintenance: Optional[float]
    available: Optional[float]
    usage_pct: Optional[float]
    error: str


class MarginBook:
    """Latest margin snapshots keyed by address, then venue."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, MarginView]] = {}
        self.updated_ms = 0
        self.error = ""

    def get(self, address: str, venue: str) -> Optional[MarginView]:
        return self.rows.get(address, {}).get(venue)

    def usage(self, address: str, venue: str) -> Optional[float]:
        row = self.get(address, venue)
        if row is None:
            return None
        return row["usage_pct"]

    def snapshot(self, address: str) -> dict[str, Any]:
        venues = self.rows.get(address) or {}
        return {
            "address": address,
            "updated_ms": self.updated_ms,
            "error": self.error,
            "venues": {venue: dict(row) for venue, row in venues.items()},
        }


def normalize_address(address: str) -> str:
    text = address.strip()
    body = text[2:] if text[:2].lower() == "0x" else text
    if len(body) != 40 or any(char not in "0123456789abcdefABCDEF" for char in body):
        raise ValueError("address must be 20 hex bytes")
    return "0x" + body.lower()


def short_address(address: str) -> str:
    if len(address) < 12:
        return address
    return f"{address[:6]}…{address[-4:]}"


def _float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _usage(used: Optional[float], equity: Optional[float]) -> Optional[float]:
    if used is None:
        return None
    if used <= 0.0:
        return 0.0
    if equity is None or equity <= 0.0:
        return 100.0
    return 100.0 * used / equity


def _empty(venue: str, address: str, error: str) -> MarginView:
    return {
        "venue": venue,
        "address": address,
        "mode": "",
        "equity": None,
        "margin_used": None,
        "maintenance": None,
        "available": None,
        "usage_pct": None,
        "error": error,
    }


async def _hl_info(body: dict[str, Any]) -> Any:
    return await request_json("POST", _HL, body=body)


def _hl_positions(state: dict[str, Any]) -> tuple[float, float, float]:
    summary = cast(dict[str, Any], state.get("marginSummary") or {})
    used = _float(summary.get("totalMarginUsed")) or 0.0
    equity = _float(summary.get("accountValue")) or 0.0
    upnl = 0.0
    for row in cast(list[dict[str, Any]], state.get("assetPositions") or []):
        position = cast(dict[str, Any], row.get("position") or {})
        upnl += _float(position.get("unrealizedPnl")) or 0.0
        if used == 0.0:
            used += _float(position.get("marginUsed")) or 0.0
    return used, equity, upnl


def _spot_usdc(spot: dict[str, Any]) -> tuple[float, Optional[float], bool, Optional[float]]:
    usdc = 0.0
    available = None
    for row in cast(list[dict[str, Any]], spot.get("balances") or []):
        if str(row.get("coin")) == "USDC":
            usdc = _float(row.get("total")) or 0.0
            break
    for pair in cast(list[Any], spot.get("tokenToAvailableAfterMaintenance") or []):
        if isinstance(pair, list) and pair and int(pair[0]) == 0:
            available = _float(pair[1] if len(pair) > 1 else None)
    enabled = bool(spot.get("portfolioMarginEnabled"))
    ratio = _float(spot.get("portfolioMarginRatio"))
    return usdc, available, enabled, ratio


async def fetch_hyperliquid(address: str) -> MarginView:
    try:
        abstraction, main, xyz, spot = await asyncio.gather(
            _hl_info({"type": "userAbstraction", "user": address}),
            _hl_info({"type": "clearinghouseState", "user": address}),
            _hl_info({"type": "clearinghouseState", "user": address, "dex": "xyz"}),
            _hl_info({"type": "spotClearinghouseState", "user": address}),
        )
    except Exception as exc:  # noqa: BLE001
        return _empty("hyperliquid", address, str(exc)[:200])
    mode = str(abstraction or "default")
    main_state = cast(dict[str, Any], main or {})
    xyz_state = cast(dict[str, Any], xyz or {})
    spot_state = cast(dict[str, Any], spot or {})
    main_used, main_equity, main_upnl = _hl_positions(main_state)
    xyz_used, xyz_equity, xyz_upnl = _hl_positions(xyz_state)
    usdc, available, pm_enabled, pm_ratio = _spot_usdc(spot_state)
    used = main_used + xyz_used
    maintenance = (_float(main_state.get("crossMaintenanceMarginUsed")) or 0.0) + (
        _float(xyz_state.get("crossMaintenanceMarginUsed")) or 0.0
    )
    usage: Optional[float]
    equity: float
    if pm_enabled or mode == "portfolioMargin":
        mode = "portfolioMargin"
        equity = usdc + main_upnl + xyz_upnl
        if equity <= 0.0:
            equity = main_equity + xyz_equity
        if pm_ratio is not None:
            usage = pm_ratio * 100.0 if pm_ratio <= 1.5 else pm_ratio
        else:
            usage = _usage(maintenance or used, equity)
    elif mode == "unifiedAccount":
        equity = usdc + main_upnl + xyz_upnl
        if equity <= 0.0:
            equity = usdc
        usage = _usage(used, equity)
        if available is None:
            available = _float(main_state.get("withdrawable"))
    else:
        equity = main_equity + xyz_equity
        usage = _usage(used, equity)
        available = (_float(main_state.get("withdrawable")) or 0.0) + (
            _float(xyz_state.get("withdrawable")) or 0.0
        )
    return {
        "venue": "hyperliquid",
        "address": address,
        "mode": mode,
        "equity": equity,
        "margin_used": used,
        "maintenance": maintenance,
        "available": available,
        "usage_pct": usage,
        "error": "",
    }


def _lighter_account_view(account: dict[str, Any]) -> tuple[float, float, float, float, float]:
    equity = _float(account.get("total_asset_value"))
    if equity is None:
        equity = _float(account.get("collateral")) or 0.0
    used = _float(account.get("cross_initial_margin_requirement")) or 0.0
    maintenance = _float(account.get("cross_maintenance_margin_requirement")) or 0.0
    available = _float(account.get("available_balance")) or 0.0
    usage = _usage(used, equity) or 0.0
    return equity, used, maintenance, available, usage


async def fetch_lighter(address: str) -> MarginView:
    try:
        payload = cast(
            dict[str, Any],
            await request_json(
                "GET",
                _LIGHTER,
                params={"by": "l1_address", "value": address},
            ),
        )
    except Exception as exc:  # noqa: BLE001
        return _empty("lighter", address, str(exc)[:200])
    accounts = cast(list[dict[str, Any]], payload.get("accounts") or [])
    if not accounts:
        return _empty("lighter", address, "no Lighter account for this address")
    equity = 0.0
    used = 0.0
    maintenance = 0.0
    available = 0.0
    worst = 0.0
    for account in accounts:
        row_equity, row_used, row_maint, row_avail, row_usage = _lighter_account_view(account)
        equity += row_equity
        used += row_used
        maintenance += row_maint
        available += row_avail
        worst = max(worst, row_usage)
    usage = worst if len(accounts) > 1 else (_usage(used, equity) or 0.0)
    return {
        "venue": "lighter",
        "address": address,
        "mode": "cross" if len(accounts) == 1 else f"{len(accounts)} accounts",
        "equity": equity,
        "margin_used": used,
        "maintenance": maintenance,
        "available": available,
        "usage_pct": usage,
        "error": "",
    }


async def fetch_address(address: str) -> dict[str, MarginView]:
    hyperliquid, lighter = await asyncio.gather(
        fetch_hyperliquid(address),
        fetch_lighter(address),
    )
    return {"hyperliquid": hyperliquid, "lighter": lighter}


async def refresh(book: MarginBook, addresses: list[str]) -> None:
    unique = []
    seen: set[str] = set()
    for raw in addresses:
        try:
            address = normalize_address(raw)
        except ValueError:
            continue
        if address not in seen:
            seen.add(address)
            unique.append(address)
    if not unique:
        return
    groups = await asyncio.gather(
        *[fetch_address(address) for address in unique],
        return_exceptions=True,
    )
    errors: list[str] = []
    nxt = dict(book.rows)
    for address, group in zip(unique, groups):
        if isinstance(group, BaseException):
            errors.append(str(group)[:200])
            continue
        nxt[address] = group
        for row in group.values():
            if row["error"]:
                errors.append(f"{row['venue']}: {row['error']}")
    book.rows = nxt
    book.updated_ms = int(time.time() * 1000)
    book.error = "; ".join(errors)
