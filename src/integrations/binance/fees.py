"""Default USD-M maker/taker in bps. BTCUSDC is 0 maker / 4 taker."""

from __future__ import annotations

from typing import Literal

Role = Literal["taker", "maker"]

MAKER_BPS = 0.0
TAKER_BPS = 4.0


def fee_bps(role: Role) -> float:
    return TAKER_BPS if role == "taker" else MAKER_BPS
