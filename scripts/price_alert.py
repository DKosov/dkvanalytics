"""Serve the local price-alert web app.

    python scripts/price_alert.py
    python scripts/price_alert.py --port 8765
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import os
import warnings

warnings.filterwarnings("ignore", category=Warning, module="urllib3")

from src.alerts.server import serve


def main() -> None:
    hosted = "PORT" in os.environ
    parser = argparse.ArgumentParser(description="Price alerts from Arcus, Hyperliquid, xyz, and Lighter.")
    parser.add_argument("--host", default="0.0.0.0" if hosted else "127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    args = parser.parse_args()
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
