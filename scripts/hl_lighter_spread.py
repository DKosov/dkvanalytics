"""Cross-venue perp spread between Hyperliquid and Lighter.

Minute closes from both venues, hourly funding, and Hyperliquid's published
fee schedule. Suggests an entry spread and an exit spread for a
mean-reverting long/short of the same perp.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Mapping, Optional, TypedDict, cast

from numpy.typing import NDArray

import numpy as np
import pandas as pd
import requests

HL_INFO = "https://api.hyperliquid.xyz/info"
LT_BASE = "https://mainnet.zklighter.elliot.ai/api/v1"
ARCUS_BASE = "https://api.arcus.xyz/v1"

# Tier-0 perp schedule. https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees
HL_BASE_TAKER = 0.00045
HL_BASE_MAKER = 0.00015

# Lighter publishes `rate` in percent (0.0009 -> 0.0009% per hour).
LT_RATE_IS_PERCENT = True


@dataclass(frozen=True)
class Market:
    name: str
    hl_coin: str
    lt_symbol: str


MARKETS = (
    Market("BTC", "BTC", "BTC"),
    Market("WTI", "xyz:CL", "WTI"),  # trade.xyz WTI crude; UI name WTIOIL
)


@dataclass
class FeeQuote:
    role: str  # "taker" or "maker"
    hl_bps_per_fill: float
    lt_bps_per_fill: float
    growth_mode: bool
    deployer_fee_scale: Optional[float]

    @property
    def round_trip_bps(self) -> float:
        """Open and close, both legs, one unit of notional each."""
        return 2.0 * (self.hl_bps_per_fill + self.lt_bps_per_fill)


Role = Literal["taker", "maker"]
FloatArray = NDArray[np.float64]


class Trade(TypedDict):
    side: str
    entry_i: int
    exit_i: int
    entry_bps: float
    exit_bps: float
    gross_bps: float
    fee_bps: float
    funding_bps: float
    net_bps: float
    hold_min: int


class TradeStats(TypedDict):
    trades: int
    net_bps: float
    gross_bps: float
    fee_bps: float
    funding_bps: float
    avg_bps: float
    median_bps: float
    win_rate: float
    avg_hold_min: float
    max_drawdown_bps: float
    minutes: int


class Hurdle(TypedDict):
    p01_bps: float
    p50_bps: float
    p99_bps: float
    tail_range_bps: float
    round_trip_bps: float
    tail_clears_fee: bool


class FundingCarry(TypedDict):
    hl_bps_per_hour: float
    lt_bps_per_hour: float
    short_hl_bps_per_day: float


class SpreadDescription(TypedDict):
    start: pd.Timestamp
    end: pd.Timestamp
    minutes: int
    hours: float
    mean_bps: float
    std_bps: float
    last_bps: float
    last_usd: float
    last_hl: float
    last_lt: float
    weeks: list[str]


class Ladder(TypedDict):
    period_min: int
    hysteresis_bps: float
    short_add: list[float]
    short_cut: list[float]
    long_add: list[float]
    long_cut: list[float]


class Lot(TypedDict):
    side: int
    entry_bps: float
    entry_i: int
    level_bps: float
    funding_bps: float


class ClosedLot(Lot):
    exit_bps: float
    exit_i: int
    net_bps: float


class ScaleResult(TypedDict):
    closed: list[ClosedLot]
    equity: FloatArray
    position_path: FloatArray
    position_end: int
    closed_net_bps: float
    open_mark_bps: float
    net_bps: float
    close_cost_bps: float
    funding_bps: float
    closes: int


class ScaleStats(TypedDict):
    closes: int
    net_bps: float
    closed_net_bps: float
    funding_bps: float
    avg_bps: float
    median_bps: float
    win_rate: float
    max_drawdown_bps: float
    end_units: int


class BandRecommendation(TypedDict):
    chosen: Optional[dict[str, Any]]
    best_any: Optional[dict[str, Any]]
    confirmed: bool
    can_split: bool
    split_time: Optional[pd.Timestamp]
    ranked: pd.DataFrame
    train: TradeStats
    test: TradeStats
    test_trades: list[Trade]
    hurdle: Hurdle


class ScaleRecommendation(TypedDict):
    chosen: Optional[dict[str, Any]]
    best_any: Optional[dict[str, Any]]
    confirmed: bool
    can_split: bool
    split_time: Optional[pd.Timestamp]
    ranked: pd.DataFrame
    train: ScaleStats
    test: ScaleStats
    train_levels: pd.DataFrame
    test_levels: pd.DataFrame
    test_result: Optional[ScaleResult]
    hurdle: Hurdle
    funding_carry_per_hour: float
    funding_hold_hours: float
    funding_shift_bps: float


def _empty_trade_stats() -> TradeStats:
    return {
        "trades": 0,
        "net_bps": 0.0,
        "gross_bps": 0.0,
        "fee_bps": 0.0,
        "funding_bps": 0.0,
        "avg_bps": 0.0,
        "median_bps": 0.0,
        "win_rate": 0.0,
        "avg_hold_min": 0.0,
        "max_drawdown_bps": 0.0,
        "minutes": 0,
    }


def _empty_scale_stats() -> ScaleStats:
    return {
        "closes": 0,
        "net_bps": 0.0,
        "closed_net_bps": 0.0,
        "funding_bps": 0.0,
        "avg_bps": 0.0,
        "median_bps": 0.0,
        "win_rate": 0.0,
        "max_drawdown_bps": 0.0,
        "end_units": 0,
    }


def hl_fee_rate(
    deployer_fee_scale: Optional[float],
    growth_mode: bool,
    role: Role = "taker",
    staking_discount: float = 0.0,
) -> float:
    """All-in Hyperliquid fee as a fraction of notional.

    Native perps use the tier-0 base rate. HIP-3 perps scale that rate by the
    deployer fee scale and, when growth mode is on, by 0.1. This matches the
    fee formula in the Hyperliquid docs and the 0.009% / 0.003% schedule shown
    for xyz:CL (fee scale 1, growth mode on).
    """
    if role not in ("taker", "maker"):
        raise ValueError("role must be 'taker' or 'maker'")
    base = HL_BASE_TAKER if role == "taker" else HL_BASE_MAKER
    discount = max(0.0, min(1.0, staking_discount))
    if deployer_fee_scale is None:
        return base * (1.0 - discount)
    scale = float(deployer_fee_scale)
    scale_if_hip3 = (scale + 1.0) if scale < 1.0 else scale * 2.0
    growth = 0.1 if growth_mode else 1.0
    return base * scale_if_hip3 * growth * (1.0 - discount)


class Client:
    def __init__(self, pause_s: float = 0.2, timeout: float = 30.0):
        self.pause_s = pause_s
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "hl-lighter-spread/1.0"

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        last_error: Optional[BaseException] = None
        for attempt in range(5):
            try:
                response = self.session.request(method, url, timeout=self.timeout, **kwargs)
                if response.status_code in (429, 500, 502, 503, 504):
                    time.sleep(self.pause_s * (attempt + 1))
                    last_error = RuntimeError(f"{response.status_code} {url}")
                    continue
                if response.status_code >= 400:
                    raise RuntimeError(f"{response.status_code} {url}: {response.text[:400]}")
                return cast(Any, response.json())
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(self.pause_s * (attempt + 1))
        raise RuntimeError(f"request failed: {url}") from last_error

    def hl(self, body: dict[str, Any]) -> Any:
        return self._request("POST", HL_INFO, json=body)

    def lt(
        self,
        path: str,
        params: Mapping[str, object],
        headers: Optional[Mapping[str, str]] = None,
    ) -> Any:
        kwargs: dict[str, Any] = {"params": params}
        if headers:
            kwargs["headers"] = dict(headers)
        payload = self._request("GET", f"{LT_BASE}/{path}", **kwargs)
        time.sleep(self.pause_s)
        return payload

    def ar(self, path: str, params: Mapping[str, object]) -> Any:
        payload = self._request("GET", f"{ARCUS_BASE}/{path}", params=params)
        time.sleep(self.pause_s)
        return payload


def lighter_markets(client: Client) -> pd.DataFrame:
    payload = cast(dict[str, Any], client.lt("orderBooks", {}))
    frame = pd.DataFrame(payload["order_books"])
    frame["market_id"] = frame["market_id"].astype(int)
    return frame


def hyperliquid_asset(client: Client, coin: str) -> dict[str, Any]:
    dex = ""
    if ":" in coin:
        dex = coin.split(":", 1)[0]
    payload = cast(dict[str, Any], client.hl({"type": "meta", "dex": dex}))
    universe = cast(list[dict[str, Any]], payload["universe"])
    for asset in universe:
        if asset["name"] == coin:
            return asset
    raise KeyError(f"Hyperliquid coin not found: {coin}")


def fee_quote(
    asset: Mapping[str, Any],
    lighter_row: "pd.Series[Any] | Mapping[str, Any]",
    role: Role,
    staking_discount: float,
) -> FeeQuote:
    scale = asset.get("deployerFeeScale")
    scale_f = None if scale is None else float(scale)
    growth = str(asset.get("growthMode", "")).lower() == "enabled"
    hl_rate = hl_fee_rate(scale_f, growth, role, staking_discount)
    lt_field = "taker_fee" if role == "taker" else "maker_fee"
    lt_rate = float(lighter_row[lt_field])
    return FeeQuote(
        role=role,
        hl_bps_per_fill=hl_rate * 1e4,
        lt_bps_per_fill=lt_rate * 1e4,
        growth_mode=growth,
        deployer_fee_scale=scale_f,
    )


def fetch_hl_candles(client: Client, coin: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    """Most recent minute candles. The API keeps only ~5000 of them."""
    raw = cast(list[dict[str, Any]], client.hl(
        {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": "1m",
                "startTime": start_ms,
                "endTime": end_ms,
            },
        }
            ),
        )
    frame = pd.DataFrame(raw)
    if frame.empty:
        return frame
    for col in ("o", "h", "l", "c", "v"):
        frame[col] = frame[col].astype(float)
    frame["time"] = pd.to_datetime(frame["t"], unit="ms", utc=True)
    frame = frame.rename(columns={"c": "close", "v": "volume"})
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_hl_funding(client: Client, coin: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    """Hourly funding. `fundingRate` is the signed fraction longs pay shorts."""
    rows: list[dict[str, Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        batch = cast(
            list[dict[str, Any]],
            client.hl(
                {
                    "type": "fundingHistory",
                    "coin": coin,
                    "startTime": cursor,
                    "endTime": end_ms,
                }
            ),
        )
        if not batch:
            break
        rows.extend(batch)
        next_cursor = int(batch[-1]["time"]) + 1
        if next_cursor <= cursor or len(batch) < 500:
            break
        cursor = next_cursor
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["funding_rate"] = pd.to_numeric(frame["fundingRate"])
    frame["time"] = pd.to_datetime(frame["time"].astype(np.int64), unit="ms", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]


def fetch_lt_candles(client: Client, market_id: int, start_s: int, end_s: int) -> pd.DataFrame:
    """Walk backward. A call returns at most 500 minute bars, ending at end_timestamp."""
    rows: list[dict[str, Any]] = []
    cursor_end = end_s
    seen: set[int] = set()
    while cursor_end > start_s:
        payload = cast(
            dict[str, Any],
            client.lt(
                "candles",
                {
                    "market_id": market_id,
                    "resolution": "1m",
                    "start_timestamp": max(0, cursor_end - 500 * 60),
                    "end_timestamp": cursor_end,
                    "count_back": 500,
                },
            ),
        )
        candles = cast(list[dict[str, Any]], payload.get("c") or [])
        if not candles:
            break
        fresh = [bar for bar in candles if bar["t"] not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(bar["t"] for bar in fresh)
        earliest = min(bar["t"] for bar in fresh) // 1000
        if earliest <= start_s:
            break
        next_end = earliest - 60
        if next_end >= cursor_end:
            break
        cursor_end = next_end
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["t"], unit="ms", utc=True)
    frame["close"] = frame["c"].astype(float)
    frame["volume"] = frame["v"].astype(float)
    frame = frame[(frame["time"] >= pd.to_datetime(start_s, unit="s", utc=True))]
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_lt_funding(client: Client, market_id: int, start_s: int, end_s: int) -> pd.DataFrame:
    """Hourly funding. `rate` is a positive percent; `direction` says who pays."""
    payload = cast(
        dict[str, Any],
        client.lt(
            "fundings",
            {
                "market_id": market_id,
                "resolution": "1h",
                "start_timestamp": start_s,
                "end_timestamp": end_s,
                "count_back": 0,
            },
        ),
    )
    frame = pd.DataFrame(cast(list[dict[str, Any]], payload.get("fundings") or []))
    if frame.empty:
        return frame
    rate_pct = frame["rate"].astype(float)
    signed_pct = np.where(frame["direction"].eq("long"), rate_pct, -rate_pct)
    # percent -> fraction. 0.0009% per hour == 0.000009.
    frame["funding_rate"] = signed_pct / 100.0
    frame["time"] = pd.to_datetime(frame["timestamp"].astype(np.int64), unit="s", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]


def fetch_arcus_markets(client: Client) -> dict[str, dict[str, Any]]:
    payload = cast(dict[str, Any], client.ar("markets", {}))
    markets = cast(list[dict[str, Any]], payload["markets"])
    return {str(row["marketDisplayName"]): row for row in markets}


def arcus_fee_bps(market: Mapping[str, Any], role: Role) -> float:
    """Tier-0 fee in bps. 225 ppm is 2.25 bps."""
    key = "takerFeePpm" if role == "taker" else "makerFeePpm"
    tiers = cast(list[dict[str, Any]], market.get("feeTiers") or [])
    tier0 = next((tier for tier in tiers if int(tier["level"]) == 0), None)
    if tier0 is not None:
        return float(tier0[key]) / 100.0
    fallback = "baseTakerFeePpm" if role == "taker" else "baseMakerFeePpm"
    return float(market[fallback]) / 100.0


def fetch_arcus_candles(client: Client, market: str, start_us: int, end_us: int) -> pd.DataFrame:
    """Minute oracle candles. `to` is unix microseconds; a page is at most 1500 bars."""
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = end_us
    while cursor > start_us:
        payload = cast(
            dict[str, Any],
            client.ar(
                "candles",
                {"market": market, "timeframe": "1m", "to": cursor, "countback": 1500},
            ),
        )
        candles = cast(list[dict[str, Any]], payload.get("candles") or [])
        fresh = [bar for bar in candles if int(bar["openTime"]) not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(int(bar["openTime"]) for bar in fresh)
        earliest = min(int(bar["openTime"]) for bar in fresh)
        if earliest <= start_us:
            break
        nxt = earliest - 1
        if nxt >= cursor:
            break
        cursor = nxt
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["openTime"].astype("int64"), unit="us", utc=True)
    frame["close"] = frame["close"].astype(float)
    frame["volume"] = frame["volume"].astype(float)
    start = pd.to_datetime(start_us, unit="us", utc=True)
    frame = frame[frame["time"] >= start]
    return frame[["time", "close", "volume"]].drop_duplicates("time").sort_values("time")


def fetch_arcus_funding(client: Client, market: str, start_us: int, end_us: int) -> pd.DataFrame:
    """Hourly funding. A positive rate means longs pay shorts."""
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    cursor = end_us
    while cursor > start_us:
        payload = cast(
            dict[str, Any],
            client.ar(
                "fundingRates",
                {"market": market, "limit": 1000, "from": start_us, "to": cursor},
            ),
        )
        batch = cast(list[dict[str, Any]], payload.get("fundingRates") or [])
        fresh = [row for row in batch if int(row["time"]) not in seen]
        if not fresh:
            break
        rows.extend(fresh)
        seen.update(int(row["time"]) for row in fresh)
        oldest = min(int(row["time"]) for row in fresh)
        if oldest <= start_us or len(batch) < 1000:
            break
        nxt = oldest - 1
        if nxt >= cursor:
            break
        cursor = nxt
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["funding_rate"] = frame["fundingRate"].astype(float)
    frame["time"] = pd.to_datetime(frame["time"].astype("int64"), unit="us", utc=True).dt.floor("h")
    frame = frame.drop_duplicates("time").sort_values("time")
    return frame[["time", "funding_rate"]]


def build_panel(
    hl_candles: pd.DataFrame,
    lt_candles: pd.DataFrame,
    hl_funding: pd.DataFrame,
    lt_funding: pd.DataFrame,
) -> pd.DataFrame:
    hl = hl_candles.rename(columns={"close": "hl_close", "volume": "hl_volume"})
    lt = lt_candles.rename(columns={"close": "lt_close", "volume": "lt_volume"})
    panel = hl.merge(lt, on="time", how="inner")
    if panel.empty:
        return panel
    panel = panel.sort_values("time").reset_index(drop=True)
    mid = (panel["hl_close"] + panel["lt_close"]) / 2.0
    panel["spread_usd"] = panel["hl_close"] - panel["lt_close"]
    panel["spread_bps"] = panel["spread_usd"] / mid * 1e4

    def _hourly_bps(funding: pd.DataFrame, column: str) -> pd.Series[Any]:
        if funding.empty:
            return pd.Series(0.0, index=panel.index)
        hours = funding.copy()
        hours[column] = hours["funding_rate"] * 1e4
        mapped = panel[["time"]].merge(hours[["time", column]], on="time", how="left")
        return mapped[column].fillna(0.0)

    # Non-zero only on the minute the hourly payment hits.
    panel["hl_funding_bps"] = _hourly_bps(hl_funding, "hl_funding_bps").to_numpy()
    panel["lt_funding_bps"] = _hourly_bps(lt_funding, "lt_funding_bps").to_numpy()
    iso = panel["time"].dt.isocalendar()
    panel["iso_year"] = iso.year.astype(int)
    panel["iso_week"] = iso.week.astype(int)
    panel["week"] = panel["iso_year"].astype(str) + "-W" + panel["iso_week"].map(lambda w: f"{w:02d}")
    return panel


def filter_week(panel: pd.DataFrame, week: Optional[str]) -> pd.DataFrame:
    if not week:
        return panel
    label = week.upper().replace(" ", "")
    if "-W" not in label:
        raise ValueError("WEEK must look like '2026-W42'")
    out = panel[panel["week"] == label]
    return out.reset_index(drop=True)


def _quarter(value: float) -> float:
    return round(float(value) * 4.0) / 4.0


def _quantile_grid(values: FloatArray, qs: Iterable[float]) -> list[float]:
    if len(values) == 0:
        return []
    raw = np.quantile(values, list(qs))
    return sorted({_quarter(x) for x in raw})


def _candidate_pairs(spread: FloatArray) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """(entry, exit) pairs. An unreachable entry disables that side."""
    hi_entries = _quantile_grid(spread, (0.8, 0.85, 0.9, 0.94, 0.97, 0.99, 0.995))
    hi_exits = _quantile_grid(spread, (0.2, 0.35, 0.5, 0.6, 0.7, 0.8))
    hi_exits.append(_quarter(float(np.median(spread))))
    hi = [(1e9, 1e9)]
    for entry in hi_entries:
        for exit_ in hi_exits:
            if exit_ < entry:
                hi.append((entry, exit_))
    hi = list(dict.fromkeys(hi))

    lo_entries = _quantile_grid(spread, (0.005, 0.01, 0.03, 0.06, 0.1, 0.15, 0.2))
    lo_exits = _quantile_grid(spread, (0.2, 0.3, 0.4, 0.5, 0.65, 0.8))
    lo_exits.append(_quarter(float(np.median(spread))))
    lo = [(-1e9, -1e9)]
    for entry in lo_entries:
        for exit_ in lo_exits:
            if entry < exit_:
                lo.append((entry, exit_))
    lo = list(dict.fromkeys(lo))
    return hi, lo


def _simulate(
    spread: FloatArray,
    hl_fund: FloatArray,
    lt_fund: FloatArray,
    entry_hi: float,
    exit_hi: float,
    entry_lo: float,
    exit_lo: float,
    fee_bps: float,
) -> list[Trade]:
    """Fade the spread. Signal on this close, fill on the next close.

    Position +1 is short Hyperliquid / long Lighter (spread is rich on Hyperliquid).
    Position -1 is the other way around. Funding is the hourly payment if the
    position was already open at that minute.
    """
    position = 0
    pending = 0  # +1 / -1 enter, 2 exit
    entry_spread = 0.0
    entry_i = 0
    funding = 0.0
    trades: list[Trade] = []
    n = len(spread)
    for i in range(n):
        if position != 0:
            funding += position * (hl_fund[i] - lt_fund[i])
        if pending == 2 and position != 0:
            price_spread = spread[i]
            gross = position * (entry_spread - price_spread)
            trades.append(
                {
                    "side": "short_hl" if position == 1 else "long_hl",
                    "entry_i": entry_i,
                    "exit_i": i,
                    "entry_bps": entry_spread,
                    "exit_bps": price_spread,
                    "gross_bps": gross,
                    "fee_bps": 2.0 * fee_bps,
                    "funding_bps": funding,
                    "net_bps": gross - 2.0 * fee_bps + funding,
                    "hold_min": i - entry_i,
                }
            )
            position = 0
            funding = 0.0
            pending = 0
        elif pending in (1, -1) and position == 0:
            position = pending
            entry_spread = spread[i]
            entry_i = i
            funding = 0.0
            pending = 0
        if i + 1 >= n or pending != 0:
            continue
        price_spread = spread[i]
        if position == 0:
            if price_spread >= entry_hi:
                pending = 1
            elif price_spread <= entry_lo:
                pending = -1
        elif position == 1 and price_spread <= exit_hi:
            pending = 2
        elif position == -1 and price_spread >= exit_lo:
            pending = 2
    return trades


def _summary(trades: list[Trade], minutes: int) -> TradeStats:
    if not trades:
        stats = _empty_trade_stats()
        stats["minutes"] = minutes
        return stats
    net = np.array([t["net_bps"] for t in trades], dtype=float)
    equity = np.cumsum(net)
    peak = np.maximum.accumulate(equity)
    return {
        "trades": int(len(trades)),
        "net_bps": float(net.sum()),
        "gross_bps": float(sum(t["gross_bps"] for t in trades)),
        "fee_bps": float(sum(t["fee_bps"] for t in trades)),
        "funding_bps": float(sum(t["funding_bps"] for t in trades)),
        "avg_bps": float(net.mean()),
        "median_bps": float(np.median(net)),
        "win_rate": float(np.mean(net > 0)),
        "avg_hold_min": float(np.mean([t["hold_min"] for t in trades])),
        "max_drawdown_bps": float(np.max(peak - equity)) if len(equity) else 0.0,
        "minutes": minutes,
    }


def search_bands(
    panel: pd.DataFrame,
    fee_bps: float,
    min_trades: int = 4,
) -> pd.DataFrame:
    spread = panel["spread_bps"].to_numpy(dtype=float)
    hl_fund = panel["hl_funding_bps"].to_numpy(dtype=float)
    lt_fund = panel["lt_funding_bps"].to_numpy(dtype=float)
    hi_pairs, lo_pairs = _candidate_pairs(spread)
    rows: list[dict[str, Any]] = []
    for entry_hi, exit_hi in hi_pairs:
        for entry_lo, exit_lo in lo_pairs:
            if entry_hi > 1e8 and entry_lo < -1e8:
                continue
            # The threshold gap has to clear a round trip before funding.
            hi_edge = 0.0 if entry_hi > 1e8 else entry_hi - exit_hi
            lo_edge = 0.0 if entry_lo < -1e8 else exit_lo - entry_lo
            active_edges = [edge for edge in (hi_edge, lo_edge) if edge > 0]
            if not active_edges or max(active_edges) <= 2.0 * fee_bps:
                continue
            trades = _simulate(
                spread, hl_fund, lt_fund, entry_hi, exit_hi, entry_lo, exit_lo, fee_bps
            )
            stats = _summary(trades, len(spread))
            if stats["trades"] < min_trades:
                continue
            rows.append(
                {
                    "entry_hi": None if entry_hi > 1e8 else entry_hi,
                    "exit_hi": None if entry_hi > 1e8 else exit_hi,
                    "entry_lo": None if entry_lo < -1e8 else entry_lo,
                    "exit_lo": None if entry_lo < -1e8 else exit_lo,
                    **stats,
                }
            )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    return frame.sort_values(
        ["net_bps", "avg_bps", "trades"], ascending=[False, False, False]
    ).reset_index(drop=True)


def hurdle(panel: pd.DataFrame, round_trip_bps: float) -> Hurdle:
    spread = panel["spread_bps"]
    p01 = float(spread.quantile(0.01))
    p99 = float(spread.quantile(0.99))
    return {
        "p01_bps": p01,
        "p50_bps": float(spread.median()),
        "p99_bps": p99,
        "tail_range_bps": p99 - p01,
        "round_trip_bps": round_trip_bps,
        "tail_clears_fee": (p99 - p01) > round_trip_bps,
    }


def recommend(
    panel: pd.DataFrame,
    fee_bps: float,
    min_trades: int = 5,
    train_frac: float = 0.6,
) -> BandRecommendation:
    """Fit bands on the earlier window and check them on the later window."""
    split = int(len(panel) * train_frac)
    can_split = split >= 60 and (len(panel) - split) >= 60
    train = panel.iloc[:split].reset_index(drop=True) if can_split else panel
    test = panel.iloc[split:].reset_index(drop=True) if can_split else panel.iloc[0:0]
    ranked = search_bands(train, fee_bps, min_trades=min_trades)
    robust = ranked[(ranked["avg_bps"] > 0) & (ranked["median_bps"] > 0)] if len(ranked) else ranked
    chosen = None if robust.empty else cast(dict[str, Any], robust.iloc[0].to_dict())
    best_any = None if ranked.empty else cast(dict[str, Any], ranked.iloc[0].to_dict())
    train_stats = _empty_trade_stats()
    test_stats = _empty_trade_stats()
    test_trades: list[Trade] = []
    confirmed = False
    if chosen is not None:
        train_trades = apply_bands(train, chosen, fee_bps)
        train_stats = _summary(train_trades, len(train))
        if can_split:
            test_trades = apply_bands(test, chosen, fee_bps)
            test_stats = _summary(test_trades, len(test))
            confirmed = (
                test_stats["trades"] >= 3
                and test_stats["net_bps"] > 0
                and test_stats["avg_bps"] > 0
                and test_stats["median_bps"] > 0
            )
    return {
        "chosen": chosen,
        "best_any": best_any,
        "confirmed": confirmed,
        "can_split": can_split,
        "split_time": panel["time"].iloc[split] if can_split else None,
        "ranked": ranked,
        "train": train_stats,
        "test": test_stats,
        "test_trades": test_trades,
        "hurdle": hurdle(panel, 2.0 * fee_bps),
    }


def _band(value: Any, disabled: float) -> float:
    if value is None:
        return disabled
    try:
        number = float(value)
    except (TypeError, ValueError):
        return disabled
    if np.isnan(number) or abs(number) > 1e8:
        return disabled
    return number


def apply_bands(panel: pd.DataFrame, bands: Mapping[str, Any], fee_bps: float) -> list[Trade]:
    return _simulate(
        panel["spread_bps"].to_numpy(dtype=float),
        panel["hl_funding_bps"].to_numpy(dtype=float),
        panel["lt_funding_bps"].to_numpy(dtype=float),
        _band(bands.get("entry_hi"), 1e9),
        _band(bands.get("exit_hi"), 0.0),
        _band(bands.get("entry_lo"), -1e9),
        _band(bands.get("exit_lo"), 0.0),
        fee_bps,
    )


def trades_frame(panel: pd.DataFrame, trades: list[Trade]) -> pd.DataFrame:
    if not trades:
        return pd.DataFrame()
    frame = pd.DataFrame(trades)
    times = panel["time"]
    frame["entry_time"] = times.iloc[frame["entry_i"].to_numpy()].to_numpy()
    frame["exit_time"] = times.iloc[frame["exit_i"].to_numpy()].to_numpy()
    return frame


def week_table(panel: pd.DataFrame) -> pd.DataFrame:
    grouped = panel.groupby("week")["spread_bps"]
    out = grouped.agg(
        minutes="size",
        mean_bps="mean",
        std_bps="std",
        p10=lambda s: s.quantile(0.10),
        p50="median",
        p90=lambda s: s.quantile(0.90),
    ).reset_index()
    return out


def funding_carry(panel: pd.DataFrame) -> FundingCarry:
    """Average hourly funding in bps. Positive rate means longs pay shorts."""
    hl = panel.loc[panel["hl_funding_bps"] != 0, "hl_funding_bps"]
    lt = panel.loc[panel["lt_funding_bps"] != 0, "lt_funding_bps"]
    hl_mean = float(hl.mean()) if len(hl) else 0.0
    lt_mean = float(lt.mean()) if len(lt) else 0.0
    return {
        "hl_bps_per_hour": hl_mean,
        "lt_bps_per_hour": lt_mean,
        # Short the first venue / long the second receives the first venue's funding.
        "short_hl_bps_per_day": (hl_mean - lt_mean) * 24.0,
    }


def print_funding_week(name: str, first_venue: str, second_venue: str, panel: pd.DataFrame) -> None:
    """Expected funding over seven days if the lookback's average hourly rate persists."""
    carry = funding_carry(panel)
    first = carry["hl_bps_per_hour"] * 24.0 * 7.0
    second = carry["lt_bps_per_hour"] * 24.0 * 7.0
    short_first = carry["short_hl_bps_per_day"] * 7.0
    print(
        f"# {name} expected funding/week: {first_venue} {first:+.2f} bps, "
        f"{second_venue} {second:+.2f} bps, short {first_venue} {short_first:+.2f} bps"
    )


