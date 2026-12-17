"""How many chat turns go to Qwen at once (``QWEN_PROXY_MAX_CONCURRENT``).

Public API: TurnLimiter, TURNS.

``client.QwenClient.create_chat`` holds a slot from its first send to the end of the reply
(text, image and video sends; a video gives its slot back before the task is polled).
Turns over the limit wait in arrival order; a waiter that is cancelled (its client left)
leaves the queue. ``/health``, ``/v1/models`` and task polling never take a slot.
"""

from __future__ import annotations

import asyncio
from collections import deque

from .settings import get_settings

__all__ = ["TurnLimiter", "TURNS"]


class _Slot:
    """One turn's hold on the limiter; :meth:`release` is safe to call more than once."""

    def __init__(self, limiter: TurnLimiter) -> None:
        self._limiter = limiter
        self._held = False

    async def acquire(self) -> None:
        await self._limiter.acquire()
        self._held = True

    def release(self) -> None:
        if self._held:
            self._held = False
            self._limiter.release()


class TurnLimiter:
    """A FIFO counting limit, read from the settings at use time unless ``limit`` is fixed; 0 = unlimited."""

    def __init__(self, limit: int | None = None) -> None:
        self._fixed = limit
        self._waiters: deque[asyncio.Future[None]] = deque()
        self.active = 0
        self.peak = 0

    @property
    def limit(self) -> int:
        value = self._fixed if self._fixed is not None else get_settings().max_concurrent
        return max(0, int(value or 0))

    def _free(self) -> bool:
        return self.limit == 0 or self.active < self.limit

    def _take(self) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)

    def slot(self) -> _Slot:
        return _Slot(self)

    async def acquire(self) -> None:
        if self._free() and not self._waiters:
            self._take()
            return
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await waiter
        except BaseException:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
            elif waiter.done() and not waiter.cancelled():
                self.release()  # granted just as it was cancelled: pass the slot on
            raise

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        self._wake()

    def _wake(self) -> None:
        while self._waiters and self._free():
            waiter = self._waiters.popleft()
            if not waiter.done():
                self._take()
                waiter.set_result(None)

    def health(self) -> dict[str, int]:
        """``/health.concurrency``."""
        self._wake()  # the limit may have been raised meanwhile
        return {"limit": self.limit, "active": self.active, "queued": len(self._waiters), "peak": self.peak}

    def clear(self) -> None:
        for waiter in self._waiters:
            waiter.cancel()
        self._waiters.clear()
        self.active = self.peak = 0


TURNS = TurnLimiter()
