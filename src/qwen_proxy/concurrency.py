"""The one gate in front of Qwen: how many chat turns run at once (``QWEN_PROXY_MAX_CONCURRENT``) and how fast
sends start (``QWEN_PROXY_MIN_INTERVAL``, ``QWEN_PROXY_MAX_PER_MINUTE``).

Public API: TurnLimiter, TURNS.

``client.QwenClient.create_chat`` holds a slot from its first send to the end of the reply
(text, image and video sends; a video gives its slot back before the task is polled), and passes
:meth:`_Slot.pace` before EVERY send, the first one and each re-send (429, backup model, refusal),
so a burst of agents or a retry storm reaches Qwen spaced out. Turns over the limit and sends that
must wait wait in arrival order; a waiter that is cancelled (its client left) leaves the queue.
``/health``, ``/v1/models``, task polling, chat titles and the dashboard never pass the gate.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from .settings import get_settings

__all__ = ["TurnLimiter", "TURNS"]

WINDOW = 60.0


class _Slot:
    """One turn's hold on the limiter; :meth:`release` is safe to call more than once."""

    def __init__(self, limiter: TurnLimiter) -> None:
        self._limiter = limiter
        self._held = False
        self.waited = 0.0
        """Seconds this turn spent waiting for its slot and for its sends' turns."""

    async def acquire(self) -> None:
        started = self._limiter.clock()
        await self._limiter.acquire()
        self.waited += self._limiter.clock() - started
        self._held = True

    async def pace(self) -> None:
        """Wait until the next send may start (see :meth:`TurnLimiter.pace`)."""
        self.waited += await self._limiter.pace()

    def release(self) -> None:
        if self._held:
            self._held = False
            self._limiter.release()


class TurnLimiter:
    """A FIFO counting limit plus send pacing, both read from the settings at use time unless fixed.

    ``limit`` 0 = unlimited; ``min_interval`` 0 and ``per_minute`` 0 = no pacing. ``clock`` and ``sleep``
    exist for tests (a fake clock).
    """

    def __init__(self, limit: int | None = None, *, min_interval: float | None = None,
                 per_minute: int | None = None) -> None:
        self._fixed = limit
        self._fixed_interval = min_interval
        self._fixed_per_minute = per_minute
        self._waiters: deque[asyncio.Future[None]] = deque()
        self.active = 0
        self.peak = 0
        self.clock: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        self._last_start: float | None = None
        self._starts: deque[float] = deque()
        self._pacing = 0
        self._waited = 0.0
        self._sends = 0

    @property
    def limit(self) -> int:
        value = self._fixed if self._fixed is not None else get_settings().max_concurrent
        return max(0, int(value or 0))

    @property
    def min_interval(self) -> float:
        value = self._fixed_interval if self._fixed_interval is not None else get_settings().min_interval
        return max(0.0, float(value or 0))

    @property
    def per_minute(self) -> int:
        value = self._fixed_per_minute if self._fixed_per_minute is not None else get_settings().max_per_minute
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

    # -- pacing --------------------------------------------------------------

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = self._locks[loop] = asyncio.Lock()
        return lock

    def _recent(self, now: float) -> int:
        while self._starts and self._starts[0] <= now - WINDOW:
            self._starts.popleft()
        return len(self._starts)

    def _wait_for(self, now: float) -> float:
        wait = 0.0
        interval = self.min_interval
        if interval > 0 and self._last_start is not None:
            wait = self._last_start + interval - now
        cap = self.per_minute
        if cap > 0 and self._recent(now) >= cap:
            wait = max(wait, self._starts[-cap] + WINDOW - now)
        return wait

    async def pace(self) -> float:
        """Wait until a send may start: ``min_interval`` after the last start, and under ``per_minute`` starts in
        the last 60 s. Sends wait one at a time in arrival order (``asyncio.Lock`` is FIFO); a cancelled one
        leaves its place to the next. Returns the seconds waited."""
        started = self.clock()
        self._pacing += 1
        try:
            async with self._lock():
                while (wait := self._wait_for(self.clock())) > 0:
                    await self.sleep(wait)  # settings are read again: a lowered interval takes effect at once
                now = self.clock()
                self._last_start = now
                self._starts.append(now)
                self._recent(now)
        finally:
            self._pacing -= 1
        waited = max(0.0, self.clock() - started)
        self._waited += waited
        self._sends += 1
        return waited

    def health(self) -> dict[str, Any]:
        """``/health.concurrency``."""
        self._wake()  # the limit may have been raised meanwhile
        return {
            "limit": self.limit, "active": self.active, "queued": len(self._waiters) + self._pacing, "peak": self.peak,
            "min_interval": self.min_interval,
            "per_minute": {"limit": self.per_minute, "used": self._recent(self.clock())},
            "waited_ms_avg": round(1000 * self._waited / self._sends) if self._sends else 0,
        }

    def clear(self) -> None:
        for waiter in self._waiters:
            waiter.cancel()
        self._waiters.clear()
        self.active = self.peak = 0
        self._last_start = None
        self._starts.clear()
        self._pacing = 0
        self._waited = 0.0
        self._sends = 0
        self.clock = time.monotonic
        self.sleep = asyncio.sleep


TURNS = TurnLimiter()
