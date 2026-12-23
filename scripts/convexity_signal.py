"""Tradeable form of the +convexity rule.

The vault's position is a daily step toward

    trend x participation / variance

with trend = ln(EMA_48h / EMA_480h), participation = 24h quote volume over its
30-day average, and variance the annualized EWMA of squared hourly returns.
The step closes 80% of the gap to that target. A second sleeve ranks the same
score across coins, longs the top, and shorts the bottom.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import time
from typing import Any, Iterable, Mapping, Optional, cast

import numpy as np
import pandas as pd
import requests
from numpy.typing import NDArray

from scripts._path import ROOT

CACHE = ROOT / "data" / "convexity"
START = pd.Timestamp("2020-01-01", tz="UTC")
FEE = 2.0 / 1e4
STEP = 0.8
SIGMA_FLOOR = 0.05
PAIRS = ((36, 360), (48, 480), (60, 600))
VOL_DAYS = (14, 30)
BREADTH = (5, 10)
SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "SOLUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "LTCUSDT",
    "BCHUSDT",
    "ATOMUSDT",
    "UNIUSDT",
    "DOTUSDT",
    "NEARUSDT",
    "FILUSDT",
)


def _get(url: str, params: Mapping[str, str]) -> object:
    for attempt in range(6):
        response = requests.get(url, params=dict(params), timeout=30)
        if response.status_code in (418, 429, 500, 502, 503):
            time.sleep(1.5 * (attempt + 1))
            continue
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("code") not in (None, 0):
            raise RuntimeError(f"{payload.get('code')} {payload.get('msg')}")
        return payload
    raise RuntimeError(f"gave up on {url}")


def fetch_klines(symbol: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    rows: list[list[object]] = []
    cursor = start_ms
    while cursor < end_ms:
        payload = _get(
            "https://fapi.binance.com/fapi/v1/klines",
            {
                "symbol": symbol,
                "interval": "1h",
                "startTime": str(cursor),
                "endTime": str(end_ms),
                "limit": "1500",
            },
        )
        if not isinstance(payload, list):
            raise RuntimeError(f"unexpected kline payload for {symbol}")
        batch = cast(list[list[Any]], payload)
        if not batch:
            break
        rows.extend(batch)
        last = int(batch[-1][0])
        nxt = last + 3_600_000
        if nxt <= cursor or len(batch) < 1500:
            break
        cursor = nxt
        time.sleep(0.12)
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    out = pd.DataFrame(
        {
            "time": pd.to_datetime(frame[0].astype(np.int64), unit="ms", utc=True),
            "close": frame[4].astype(float),
            "quote_volume": frame[7].astype(float),
        }
    )
    return out.drop_duplicates("time").sort_values("time").reset_index(drop=True)


def fetch_funding(symbol: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    cursor = start_ms
    while cursor < end_ms:
        payload = _get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            {
                "symbol": symbol,
                "startTime": str(cursor),
                "endTime": str(end_ms),
                "limit": "1000",
            },
        )
        if not isinstance(payload, list):
            raise RuntimeError(f"unexpected funding payload for {symbol}")
        batch = cast(list[dict[str, Any]], payload)
        if not batch:
            break
        rows.extend(batch)
        nxt = int(batch[-1]["fundingTime"]) + 1
        if nxt <= cursor or len(batch) < 1000:
            break
        cursor = nxt
        time.sleep(0.05)
    if not rows:
        return pd.DataFrame(columns=["time", "rate"])
    out = pd.DataFrame(rows)
    out["time"] = pd.to_datetime(out["fundingTime"].astype(np.int64), unit="ms", utc=True)
    out["rate"] = out["fundingRate"].astype(float)
    return out[["time", "rate"]].drop_duplicates("time").sort_values("time").reset_index(drop=True)


def load_symbol(symbol: str, refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    CACHE.mkdir(parents=True, exist_ok=True)
    bars_path = CACHE / f"{symbol.lower()}_1h.csv.gz"
    fund_path = CACHE / f"{symbol.lower()}_funding.csv.gz"
    end = pd.Timestamp.now(tz="UTC").floor("h")
    start_ms = int(START.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    if refresh or not bars_path.exists():
        print(f"downloading {symbol} hours...")
        bars = fetch_klines(symbol, start_ms, end_ms)
        if bars.empty:
            raise RuntimeError(f"no hourly bars for {symbol}")
        bars.to_csv(bars_path, index=False, compression="gzip")
    else:
        bars = pd.read_csv(bars_path)
        bars["time"] = pd.to_datetime(bars["time"], utc=True, format="ISO8601")
    if refresh or not fund_path.exists():
        print(f"downloading {symbol} funding...")
        funding = fetch_funding(symbol, start_ms, end_ms)
        funding.to_csv(fund_path, index=False, compression="gzip")
    else:
        funding = pd.read_csv(fund_path)
        if len(funding):
            funding["time"] = pd.to_datetime(funding["time"], utc=True, format="ISO8601")
    bars = bars.set_index("time").sort_index()
    return bars, funding


def hourly_score(
    close: pd.Series[Any],
    quote: pd.Series[Any],
    fast: int,
    slow: int,
    vol_days: int,
) -> pd.DataFrame:
    """Target before the daily 80% step. Units are proportional leverage."""
    ret = close.pct_change()
    fast_ema = close.ewm(span=fast, adjust=False).mean()
    slow_ema = close.ewm(span=slow, adjust=False).mean()
    trend = np.log(fast_ema / slow_ema)
    day = quote.rolling(24, min_periods=24).sum()
    base = day.rolling(24 * vol_days, min_periods=24 * vol_days).mean()
    participation = day / base
    variance = (ret ** 2).ewm(span=336, adjust=False).mean()
    sigma = np.sqrt(8760.0 * variance).clip(lower=SIGMA_FLOOR)
    raw = trend * participation / sigma ** 2
    raw = raw.replace([np.inf, -np.inf], np.nan)
    return pd.DataFrame(
        {"trend": trend, "participation": participation, "sigma": sigma, "raw": raw}
    )


def _funding_columns(index: pd.DatetimeIndex, funding: pd.DataFrame) -> pd.DataFrame:
    """Last rate known at 01:00 UTC, and the sum of rates until the next 01:00."""
    known = index + pd.Timedelta(hours=1)
    if funding.empty:
        return pd.DataFrame({"last_rate": 0.0, "rate_sum": 0.0}, index=index)
    times = funding["time"].to_numpy()
    rates = funding["rate"].to_numpy(dtype=float)
    known_np = known.to_numpy()
    pos = np.searchsorted(times, known_np, side="right") - 1
    last = np.where(pos >= 0, rates[np.clip(pos, 0, len(rates) - 1)], np.nan)
    last = np.where(pos >= 0, last, np.nan)
    sums = np.zeros(len(index))
    right = np.searchsorted(times, known_np, side="right")
    for i in range(len(index) - 1):
        sums[i] = float(rates[right[i] : right[i + 1]].sum())
    return pd.DataFrame({"last_rate": last, "rate_sum": sums}, index=index)


def daily_frame(bars: pd.DataFrame, funding: pd.DataFrame, fast: int, slow: int, vol_days: int) -> pd.DataFrame:
    score = hourly_score(bars["close"], bars["quote_volume"], fast, slow, vol_days)
    index = pd.DatetimeIndex(score.index)
    daily = score[index.hour == 0].copy()
    daily["close"] = bars.loc[daily.index, "close"]
    daily["ret"] = daily["close"].shift(-1) / daily["close"] - 1.0
    funding_cols = _funding_columns(pd.DatetimeIndex(daily.index), funding)
    joined = daily.join(funding_cols)
    if not isinstance(joined, pd.DataFrame):
        raise RuntimeError("daily funding join did not return a frame")
    return joined


def step_leverage(
    target: Iterable[float],
    gate: Optional[Iterable[float]] = None,
) -> NDArray[np.floating[Any]]:
    """Move 80% of the way to the target once per decision. A negative gate flattens it."""
    values = np.asarray(list(target), dtype=float)
    flags = np.ones(len(values)) if gate is None else np.asarray(list(gate), dtype=float)
    out = np.zeros(len(values))
    prev = 0.0
    for i, value in enumerate(values):
        aim = 0.0 if flags[i] < 0 else value
        if not np.isfinite(aim):
            out[i] = prev
            continue
        prev = prev + STEP * (aim - prev)
        out[i] = prev
    return out


def _scale_to(
    reference: NDArray[np.floating[Any]],
    other: NDArray[np.floating[Any]],
) -> tuple[NDArray[np.floating[Any]], NDArray[np.floating[Any]]]:
    live = np.isfinite(reference)
    scale = float(np.mean(np.abs(reference[live])))
    if not np.isfinite(scale) or scale == 0.0:
        scale = 1.0
    return reference / scale, other / scale


def btc_books(bars: pd.DataFrame, funding: pd.DataFrame) -> pd.DataFrame:
    """BTC sleeve on the article's 48h/480h and 30-day volume pair."""
    daily = daily_frame(bars, funding, 48, 480, 30)
    raw = daily["raw"].to_numpy(dtype=float)
    plain = step_leverage(raw)
    gated = step_leverage(raw, daily["last_rate"].to_numpy(dtype=float))
    plain, gated = _scale_to(plain, gated)
    ret = daily["ret"].to_numpy(dtype=float)
    turn_plain = np.abs(np.diff(plain, prepend=0.0))
    turn_gated = np.abs(np.diff(gated, prepend=0.0))
    out = pd.DataFrame(
        {
            "ret": ret,
            "leverage": plain,
            "gated": gated,
            "gross": plain * ret,
            "net": plain * ret - turn_plain * FEE,
            "full": plain * ret - turn_plain * FEE - plain * daily["rate_sum"].to_numpy(dtype=float),
            "gated_gross": gated * ret,
            "gated_full": gated * ret - turn_gated * FEE - gated * daily["rate_sum"].to_numpy(dtype=float),
            "close": daily["close"].to_numpy(dtype=float),
        },
        index=daily.index,
    )
    out = out.dropna(subset=["ret"])
    started = np.flatnonzero(np.isfinite(raw[: len(out)]))
    if len(started) == 0:
        return out.iloc[0:0]
    return out.iloc[int(started[0]) :]


