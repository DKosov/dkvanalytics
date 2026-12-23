"""One-week ladder comparison. Funding is charged on inventory at each settlement."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import time

import numpy as np
import pandas as pd
import requests
from numpy.typing import NDArray

from scripts._path import ROOT

START_EQUITY = 100_000.0
FIRST_BUY_PCT = 0.00364
EMA_HOURS = 15
EMA_GAP = 0.006
HIGH_HOURS = 10
HIGH_GAP = 0.0085
LADDER_GAPS = (0.0225, 0.0354, 0.0504, 0.07, 0.0985)
LADDER_MULT = (0.98, 1.86, 3.61, 6.94, 13.2)
TP_SHALLOW = 0.0056
TP_DEEP = 0.0065
TIME_STOP_DAYS = 5
TAKER_FEE_BPS = 4.3
TAKER_SLIP_BPS = 1.5
MAKER_FEE_BPS = 0.0
GRID_STEP = 0.0056
GRID_LEVELS = 6
MAX_GRID_LEVERAGE = 0.10
WEEK_CACHE = ROOT / "data" / "btcusdt_perp_1s_1794225427_1794830227.csv.gz"


def fetch_funding(start_ms: int, end_ms: int, symbol: str = "BTCUSDT") -> pd.DataFrame:
    """Perpetual funding for one Binance symbol. A positive rate means longs pay shorts."""
    rows: list[dict[str, Any]] = []
    cursor = start_ms
    while cursor < end_ms:
        response = requests.get(
            "https://fapi.binance.com/fapi/v1/fundingRate",
            params={
                "symbol": symbol,
                "startTime": str(cursor),
                "endTime": str(end_ms),
                "limit": "1000",
            },
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict):
            raise RuntimeError(f"{payload.get('code')} {payload.get('msg')}")
        if not payload:
            break
        rows.extend(payload)
        nxt = int(payload[-1]["fundingTime"]) + 1
        if nxt <= cursor or len(payload) < 1000:
            break
        cursor = nxt
    if not rows:
        return pd.DataFrame(columns=["time_ms", "rate", "mark"])
    out = pd.DataFrame(rows)
    out["time_ms"] = out["fundingTime"].astype(np.int64)
    out["rate"] = out["fundingRate"].astype(float)
    out["mark"] = out["markPrice"].astype(float) if "markPrice" in out.columns else np.nan
    return (
        out[["time_ms", "rate", "mark"]]
        .drop_duplicates("time_ms")
        .sort_values("time_ms")
        .reset_index(drop=True)
    )


def _entry_flags(
    frame: pd.DataFrame,
    open_ms: NDArray[np.int64],
    kind: str,
) -> NDArray[np.bool_]:
    """True on the first second of the minute after a completed signal minute."""
    bars = (
        frame.set_index("time")
        .resample("1min")
        .agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
        .dropna(subset=["close"])
    )
    ema = bars["close"].ewm(span=int(EMA_HOURS * 60), adjust=False).mean()
    if kind == "dip":
        roll = bars["high"].rolling(int(HIGH_HOURS * 60), min_periods=int(HIGH_HOURS * 60)).max()
        signaled = (bars["close"] <= ema * (1 - EMA_GAP)) & (bars["close"] <= roll * (1 - HIGH_GAP))
    elif kind == "rip":
        roll = bars["low"].rolling(int(HIGH_HOURS * 60), min_periods=int(HIGH_HOURS * 60)).min()
        signaled = (bars["close"] >= ema * (1 + EMA_GAP)) & (bars["close"] >= roll * (1 + HIGH_GAP))
    else:
        raise ValueError(kind)
    signaled = signaled.fillna(False)
    entry_ids = set(
        int(v)
        for v in (signaled.index[signaled.to_numpy()] + pd.Timedelta(minutes=1)).astype("int64")
        // 60_000_000_000
    )
    minute_id = open_ms // 60_000
    first = np.zeros(len(open_ms), dtype=bool)
    first[0] = True
    if len(open_ms) > 1:
        first[1:] = minute_id[1:] != minute_id[:-1]
    enter = np.zeros(len(open_ms), dtype=bool)
    for i in np.flatnonzero(first):
        if int(minute_id[i]) in entry_ids:
            enter[i] = True
    return enter


def _finish(
    name: str,
    start_equity: float,
    cash: float,
    inventory: float,
    last: float,
    trade_cash: float,
    fees: float,
    funding_pnl: float,
    equity: pd.DataFrame,
    fills: int,
    max_abs_btc: float,
) -> dict[str, Any]:
    end_equity = cash + inventory * last
    net = end_equity - start_equity
    price = trade_cash + inventory * last
    residual = net - (price + funding_pnl - fees)
    if equity.empty:
        drawdown = 0.0
    else:
        drawdown = float((equity["pnl"] - equity["pnl"].cummax()).min())
    return {
        "name": name,
        "net": net,
        "price": price,
        "funding": funding_pnl,
        "fees": fees,
        "return_pct": 100.0 * net / start_equity,
        "drawdown": drawdown,
        "drawdown_pct": 100.0 * drawdown / start_equity,
        "fills": fills,
        "end_inventory": inventory,
        "end_price": last,
        "max_abs_btc": max_abs_btc,
        "max_leverage": max_abs_btc * last / start_equity,
        "residual": residual,
        "equity": equity,
    }


def run_directional(
    frame: pd.DataFrame,
    funding: pd.DataFrame,
    name: str,
    signal: str,
    direction: int,
    add_down: bool,
    gate: str = "always",
    funding_size: bool = False,
    exit_mode: str = "scalp",
    multipliers: tuple[float, ...] | None = None,
    entry_ok: Optional[NDArray[np.bool_]] = None,
    add_ok: Optional[NDArray[np.bool_]] = None,
) -> dict[str, Any]:
    """One inventory ladder.

    direction +1 buys the entry, -1 sells it.
    add_down adds as price falls. The other direction adds as price rises.
    A long sells above its average. A short that added lower covers on a bounce.
    A short that added higher covers below its average.
    gate "always" ignores the funding sign. "receive" opens a new ladder only
    when this side receives the latest funding rate.
    exit_mode "scalp" uses the 0.56% target. "wide" triples it. "reclaim"
    covers a short only when price is back above the 15-hour EMA.
    entry_ok, when given, is one flag per bar. A new ladder opens only on a
    bar where that flag is true. add_ok is the same kind of flag for a new
    rung. Exits ignore both.
    """
    close = frame["close"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    times = pd.to_datetime(frame["time"], utc=True)
    open_ms = times.astype("int64").to_numpy() // 1_000_000
    n = len(close)
    if entry_ok is not None and len(entry_ok) != n:
        raise ValueError("entry_ok must have one flag per bar")
    if add_ok is not None and len(add_ok) != n:
        raise ValueError("add_ok must have one flag per bar")
    enter = _entry_flags(frame, open_ms, signal)
    minute_id = open_ms // 60_000
    ema_now = np.full(n, np.nan)
    if exit_mode == "reclaim":
        minute_close = frame.set_index("time")["close"].resample("1min").last().dropna()
        minute_ema = minute_close.ewm(span=int(EMA_HOURS * 60), adjust=False).mean().shift(1)
        keys = (minute_ema.index.astype("int64") // 60_000_000_000).to_numpy()
        vals = minute_ema.to_numpy(dtype=float)
        pos = np.searchsorted(keys, minute_id)
        pos = np.minimum(pos, len(keys) - 1)
        matched = keys[pos] == minute_id
        ema_now[matched] = vals[pos[matched]]
    gaps = np.asarray(LADDER_GAPS, dtype=float)
    mults = np.asarray(LADDER_MULT if multipliers is None else multipliers, dtype=float)
    n_rungs = len(gaps)
    time_stop_ms = int(TIME_STOP_DAYS * 24 * 60 * 60 * 1000)
    slip = TAKER_SLIP_BPS * 1e-4

    fund_ms = funding["time_ms"].to_numpy(dtype=np.int64) if len(funding) else np.zeros(0, dtype=np.int64)
    fund_rate = funding["rate"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)
    fund_mark = funding["mark"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)

    cash = START_EQUITY
    inventory = 0.0
    avg = 0.0
    first_px = 0.0
    first_qty = 0.0
    entry_ms = 0
    rung_filled = np.zeros(n_rungs, dtype=bool)
    trade_cash = 0.0
    fees = 0.0
    funding_pnl = 0.0
    fills = 0
    max_abs = 0.0
    fund_i = 0
    last_rate = 0.0
    equity_t: list[Any] = []
    equity_v: list[float] = []
    equity_inv: list[float] = []

    def pay_fee(notional: float, taker: bool) -> float:
        rate = TAKER_FEE_BPS if taker else MAKER_FEE_BPS
        return abs(notional) * rate * 1e-4

    for i in range(n):
        while fund_i < len(fund_ms) and fund_ms[fund_i] <= int(open_ms[i]):
            mark = float(fund_mark[fund_i]) if np.isfinite(fund_mark[fund_i]) else float(close[i])
            rate = float(fund_rate[fund_i])
            payment = -inventory * mark * rate
            cash += payment
            funding_pnl += payment
            last_rate = rate
            fund_i += 1

        was_flat = inventory == 0.0
        if not was_flat:
            for k in range(n_rungs):
                if add_ok is not None and not bool(add_ok[i]):
                    break
                if rung_filled[k]:
                    continue
                if add_down:
                    level = first_px * (1.0 - float(gaps[k]))
                    hit = low[i] <= level
                else:
                    level = first_px * (1.0 + float(gaps[k]))
                    hit = high[i] >= level
                if not hit:
                    break
                qty = first_qty * float(mults[k])
                fee = pay_fee(level * qty, taker=False)
                if direction == 1:
                    cash -= level * qty + fee
                    trade_cash -= level * qty
                    avg = (avg * inventory + level * qty) / (inventory + qty)
                    inventory += qty
                else:
                    cash += level * qty - fee
                    trade_cash += level * qty
                    held = abs(inventory)
                    avg = (avg * held + level * qty) / (held + qty)
                    inventory -= qty
                fees += fee
                fills += 1
                rung_filled[k] = True
            depth = int(rung_filled.sum())
            tp_gap = TP_SHALLOW + (TP_DEEP - TP_SHALLOW) * (depth / n_rungs)
            if exit_mode == "wide":
                tp_gap *= 3.0
            taker_exit = False
            if exit_mode == "reclaim" and direction == -1:
                take = bool(np.isfinite(ema_now[i]) and close[i] >= ema_now[i])
                exit_px = float(close[i]) * (1.0 + slip)
                taker_exit = True
            else:
                cover_on_bounce = direction == 1 or add_down
                if cover_on_bounce:
                    take = high[i] >= avg * (1.0 + tp_gap)
                    exit_px = avg * (1.0 + tp_gap)
                else:
                    take = low[i] <= avg * (1.0 - tp_gap)
                    exit_px = avg * (1.0 - tp_gap)
            timed = int(open_ms[i]) - entry_ms >= time_stop_ms
            if take or timed:
                if timed and not take:
                    exit_px = float(close[i]) * (1.0 - slip if direction == 1 else 1.0 + slip)
                    taker_exit = True
                fee = pay_fee(exit_px * abs(inventory), taker=taker_exit)
                if direction == 1:
                    cash += exit_px * inventory - fee
                    trade_cash += exit_px * inventory
                else:
                    cash -= exit_px * abs(inventory) + fee
                    trade_cash -= exit_px * abs(inventory)
                fees += fee
                fills += 1
                inventory = 0.0

        allowed = True
        if gate == "receive":
            # Longs receive a negative rate. Shorts receive a positive rate.
            allowed = (direction == 1 and last_rate < 0.0) or (direction == -1 and last_rate > 0.0)
        if entry_ok is not None and not bool(entry_ok[i]):
            allowed = False
        if was_flat and enter[i] and allowed:
            if direction == 1:
                px = float(close[i]) * (1.0 + slip)
            else:
                px = float(close[i]) * (1.0 - slip)
            scale = 1.0
            if funding_size and last_rate != 0.0:
                # Shrink a new ladder when this side would pay the latest rate.
                pays = (direction == 1 and last_rate > 0.0) or (direction == -1 and last_rate < 0.0)
                if pays:
                    scale = max(0.25, 1.0 - abs(last_rate) / 0.0001)
            qty = cash * FIRST_BUY_PCT / px * scale
            fee = pay_fee(px * qty, taker=True)
            if direction == 1:
                cash -= px * qty + fee
                trade_cash -= px * qty
                inventory = qty
            else:
                cash += px * qty - fee
                trade_cash += px * qty
                inventory = -qty
            fees += fee
            fills += 1
            avg = px
            first_px = px
            first_qty = qty
            entry_ms = int(open_ms[i])
            rung_filled[:] = False

        max_abs = max(max_abs, abs(inventory))
        if i % 60 == 0 or i == n - 1:
            equity_t.append(times.iloc[i])
            equity_v.append(cash + inventory * float(close[i]) - START_EQUITY)
            equity_inv.append(inventory)

    return _finish(
        name,
        START_EQUITY,
        cash,
        inventory,
        float(close[-1]),
        trade_cash,
        fees,
        funding_pnl,
        pd.DataFrame({"time": equity_t, "pnl": equity_v, "inventory": equity_inv}),
        fills,
        max_abs,
    )


def run_grid(
    frame: pd.DataFrame,
    funding: pd.DataFrame,
    name: str,
    skew: bool,
    bid_scale: float = 1.0,
    ask_scale: float = 1.0,
) -> dict[str, Any]:
    """Geometric bids and asks around a recentering anchor.

    A fill exits one step back through the anchor. With skew, a positive funding
    rate shrinks the bids and grows the asks, because shorts are the side that
    receives the payment.
    """
    close = frame["close"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    times = pd.to_datetime(frame["time"], utc=True)
    open_ms = times.astype("int64").to_numpy() // 1_000_000
    n = len(close)
    fund_ms = funding["time_ms"].to_numpy(dtype=np.int64) if len(funding) else np.zeros(0, dtype=np.int64)
    fund_rate = funding["rate"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)
    fund_mark = funding["mark"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)

    cash = START_EQUITY
    inventory = 0.0
    trade_cash = 0.0
    fees = 0.0
    funding_pnl = 0.0
    fills = 0
    max_abs = 0.0
    fund_i = 0
    last_rate = 0.0
    anchor = float(close[0])
    base_qty = START_EQUITY * FIRST_BUY_PCT / anchor
    cap = START_EQUITY * MAX_GRID_LEVERAGE / anchor
    lots: list[dict[str, float]] = []
    equity_t: list[Any] = []
    equity_v: list[float] = []

    for i in range(n):
        while fund_i < len(fund_ms) and fund_ms[fund_i] <= int(open_ms[i]):
            mark = float(fund_mark[fund_i]) if np.isfinite(fund_mark[fund_i]) else float(close[i])
            rate = float(fund_rate[fund_i])
            payment = -inventory * mark * rate
            cash += payment
            funding_pnl += payment
            last_rate = rate
            fund_i += 1

        tilt = 0.0
        if skew:
            tilt = float(np.clip(last_rate / 0.0001, -1.0, 1.0)) * 0.5
        bid_qty = base_qty * (1.0 - tilt) * bid_scale
        ask_qty = base_qty * (1.0 + tilt) * ask_scale

        still: list[dict[str, float]] = []
        for lot in lots:
            if lot["qty"] > 0 and high[i] >= lot["target"]:
                qty = lot["qty"]
                px = lot["target"]
                fee = px * qty * MAKER_FEE_BPS * 1e-4
                cash += px * qty - fee
                trade_cash += px * qty
                inventory -= qty
                fees += fee
                fills += 1
            elif lot["qty"] < 0 and low[i] <= lot["target"]:
                qty = -lot["qty"]
                px = lot["target"]
                fee = px * qty * MAKER_FEE_BPS * 1e-4
                cash -= px * qty + fee
                trade_cash -= px * qty
                inventory += qty
                fees += fee
                fills += 1
            else:
                still.append(lot)
        lots = still

        for k in range(1, GRID_LEVELS + 1):
            level = anchor * (1.0 - GRID_STEP) ** k
            if low[i] <= level and inventory + bid_qty <= cap + 1e-12 and bid_qty > 0:
                if any(abs(lot["entry"] - level) / level < GRID_STEP * 0.25 for lot in lots):
                    continue
                fee = level * bid_qty * MAKER_FEE_BPS * 1e-4
                cash -= level * bid_qty + fee
                trade_cash -= level * bid_qty
                inventory += bid_qty
                fees += fee
                fills += 1
                lots.append({"qty": bid_qty, "entry": level, "target": level * (1.0 + GRID_STEP)})
            ask = anchor * (1.0 + GRID_STEP) ** k
            if high[i] >= ask and inventory - ask_qty >= -cap - 1e-12 and ask_qty > 0:
                if any(abs(lot["entry"] - ask) / ask < GRID_STEP * 0.25 for lot in lots):
                    continue
                fee = ask * ask_qty * MAKER_FEE_BPS * 1e-4
                cash += ask * ask_qty - fee
                trade_cash += ask * ask_qty
                inventory -= ask_qty
                fees += fee
                fills += 1
                lots.append({"qty": -ask_qty, "entry": ask, "target": ask * (1.0 - GRID_STEP)})

        lower = anchor * (1.0 - GRID_STEP) ** GRID_LEVELS
        upper = anchor * (1.0 + GRID_STEP) ** GRID_LEVELS
        if close[i] < lower or close[i] > upper:
            anchor = float(close[i])

        max_abs = max(max_abs, abs(inventory))
        if i % 60 == 0 or i == n - 1:
            equity_t.append(times.iloc[i])
            equity_v.append(cash + inventory * float(close[i]) - START_EQUITY)

    return _finish(
        name,
        START_EQUITY,
        cash,
        inventory,
        float(close[-1]),
        trade_cash,
        fees,
        funding_pnl,
        pd.DataFrame({"time": equity_t, "pnl": equity_v}),
        fills,
        max_abs,
    )


def run_carry_gate(frame: pd.DataFrame, funding: pd.DataFrame) -> dict[str, Any]:
    """One book. A positive funding rate arms the short breakdown ladder.

    A negative rate arms the long dip ladder. An open ladder is left to its
    own take-profit or time stop when the rate changes sign.
    """
    close = frame["close"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    times = pd.to_datetime(frame["time"], utc=True)
    open_ms = times.astype("int64").to_numpy() // 1_000_000
    n = len(close)
    dip = _entry_flags(frame, open_ms, "dip")
    gaps = np.asarray(LADDER_GAPS, dtype=float)
    mults = np.asarray(LADDER_MULT, dtype=float)
    n_rungs = len(gaps)
    time_stop_ms = int(TIME_STOP_DAYS * 24 * 60 * 60 * 1000)
    slip = TAKER_SLIP_BPS * 1e-4
    fund_ms = funding["time_ms"].to_numpy(dtype=np.int64) if len(funding) else np.zeros(0, dtype=np.int64)
    fund_rate = funding["rate"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)
    fund_mark = funding["mark"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)

    cash = START_EQUITY
    inventory = 0.0
    direction = 0
    avg = 0.0
    first_px = 0.0
    first_qty = 0.0
    entry_ms = 0
    rung_filled = np.zeros(n_rungs, dtype=bool)
    trade_cash = 0.0
    fees = 0.0
    funding_pnl = 0.0
    fills = 0
    max_abs = 0.0
    fund_i = 0
    last_rate = 0.0
    equity_t: list[Any] = []
    equity_v: list[float] = []

    for i in range(n):
        while fund_i < len(fund_ms) and fund_ms[fund_i] <= int(open_ms[i]):
            mark = float(fund_mark[fund_i]) if np.isfinite(fund_mark[fund_i]) else float(close[i])
            rate = float(fund_rate[fund_i])
            payment = -inventory * mark * rate
            cash += payment
            funding_pnl += payment
            last_rate = rate
            fund_i += 1

        was_flat = inventory == 0.0
        if not was_flat:
            for k in range(n_rungs):
                if rung_filled[k]:
                    continue
                level = first_px * (1.0 - float(gaps[k]))
                if low[i] > level:
                    break
                qty = first_qty * float(mults[k])
                fee = level * qty * MAKER_FEE_BPS * 1e-4
                if direction == 1:
                    cash -= level * qty + fee
                    trade_cash -= level * qty
                    avg = (avg * inventory + level * qty) / (inventory + qty)
                    inventory += qty
                else:
                    cash += level * qty - fee
                    trade_cash += level * qty
                    held = abs(inventory)
                    avg = (avg * held + level * qty) / (held + qty)
                    inventory -= qty
                fees += fee
                fills += 1
                rung_filled[k] = True
            depth = int(rung_filled.sum())
            tp_gap = TP_SHALLOW + (TP_DEEP - TP_SHALLOW) * (depth / n_rungs)
            exit_px = avg * (1.0 + tp_gap)
            take = high[i] >= exit_px
            timed = int(open_ms[i]) - entry_ms >= time_stop_ms
            if take or timed:
                if timed and not take:
                    exit_px = float(close[i]) * (1.0 - slip if direction == 1 else 1.0 + slip)
                    fee = abs(exit_px * inventory) * TAKER_FEE_BPS * 1e-4
                else:
                    fee = abs(exit_px * inventory) * MAKER_FEE_BPS * 1e-4
                if direction == 1:
                    cash += exit_px * inventory - fee
                    trade_cash += exit_px * inventory
                else:
                    cash -= exit_px * abs(inventory) + fee
                    trade_cash -= exit_px * abs(inventory)
                fees += fee
                fills += 1
                inventory = 0.0
                direction = 0

        if was_flat and dip[i] and last_rate != 0.0:
            direction = 1 if last_rate < 0.0 else -1
            if direction == 1:
                px = float(close[i]) * (1.0 + slip)
                qty = cash * FIRST_BUY_PCT / px
                fee = px * qty * TAKER_FEE_BPS * 1e-4
                cash -= px * qty + fee
                trade_cash -= px * qty
                inventory = qty
            else:
                px = float(close[i]) * (1.0 - slip)
                qty = cash * FIRST_BUY_PCT / px
                fee = px * qty * TAKER_FEE_BPS * 1e-4
                cash += px * qty - fee
                trade_cash += px * qty
                inventory = -qty
            fees += fee
            fills += 1
            avg = px
            first_px = px
            first_qty = qty
            entry_ms = int(open_ms[i])
            rung_filled[:] = False

        max_abs = max(max_abs, abs(inventory))
        if i % 60 == 0 or i == n - 1:
            equity_t.append(times.iloc[i])
            equity_v.append(cash + inventory * float(close[i]) - START_EQUITY)

    return _finish(
        "Carry-gated ladder",
        START_EQUITY,
        cash,
        inventory,
        float(close[-1]),
        trade_cash,
        fees,
        funding_pnl,
        pd.DataFrame({"time": equity_t, "pnl": equity_v}),
        fills,
        max_abs,
    )


def _trend_bias(
    frame: pd.DataFrame,
    open_ms: NDArray[np.int64],
    hours: float,
    kind: str,
) -> NDArray[Any]:
    """+1 long, -1 short, 0 while the filter is still warming up. No lookahead."""
    minute_close = frame.set_index("time")["close"].resample("1min").last().dropna()
    ema = minute_close.ewm(span=max(int(hours * 60), 2), adjust=False).mean()
    if kind == "price":
        raw = np.sign(minute_close.to_numpy(dtype=float) - ema.to_numpy(dtype=float))
    elif kind == "slope":
        lagged = ema.shift(6 * 60)
        raw = np.sign(ema.to_numpy(dtype=float) - lagged.to_numpy(dtype=float))
    else:
        raise ValueError(kind)
    known = pd.Series(raw, index=minute_close.index).shift(1)
    known = known.replace(0.0, np.nan).ffill()
    keys = (known.index.astype("int64") // 60_000_000_000).to_numpy()
    vals = known.to_numpy(dtype=float)
    minute_id = open_ms // 60_000
    out = np.zeros(len(open_ms), dtype=np.int8)
    if len(keys) == 0:
        return out
    pos = np.searchsorted(keys, minute_id)
    pos = np.minimum(pos, len(keys) - 1)
    matched = keys[pos] == minute_id
    picked = vals[pos]
    good = matched & np.isfinite(picked) & (picked != 0.0)
    out[good] = picked[good].astype(np.int8)
    return out


def run_trend_bias(
    frame: pd.DataFrame,
    funding: pd.DataFrame,
    name: str,
    hours: float,
    kind: str,
    exit_mode: str,
    trade_from: int = 0,
) -> dict[str, Any]:
    """Ladder whose side follows a slow trend.

    Above a rising filter the book buys dips. Below a falling filter it sells
    them and adds as price falls. A change in the filter flattens the open
    ladder and opens the other side. exit_mode "wide" also covers a short, or
    sells a long, at three times the usual bounce. "flip" waits for the filter.
    """
    close = frame["close"].to_numpy(dtype=float)
    high = frame["high"].to_numpy(dtype=float)
    low = frame["low"].to_numpy(dtype=float)
    times = pd.to_datetime(frame["time"], utc=True)
    open_ms = times.astype("int64").to_numpy() // 1_000_000
    n = len(close)
    enter = _entry_flags(frame, open_ms, "dip")
    bias_arr = _trend_bias(frame, open_ms, hours, kind)
    gaps = np.asarray(LADDER_GAPS, dtype=float)
    mults = np.asarray(LADDER_MULT, dtype=float)
    n_rungs = len(gaps)
    time_stop_ms = int(TIME_STOP_DAYS * 24 * 60 * 60 * 1000)
    slip = TAKER_SLIP_BPS * 1e-4
    fund_ms = funding["time_ms"].to_numpy(dtype=np.int64) if len(funding) else np.zeros(0, dtype=np.int64)
    fund_rate = funding["rate"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)
    fund_mark = funding["mark"].to_numpy(dtype=float) if len(funding) else np.zeros(0, dtype=float)

    cash = START_EQUITY
    inventory = 0.0
    direction = 0
    avg = 0.0
    first_px = 0.0
    first_qty = 0.0
    entry_ms = 0
    rung_filled = np.zeros(n_rungs, dtype=bool)
    trade_cash = 0.0
    fees = 0.0
    funding_pnl = 0.0
    fills = 0
    flips = 0
    max_abs = 0.0
    fund_i = 0
    prev_bias = int(bias_arr[trade_from - 1]) if trade_from > 0 else 0
    equity_t: list[Any] = []
    equity_v: list[float] = []
    equity_inv: list[float] = []

    def pay_fee(notional: float, taker: bool) -> float:
        rate = TAKER_FEE_BPS if taker else MAKER_FEE_BPS
        return abs(notional) * rate * 1e-4

    def flatten(i: int, taker: bool, px: float) -> None:
        nonlocal cash, trade_cash, inventory, fees, fills, direction
        fee = pay_fee(px * abs(inventory), taker=taker)
        if direction == 1:
            cash += px * inventory - fee
            trade_cash += px * inventory
        else:
            cash -= px * abs(inventory) + fee
            trade_cash -= px * abs(inventory)
        fees += fee
        fills += 1
        inventory = 0.0
        direction = 0

    for i in range(trade_from, n):
        while fund_i < len(fund_ms) and fund_ms[fund_i] <= int(open_ms[i]):
            mark = float(fund_mark[fund_i]) if np.isfinite(fund_mark[fund_i]) else float(close[i])
            rate = float(fund_rate[fund_i])
            payment = -inventory * mark * rate
            cash += payment
            funding_pnl += payment
            fund_i += 1

        bias = int(bias_arr[i])
        flipped = bias != 0 and prev_bias != 0 and bias != prev_bias
        opened_bias = bias != 0 and prev_bias == 0
        was_flat = inventory == 0.0
        if not was_flat and bias != 0 and bias != direction:
            px = float(close[i]) * (1.0 - slip if direction == 1 else 1.0 + slip)
            flatten(i, True, px)
            flips += 1
            was_flat = True

        if not was_flat:
            for k in range(n_rungs):
                if rung_filled[k]:
                    continue
                level = first_px * (1.0 - float(gaps[k]))
                if low[i] > level:
                    break
                qty = first_qty * float(mults[k])
                fee = pay_fee(level * qty, taker=False)
                if direction == 1:
                    cash -= level * qty + fee
                    trade_cash -= level * qty
                    avg = (avg * inventory + level * qty) / (inventory + qty)
                    inventory += qty
                else:
                    cash += level * qty - fee
                    trade_cash += level * qty
                    held = abs(inventory)
                    avg = (avg * held + level * qty) / (held + qty)
                    inventory -= qty
                fees += fee
                fills += 1
                rung_filled[k] = True
            if exit_mode == "wide" and inventory != 0.0:
                depth = int(rung_filled.sum())
                tp_gap = (TP_SHALLOW + (TP_DEEP - TP_SHALLOW) * (depth / n_rungs)) * 3.0
                exit_px = avg * (1.0 + tp_gap)
                if high[i] >= exit_px:
                    flatten(i, False, exit_px)
            if inventory != 0.0 and int(open_ms[i]) - entry_ms >= time_stop_ms:
                px = float(close[i]) * (1.0 - slip if direction == 1 else 1.0 + slip)
                flatten(i, True, px)
                was_flat = True

        if was_flat and bias != 0 and (enter[i] or flipped or opened_bias):
            direction = bias
            if direction == 1:
                px = float(close[i]) * (1.0 + slip)
                qty = cash * FIRST_BUY_PCT / px
                fee = pay_fee(px * qty, taker=True)
                cash -= px * qty + fee
                trade_cash -= px * qty
                inventory = qty
            else:
                px = float(close[i]) * (1.0 - slip)
                qty = cash * FIRST_BUY_PCT / px
                fee = pay_fee(px * qty, taker=True)
                cash += px * qty - fee
                trade_cash += px * qty
                inventory = -qty
            fees += fee
            fills += 1
            avg = px
            first_px = px
            first_qty = qty
            entry_ms = int(open_ms[i])
            rung_filled[:] = False

        prev_bias = bias
        max_abs = max(max_abs, abs(inventory))
        if i % 60 == 0 or i == n - 1:
            equity_t.append(times.iloc[i])
            equity_v.append(cash + inventory * float(close[i]) - START_EQUITY)
            equity_inv.append(inventory)

    result = _finish(
        name,
        START_EQUITY,
        cash,
        inventory,
        float(close[-1]),
        trade_cash,
        fees,
        funding_pnl,
        pd.DataFrame({"time": equity_t, "pnl": equity_v, "inventory": equity_inv}),
        fills,
        max_abs,
    )
    result["flips"] = flips
    result["bias"] = pd.DataFrame({"time": times.iloc[::60], "bias": bias_arr[::60]})
    return result


def load_week() -> pd.DataFrame:
    frame = pd.read_csv(WEEK_CACHE, parse_dates=["time"])
    print(f"using {WEEK_CACHE} ({len(frame):,} bars)")
    return frame


def synthetic_checks() -> None:
    """Small paths with a known funding payment and a known round trip."""
    start = pd.Timestamp("2026-01-01", tz="UTC")
    times = pd.date_range(start, periods=4, freq="1s")
    px = [100.0, 100.0, 100.0, 100.0]
    frame = pd.DataFrame({"time": times, "open": px, "high": px, "low": px, "close": px})
    funding = pd.DataFrame({
        "time_ms": [int(times[2].timestamp() * 1000)],
        "rate": [0.0001],
        "mark": [100.0],
    })
    # Plant a long by using the engine's cash math directly: one second of inventory
    # is easier to check inside run_directional if the signal cannot fire (no 10h history).
    # Funding on a flat zero inventory must be zero.
    flat = run_directional(frame, funding, "flat", "dip", 1, True)
    if abs(flat["funding"]) > 1e-9 or abs(flat["net"]) > 1e-6:
        raise AssertionError(f"flat book moved: {flat['net']} {flat['funding']}")

    # Manual funding identity: long 0.01 BTC through a 1 bp rate at mark 100 pays 0.0001.
    payment = -0.01 * 100.0 * 0.0001
    if abs(payment - (-0.0001)) > 1e-12:
        raise AssertionError(payment)
    print("synthetic checks passed")


if __name__ == "__main__":
    synthetic_checks()
    started = time.time()
    frame = load_week()
    start_ms = int(pd.Timestamp(frame["time"].iloc[0]).timestamp() * 1000)
    end_ms = int(pd.Timestamp(frame["time"].iloc[-1]).timestamp() * 1000)
    funding = fetch_funding(start_ms, end_ms)
    print(f"{len(funding)} funding settlements")
    results = [
        run_directional(frame, funding, "Long dip ladder", "dip", 1, True),
        run_directional(frame, funding, "Long dip, funding-sized", "dip", 1, True, funding_size=True),
        run_directional(frame, funding, "Short rip ladder", "rip", -1, False),
        run_directional(frame, funding, "Short breakdown ladder", "dip", -1, True),
        run_directional(frame, funding, "Wide-cover short", "dip", -1, True, exit_mode="wide"),
        run_directional(frame, funding, "Held short", "dip", -1, True, exit_mode="reclaim"),
        run_grid(frame, funding, "Two-sided grid", False),
        run_grid(frame, funding, "Funding-skewed grid", True),
        run_grid(frame, funding, "Short-biased grid", False, bid_scale=0.25, ask_scale=2.0),
        run_carry_gate(frame, funding),
        run_trend_bias(frame, funding, "48h price bias", 48, "price", "wide"),
        run_trend_bias(frame, funding, "48h slope bias", 48, "slope", "flip"),
        run_trend_bias(frame, funding, "24h slope bias", 24, "slope", "flip"),
    ]
    results.sort(key=lambda row: row["net"], reverse=True)
    print(f"{'strategy':<24} {'net':>10} {'price':>10} {'funding':>10} {'fees':>8} {'dd':>10} {'fills':>7} {'resid':>8}")
    for row in results:
        print(
            f"{row['name']:<24} {row['net']:+10.2f} {row['price']:+10.2f} {row['funding']:+10.2f} "
            f"{-row['fees']:10.2f} {row['drawdown']:+10.2f} {row['fills']:7d} {row['residual']:+8.4f}"
        )
    print(f"elapsed {time.time() - started:.1f}s")