def bps_to_usd(bps: float, price: float) -> float:
    return float(bps) / 1e4 * float(price)


def level_is_set(value: Any) -> bool:
    return _band(value, 1e9) < 1e8 and _band(value, -1e9) > -1e8


def _ceil_quarter(value: float) -> float:
    return math.ceil(float(value) * 4.0 - 1e-9) / 4.0


def _short_carry_per_hour(panel: pd.DataFrame) -> float:
    """Funding a short-Hyperliquid unit collects per funding hour, in bps.

    Positive means that unit is paid. Prints land on the hour, so the mean of
    the non-zero hours is the hourly carry.
    """
    diff = panel["hl_funding_bps"] - panel["lt_funding_bps"]
    hits = diff[diff != 0]
    if hits.empty:
        return 0.0
    return float(hits.mean())


def _median_revert_minutes(spread: FloatArray, distance: float) -> float:
    """Minutes for the spread to return to its median after leaving it by `distance`."""
    med = float(np.median(spread))
    holds: list[int] = []
    i = 0
    n = len(spread)
    while i < n:
        above = float(spread[i]) >= med + distance
        below = float(spread[i]) <= med - distance
        if not above and not below:
            i += 1
            continue
        j = i + 1
        while j < n and ((above and float(spread[j]) > med) or (below and float(spread[j]) < med)):
            j += 1
        if j < n:
            holds.append(j - i)
        i = j
    if not holds:
        return 60.0
    return float(np.median(holds))


