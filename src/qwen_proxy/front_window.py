"""Whose Chrome window is in front when several accounts need the person at once.

Public API: Front, FRONT.

The window that came first stays until its account no longer needs the person (solved, timed out, cancelled); then the next one
comes. A hard block, which nobody can solve now, never covers what can be solved and gives way to it. A click on "Show the
browser" raises its window at once, and that one is then the first, if the person can solve what it shows.

No request waits here: a window whose turn it is not is raised later, by a task that runs only while two accounts wait.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["Front", "FRONT"]

_POLL = 0.25
_FOCUS_TIMEOUT = 5.0
_NOBODY = object()


def _account(page: CDPPage) -> Any:
    return getattr(page, "account", None)  # None: the default one


def _need(page: CDPPage) -> int:
    """2: the person can solve what this window shows; 1: nobody can now; 0: nothing is open there."""
    from . import captcha, relogin

    if getattr(page, "closed", False):
        return 0
    state = captcha._state(page)
    # Pending is enough: every request that waits has its own time, and the last one ends it. A kept captcha has none.
    if relogin._state(page).waiting is not None or (state.pending and not state.blocked and not state.left_over):
        return 2
    return 1 if state.blocked or state.pending else 0


class Front:
    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        """Forget everything (tests)."""
        self._waiting: dict[Any, CDPPage] = {}  # account -> its page, first come first; the one in front too
        self._front: Any = _NOBODY
        self._last: Any = _NOBODY  # whose window came forward last, needed or not
        self._task: asyncio.Future[None] | None = None

    def claim(self, page: CDPPage, *, asked: bool = False) -> bool:
        """Whether the window of ``page`` may come to the front now; when not, it comes in its turn. ``asked``: a click."""
        account, need = _account(page), _need(page)
        if need:
            self._waiting[account] = page
        if asked and need == 2:
            self._front = account
        turn = self._turn()
        if turn is account:
            self._front = account
        if len(self._waiting) > 1 and not self._following():
            self._task = contextvars.Context().run(asyncio.ensure_future, self._follow())
        return asked or turn is account or turn is _NOBODY

    def free(self, page: CDPPage) -> bool:
        """Whether no other account's window has the person: for what brings a tab forward without needing one."""
        turn = self._turn()
        return turn is _NOBODY or turn is _account(page)

    def holds(self, page: CDPPage) -> bool:
        """Whether no other window took the front since ``page`` claimed it. Any thread may ask."""
        return self._front is _NOBODY or self._front is _account(page)

    def came(self, page: CDPPage) -> None:
        """The window of ``page`` came forward, in its turn or for a click: the person has been led there."""
        from . import captcha

        self._last, state = _account(page), captcha._state(page)
        state._window.at, state._window.reached = state._clock(), True

    def covered(self, page: CDPPage) -> bool:
        """Whether another account's window came forward since the one of ``page`` did."""
        return self._last is not _NOBODY and self._last is not _account(page)

    def _turn(self) -> Any:
        """Whose window should be in front: the one that is there, unless it is over or another one can be solved and it
        cannot, clicked for or not. That one had its time in front and does not come back."""
        needs = {account: need for account, page in self._waiting.items() if (need := _need(page))}
        most = max(needs.values(), default=0)
        if self._front not in needs or needs[self._front] < most:
            needs.pop(self._front, None)
            self._front = _NOBODY
        self._waiting = {account: self._waiting[account] for account in needs}
        if self._front is not _NOBODY or not needs:
            return self._front
        return next(account for account, need in needs.items() if need == most)

    def _following(self) -> bool:
        return self._task is not None and not self._task.done() and self._task.get_loop() is asyncio.get_running_loop()

    async def _follow(self) -> None:
        from . import notify

        while len(self._waiting) > 1 or self._turn() is not self._front:
            await asyncio.sleep(_POLL)
            turn = self._turn()
            if turn is _NOBODY or turn is self._front:
                continue
            self._front = turn
            for _ in range(2):  # once more when it fails; oftener would keep taking the focus from the person
                if self._turn() is not turn or not notify.focus_enabled() or await self._raised(turn) is not False:
                    break
                await asyncio.sleep(_POLL)

    async def _raised(self, account: Any) -> bool | None:
        from . import captcha, notify

        page = self._waiting[account]
        state, task = captcha._state(page), asyncio.ensure_future(notify.bring_forward(page))
        state._window.start(task, state._clock())  # a request that comes meanwhile starts no second one
        with contextlib.suppress(Exception):
            return await asyncio.wait_for(task, _FOCUS_TIMEOUT)
        return False


FRONT = Front()
