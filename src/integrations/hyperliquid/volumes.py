"""Hyperliquid 24h perp notionals, including builder-deployed dexes."""

from __future__ import annotations

from typing import Any, Optional, cast

from src.http import request_json

_URL = "https://api.hyperliquid.xyz/info"


async def volumes() -> list[tuple[str, float, float]]:
    """Each row is `(ticker, day_notional_usd, mark)`. Skips delisted markets."""
    payload = cast(
        list[Optional[dict[str, Any]]],
        await request_json("POST", _URL, body={"type": "perpDexs"}),
    )
    dexes = [""] + [str(row["name"]) for row in payload if row is not None]
    rows: list[tuple[str, float, float]] = []
    for dex in dexes:
        body: dict[str, Any] = {"type": "metaAndAssetCtxs"}
        if dex:
            body["dex"] = dex
        meta, ctxs = cast(
            tuple[dict[str, Any], list[dict[str, Any]]],
            await request_json("POST", _URL, body=body),
        )
        universe = cast(list[dict[str, Any]], meta["universe"])
        if len(universe) != len(ctxs):
            raise RuntimeError(f"Hyperliquid meta/context length mismatch for {dex or 'main'}")
        for asset, ctx in zip(universe, ctxs):
            if asset.get("isDelisted"):
                continue
            rows.append(
                (str(asset["name"]), float(ctx["dayNtlVlm"]), float(ctx.get("markPx") or 0.0))
            )
    return rows
