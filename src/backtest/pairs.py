"""Venue-pair registry for a week spread ladder.

A pair is the same perp on two venues. Spread is first minus second, in bps
of the midpoint. More couples are added here. Hyperliquid / Lighter WTI and
Arcus / Lighter QQQ are listed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Pair:
    name: str
    first_venue: str
    second_venue: str
    first_ticker: str
    second_ticker: str
    first_market_id: Optional[int] = None
    second_market_id: Optional[int] = None
    first_price_scale: float = 1.0


PAIRS: tuple[Pair, ...] = (
    Pair(
        name="WTI",
        first_venue="hyperliquid",
        second_venue="lighter",
        first_ticker="xyz:CL",
        second_ticker="WTI",
        second_market_id=145,
    ),
    Pair(
        name="QQQ",
        first_venue="arcus",
        second_venue="lighter",
        first_ticker="QQQ-USD",
        second_ticker="QQQ",
        first_market_id=24,
        second_market_id=129,
    ),
)


def get_pair(
    name: str,
    first_venue: Optional[str] = None,
    second_venue: Optional[str] = None,
) -> Pair:
    key = name.upper()
    matches = [pair for pair in PAIRS if pair.name.upper() == key]
    if first_venue:
        matches = [pair for pair in matches if pair.first_venue == first_venue]
    if second_venue:
        matches = [pair for pair in matches if pair.second_venue == second_venue]
    if not matches:
        listed = ", ".join(f"{p.first_venue}-{p.second_venue} {p.name}" for p in PAIRS)
        raise KeyError(f"no pair {name!r}. listed: {listed}")
    return matches[0]
