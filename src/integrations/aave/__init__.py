"""Aave v3 market data."""

from src.integrations.aave.borrow import borrow_rates
from src.integrations.aave.markets import chains, market, markets, reserve, reserves, user_markets
from src.integrations.aave.rates import WINDOWS, apy_history, current_rate, current_rates

__all__ = [
    "WINDOWS",
    "apy_history",
    "borrow_rates",
    "current_rate",
    "current_rates",
    "chains",
    "market",
    "markets",
    "reserve",
    "reserves",
    "user_markets",
]