def _scale_ladders(
    spread: FloatArray,
    round_trip_bps: float,
    hyst: Optional[float] = None,
    level_shift: float = 0.0,
) -> list[Ladder]:
    """Ladders that add one unit at a time and take it off one unit at a time.

    A short-Hyperliquid unit is added when the spread is rich, and removed when
    it falls by at least a round trip. The long-Hyperliquid side is the mirror.
    `hyst` overrides that distance when the spread is too tight for a round trip.
    `level_shift` moves every rung. A negative shift makes the short side easier
    to enter, which is what a positive short-Hyperliquid funding carry calls for.
    """
    med = float(np.median(spread))
    required = max(_ceil_quarter(round_trip_bps + 0.25), 0.25)
    hyst = required if hyst is None else max(_ceil_quarter(hyst), 0.25)
    rich = spread[spread > med] - med
    cheap = med - spread[spread < med]
    if len(rich) < 20 or len(cheap) < 20:
        return []
    cap_rich = float(np.quantile(rich, 0.995))
    cap_cheap = float(np.quantile(cheap, 0.995))
    gaps_rich = sorted({_ceil_quarter(x) for x in np.quantile(rich, (0.5, 0.7, 0.85, 0.95)) if x >= hyst})
    gaps_cheap = sorted({_ceil_quarter(x) for x in np.quantile(cheap, (0.5, 0.7, 0.85, 0.95)) if x >= hyst})
    steps = [0.5, 1.0, 1.5, 2.0]
    ladders: list[Ladder] = []
    seen: set[tuple[object, ...]] = set()
    for period in (30, 60):
        for gap_r in gaps_rich:
            for gap_c in gaps_cheap:
                for step_r in steps:
                    for step_c in steps:
                        short_add, short_cut = _side_levels(
                            med, 1.0, gap_r, step_r, hyst, cap_rich, level_shift, required
                        )
                        long_add, long_cut = _side_levels(
                            med, -1.0, gap_c, step_c, hyst, cap_cheap, level_shift, required
                        )
                        if not short_add and not long_add:
                            continue
                        # Flat zone: the first short cut stays above the first long cut.
                        if short_cut and long_cut and short_cut[0] <= long_cut[0]:
                            continue
                        key = (period, tuple(short_add), tuple(short_cut), tuple(long_add), tuple(long_cut))
                        if key in seen:
                            continue
                        seen.add(key)
                        ladders.append(
                            {
                                "period_min": period,
                                "hysteresis_bps": hyst,
                                "short_add": short_add,
                                "short_cut": short_cut,
                                "long_add": long_add,
                                "long_cut": long_cut,
                            }
                        )
    return ladders


