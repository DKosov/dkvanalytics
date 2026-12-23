"""MEXC candle download."""

from src.integrations.mexc.book import OrderBookHandler, subscribe_orderbook
from src.integrations.mexc.trades import TradeHandler, last_trades, subscribe_trades
from src.integrations.mexc.candles import download_funding, download_minutes
from src.integrations.mexc.spot import download_minutes as download_spot_minutes

__all__ = [
    "OrderBookHandler",
    "download_funding",
    "download_minutes",
    "download_spot_minutes",
    "TradeHandler",
    "last_trades",
    "subscribe_orderbook",
    "subscribe_trades",
]
