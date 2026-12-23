"""Shared minute bar for the exchange downloads."""

from __future__ import annotations

from typing import TypedDict


class MinuteBar(TypedDict):
    time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