def _side_levels(
    median: float,
    sign: float,
    gap: float,
    step: float,
    hyst: float,
    cap: float,
    shift: float = 0.0,
    min_abs: float = 0.0,
) -> tuple[list[float], list[float]]:
    adds = []
    cuts = []
    for k in range(3):
        dist = gap + k * step
        if dist > cap:
            break
        # The funding shift stays in basis points. Snapping it to a quarter-point
        # would erase a hold of about an hour.
        level = _quarter(median + sign * dist) + shift
        if abs(level) < min_abs:
            continue
        adds.append(level)
        cuts.append(_quarter(median + sign * (dist - hyst)) + shift)
    if sign > 0:
        ordered = all(
            adds[i] > cuts[i] and (i == 0 or (adds[i] > adds[i - 1] and cuts[i] > cuts[i - 1]))
            for i in range(len(adds))
        )
    else:
        ordered = all(
            adds[i] < cuts[i] and (i == 0 or (adds[i] < adds[i - 1] and cuts[i] < cuts[i - 1]))
            for i in range(len(adds))
        )
    if not ordered:
        return [], []
    return adds, cuts


def _round_trip(fee_bps: float) -> float:
    return 2.0 * float(fee_bps)


def _covers_fee(side: int, entry: float, price: float, fee_bps: float) -> bool:
    return side * (entry - price) >= _round_trip(fee_bps)


