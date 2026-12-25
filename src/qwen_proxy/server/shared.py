"""What the turns of all requests share when they go to another account (``moving``): one start of its Chrome, one scout to
find out whether it is limited, and the wait for the person at a captcha.

Public API: STARTS, SCOUTS, Starts, Scouts, Scout, waiting_for_person, once_readable, health, clear.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, TypeVar

from .. import accounts, waits
from ..account_runtime import DEFAULT_WEB, RUNTIMES
from ..accounts import DEFAULT
from ..breaker import BREAKER
from ..errors import AccountError, AccountNotSignedIn, AccountsUnreadable, LoginUnchecked, QwenError
from ..rotation import Member, Trouble

__all__ = ["STARTS", "SCOUTS", "Starts", "Scouts", "Scout", "waiting_for_person", "once_readable", "health", "clear"]

T = TypeVar("T")

log = logging.getLogger("qwen_proxy.server")

START_SECONDS = 60.0  # how long turns wait for a start, from its beginning; it goes on for the next ones
AGAIN_SECONDS = 60.0  # an account whose start failed is not tried again for this long
SCOUT_SECONDS = 60.0  # the longest wait for another turn's first event
LOOK_SECONDS = 1.0  # how often they look whether the scout met a captcha, which it may wait at
GOOD_SECONDS = 600.0  # an account that answered this recently needs no scout


class _Start:
    def __init__(self, member: Member) -> None:
        self.member = member
        self.began = time.monotonic()
        self.waiting = 0
        self.task: asyncio.Future[None]

    def left(self) -> float:
        return self.began + START_SECONDS - time.monotonic()


class Starts:
    """The Chromes being started for turns that move. A start is nobody's own: it goes on when every turn has left it, and
    the server's shutdown ends it (:meth:`tasks`)."""

    def __init__(self) -> None:
        self._running: dict[str, _Start] = {}
        self._failed: dict[str, tuple[float, QwenError]] = {}

    def clear(self) -> None:
        self._running.clear()
        self._failed.clear()

    def tasks(self) -> list[asyncio.Future[None]]:
        return [start.task for start in self._running.values()]

    def trouble(self, member: Member) -> Trouble | None:
        """A start that takes too long, or failed a moment ago."""
        start = self._running.get(member.id)
        if start is not None and start.left() <= 0:
            return Trouble("not_running", _slow(member))
        until, error = self._failed.get(member.id, (0.0, None))
        return Trouble("not_running", error) if error is not None and time.monotonic() < until else None

    def forget(self, account_id: str) -> None:
        """The account can be tried again now: somebody just signed in there."""
        self._failed.pop(account_id, None)

    async def stop(self, account_id: str) -> None:
        """End a start of an account that is being removed."""
        start = self._running.get(account_id)
        if start is not None:
            start.task.cancel()
            await asyncio.wait({start.task})

    def failed(self, account_id: str) -> bool:
        return time.monotonic() < self._failed.get(account_id, (0.0, None))[0]

    def fail(self, member: Member, error: QwenError) -> None:
        self._failed[member.id] = time.monotonic() + AGAIN_SECONDS, error

    async def wait(self, member: Member, work: Callable[[Member], Awaitable[None]]) -> None:
        """Until ``work`` (start the account's Chrome, look who is signed in) is done, by whoever began it; an AccountError
        when it fails, takes longer than START_SECONDS, or the request has no time left (``waits``)."""
        if waits.left() <= 0:
            raise _too_late(member)
        start = self._running.get(member.id)
        if start is None:
            start = self._running[member.id] = _Start(member)
            # An empty context: the start is not part of the request that needs it first.
            start.task = contextvars.Context().run(asyncio.ensure_future, self._run(start, work))
            start.task.add_done_callback(self._ended(start))
        start.waiting += 1
        try:
            await asyncio.wait({start.task}, timeout=max(0.0, min(start.left(), waits.left())))
        finally:
            start.waiting -= 1
        if not start.task.done():
            raise _slow(member) if start.left() <= 0 else _too_late(member)
        if start.task.cancelled():
            raise AccountError(f"the start of account {member.label} was stopped")
        start.task.result()

    async def _run(self, start: _Start, work: Callable[[Member], Awaitable[None]]) -> None:
        member = start.member
        try:
            await work(member)
        except (AccountNotSignedIn, LoginUnchecked) as exc:
            log.warning("account %s cannot take turns over: %s", member.label, exc.message)
            raise
        except Exception as exc:
            said = exc.message if isinstance(exc, QwenError) else type(exc).__name__
            error = AccountError(f"the Chrome of account {member.label} could not be started: {said}")
            error.said = "could not be started"
            self.fail(member, error)
            log.warning("%s; it is tried again in %g s at the earliest", error.message, AGAIN_SECONDS)
            raise error from exc
        log.info("account %s is ready to take turns over (%.1f s)", member.label, time.monotonic() - start.began)

    def _ended(self, start: _Start) -> Callable[[asyncio.Future[None]], None]:
        def ended(task: asyncio.Future[None]) -> None:
            if self._running.get(start.member.id) is start:
                del self._running[start.member.id]
            if not task.cancelled():
                task.exception()  # nobody may be waiting any more

        return ended

    def health(self) -> list[dict[str, Any]]:
        return [{"account": s.member.id, "seconds": round(time.monotonic() - s.began, 1), "waiting": s.waiting}
                for s in self._running.values()]


