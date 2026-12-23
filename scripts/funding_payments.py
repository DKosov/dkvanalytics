"""Sum Lighter and Arcus funding payments for an address over the last month.

A positive amount was credited to the account and a negative amount was charged.
Lighter private accounts need a read token (``--lighter-auth`` or ``LIGHTER_AUTH``).
Arcus needs no token. The window is the last ``--days`` days (default 30).
Markets that share a ticker are listed again with Lighter minus Arcus.

    python scripts/funding_payments.py --address 0x...
    python scripts/funding_payments.py --address 0x... --lighter-auth "$LIGHTER_AUTH"
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import os
import time
import warnings
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, cast

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from scripts.hl_lighter_spread import Client
from scripts.top_tickers import _key

ARCUS_LIMIT = 1000
LIGHTER_LIMIT = 100
USDC_SCALE = Decimal("1e18")
RAW_QUOTE_CUTOFF = Decimal("1e15")


def normalize_address(address: str) -> str:
    text = address.strip()
    if text[:2].lower() == "0x":
        body = text[2:]
    else:
        body = text
    if len(body) != 40 or any(char not in "0123456789abcdefABCDEF" for char in body):
        raise SystemExit(f"address must be 20 hex bytes, got {address!r}")
    return "0x" + body.lower()


def as_decimal(value: object) -> Decimal:
    text = str(value).strip()
    if not text:
        return Decimal(0)
    amount = Decimal(text)
    if "." not in text and "e" not in text.lower() and abs(amount) >= RAW_QUOTE_CUTOFF:
        amount /= USDC_SCALE
    return amount


def fmt(amount: Decimal) -> str:
    return f"{amount.quantize(Decimal('0.000001')):+,.6f}"


def lighter_accounts(client: Client, address: str) -> list[int]:
    indexes: list[int] = []
    cursor = ""
    while True:
        params: dict[str, object] = {"l1_address": address}
        if cursor:
            params["cursor"] = cursor
        payload = cast(dict[str, Any], client.lt("accountsByL1Address", params))
        for row in cast(list[dict[str, Any]], payload.get("sub_accounts") or []):
            indexes.append(int(row["index"]))
        cursor = str(payload.get("next_cursor") or "")
        if not cursor:
            return indexes


def lighter_symbols(client: Client) -> dict[int, str]:
    payload = cast(dict[str, Any], client.lt("orderBooks", {}))
    symbols: dict[int, str] = {}
    for row in cast(list[dict[str, Any]], payload["order_books"]):
        symbols[int(row["market_id"])] = str(row["symbol"])
    return symbols


def lighter_payments(
    client: Client,
    account_index: int,
    start_s: int,
    end_s: int,
    authorization: str,
) -> list[dict[str, Any]]:
    headers: Optional[dict[str, str]] = {"authorization": authorization} if authorization else None
    rows: list[dict[str, Any]] = []
    cursor = ""
    while True:
        params: dict[str, object] = {
            "account_index": account_index,
            "limit": LIGHTER_LIMIT,
            "side": "all",
            "start_timestamp": start_s,
            "end_timestamp": end_s,
        }
        if cursor:
            params["cursor"] = cursor
        payload = cast(dict[str, Any], client.lt("positionFunding", params, headers=headers))
        page = cast(list[dict[str, Any]], payload.get("position_fundings") or [])
        rows.extend(page)
        cursor = str(payload.get("next_cursor") or "")
        if not cursor or len(page) < LIGHTER_LIMIT:
            return rows


def arcus_payments(
    client: Client,
    address: str,
    account_index: int,
    start_us: int,
    end_us: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[int, int, str, str]] = set()
    window_to = end_us
    while True:
        payload = cast(
            dict[str, Any],
            client.ar(
                "funding",
                {
                    "address": address,
                    "accountIndex": account_index,
                    "from": start_us,
                    "to": window_to,
                    "limit": ARCUS_LIMIT,
                },
            ),
        )
        page = cast(list[dict[str, Any]], payload.get("fundingPayments") or [])
        if not page:
            return rows
        oldest: Optional[int] = None
        fresh = 0
        for row in page:
            stamp = int(row["time"])
            key = (stamp, int(row["marketId"]), str(row["payment"]), str(row.get("size", "")))
            oldest = stamp if oldest is None else min(oldest, stamp)
            if key in seen or stamp < start_us or stamp > end_us:
                continue
            seen.add(key)
            rows.append(row)
            fresh += 1
        if len(page) < ARCUS_LIMIT or oldest is None or oldest <= start_us or fresh == 0:
            return rows
        window_to = oldest


def bucket(rows: Mapping[str, Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    received = sum((amount for amount in rows.values() if amount > 0), Decimal(0))
    paid = sum((amount for amount in rows.values() if amount < 0), Decimal(0))
    return received, paid, received + paid


def print_markets(by_market: Mapping[str, Decimal], label: str) -> None:
    print(f"  {label}")
    if not by_market:
        print("    no payments")
        return
    for name in sorted(by_market):
        print(f"    {name:<16} {fmt(by_market[name])}")
    received, paid, net = bucket(by_market)
    print(f"    {'received':<16} {fmt(received)}")
    print(f"    {'paid':<16} {fmt(paid)}")
    print(f"    {'net':<16} {fmt(net)}")


def by_token(by_market: Mapping[str, Decimal]) -> dict[str, Decimal]:
    grouped: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    for name, amount in by_market.items():
        grouped[_key(name)] += amount
    return dict(grouped)


def print_differences(lighter: Mapping[str, Decimal], arcus: Mapping[str, Decimal]) -> None:
    left = by_token(lighter)
    right = by_token(arcus)
    shared = sorted(set(left) & set(right))
    print("Same tokens")
    print(f"  {'token':<16} {'Lighter':>16} {'Arcus':>16} {'Lighter-Arcus':>16}")
    if not shared:
        print("  no shared markets")
        return
    net = Decimal(0)
    for name in shared:
        diff = left[name] + right[name]
        net += diff
        print(f"  {name:<16} {fmt(left[name]):>16} {fmt(right[name]):>16} {fmt(diff):>16}")
    lighter_net = sum((left[name] for name in shared), Decimal(0))
    arcus_net = sum((right[name] for name in shared), Decimal(0))
    print(f"  {'net':<16} {fmt(lighter_net):>16} {fmt(arcus_net):>16} {fmt(net):>16}")


def lighter_report(
    client: Client,
    address: str,
    start_s: int,
    end_s: int,
    authorization: str,
) -> Optional[dict[str, Decimal]]:
    print("Lighter")
    try:
        indexes = lighter_accounts(client, address)
    except RuntimeError as exc:
        print(f"  {exc}")
        return None
    if not indexes:
        print("  no account for this address")
        return None
    try:
        symbols = lighter_symbols(client)
    except RuntimeError as exc:
        print(f"  {exc}")
        symbols = {}
    combined: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    loaded = 0
    for index in indexes:
        try:
            rows = lighter_payments(client, index, start_s, end_s, authorization)
        except RuntimeError as exc:
            print(f"  account {index}: {exc}")
            continue
        loaded += 1
        by_market: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        for row in rows:
            market_id = int(row["market_id"])
            name = symbols.get(market_id, f"market {market_id}")
            by_market[name] += as_decimal(row["change"])
        print_markets(by_market, f"account {index}  ({len(rows)} payments)")
        for name, amount in by_market.items():
            combined[name] += amount
    if loaded == 0:
        return None
    if len(indexes) > 1:
        print_markets(combined, "all accounts")
    return dict(combined)


def arcus_report(
    client: Client,
    address: str,
    start_us: int,
    end_us: int,
    account_index: Optional[int],
) -> Optional[dict[str, Decimal]]:
    print("Arcus")
    indexes = [account_index] if account_index is not None else list(range(10))
    combined: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
    found = 0
    for index in indexes:
        try:
            rows = arcus_payments(client, address, index, start_us, end_us)
        except RuntimeError as exc:
            print(f"  account {index}: {exc}")
            if account_index is None and found == 0:
                return None
            continue
        if not rows and account_index is None:
            continue
        found += 1
        by_market: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        for row in rows:
            name = str(row.get("marketDisplayName") or row["marketId"])
            by_market[name] += as_decimal(row["payment"])
        print_markets(by_market, f"account {index}  ({len(rows)} payments)")
        for name, amount in by_market.items():
            combined[name] += amount
    if found == 0:
        print("  no payments")
        return {}
    if found > 1:
        print_markets(combined, "all accounts")
    return dict(combined)

# python scripts/funding_payments.py --lighter-auth '' --address 0xbFd80971023eC42C236979015657bbBE3F05a0a1

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", required=True, help="EVM address, with or without 0x")
    parser.add_argument("--days", type=int, default=80, help="lookback in days (default 30)")
    parser.add_argument(
        "--lighter-auth",
        default=os.environ.get("LIGHTER_AUTH", ""),
        help="Lighter authorization header value; defaults to LIGHTER_AUTH",
    )
    parser.add_argument(
        "--arcus-account",
        type=int,
        default=None,
        help="Arcus subaccount 0-9; default scans every subaccount",
    )
    args = parser.parse_args()
    if args.days < 1:
        raise SystemExit("--days must be at least 1")
    if args.arcus_account is not None and not 0 <= args.arcus_account <= 9:
        raise SystemExit("--arcus-account must be from 0 to 9")

    address = normalize_address(args.address)
    end_s = int(time.time())
    start_s = end_s - args.days * 24 * 60 * 60
    start = datetime.fromtimestamp(start_s, timezone.utc)
    end = datetime.fromtimestamp(end_s, timezone.utc)
    print(address)
    print(f"{start:%Y-%m-%d %H:%M} UTC  ..  {end:%Y-%m-%d %H:%M} UTC")
    print("positive = received, negative = paid")
    print()

    client = Client()
    lighter = lighter_report(client, address, start_s, end_s, str(args.lighter_auth).strip())
    print()
    arcus = arcus_report(client, address, start_s * 1_000_000, end_s * 1_000_000, args.arcus_account)
    if lighter is not None and "BTC" in lighter:
        del lighter["BTC"]
    if arcus is not None and "BTC" in arcus:
        del arcus["BTC"]
    if lighter is not None and arcus is not None:
        print()
        print_differences(lighter, arcus)


if __name__ == "__main__":
    main()

