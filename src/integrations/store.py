"""On-disk minute bars at data/candles/<integration>/<ticker>/.

Dated files from older runs are still read. New writes go to `bars`, so a
rolling lookback reuses overlap and only downloads the missing head or tail.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional, cast

from src.bars import MinuteBar
from src.paths import CANDLES_ROOT

ROOT = CANDLES_ROOT
_BARS = "bars"
DownloadRange = Callable[[int, int], Awaitable[list[MinuteBar]]]


def _ticker(ticker: str) -> str:
    return ticker.replace("/", "_").replace(":", "_")


def candle_dir(integration: str, ticker: str) -> Path:
    return ROOT / integration / _ticker(ticker)


def load_minutes(path: Path) -> Optional[list[MinuteBar]]:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text())
    return [_bar(row) for row in cast(list[Mapping[str, Any]], payload)]


def _bar(row: Mapping[str, Any]) -> MinuteBar:
    return {
        "time_ms": int(row["time_ms"]),
        "open": float(row["open"]),
        "high": float(row["high"]),
        "low": float(row["low"]),
        "close": float(row["close"]),
        "volume": float(row["volume"]),
    }


def save_minutes(path: Path, rows: list[MinuteBar]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rows, separators=(",", ":")))
    tmp.replace(path)


def load_all_minutes(integration: str, ticker: str) -> list[MinuteBar]:
    folder = candle_dir(integration, ticker)
    if not folder.is_dir():
        return []
    bars_path = folder / _BARS
    if bars_path.is_file():
        return load_minutes(bars_path) or []
    rows: dict[int, MinuteBar] = {}
    for path in folder.iterdir():
        if not path.is_file() or path.name.endswith(".tmp"):
            continue
        batch = load_minutes(path)
        if not batch:
            continue
        for bar in batch:
            rows[int(bar["time_ms"])] = bar
    return sorted(rows.values(), key=lambda bar: int(bar["time_ms"]))


def _in_window(rows: list[MinuteBar], start_timestamp: int, end_timestamp: int) -> list[MinuteBar]:
    lo = start_timestamp * 1000
    hi = end_timestamp * 1000
    return [bar for bar in rows if lo <= int(bar["time_ms"]) <= hi]


async def load_or_download(
    integration: str,
    ticker: str,
    start_timestamp: int,
    end_timestamp: int,
    download: DownloadRange,
) -> list[MinuteBar]:
    cached = load_all_minutes(integration, ticker)
    rows = {int(bar["time_ms"]): bar for bar in cached}
    grew = False

    async def fill(start: int, end: int) -> None:
        nonlocal grew
        if end <= start:
            return
        extra = await download(start, end)
        if not extra:
            return
        grew = True
        for bar in extra:
            rows[int(bar["time_ms"])] = bar

    if not rows:
        await fill(start_timestamp, end_timestamp)
    else:
        have_start = min(rows) // 1000
        have_end = max(rows) // 1000
        if have_start > start_timestamp + 60:
            await fill(start_timestamp, have_start - 60)
        if have_end < end_timestamp - 60:
            await fill(have_end + 60, end_timestamp)

    merged = sorted(rows.values(), key=lambda bar: int(bar["time_ms"]))
    if merged and (grew or not (candle_dir(integration, ticker) / _BARS).is_file()):
        save_minutes(candle_dir(integration, ticker) / _BARS, merged)
    return _in_window(merged, start_timestamp, end_timestamp)
