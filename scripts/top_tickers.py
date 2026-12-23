"""Print the ten highest-volume perp tickers on Arcus, Hyperliquid, and Lighter.

Volume is 24h notional in USD. Hyperliquid includes builder-deployed perp dexes.
Only online, active, non-delisted markets are ranked.

    python scripts/top_tickers.py
    python scripts/top_tickers.py --top 10
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import warnings
from typing import Any, Optional, cast

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from scripts.hl_lighter_spread import Client, fetch_arcus_markets, lighter_markets


def hyperliquid_volumes(client: Client) -> list[tuple[str, float, float]]:
    payload = cast(list[Optional[dict[str, Any]]], client.hl({"type": "perpDexs"}))
    dexes = [""] + [str(row["name"]) for row in payload if row is not None]
    rows: list[tuple[str, float, float]] = []
    for dex in dexes:
        body: dict[str, Any] = {"type": "metaAndAssetCtxs"}
        if dex:
            body["dex"] = dex
        meta, ctxs = cast(tuple[dict[str, Any], list[dict[str, Any]]], client.hl(body))
        universe = cast(list[dict[str, Any]], meta["universe"])
        if len(universe) != len(ctxs):
            raise RuntimeError(f"Hyperliquid meta/context length mismatch for {dex or 'main'}")
        for asset, ctx in zip(universe, ctxs):
            if asset.get("isDelisted"):
                continue
            rows.append((str(asset["name"]), float(ctx["dayNtlVlm"]), float(ctx.get("markPx") or 0.0)))
    return rows


def lighter_volumes(client: Client) -> list[tuple[str, float, float]]:
    books = lighter_markets(client)
    active = set(
        books.loc[(books["market_type"] == "perp") & (books["status"] == "active"), "symbol"].astype(str)
    )
    payload = cast(dict[str, Any], client.lt("exchangeStats", {}))
    stats = cast(list[dict[str, Any]], payload["order_book_stats"])
    return [
        (str(row["symbol"]), float(row["daily_quote_token_volume"]), float(row.get("last_trade_price") or 0.0))
        for row in stats
        if str(row["symbol"]) in active
    ]


def arcus_volumes(client: Client) -> list[tuple[str, float, float]]:
    rows: list[tuple[str, float, float]] = []
    for name, market in fetch_arcus_markets(client).items():
        if str(market.get("status")) != "ONLINE":
            continue
        if str(market.get("type")) != "PERPETUAL":
            continue
        rows.append((name, float(market["volume24hNotional"]), float(market.get("markPrice") or 0.0)))
    return rows


# Venue ticker -> shared key, for the same perp listed under different names.
# Marks agreed when this was built. `kPEPE` is already the 1000-coin price.
# `NOT` is one coin on Hyperliquid and 1000 coins on Lighter.
# `mkts:US500` is the SPY ETF, not the US500 index. `xyz:SP500` is the index.
TICKER_ALIASES = {
    "xyz:CL": "WTI",
    "xyz:GOLD": "XAU",
    "GLD-USD": "XAU",
    "GLD": "XAU",
    "xyz:SILVER": "XAG",
    "xyz:COPPER": "XCU",
    "xyz:PLATINUM": "XPT",
    "xyz:PALLADIUM": "XPD",
    "xyz:XYZ100": "US100",
    "xyz:SP500": "US500",
    "mkts:US500": "SPY",
    "mkts:USTECH": "QQQ",
    "mkts:SMALL2000": "IWM",
    "xyz:EUR": "EURUSD",
    "xyz:GBP": "GBPUSD",
    "xyz:JPY": "USDJPY",
    "xyz:SKHX": "SKHYNIXUSD",
    "xyz:SMSN": "SAMSUNGUSD",
    "xyz:HYUNDAI": "HYUNDAIUSD",
    "io:TCNT": "TENCENT",
    "io:OAI": "OPENAI",
    "io:ANTH": "ANTHROPIC",
    "kPEPE": "1000PEPE",
    "kSHIB": "1000SHIB",
    "kBONK": "1000BONK",
    "kFLOKI": "1000FLOKI",
    "KBONK-USD": "1000BONK",
    "NOT": "1000NOT",
}

# First-venue close multiplier so both legs are the same unit.
# GLD is the SPDR 1/10 oz gold ETF: 10 shares = 1 XAU ounce.
PRICE_SCALE = {
    "GLD-USD": 10.0,
    "GLD": 10.0,
}


def _base(symbol: str) -> str:
    if ":" in symbol:
        symbol = symbol.split(":", 1)[1]
    if symbol.endswith("-USD"):
        symbol = symbol[:-4]
    return symbol


def _key(symbol: str) -> str:
    return TICKER_ALIASES.get(symbol, _base(symbol))


def _best(rows: list[tuple[str, float, float]]) -> dict[str, tuple[str, float, float, bool]]:
    totals: dict[str, list[float]] = {}
    for symbol, volume, price in rows:
        slot = totals.get(symbol)
        if slot is None:
            totals[symbol] = [volume, price]
        else:
            slot[0] += volume
            if price > 0.0:
                slot[1] = price
    chosen: dict[str, tuple[str, float, float, bool]] = {}
    for symbol, slot in totals.items():
        volume, price = slot[0], slot[1]
        key = _key(symbol)
        current = chosen.get(key)
        if current is None or volume > current[1]:
            chosen[key] = (symbol, volume, price, symbol in TICKER_ALIASES)
    return chosen


def _marks_agree(rows: list[tuple[str, float, float, bool]]) -> bool:
    priced = [(price, aliased) for _symbol, _volume, price, aliased in rows if price > 0.0]
    if len(priced) < 2:
        return True
    if any(aliased for _price, aliased in priced):
        return True
    high = max(price for price, _aliased in priced)
    low = min(price for price, _aliased in priced)
    return (high - low) / high <= 0.15


def top_pairs(
    left: list[tuple[str, float, float]],
    right: list[tuple[str, float, float]],
    n: int = 10,
) -> list[tuple[str, str, str, float]]:
    """Markets on both venues, highest thinner-leg 24h notional first.

    Each row is `(name, left_symbol, right_symbol, min_volume_usd)`.
    A renamed ticker uses `TICKER_ALIASES`. Every other pair shares a base
    ticker, so `xyz:NVDA` matches `NVDA-USD`. The same base is kept only when
    the two marks are within 15%, which drops Lighter QNT from Arcus Quantinuum.
    """
    left_best = _best(left)
    right_best = _best(right)
    ranked: list[tuple[str, str, str, float]] = []
    for key, left_row in left_best.items():
        match = right_best.get(key)
        if match is None:
            continue
        if not _marks_agree([left_row, match]):
            continue
        ranked.append((key, left_row[0], match[0], min(left_row[1], match[1])))
    ranked.sort(key=lambda item: item[3], reverse=True)
    return ranked[:n]


def matched_triples(
    arcus: list[tuple[str, float, float]],
    hyperliquid: list[tuple[str, float, float]],
    lighter: list[tuple[str, float, float]],
) -> list[tuple[str, str, str]]:
    """Tickers listed on Arcus, Hyperliquid, and Lighter.

    Each row is `(arcus, hyperliquid, lighter)`. Same alias and mark rules as
    `top_pairs`.
    """
    arcus_best = _best(arcus)
    hl_best = _best(hyperliquid)
    lt_best = _best(lighter)
    triples: list[tuple[str, float, str, str, str]] = []
    for key, arcus_row in arcus_best.items():
        hl_row = hl_best.get(key)
        lt_row = lt_best.get(key)
        if hl_row is None or lt_row is None:
            continue
        if not _marks_agree([arcus_row, hl_row, lt_row]):
            continue
        volume = min(arcus_row[1], hl_row[1], lt_row[1])
        triples.append((key, volume, arcus_row[0], hl_row[0], lt_row[0]))
    triples.sort(key=lambda item: item[1], reverse=True)
    return [(arcus_sym, hl_sym, lt_sym) for _key, _volume, arcus_sym, hl_sym, lt_sym in triples]


def top_n(rows: list[tuple[str, float, float]], n: int) -> list[tuple[str, float]]:
    totals: dict[str, float] = {}
    for ticker, volume, _price in rows:
        totals[ticker] = totals.get(ticker, 0.0) + volume
    return sorted(totals.items(), key=lambda item: item[1], reverse=True)[:n]


def print_board(title: str, rows: list[tuple[str, float]]) -> None:
    width = max((len(ticker) for ticker, _ in rows), default=6)
    print(f"{title}  24h notional USD")
    if not rows:
        print("  (none)")
        return
    for rank, (ticker, volume) in enumerate(rows, start=1):
        print(f"{rank:2}  {ticker:<{width}}  {volume:15,.0f}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Print the top perp tickers by 24h notional volume.")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument(
        "--triples",
        action="store_true",
        help="Print (arcus, hyperliquid, lighter) tickers listed on all three venues.",
    )
    args = parser.parse_args()
    n = int(args.top)
    if n < 1:
        raise SystemExit("--top must be at least 1")

    client = Client(pause_s=0.15)
    arcus = arcus_volumes(client)
    hyperliquid = hyperliquid_volumes(client)
    lighter = lighter_volumes(client)
    if args.triples:
        triples = matched_triples(arcus, hyperliquid, lighter)
        print(f"{len(triples)} triples  (arcus, hyperliquid, lighter)")
        for row in triples:
            print(row)
        return
    print_board("Arcus", top_n(arcus, n))
    print_board("Hyperliquid", top_n(hyperliquid, n))
    print_board("Lighter", top_n(lighter, n))


if __name__ == "__main__":
    main()