def _scale_step(position: int, spread: float, ladder: Ladder, fee_bps: float) -> int:
    """+1 adds a short-Hyperliquid unit. -1 adds a long-Hyperliquid unit."""
    short_add = ladder["short_add"]
    short_cut = ladder["short_cut"]
    long_add = ladder["long_add"]
    long_cut = ladder["long_cut"]
    round_trip = _round_trip(fee_bps)
    if position > 0 and spread <= short_cut[position - 1]:
        return -1
    if position < 0 and spread >= long_cut[-position - 1]:
        return 1
    if (
        position >= 0
        and position < len(short_add)
        and spread >= short_add[position]
        and spread >= round_trip
    ):
        return 1
    if (
        position <= 0
        and -position < len(long_add)
        and spread <= long_add[-position]
        and spread <= -round_trip
    ):
        return -1
    return 0


def _new_lot(side: int, spread: float, opened_i: int, level: float) -> Lot:
    return {
        "side": side,
        "entry_bps": spread,
        "entry_i": opened_i,
        "level_bps": level,
        "funding_bps": 0.0,
    }


def _as_ladder(ladder: Mapping[str, Any]) -> Ladder:
    def floats(key: str) -> list[float]:
        return [float(value) for value in cast(Iterable[Any], ladder[key])]

    return {
        "period_min": int(ladder["period_min"]),
        "hysteresis_bps": float(ladder.get("hysteresis_bps", 0.0)),
        "short_add": floats("short_add"),
        "short_cut": floats("short_cut"),
        "long_add": floats("long_add"),
        "long_cut": floats("long_cut"),
    }


