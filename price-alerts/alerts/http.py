"""Small async JSON client on top of requests."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping, Optional, cast

import requests

_RETRY = {405, 418, 429, 500, 502, 503, 504}
_REQUESTS_PER_SEC = 5.0


class RetryableStatus(RuntimeError):
    pass


class _Limiter:
    """Token bucket. Capacity and refill are `_REQUESTS_PER_SEC`."""

    def __init__(self, rate: float) -> None:
        self._rate = rate
        self._tokens = rate
        self._updated = time.monotonic()
        self._lock: Optional[asyncio.Lock] = None

    async def take(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        while True:
            async with self._lock:
                now = time.monotonic()
                self._tokens = min(self._rate, self._tokens + (now - self._updated) * self._rate)
                self._updated = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / self._rate
            await asyncio.sleep(wait)


_limiter = _Limiter(_REQUESTS_PER_SEC)


async def take() -> None:
    await _limiter.take()


def _once(
    method: str,
    url: str,
    params: Optional[Mapping[str, object]],
    body: Optional[Mapping[str, object]],
) -> Any:
    response = requests.request(
        method,
        url,
        params=None if params is None else cast(Any, dict(params)),
        json=None if body is None else dict(body),
        timeout=30,
        headers={"User-Agent": "python-test-candles/1.0"},
    )
    if response.status_code in _RETRY:
        raise RetryableStatus(f"{response.status_code} {url}")
    if response.status_code >= 400:
        raise RuntimeError(f"{response.status_code} {url}: {response.text[:400]}")
    return response.json()


async def request_json(
    method: str,
    url: str,
    *,
    params: Optional[Mapping[str, object]] = None,
    body: Optional[Mapping[str, object]] = None,
) -> Any:
    last: Optional[BaseException] = None
    for attempt in range(5):
        try:
            await _limiter.take()
            return await asyncio.to_thread(_once, method, url, params, body)
        except (RetryableStatus, requests.RequestException) as exc:
            last = exc
            delay = 0.4 * (attempt + 1)
            status = str(exc)
            if isinstance(exc, RetryableStatus) and (
                status.startswith("429") or status.startswith("405")
            ):
                delay = 12.0 * (attempt + 1)
            await asyncio.sleep(delay)
    raise RuntimeError(f"request failed: {url}") from last
