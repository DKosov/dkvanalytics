"""Sum Binance USD-M and Lighter funding payments over the last month.

A positive amount was credited and a negative amount was charged. Binance uses a
USD-M futures API key with read permission (``BINANCE_API_KEY`` and
``BINANCE_API_SECRET``). Lighter uses the same address and read token as
``funding_payments.py``. Shared tickers are listed again; the last column is
the sum of the two signed payments.

    python scripts/binance_lighter_funding.py --address 0x... --lighter-auth "$LIGHTER_AUTH"
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import hashlib
import hmac
import os
import time
import warnings
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, cast
from urllib.parse import urlencode

import requests

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from scripts.funding_payments import (
    as_decimal,
    by_token,
    fmt,
    lighter_report,
    normalize_address,
    print_markets,
)
from scripts.hl_lighter_spread import Client

BINANCE_FAPI = "https://fapi.binance.com"
BINANCE_PAPI = "https://papi.binance.com"
BINANCE_LIMIT = 1000
CHUNK_MS = 7 * 24 * 60 * 60 * 1000
USD_ASSETS = {"USDT", "USDC", "FDUSD", "BFUSD", "BUSD"}
QUOTES = ("USDT", "USDC", "FDUSD", "BUSD")


def binance_name(symbol: str, asset: str) -> str:
    name = symbol
    for quote in QUOTES:
        if symbol.endswith(quote) and len(symbol) > len(quote):
            name = symbol[: -len(quote)]
            break
    if asset not in USD_ASSETS:
        return f"{name} ({asset})"
    return name


def signed_get(
    session: requests.Session,
    base: str,
    path: str,
    api_key: str,
    api_secret: str,
    params: Mapping[str, object],
) -> list[dict[str, Any]]:
    query = {key: str(value) for key, value in params.items()}
    query["timestamp"] = str(int(time.time() * 1000))
    query["recvWindow"] = "10000"
    payload = urlencode(query)
    signature = hmac.new(api_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    url = f"{base}{path}?{payload}&signature={signature}"
    last_error: Optional[BaseException] = None
    for attempt in range(5):
        try:
            response = session.get(url, headers={"X-MBX-APIKEY": api_key}, timeout=30)
            if response.status_code in (429, 500, 502, 503, 504):
                time.sleep(0.2 * (attempt + 1))
                last_error = RuntimeError(f"{response.status_code} {base}{path}")
                continue
            body = cast(Any, response.json())
            if response.status_code >= 400 or isinstance(body, dict):
                message = body.get("msg", response.text[:400]) if isinstance(body, dict) else response.text[:400]
                raise RuntimeError(f"{response.status_code} {base}{path}: {message}")
            return cast(list[dict[str, Any]], body)
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError(f"request failed: {base}{path}") from last_error


def binance_payments(
    session: requests.Session,
    base: str,
    api_key: str,
    api_secret: str,
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    path = "/papi/v1/um/income" if base == BINANCE_PAPI else "/fapi/v1/income"
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    window = start_ms
    while window <= end_ms:
        chunk_end = min(end_ms, window + CHUNK_MS - 1)
        cursor = window
        page = 1
        while cursor <= chunk_end:
            page_rows = signed_get(
                session,
                base,
                path,
                api_key,
                api_secret,
                {
                    "incomeType": "FUNDING_FEE",
                    "startTime": cursor,
                    "endTime": chunk_end,
                    "page": page,
                    "limit": BINANCE_LIMIT,
                },
            )
            time.sleep(0.2)
            if not page_rows:
                break
            fresh = 0
            last_time = cursor
            for row in page_rows:
                stamp = int(row["time"])
                last_time = max(last_time, stamp)
                if stamp < start_ms or stamp > end_ms:
                    continue
                tran_id = str(row.get("tranId") or f"{row.get('symbol')}:{stamp}:{row.get('income')}")
                if tran_id in seen:
                    continue
                seen.add(tran_id)
                rows.append(row)
                fresh += 1
            if len(page_rows) < BINANCE_LIMIT:
                break
            if fresh == 0:
                if last_time + 1 <= cursor:
                    break
                cursor = last_time + 1
                page = 1
                continue
            page += 1
        window = chunk_end + 1
    return rows


def binance_report(
    api_key: str,
    api_secret: str,
    start_ms: int,
    end_ms: int,
    portfolio: bool,
) -> Optional[dict[str, Decimal]]:
    print("Binance")
    if not api_key or not api_secret:
        print("  set BINANCE_API_KEY and BINANCE_API_SECRET")
        return None
    base = BINANCE_PAPI if portfolio else BINANCE_FAPI
    try:
        rows = binance_payments(requests.Session(), base, api_key, api_secret, start_ms, end_ms)
    except RuntimeError as exc:
        print(f"  {exc}")
        return None
    by_market: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    for row in rows:
        asset = str(row.get("asset") or "")
        symbol = str(row.get("symbol") or asset or "unknown")
        by_market[binance_name(symbol, asset)] += as_decimal(row.get("income"))
    print_markets(by_market, f"USD-M  ({len(rows)} payments)")
    return dict(by_market)


def print_differences(binance: Mapping[str, Decimal], lighter: Mapping[str, Decimal]) -> None:
    left = by_token(binance)
    right = by_token(lighter)
    shared = sorted(set(left) & set(right))
    print("Same tokens")
    print(f"  {'token':<16} {'Binance':>16} {'Lighter':>16} {'Binance+Lighter':>18}")
    if not shared:
        print("  no shared markets")
        return
    net = Decimal(0)
    for name in shared:
        both = left[name] + right[name]
        net += both
        print(f"  {name:<16} {fmt(left[name]):>16} {fmt(right[name]):>16} {fmt(both):>18}")
    binance_net = sum((left[name] for name in shared), Decimal(0))
    lighter_net = sum((right[name] for name in shared), Decimal(0))
    print(f"  {'net':<16} {fmt(binance_net):>16} {fmt(lighter_net):>16} {fmt(net):>18}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", required=True, help="Lighter L1 address, with or without 0x")
    parser.add_argument("--days", type=int, default=30, help="lookback in days (default 30)")
    parser.add_argument(
        "--lighter-auth",
        default=os.environ.get("LIGHTER_AUTH", ""),
        help="Lighter authorization header value; defaults to LIGHTER_AUTH",
    )
    parser.add_argument(
        "--binance-key",
        default=os.environ.get("BINANCE_API_KEY", ""),
        help="USD-M API key; defaults to BINANCE_API_KEY",
    )
    parser.add_argument(
        "--binance-secret",
        default=os.environ.get("BINANCE_API_SECRET", ""),
        help="USD-M API secret; defaults to BINANCE_API_SECRET",
    )
    parser.add_argument(
        "--portfolio",
        action="store_true",
        help="read portfolio-margin USD-M income instead of the standard futures account",
    )

    args = parser.parse_args()
    if args.days < 1:
        raise SystemExit("--days must be at least 1")

    address = normalize_address(args.address)
    end_s = int(time.time())
    start_s = end_s - args.days * 24 * 60 * 60
    start = datetime.fromtimestamp(start_s, timezone.utc)
    end = datetime.fromtimestamp(end_s, timezone.utc)
    print(address)
    print(f"{start:%Y-%m-%d %H:%M} UTC  ..  {end:%Y-%m-%d %H:%M} UTC")
    print("positive = received, negative = paid")
    print()

    binance = binance_report(
        str(args.binance_key).strip(),
        str(args.binance_secret).strip(),
        start_s * 1000,
        end_s * 1000,
        bool(args.portfolio),
    )
    print()
    lighter = lighter_report(Client(), address, start_s, end_s, str(args.lighter_auth).strip())
    lighter_funding = None if lighter is None else lighter[0]
    if binance is not None and lighter_funding is not None:
        print()
        print_differences(binance, lighter_funding)


if __name__ == "__main__":
    main()