def scale_simulate(
    panel: pd.DataFrame,
    ladder: Mapping[str, Any],
    fee_bps: float,
    track_equity: bool = True,
) -> ScaleResult:
    """Scale one unit every `period_min` minutes. Funding accrues on open units."""
    spread = panel["spread_bps"].to_numpy(dtype=float)
    hl_fund = panel["hl_funding_bps"].to_numpy(dtype=float)
    lt_fund = panel["lt_funding_bps"].to_numpy(dtype=float)
    ladder = _as_ladder(ladder)
    period = ladder["period_min"]
    n = len(spread)
    position = 0
    pending = 0
    lots: list[Lot] = []
    closed: list[ClosedLot] = []
    equity = np.zeros(n) if track_equity else np.zeros(0)
    position_path = np.zeros(n) if track_equity else np.zeros(0)
    realized = 0.0

    def close_lot(price: float, index: int) -> None:
        nonlocal realized, position
        lot = lots.pop()  # last unit added is the one taken off
        net = lot["side"] * (lot["entry_bps"] - price) + lot["funding_bps"] - 2.0 * fee_bps
        realized += net
        closed.append(
            {
                "side": lot["side"],
                "entry_bps": lot["entry_bps"],
                "entry_i": lot["entry_i"],
                "level_bps": lot["level_bps"],
                "funding_bps": lot["funding_bps"],
                "exit_bps": price,
                "exit_i": index,
                "net_bps": net,
            }
        )
        position -= lot["side"]

    def mark(price: float, charge_close: bool) -> float:
        total = realized
        for lot in lots:
            total += lot["side"] * (lot["entry_bps"] - price) + lot["funding_bps"] - fee_bps
            if charge_close:
                total -= fee_bps
        return total

    for i, price in enumerate(spread):
        if lots:
            carry = hl_fund[i] - lt_fund[i]
            if carry:
                for lot in lots:
                    lot["funding_bps"] += lot["side"] * carry
        if pending > 0 and position < 0:
            lot = lots[-1]
            if _covers_fee(lot["side"], lot["entry_bps"], price, fee_bps):
                close_lot(price, i)
        elif pending < 0 and position > 0:
            lot = lots[-1]
            if _covers_fee(lot["side"], lot["entry_bps"], price, fee_bps):
                close_lot(price, i)
        elif pending > 0 and abs(price) >= _round_trip(fee_bps):
            lots.append(_new_lot(1, price, i, ladder["short_add"][position]))
            position += 1
        elif pending < 0 and abs(price) >= _round_trip(fee_bps):
            lots.append(_new_lot(-1, price, i, ladder["long_add"][-position]))
            position -= 1
        pending = 0
        if track_equity:
            equity[i] = mark(price, charge_close=False)
            position_path[i] = position
        if i + 1 < n and i % period == 0:
            pending = _scale_step(position, price, ladder, fee_bps)
    close_cost = fee_bps * abs(position)
    open_mark = mark(float(spread[-1]), charge_close=True) if len(spread) else 0.0
    closed_net = float(sum(lot["net_bps"] for lot in closed))
    return {
        "closed": closed,
        "equity": equity,
        "position_path": position_path,
        "position_end": position,
        "closed_net_bps": closed_net,
        "open_mark_bps": float(open_mark - closed_net),
        "net_bps": float(open_mark),
        "close_cost_bps": float(close_cost),
        "funding_bps": float(sum(lot["funding_bps"] for lot in closed) + sum(lot["funding_bps"] for lot in lots)),
        "closes": len(closed),
    }