def _slow(member: Member) -> AccountError:
    error = AccountError(f"the Chrome of account {member.label} is still starting after {START_SECONDS:g} s; a later turn can use it")
    error.said = "is still starting"
    return error


def _too_late(member: Member) -> AccountError:
    return waits.out_of_time(f"start {member.label}", "could not be started")


class Scout:
    """The turn that finds out for the others."""

    def __init__(self) -> None:
        self.done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.began = time.monotonic()
        self.waiting = 0


class Scouts:
    """When many turns meet a limit at once, one of them goes to an account that has not answered lately, and the others wait
    for its first event: ten turns that find the next account limited too cost one message, not ten."""

    def __init__(self) -> None:
        self._out: dict[tuple[str, str], Scout] = {}
        self._good: dict[tuple[str, str], float] = {}

    def clear(self) -> None:
        self._out.clear()
        self._good.clear()

    async def go(self, member: Member, model: str, look: Callable[[], Trouble | None]) -> Scout | None:
        """The turn may go to ``member``: as its scout, or (None) since it answers. Raises the error of the trouble
        (``look``) that a scout met there. :meth:`back` must follow for a scout, also one that leaves."""
        key, until = (member.id, model), time.monotonic() + SCOUT_SECONDS
        while time.monotonic() - self._good.get(key, -GOOD_SECONDS) >= GOOD_SECONDS:
            scout = self._out.get(key)
            if scout is None:
                scout = self._out[key] = Scout()
                return scout
            left = until - time.monotonic()
            if left <= 0:
                break  # it was not refused in all that time
            if waits.left() <= 0:
                raise waits.out_of_time(f"wait for another turn that asks {member.label}", "could not be asked")
            scout.waiting += 1
            try:
                await asyncio.wait({scout.done}, timeout=min(left, LOOK_SECONDS, waits.left()))
            finally:
                scout.waiting -= 1
            trouble = look()
            if trouble is not None:
                raise trouble.error
        return None

    def back(self, scout: Scout) -> None:
        """The scout's turn began to answer or left: the others go on, or one of them takes its place."""
        for key in [k for k, out in self._out.items() if out is scout]:
            del self._out[key]
        if not scout.done.done():
            scout.done.set_result(None)

    def good(self, account: str, model: str) -> None:
        self._good[account, model] = time.monotonic()

    def bad(self, account: str) -> None:
        for key in [k for k in self._good if k[0] == account]:
            del self._good[key]

    def health(self) -> list[dict[str, Any]]:
        return [{"account": account, "model": model, "seconds": round(time.monotonic() - s.began, 1), "waiting": s.waiting}
                for (account, model), s in self._out.items()]


STARTS = Starts()
SCOUTS = Scouts()
_waiting: Counter[str] = Counter()  # turns that wait for the person at an account's captcha before they are sent


@contextlib.contextmanager
def waiting_for_person(account: str) -> Iterator[None]:
    _waiting[account] += 1
    try:
        yield
    finally:
        _waiting[account] -= 1


async def once_readable(call: Callable[[], T]) -> T:
    """``call``, again while accounts.json is just being replaced (``accounts.load``)."""
    for pause in accounts.BUSY_WAITS:
        try:
            return call()
        except AccountsUnreadable as exc:
            if not exc.busy:
                raise
        await asyncio.sleep(pause)
    return call()


def health() -> dict[str, Any]:
    """The part of ``/health.rotation`` that says what is going on now."""
    captchas = [{"account": web.id or DEFAULT, "since": web.captcha.since, "remaining": round(max(0.0, web.captcha.remaining()), 1),
                 "waiting": _waiting[web.id or DEFAULT]}
                for web in (DEFAULT_WEB, *RUNTIMES._web.values()) if web.captcha.pending]
    return {"starting": STARTS.health(), "scouts": SCOUTS.health(), "captchas": captchas, "breaker": BREAKER.health()}


def clear() -> None:
    """Forget everything without ending it (tests)."""
    STARTS.clear()
    SCOUTS.clear()
    BREAKER.clear()
    _waiting.clear()
