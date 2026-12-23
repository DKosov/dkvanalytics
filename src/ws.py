"""Async JSON websocket helper."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable, Optional, TypeVar

import websockets
from websockets.exceptions import ConnectionClosed

Json = Any
_T = TypeVar("_T")


class StreamReset(RuntimeError):
    """Local book is stale; reconnect and resubscribe."""


class JsonSocket:
    """JSON text frames, with an optional application ping."""

    def __init__(
        self,
        url: str,
        *,
        ping: Optional[Json] = None,
        ping_interval: float = 0.0,
    ) -> None:
        self.url = url
        self.ping = ping
        self.ping_interval = ping_interval
        self._cm: Any = None
        self._ws: Any = None
        self._ping_task: Optional[asyncio.Task[None]] = None

    async def __aenter__(self) -> JsonSocket:
        self._cm = websockets.connect(
            self.url,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=5,
            max_size=8 * 1024 * 1024,
            open_timeout=20,
        )
        self._ws = await self._cm.__aenter__()
        if self.ping is not None and self.ping_interval > 0:
            self._ping_task = asyncio.create_task(self._ping_loop())
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._ping_task is not None:
            self._ping_task.cancel()
            try:
                await self._ping_task
            except (asyncio.CancelledError, Exception):
                pass
            self._ping_task = None
        if self._ws is not None:
            try:
                await asyncio.wait_for(self._ws.close(), timeout=2)
            except Exception:
                pass
        if self._cm is not None:
            try:
                await self._cm.__aexit__(None, None, None)
            except Exception:
                pass
            self._cm = None
            self._ws = None

    async def send(self, payload: Json) -> None:
        if self._ws is None:
            raise RuntimeError("websocket is closed")
        await self._ws.send(json.dumps(payload))

    def __aiter__(self) -> JsonSocket:
        return self

    async def __anext__(self) -> Json:
        return await self.recv()

    async def recv(self) -> Json:
        if self._ws is None:
            raise RuntimeError("websocket is closed")
        while True:
            raw = await self._ws.recv()
            if isinstance(raw, bytes):
                raw = raw.decode()
            if not raw:
                continue
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                continue

    async def _ping_loop(self) -> None:
        assert self.ping is not None
        try:
            while True:
                await asyncio.sleep(self.ping_interval)
                await self.send(self.ping)
        except (ConnectionClosed, OSError, RuntimeError):
            return


async def loop_stream(
    factory: Callable[[], AsyncIterator[_T]],
) -> AsyncIterator[_T]:
    """Reconnect after a dropped socket or a stale local book."""
    while True:
        try:
            async for book in factory():
                yield book
        except GeneratorExit:
            raise
        except (ConnectionClosed, OSError, asyncio.TimeoutError, StreamReset):
            await asyncio.sleep(1.0)
