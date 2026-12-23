"""Cache the BTC study week of 1-second Binance perpetual candles for other symbols."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import time
from typing import Any

import numpy as np
import pandas as pd
import requests

from scripts._path import ROOT
import scripts.ladder_week as lw

START_S = 1794225427
END_S = 1794830227
PAGE = 1500
FAPI = "https://fapi.binance.com/fapi/v1/continuousKlines"
CACHE = ROOT / "data"

ASSETS = (
    ("ETH", "ETHUSDT", "PERPETUAL"),
    ("SOL", "SOLUSDT", "PERPETUAL"),
    ("HYPE", "HYPEUSDT", "PERPETUAL"),
    ("DOGE", "DOGEUSDT", "PERPETUAL"),
    ("WTI", "CLUSDT", "TRADIFI_PERPETUAL"),
    ("SP500", "SPYUSDT", "TRADIFI_PERPETUAL"),
)


def cache_path(symbol: str) -> Path:
    return CACHE / f"{symbol.lower()}_perp_1s_{START_S}_{END_S}.csv.gz"


def funding_path(symbol: str) -> Path:
    return CACHE / f"{symbol.lower()}_funding_{START_S}_{END_S}.csv"


def fetch_klines(symbol: str, contract_type: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    rows: list[list[Any]] = []
    cursor = start_ms
    session = requests.Session()
    while cursor < end_ms:
        page_end = min(end_ms, cursor + PAGE * 1000 - 1)
        payload: Any = None
        last_error: Exception | None = None
        for attempt in range(6):
            try:
                response = session.get(
                    FAPI,
                    params={
                        "pair": symbol,
                        "contractType": contract_type,
                        "interval": "1s",
                        "startTime": str(cursor),
                        "endTime": str(page_end),
                        "limit": str(PAGE),
                    },
                    timeout=30,
                )
                if response.status_code in (418, 429, 500, 502, 503, 504):
                    time.sleep(0.5 * (attempt + 1))
                    last_error = RuntimeError(f"{response.status_code}")
                    continue
                response.raise_for_status()
                payload = response.json()
                break
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(0.5 * (attempt + 1))
        if payload is None:
            raise RuntimeError(f"{symbol} klines failed at {cursor}") from last_error
        if isinstance(payload, dict):
            raise RuntimeError(f"{symbol} {payload.get('code')} {payload.get('msg')}")
        if not payload:
            break
        rows.extend(payload)
        nxt = int(payload[-1][0]) + 1000
        if nxt <= cursor:
            break
        cursor = nxt
        if len(rows) % (PAGE * 40) == 0:
            print(f"  {symbol} {len(rows):,} bars", flush=True)
        time.sleep(0.12)
    frame = pd.DataFrame(
        rows,
        columns=[
            "open_time", "open", "high", "low", "close", "volume",
            "close_time", "quote_volume", "trades", "taker_base", "taker_quote", "ignore",
        ],
    )
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = frame[column].astype(float)
    frame["time"] = pd.to_datetime(frame["open_time"].astype(np.int64), unit="ms", utc=True)
    frame = frame.drop_duplicates("open_time").sort_values("open_time")
    return frame[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def main() -> None:
    CACHE.mkdir(exist_ok=True)
    start_ms = START_S * 1000
    end_ms = END_S * 1000 + 999
    for _label, symbol, contract_type in ASSETS:
        path = cache_path(symbol)
        if path.exists():
            print(f"have {path}", flush=True)
        else:
            print(f"downloading {symbol} {contract_type}", flush=True)
            frame = fetch_klines(symbol, contract_type, start_ms, end_ms)
            frame.to_csv(path, index=False, compression="gzip")
            print(f"cached {symbol} {len(frame):,} bars {frame['time'].iloc[0]} .. {frame['time'].iloc[-1]}", flush=True)
        fund_file = funding_path(symbol)
        if fund_file.exists():
            print(f"have {fund_file}", flush=True)
            continue
        funding = lw.fetch_funding(start_ms, end_ms, symbol)
        funding.to_csv(fund_file, index=False)
        print(f"funding {symbol} {len(funding)} settlements", flush=True)


if __name__ == "__main__":
    main()