def _scale_stats(result: ScaleResult) -> ScaleStats:
    closed = result["closed"]
    nets = np.array([lot["net_bps"] for lot in closed], dtype=float) if closed else np.array([])
    equity = result["equity"]
    peak = np.maximum.accumulate(equity) if len(equity) else np.array([0.0])
    return {
        "closes": int(result["closes"]),
        "net_bps": float(result["net_bps"]),
        "closed_net_bps": float(result["closed_net_bps"]),
        "funding_bps": float(result["funding_bps"]),
        "avg_bps": float(nets.mean()) if len(nets) else 0.0,
        "median_bps": float(np.median(nets)) if len(nets) else 0.0,
        "win_rate": float(np.mean(nets > 0)) if len(nets) else 0.0,
        "max_drawdown_bps": float(np.max(peak - equity)) if len(equity) else 0.0,
        "end_units": int(result["position_end"]),
    }


def search_scale(
    panel: pd.DataFrame,
    fee_bps: float,
    min_closes: int = 4,
    hyst: Optional[float] = None,
    level_shift: float = 0.0,
    rank_funding: bool = False,
) -> pd.DataFrame:
    spread = panel["spread_bps"].to_numpy(dtype=float)
    rows: list[dict[str, Any]] = []
    for ladder in _scale_ladders(spread, 2.0 * fee_bps, hyst=hyst, level_shift=level_shift):
        result = scale_simulate(panel, ladder, fee_bps, track_equity=False)
        stats = _scale_stats(result)
        if stats["closes"] < min_closes:
            continue
        rows.append({**ladder, **stats})
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    if rank_funding:
        # Closed result already adds funding payments and subtracts fees.
        # The funding column breaks a tie toward the schedule that was paid more.
        keys = ["closed_net_bps", "funding_bps", "median_bps", "closes"]
    else:
        keys = ["net_bps", "median_bps", "closes"]
    return frame.sort_values(keys, ascending=[False] * len(keys)).reset_index(drop=True)


def level_pnl(closed: list[ClosedLot]) -> pd.DataFrame:
    if not closed:
        return pd.DataFrame(columns=["side", "level_bps", "closes", "net_bps", "funding_bps", "avg_bps"])
    frame = pd.DataFrame(closed)
    frame["side"] = np.where(frame["side"] > 0, "short_hl", "long_hl")
    grouped = frame.groupby(["side", "level_bps"], as_index=False).agg(
        closes=("net_bps", "size"),
        net_bps=("net_bps", "sum"),
        funding_bps=("funding_bps", "sum"),
        avg_bps=("net_bps", "mean"),
    )
    return grouped.sort_values("net_bps", ascending=False).reset_index(drop=True)


