"""The one gate in front of Qwen: how many chat turns run at once (``QWEN_PROXY_MAX_CONCURRENT``) and how fast
sends start (``QWEN_PROXY_MIN_INTERVAL``, ``QWEN_PROXY_MAX_PER_MINUTE``).

Public API: TurnLimiter, TURNS, ACROSS.

``client.QwenClient.create_chat`` holds a slot from its first send to the end of the reply
(text, image and video sends; a video gives its slot back before the task is polled), and passes
:meth:`_Slot.pace` before EVERY send, the first one and each re-send (429, backup model, refusal),
so a burst of agents or a retry storm reaches Qwen spaced out; a send that creates a new chat waits a random
extra gap on top (``QWEN_PROXY_NEWCHAT_JITTER``), so a burst of new chats is not evenly spaced. Turns over the limit and sends that
must wait wait in arrival order; a waiter that is cancelled (its client left) leaves the queue.
``/health``, ``/v1/models``, task polling, chat titles and the dashboard never pass the gate.

:data:`TURNS` is the default account's gate; each added account has its own (``account_runtime``). Between the sends of
two accounts there is a small gap on top (``QWEN_PROXY_ACCOUNT_GAP``, :data:`ACROSS`); one account alone never sees it.
A send that its own account's pacing lets go waits for that gap in one queue with the others', in arrival order.
"""

from __future__ import annotations

import asyncio
import random
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from .settings import get_settings

__all__ = ["TurnLimiter", "TURNS", "ACROSS"]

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

    async def pace(self, *, new_chat: bool = False) -> None:
        """Wait until the next send may start (see :meth:`TurnLimiter.pace`)."""
        self.waited += await self._limiter.pace(new_chat=new_chat)

    def release(self) -> None:
        if self._held:
            self._held = False
            self._limiter.release()


class _LoopLock:
    """An ``asyncio.Lock`` (FIFO) per event loop."""

    def __init__(self) -> None:
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()

    def __call__(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = self._locks[loop] = asyncio.Lock()
        return lock


class _Across:
    """The latest send of any account; ``limiter`` is that account's gate. A send holds :attr:`turn` while it waits for
    the gap, or an account sending faster than the gap would push the others' wait on for ever."""

    def __init__(self) -> None:
        self._fixed: float | None = None  # tests
        self.turn = _LoopLock()
        self.clear()

    def clear(self) -> None:
        self._limiter: TurnLimiter | None = None
        self._start = 0.0

    def wait_for(self, limiter: TurnLimiter, now: float) -> float:
        if self._limiter is None or self._limiter is limiter:
            return 0.0
        gap = float((self._fixed if self._fixed is not None else get_settings().account_gap) or 0)
        return self._start + gap - now if gap > 0 else 0.0

    def started(self, limiter: TurnLimiter, now: float) -> None:
        self._limiter, self._start = limiter, now


ACROSS = _Across()


class TurnLimiter:
    """A FIFO counting limit plus send pacing, both read from the settings at use time unless fixed.

    ``limit`` 0 = unlimited; ``min_interval``, ``per_minute`` and ``newchat_jitter`` 0 = no pacing. ``clock``,
    ``sleep`` and ``jitter`` exist for tests (a fake clock).
    """

    def __init__(self, limit: int | None = None, *, min_interval: float | None = None,
                 per_minute: int | None = None, newchat_jitter: float | None = None) -> None:
        self._fixed = limit
        self._fixed_interval = min_interval
        self._fixed_per_minute = per_minute
        self._fixed_jitter = newchat_jitter
        self._waiters: deque[asyncio.Future[None]] = deque()
        self.active = 0
        self.peak = 0
        self.clock: Callable[[], float] = time.monotonic
        self.sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep
        self.jitter: Callable[[float, float], float] = random.uniform
        self._lock = _LoopLock()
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

    @property
    def newchat_jitter(self) -> float:
        value = self._fixed_jitter if self._fixed_jitter is not None else get_settings().newchat_jitter
        return max(0.0, float(value or 0))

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

    def _recent(self, now: float) -> int:
        while self._starts and self._starts[0] <= now - WINDOW:
            self._starts.popleft()
        return len(self._starts)

    def _wait_for(self, now: float, extra: float = 0.0) -> float:
        wait = 0.0
        interval = self.min_interval + extra
        if interval > 0 and self._last_start is not None:
            wait = self._last_start + interval - now
        cap = self.per_minute
        if cap > 0 and self._recent(now) >= cap:
            wait = max(wait, self._starts[-cap] + WINDOW - now)
        return wait

    async def pace(self, *, new_chat: bool = False) -> float:
        """Wait until a send may start: ``min_interval`` after the last start (for a ``new_chat`` send plus a random
        0.2-1.5 x ``newchat_jitter``), and under ``per_minute`` starts in the last 60 s; then for the gap after
        another account's send. Sends wait one at a time in arrival order (``asyncio.Lock`` is FIFO); a cancelled one leaves its place to the next. Returns the
        seconds waited."""
        started = self.clock()
        self._pacing += 1
        try:
            async with self._lock():
                scale = self.newchat_jitter if new_chat else 0.0
                extra = self.jitter(0.2, 1.5) * scale if scale > 0 else 0.0
                while (wait := self._wait_for(self.clock(), extra)) > 0:
                    await self.sleep(wait)  # settings are read again: a lowered interval takes effect at once
                async with ACROSS.turn():
                    while (wait := ACROSS.wait_for(self, self.clock())) > 0:
                        await self.sleep(wait)
                    now = self.clock()
                    self._last_start = now
                    ACROSS.started(self, now)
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
        self.jitter = random.uniform


TURNS = TurnLimiter()