def _weights(score: pd.Series[Any], sigma: pd.Series[Any], breadth: int) -> pd.Series[Any]:
    valid = score.replace([np.inf, -np.inf], np.nan).dropna()
    sigma_ok = sigma.reindex(valid.index).to_numpy(dtype=float)
    valid = valid[np.isfinite(sigma_ok)]
    if len(valid) < 2 * breadth:
        return pd.Series(dtype=float)
    ranked = valid.rank(pct=True)
    centered = ranked - ranked.mean()
    keep = valid.nlargest(breadth).index.union(valid.nsmallest(breadth).index)
    weight = (centered.loc[keep] / sigma.loc[keep]).astype(float)
    weight = weight - weight.mean()
    gross = float(weight.abs().sum())
    if gross == 0.0:
        return pd.Series(dtype=float)
    return cast(pd.Series[Any], weight / gross)


def cross_section(
    market: dict[str, tuple[pd.DataFrame, pd.DataFrame]],
    score: str = "raw",
) -> pd.DataFrame:
    """Equal average of the top/bottom books across speeds, volume windows, and breadths."""
    books: list[pd.Series[Any]] = []
    nets: list[pd.Series[Any]] = []
    fulls: list[pd.Series[Any]] = []
    for fast, slow in PAIRS:
        for vol_days in VOL_DAYS:
            daily: dict[str, pd.DataFrame] = {}
            for symbol, (bars, funding) in market.items():
                frame = daily_frame(bars, funding, fast, slow, vol_days)
                if score == "trend":
                    frame["used"] = frame["trend"]
                elif score == "trend_sigma":
                    frame["used"] = frame["trend"] / frame["sigma"]
                else:
                    frame["used"] = frame["raw"]
                daily[symbol] = frame.dropna(subset=["ret"])
            used = pd.DataFrame({symbol: frame["used"] for symbol, frame in daily.items()})
            sigma = pd.DataFrame({symbol: frame["sigma"] for symbol, frame in daily.items()})
            ret = pd.DataFrame({symbol: frame["ret"] for symbol, frame in daily.items()})
            fund = pd.DataFrame({symbol: frame["rate_sum"] for symbol, frame in daily.items()})
            for breadth in BREADTH:
                previous: dict[Any, float] = {}
                gross_b: dict[pd.Timestamp, float] = {}
                net_b: dict[pd.Timestamp, float] = {}
                full_b: dict[pd.Timestamp, float] = {}
                for date in used.index:
                    row_ret = ret.loc[date]
                    tradable = np.isfinite(row_ret.to_numpy(dtype=float))
                    weight = _weights(used.loc[date].where(tradable), sigma.loc[date], breadth)
                    if weight.empty:
                        previous = {}
                        continue
                    names = list(weight.index)
                    picture = {name: previous.get(name, 0.0) for name in set(previous) | set(names)}
                    turnover = sum(abs(weight.get(name, 0.0) - picture.get(name, 0.0)) for name in picture)
                    held = weight.to_numpy(dtype=float)
                    pnl = float(np.dot(held, row_ret.reindex(names).to_numpy(dtype=float)))
                    carry = float(-np.dot(held, fund.loc[date].reindex(names).to_numpy(dtype=float)))
                    gross_b[date] = pnl
                    net_b[date] = pnl - turnover * FEE
                    full_b[date] = pnl - turnover * FEE + carry
                    previous = {name: float(weight[name]) for name in names}
                books.append(pd.Series(gross_b, name=f"{fast}-{slow}-{vol_days}-{breadth}"))
                nets.append(pd.Series(net_b))
                fulls.append(pd.Series(full_b))
    gross_frame = pd.concat(books, axis=1).sort_index()
    net_frame = pd.concat(nets, axis=1).sort_index()
    full_frame = pd.concat(fulls, axis=1).sort_index()
    index = gross_frame.index
    return pd.DataFrame(
        {
            "gross": gross_frame.mean(axis=1),
            "net": net_frame.mean(axis=1).reindex(index),
            "full": full_frame.mean(axis=1).reindex(index),
        },
        index=index,
    )


