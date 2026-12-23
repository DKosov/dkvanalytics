"""Fit a scale ladder on this week's spread and mark potential profit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, cast

import pandas as pd

from scripts.hl_lighter_spread import (
    FeeQuote,
    Role,
    arcus_fee_bps,
    bps_to_usd,
    describe_spread,
    fee_quote,
    print_ladder,
    recommend_scale,
    scale_simulate,
)
from src.backtest.pairs import Pair, get_pair
from src.backtest.week import load_week
from src.integrations.binance.fees import fee_bps as binance_fee_bps


@dataclass(frozen=True)
class WeekVolume:
    week: str
    minutes: int
    first_vol: float
    second_vol: float
    first_notional: float
    second_notional: float


@dataclass(frozen=True)
class Profit:
    closes: int
    closed_net_bps: float
    week_net_bps: float
    funding_bps: float
    median_unit_bps: float
    usd_closed: float
    usd_week: float


@dataclass(frozen=True)
class Forecast:
    pair: Pair
    role: str
    confirmed: bool
    market_id: int
    quote: FeeQuote
    ladder: Optional[dict[str, Any]]
    profit: Profit
    start: pd.Timestamp
    end: pd.Timestamp
    minutes: int
    last_spread_bps: float
    last_mid: float
    funding_carry_per_hour: float
    funding_shift_bps: float
    weeks: tuple[str, ...]
    mean_first_vol: float
    mean_second_vol: float
    mean_first_notional: float
    mean_second_notional: float
    week_volumes: tuple[WeekVolume, ...]


def _profit(stats: Mapping[str, Any], mid: float) -> Profit:
    closed = float(stats["closed_net_bps"])
    week = float(stats["net_bps"])
    return Profit(
        closes=int(stats["closes"]),
        closed_net_bps=closed,
        week_net_bps=week,
        funding_bps=float(stats["funding_bps"]),
        median_unit_bps=float(stats["median_bps"]),
        usd_closed=bps_to_usd(closed, mid),
        usd_week=bps_to_usd(week, mid),
    )


def _week_stats(panel: pd.DataFrame, ladder: Mapping[str, Any], fee_bps: float) -> dict[str, Any]:
    result = scale_simulate(panel, ladder, fee_bps)
    nets = [lot["net_bps"] for lot in result["closed"]]
    median = float(pd.Series(nets).median()) if nets else 0.0
    return {
        "closes": int(result["closes"]),
        "closed_net_bps": float(result["closed_net_bps"]),
        "net_bps": float(result["net_bps"]),
        "funding_bps": float(result["funding_bps"]),
        "median_bps": median,
    }


def _volumes(panel: pd.DataFrame) -> tuple[WeekVolume, ...]:
    rows: list[WeekVolume] = []
    for week, chunk in panel.groupby("week", sort=True):
        rows.append(
            WeekVolume(
                week=str(week),
                minutes=int(len(chunk)),
                first_vol=float(chunk["hl_volume"].mean()),
                second_vol=float(chunk["lt_volume"].mean()),
                first_notional=float((chunk["hl_volume"] * chunk["hl_close"]).mean()),
                second_notional=float((chunk["lt_volume"] * chunk["lt_close"]).mean()),
            )
        )
    return tuple(rows)


def _quote(
    pair: Pair,
    first_meta: Mapping[str, Any],
    lighter_row: Mapping[str, Any],
    role: Role,
    staking_discount: float,
) -> FeeQuote:
    if pair.first_venue == "hyperliquid":
        return fee_quote(first_meta, lighter_row, role, staking_discount)
    if pair.first_venue == "arcus":
        lt_field = "taker_fee" if role == "taker" else "maker_fee"
        return FeeQuote(
            role=role,
            hl_bps_per_fill=arcus_fee_bps(first_meta, role),
            lt_bps_per_fill=float(lighter_row[lt_field]) * 1e4,
            growth_mode=False,
            deployer_fee_scale=None,
        )
    if pair.first_venue == "binance":
        lt_field = "taker_fee" if role == "taker" else "maker_fee"
        return FeeQuote(
            role=role,
            hl_bps_per_fill=binance_fee_bps(role),
            lt_bps_per_fill=float(lighter_row[lt_field]) * 1e4,
            growth_mode=False,
            deployer_fee_scale=None,
        )
    raise NotImplementedError(pair.first_venue)


async def forecast_pair(
    pair: Pair,
    *,
    lookback_days: int = 7,
    staking_discount: float = 0.0,
    min_closes: int = 4,
    train_frac: float = 0.6,
    use_funding: bool = True,
) -> Forecast:
    """Optimal ladder for this pair and the PnL that ladder posted on the week.

    Maker and taker are both fitted with funding on every open unit. Rungs are
    shifted by the short-first-venue carry over a typical hold, and the fit is
    ranked on closed PnL after fees and funding. The confirmed role with the
    higher later-window closed PnL is kept. If neither confirms, the better
    full-week ladder is still returned so the print has a prediction.
    """
    panel, first_meta, lighter_row = await load_week(pair, lookback_days=lookback_days)
    desc = describe_spread(panel)
    mid = (desc["last_hl"] + desc["last_lt"]) / 2.0
    week_volumes = _volumes(panel)
    scored: list[tuple[Forecast, float]] = []
    for role in cast(tuple[Role, ...], ("taker", "maker")):
        quote = _quote(pair, first_meta, lighter_row, role, staking_discount)
        rec = recommend_scale(
            panel,
            quote.hl_bps_per_fill + quote.lt_bps_per_fill,
            min_closes=min_closes,
            train_frac=train_frac,
            use_funding=use_funding,
        )
        ladder = rec["chosen"] if rec["confirmed"] else rec["best_any"]
        if ladder is None:
            continue
        stats = _week_stats(panel, ladder, quote.hl_bps_per_fill + quote.lt_bps_per_fill)
        item = Forecast(
            pair=pair,
            role=role,
            confirmed=bool(rec["confirmed"]),
            market_id=int(lighter_row["market_id"]),
            quote=quote,
            ladder=ladder,
            profit=_profit(stats, mid),
            start=desc["start"],
            end=desc["end"],
            minutes=desc["minutes"],
            last_spread_bps=desc["last_bps"],
            last_mid=mid,
            funding_carry_per_hour=float(rec["funding_carry_per_hour"]),
            funding_shift_bps=float(rec["funding_shift_bps"]),
            weeks=tuple(desc["weeks"]),
            mean_first_vol=float(panel["hl_volume"].mean()),
            mean_second_vol=float(panel["lt_volume"].mean()),
            mean_first_notional=float((panel["hl_volume"] * panel["hl_close"]).mean()),
            mean_second_notional=float((panel["lt_volume"] * panel["lt_close"]).mean()),
            week_volumes=week_volumes,
        )
        rank = float(cast(dict[str, float], rec["test"])["closed_net_bps"]) if rec["confirmed"] else -1e18
        scored.append((item, rank if rec["confirmed"] else item.profit.closed_net_bps))
    if not scored:
        raise RuntimeError(f"no ladder for {pair.first_venue}-{pair.second_venue} {pair.name}")
    confirmed = [row for row in scored if row[0].confirmed]
    pool = confirmed or scored
    return max(pool, key=lambda row: row[1])[0]


async def forecast_week(
    name: str = "WTI",
    *,
    first_venue: str = "hyperliquid",
    second_venue: str = "lighter",
    lookback_days: int = 7,
    staking_discount: float = 0.0,
    use_funding: bool = True,
) -> Forecast:
    pair = get_pair(name, first_venue, second_venue)
    return await forecast_pair(
        pair,
        lookback_days=lookback_days,
        staking_discount=staking_discount,
        use_funding=use_funding,
    )


def _usd(value: float, mid: float) -> str:
    body = f"${abs(value):,.4f}" if mid < 1000 else f"${abs(value):,.2f}"
    return f"-{body}" if value < 0 else body


def print_forecast(forecast: Forecast) -> None:
    pair = forecast.pair
    print(
        f"# {pair.name}  {pair.first_venue}-{pair.second_venue}  "
        f"{forecast.start:%Y-%m-%d %H:%M} .. {forecast.end:%Y-%m-%d %H:%M} UTC  "
        f"{forecast.minutes} min  weeks {', '.join(forecast.weeks)}"
    )
    print(
        f"# last spread {forecast.last_spread_bps:+.2f} bps  mid {forecast.last_mid:.4f}  "
        f"role {forecast.role}{' confirmed' if forecast.confirmed else ' (not confirmed)'}"
    )
    print(
        f"# mean volume / min  {pair.first_venue} {forecast.mean_first_vol:,.4f} "
        f"({_usd(forecast.mean_first_notional, forecast.last_mid)})  "
        f"{pair.second_venue} {forecast.mean_second_vol:,.4f} "
        f"({_usd(forecast.mean_second_notional, forecast.last_mid)})"
    )
    for row in forecast.week_volumes:
        print(
            f"#   {row.week}  {row.minutes} min  "
            f"{pair.first_venue} {row.first_vol:,.4f} ({_usd(row.first_notional, forecast.last_mid)})  "
            f"{pair.second_venue} {row.second_vol:,.4f} ({_usd(row.second_notional, forecast.last_mid)})"
        )
    print(
        f"# fees {forecast.quote.hl_bps_per_fill:.2f}+{forecast.quote.lt_bps_per_fill:.2f} bps/fill  "
        f"round trip {forecast.quote.round_trip_bps:.2f} bps  "
        f"short-first funding {forecast.funding_carry_per_hour:+.4f} bps/h  "
        f"rung shift {forecast.funding_shift_bps:+.3f} bps"
    )
    ladder = forecast.ladder
    if ladder is None:
        print("# no ladder")
        return
    print(f"# period {int(ladder['period_min'])} min")
    print_ladder(forecast.market_id, ladder)
    profit = forecast.profit
    print(
        f"# week profit / 1 unit  closed {profit.closed_net_bps:+.2f} bps "
        f"({_usd(profit.usd_closed, forecast.last_mid)})  "
        f"with open {profit.week_net_bps:+.2f} bps "
        f"({_usd(profit.usd_week, forecast.last_mid)})  "
        f"funding {profit.funding_bps:+.2f} bps  "
        f"{profit.closes} closes  median unit {profit.median_unit_bps:+.2f} bps"
    )
