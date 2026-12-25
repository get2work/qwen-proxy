"""The end of the server's process, although something hangs (a disk that does not answer).

Public API: within, ended, arm, serving, process_ends.

The interpreter waits for every ordinary thread before it exits, ``asyncio.to_thread``'s included, so one stuck write would
keep the process alive. What the shutdown writes runs on daemon threads instead (:func:`within`), and ``serve`` arms a last
resort for the threads of others (:func:`process_ends`).
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable
from typing import Any

__all__ = ["within", "ended", "arm", "serving", "process_ends"]

_POLL = 0.01
_server: object | None = None  # the run of ``serve`` this process is for


async def within(seconds: float, work: Callable[..., bool], *args: Any) -> bool:
    """Run ``work`` on a daemon thread: what it returns, or False when that takes longer than ``seconds``; then it goes on,
    or ends with the process."""
    done, results = threading.Event(), []

    def run() -> None:
        try:
            results.append(work(*args))
        finally:
            done.set()

    threading.Thread(target=run, name="shutdown", daemon=True).start()
    return await ended(done, seconds) and results == [True]


async def ended(done: threading.Event, seconds: float) -> bool:
    """Whether ``done`` is set within ``seconds``."""
    until = time.monotonic() + seconds
    while not done.is_set():
        if time.monotonic() >= until:
            return False
        await asyncio.sleep(_POLL)
    return True


def arm(on: bool) -> None:
    """While ``serve`` runs the server, the process is its own and the shutdown may end it; a program that only embeds the
    app, or goes on after ``serve``, is never ended."""
    global _server
    _server = object() if on else None


def serving() -> bool:
    """Whether ``serve`` runs the server of this process."""
    return _server is not None


def process_ends(seconds: float) -> None:
    """The shutdown is over: end the process in ``seconds`` when it has not ended by itself, for a thread is stuck."""
    server = _server
    if server is None:
        return

    def end() -> None:
        time.sleep(seconds)
        if _server is server:  # asyncio.run() still waits for a thread or a task
            os._exit(1)

    threading.Thread(target=end, name="process-end", daemon=True).start()
