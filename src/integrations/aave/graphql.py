"""Aave v3 GraphQL reads. No API key."""

from __future__ import annotations

from typing import Any, Mapping, Optional, cast

from src.http import request_json

URL = "https://api.v3.aave.com/graphql"

# Ethereum Aave v3 core pool.
ETHEREUM = 1
CORE_MARKET = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"


async def query(
    document: str,
    variables: Optional[Mapping[str, object]] = None,
) -> dict[str, Any]:
    payload = cast(
        dict[str, Any],
        await request_json(
            "POST",
            URL,
            body={"query": document, "variables": dict(variables or {})},
        ),
    )
    errors = payload.get("errors")
    if errors:
        raise RuntimeError(str(errors)[:400])
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Aave GraphQL returned no data")
    return cast(dict[str, Any], data)


def address(value: str) -> str:
    text = value.strip()
    if not text.startswith("0x") or len(text) != 42:
        raise ValueError(f"not an EVM address: {value}")
    return text


def as_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    return float(value)


def percent(row: Any) -> Optional[float]:
    """Normalized fraction from a PercentValue. 0.035 is 3.5%."""
    if not isinstance(row, dict):
        return None
    return as_float(row.get("value"))


def token_amount(row: Any) -> Optional[float]:
    if not isinstance(row, dict):
        return None
    amount = row.get("amount")
    if isinstance(amount, dict):
        return as_float(amount.get("value"))
    return as_float(row.get("value"))


def token_usd(row: Any) -> Optional[float]:
    if not isinstance(row, dict):
        return None
    return as_float(row.get("usd"))
