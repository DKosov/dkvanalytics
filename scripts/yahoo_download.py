"""Download Yahoo world-asset bars at the finest interval each window allows.

    python scripts/yahoo_download.py
    python scripts/yahoo_download.py --only SPY
    python scripts/yahoo_download.py --windows 7d,1y
    python scripts/yahoo_download.py --force
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import time
import warnings
from typing import Optional

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.bars import MinuteBar
from src.integrations.store import save_minutes
from src.integrations.yahoo.candles import PAGE_SECONDS, download_bars, symbol
from scripts._path import project_file
from src.paths import PROJECT_ROOT, YAHOO_ROOT

DEFAULT_FILE = "yahoo_assets.txt"

# Finest Yahoo interval that covers the whole lookback.
WINDOWS: tuple[tuple[str, int, str], ...] = (
    ("7d", 7, "1m"),
    ("30d", 30, "1m"),
    ("90d", 90, "1h"),
    ("180d", 180, "1h"),
    ("1y", 365, "1h"),
    ("2y", 729, "1h"),
    ("5y", 5 * 365, "1d"),
    ("10y", 10 * 365, "1d"),
    ("15y", 15 * 365, "1d"),
)


def _slug(ticker: str) -> str:
    return (
        symbol(ticker)
        .replace("/", "_")
        .replace(":", "_")
        .replace("^", "_")
        .replace("=", "_")
    )


def load_tickers(path: str) -> list[str]:
    rows: list[str] = []
    with project_file(path).open() as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            rows.append(line.split(",")[0].strip())
    return rows


def _path(ticker: str, window: str, interval: str) -> Path:
    return YAHOO_ROOT / _slug(ticker) / f"{window}_{interval}.json"


async def fetch_range(
    ticker: str,
    start_s: int,
    end_s: int,
    interval: str,
) -> list[MinuteBar]:
    page = PAGE_SECONDS.get(interval)
    if page is None:
        return await download_bars(ticker, start_s, end_s, interval)
    rows: dict[int, MinuteBar] = {}
    cursor = end_s
    while cursor > start_s:
        batch = await download_bars(ticker, max(start_s, cursor - page), cursor, interval)
        if not batch:
            break
        for bar in batch:
            rows[int(bar["time_ms"])] = bar
        earliest = min(int(bar["time_ms"]) for bar in batch) // 1000
        if earliest <= start_s:
            break
        nxt = earliest - 60
        if nxt >= cursor:
            break
        cursor = nxt
    return sorted(rows.values(), key=lambda bar: int(bar["time_ms"]))


async def pull(
    ticker: str,
    window: str,
    days: int,
    interval: str,
    *,
    force: bool,
) -> str:
    path = _path(ticker, window, interval)
    if path.is_file() and not force:
        return f"skip {ticker} {window} {interval}  exists"
    end_s = int(time.time())
    start_s = end_s - days * 24 * 3600
    bars = await fetch_range(ticker, start_s, end_s, interval)
    if not bars:
        raise RuntimeError(f"no bars for {ticker} {window} {interval}")
    save_minutes(path, bars)
    return f"{ticker} {window} {interval}  {len(bars)} bars  {path.relative_to(PROJECT_ROOT)}"


async def run(
    tickers: list[str],
    windows: list[tuple[str, int, str]],
    *,
    force: bool,
) -> None:
    YAHOO_ROOT.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    for ticker in tickers:
        for window, days, interval in windows:
            try:
                print(await pull(ticker, window, days, interval, force=force))
            except (KeyError, RuntimeError) as exc:
                line = f"# skip {ticker} {window} {interval}: {exc}"
                print(line)
                failures.append(line)
    if failures:
        print(f"# failed {len(failures)}")


def _windows(raw: Optional[str]) -> list[tuple[str, int, str]]:
    if not raw:
        return list(WINDOWS)
    wanted = {part.strip().lower() for part in raw.split(",") if part.strip()}
    picked = [row for row in WINDOWS if row[0] in wanted]
    if not picked:
        raise SystemExit(f"unknown windows {raw}; use {', '.join(w for w, _, _ in WINDOWS)}")
    return picked


def main() -> None:
    parser = argparse.ArgumentParser(description="Download Yahoo world-asset history.")
    parser.add_argument("--file", default=DEFAULT_FILE)
    parser.add_argument("--only", default=None)
    parser.add_argument("--windows", default=None, help="Comma list, e.g. 7d,1y,15y")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    tickers = load_tickers(args.file)
    if args.only:
        needle = args.only.upper()
        tickers = [row for row in tickers if needle in symbol(row)]
    if not tickers:
        raise SystemExit("no tickers to run")
    asyncio.run(run(tickers, _windows(args.windows), force=bool(args.force)))


if __name__ == "__main__":
    main()