def recommend_scale(
    panel: pd.DataFrame,
    fee_bps: float,
    min_closes: int = 4,
    train_frac: float = 0.6,
    use_funding: bool = False,
) -> ScaleRecommendation:
    """Fit the scale ladder on the earlier window and check it on the later one.

    With `use_funding`, every rung is moved by the funding a short-Hyperliquid
    unit collects over a typical hold, and the fit window is ranked on the
    closed result (spread move plus funding payments minus fees).
    """
    split = int(len(panel) * train_frac)
    can_split = split >= 60 and (len(panel) - split) >= 60
    train = panel.iloc[:split].reset_index(drop=True) if can_split else panel
    test = panel.iloc[split:].reset_index(drop=True) if can_split else panel.iloc[0:0]
    carry = 0.0
    hold_hours = 0.0
    shift = 0.0
    if use_funding and len(train):
        carry = _short_carry_per_hour(train)
        hold_minutes = _median_revert_minutes(
            train["spread_bps"].to_numpy(dtype=float),
            max(2.0 * fee_bps, 0.25),
        )
        hold_hours = hold_minutes / 60.0
        # A paid short (positive carry) lowers every rung, so that side is entered sooner.
        shift = -(carry * hold_hours)
    ranked = search_scale(
        train,
        fee_bps,
        min_closes=min_closes,
        level_shift=shift,
        rank_funding=use_funding,
    )
    robust = ranked[(ranked["avg_bps"] > 0) & (ranked["median_bps"] > 0)] if len(ranked) else ranked
    chosen = None if robust.empty else cast(dict[str, Any], robust.iloc[0].to_dict())
    best_any = None if ranked.empty else cast(dict[str, Any], ranked.iloc[0].to_dict())
    # A tight spread never clears a round trip, so the fee-sized ladder is empty.
    # Still score the best smaller ladder, with the real fee, so the later window
    # has a pnl-by-level table.
    level_ladder = chosen
    if level_ladder is None:
        wide = search_scale(
            train,
            fee_bps,
            min_closes=min_closes,
            hyst=0.25,
            level_shift=shift,
            rank_funding=use_funding,
        )
        if len(wide):
            level_ladder = cast(dict[str, Any], wide.iloc[0].to_dict())
            if best_any is None:
                best_any = level_ladder
    train_stats = _empty_scale_stats()
    test_stats = _empty_scale_stats()
    train_levels = pd.DataFrame()
    test_levels = pd.DataFrame()
    test_result = None
    confirmed = False
    if level_ladder is not None:
        train_result = scale_simulate(train, level_ladder, fee_bps)
        train_stats = _scale_stats(train_result)
        train_levels = level_pnl(train_result["closed"])
        if can_split:
            test_result = scale_simulate(test, level_ladder, fee_bps)
            test_stats = _scale_stats(test_result)
            test_levels = level_pnl(test_result["closed"])
            if chosen is not None:
                confirmed = (
                    test_stats["closes"] >= 3
                    and test_stats["closed_net_bps"] > 2.0 * fee_bps
                    and test_stats["median_bps"] > 0
                    and test_stats["avg_bps"] > 0
                )
    return {
        "chosen": chosen,
        "best_any": best_any,
        "confirmed": confirmed,
        "can_split": can_split,
        "split_time": panel["time"].iloc[split] if can_split else None,
        "ranked": ranked,
        "train": train_stats,
        "test": test_stats,
        "train_levels": train_levels,
        "test_levels": test_levels,
        "test_result": test_result,
        "hurdle": hurdle(panel, 2.0 * fee_bps),
        "funding_carry_per_hour": carry,
        "funding_hold_hours": hold_hours,
        "funding_shift_bps": shift,
    }


def describe_spread(panel: pd.DataFrame) -> SpreadDescription:
    spread = panel["spread_bps"]
    return {
        "start": panel["time"].iloc[0],
        "end": panel["time"].iloc[-1],
        "minutes": int(len(panel)),
        "hours": float(len(panel) / 60.0),
        "mean_bps": float(spread.mean()),
        "std_bps": float(spread.std()),
        "last_bps": float(spread.iloc[-1]),
        "last_usd": float(panel["spread_usd"].iloc[-1]),
        "last_hl": float(panel["hl_close"].iloc[-1]),
        "last_lt": float(panel["lt_close"].iloc[-1]),
        "weeks": sorted(str(week) for week in panel["week"].unique()),
    }


def lesenka(var_name: str, levels_bps: Iterable[float]) -> None:
    """Percent spreads (3 bps -> 0.03) and a size fraction from 0 to 1.

    Rungs are printed tight to wide so they line up with `distribution`.
    """
    spreads = sorted(abs(float(level)) / 100.0 for level in levels_bps)
    count = len(spreads)
    if count <= 1:
        distribution = [1.0] if count == 1 else []
    else:
        distribution = [round(index / (count - 1), 4) for index in range(count)]

    def num(value: float) -> str:
        text = f"{float(value):.6f}".rstrip("0").rstrip(".")
        if "." not in text:
            text += ".0"
        return text

    def fmt(values: Iterable[float]) -> str:
        return "[" + ", ".join(num(value) for value in values) + "]"

    print(
        f"{var_name}=LesenkaConfig_(\n"
        f"                spreads={fmt(spreads)},\n"
        f"                distribution={fmt(distribution)},\n"
        f"            ),"
    )


def print_ladder(market_id: int, ladder: Mapping[str, Any]) -> None:
    def levels(key: str) -> list[float]:
        return [float(level) for level in cast(Iterable[Any], ladder[key])]

    lesenka(f"m{market_id}buy", levels("long_add"))
    lesenka(f"m{market_id}sell", levels("short_add"))


def best_scale_ladder(panel: pd.DataFrame, fee_for_role: Mapping[Role, float]) -> Optional[dict[str, Any]]:
    """Confirmed ladder with the higher later-window closed pnl. Buy is long the first venue."""
    confirmed: list[dict[str, Any]] = []
    for role in ("taker", "maker"):
        rec = recommend_scale(panel, fee_for_role[role])
        if rec["confirmed"] and rec["chosen"] is not None:
            confirmed.append(cast(dict[str, Any], rec))
    if not confirmed:
        return None
    best = max(confirmed, key=lambda item: float(cast(dict[str, float], item["test"])["closed_net_bps"]))
    return cast(dict[str, Any], best["chosen"])


def restrict_week(panel: pd.DataFrame, week: Optional[str]) -> pd.DataFrame:
    if not week:
        return panel
    available = sorted(str(label) for label in panel["week"].unique())
    out = filter_week(panel, week)
    if out.empty:
        raise ValueError(f"{week} is outside the download. Available: {', '.join(available)}")
    return out