def performance(pnl: pd.Series[Any]) -> dict[str, float]:
    series = pnl.dropna()
    if len(series) < 30 or float(series.std()) == 0.0:
        return {"days": float(len(series)), "sharpe": np.nan, "max_dd": np.nan, "total": np.nan}
    wealth = (1.0 + series).cumprod()
    drawdown = wealth / wealth.cummax() - 1.0
    return {
        "days": float(len(series)),
        "sharpe": float(series.mean() / series.std() * np.sqrt(365.0)),
        "max_dd": float(drawdown.min()),
        "total": float(wealth.iloc[-1] - 1.0),
    }


def era_table(curves: dict[str, pd.Series[Any]]) -> pd.DataFrame:
    cuts = (
        ("2020-2021", "2020-01-01", "2022-01-01"),
        ("2022-2023", "2022-01-01", "2024-01-01"),
        ("2024-2026", "2024-01-01", "2027-01-01"),
        ("full", "2020-01-01", "2027-01-01"),
    )
    rows = []
    for name, series in curves.items():
        for label, start, end in cuts:
            start_ts = pd.Timestamp(start, tz="UTC")
            end_ts = pd.Timestamp(end, tz="UTC")
            window = series[(series.index >= start_ts) & (series.index < end_ts)]
            stats = performance(window)
            rows.append({"book": name, "era": label, **stats})
    return pd.DataFrame(rows)


def formula_check() -> None:
    index = pd.date_range("2021-01-01", periods=24 * 900, freq="h", tz="UTC")
    close = pd.Series(100.0 * np.exp(np.linspace(0.0, 0.4, len(index))), index=index)
    quote = pd.Series(1.0, index=index)
    calm = hourly_score(close, quote, 48, 480, 30)
    jumpy = close * (1.0 + 0.002 * np.sin(np.arange(len(index)) / 3.0))
    wild = hourly_score(pd.Series(jumpy, index=index), quote, 48, 480, 30)
    assert float(calm["trend"].iloc[-1]) > 0.0
    assert float(calm["raw"].iloc[-1]) > float(wild["raw"].iloc[-1]) > 0.0
    stepped = step_leverage([1.0, 1.0, 1.0])
    assert abs(stepped[-1] - (1 - 0.2 ** 3)) < 1e-9
