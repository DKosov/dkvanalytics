"""On-disk data roots under `data/`."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = PROJECT_ROOT / "data"
CANDLES_ROOT = DATA_ROOT / "candles"
BOOKS_ROOT = DATA_ROOT / "books"
TAPE_ROOT = DATA_ROOT / "tape"
YAHOO_ROOT = DATA_ROOT / "yahoo"
