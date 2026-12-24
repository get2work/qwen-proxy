"""How long one client request may wait for something other than Qwen's answer: a person at a captcha, another account's
Chrome, the turn that finds out for the others, a summary. All of them take their time from the same clock.

Public API: WHOLE, STREAM, PERSON, MOVE, begin, go_on, left, out_of_time, answering, waiting, person, person_left.

A wait takes ``min(its own limit, left())``. The clock runs from the web turn's begin (:func:`go_on`), as Qwen Code may have had
the request before, and stands still while Qwen has the turn (:func:`answering`); a wait inside that time counts all the same
(:func:`waiting`). The wait for a person leaves :data:`MOVE`
of it, so that the turn can still go to another account afterwards.
"""

from __future__ import annotations

import contextlib
import contextvars
import math
import time
from collections.abc import Iterator

from .errors import AccountError

__all__ = ["WHOLE", "STREAM", "PERSON", "MOVE", "begin", "go_on", "left", "out_of_time", "answering", "waiting", "person", "person_left"]

WHOLE = 240.0  # an answer in one piece: the client hears nothing until it is there
STREAM = 420.0
PERSON = 180.0  # of these, for the person at captchas
MOVE = 60.0  # kept for the next account: its Chrome, its sign-in and the scout. PERSON + MOVE is all of WHOLE


class _Clock:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.until = time.monotonic() + seconds
        self.stopped: float | None = None
        self.person = 0.0

    def left(self) -> float:
        return self.until - (time.monotonic() if self.stopped is None else self.stopped)

    def stop(self) -> None:
        self.stopped = time.monotonic()

    def go_on(self) -> None:
        assert self.stopped is not None
        self.until += time.monotonic() - self.stopped
        self.stopped = None


_CLOCK: contextvars.ContextVar[_Clock | None] = contextvars.ContextVar("request_waits", default=None)


def begin(stream: bool, *, running: bool = True) -> None:
    """A client's request begins, in this context and the tasks it starts. Without ``running`` only :func:`waiting` counts
    until :func:`go_on`."""
    clock = _Clock(STREAM if stream else WHOLE)
    if not running:
        clock.stop()
    _CLOCK.set(clock)


def go_on() -> None:
    """From here on all of the request's time counts but :func:`answering`."""
    clock = _CLOCK.get()
    if clock is not None and clock.stopped is not None:
        clock.go_on()


def left() -> float:
    """Seconds the request may still wait; no limit outside a request."""
    clock = _CLOCK.get()
    return math.inf if clock is None else max(0.0, clock.left())


def out_of_time(what: str, said: str) -> AccountError:
    """There is no time left to do ``what``; ``said``: :attr:`QwenError.said`."""
    clock = _CLOCK.get()
    error = AccountError(f"no time left to {what}: the request has waited {clock.seconds if clock else 0:g} s, as long as it may")
    error.said = f"{said}: no time left"
    return error


@contextlib.contextmanager
def answering() -> Iterator[None]:
    """Qwen has the turn: this time does not count."""
    clock = _CLOCK.get()
    if clock is None or clock.stopped is not None:
        yield
        return
    clock.stop()
    try:
        yield
    finally:
        clock.go_on()


@contextlib.contextmanager
def waiting() -> Iterator[None]:
    """A wait inside :func:`answering`: it counts."""
    clock = _CLOCK.get()
    if clock is None or clock.stopped is None:
        yield
        return
    clock.go_on()
    try:
        yield
    finally:
        clock.stop()


@contextlib.contextmanager
def person() -> Iterator[None]:
    """:func:`waiting`, for the person at a captcha."""
    clock, began = _CLOCK.get(), time.monotonic()
    try:
        with waiting():
            yield
    finally:
        if clock is not None:
            clock.person += time.monotonic() - began


def person_left(moves: bool = True) -> float:
    """What is left of :data:`PERSON` and of the request's time, less :data:`MOVE` for a turn that can go on elsewhere. Read it
    before :func:`person` begins or in it: only finished waits are taken off."""
    clock = _CLOCK.get()
    return math.inf if clock is None else max(0.0, min(left() - (MOVE if moves else 0.0), PERSON - clock.person))
