"""The clock for ages and cooldowns that must not stand still while the computer sleeps.

Public API: age_clock.

``time.monotonic`` stops during sleep on macOS and Linux, so what was read last night counts as minutes old in the morning.
The wall clock goes on, but it can be set back. ``age_clock`` goes on and cannot be set. For how long to wait for something,
``time.monotonic`` stays right: a sleep must not use up a person's time.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from functools import partial

__all__ = ["age_clock"]

_WITH_SLEEP = {"darwin": "CLOCK_MONOTONIC_RAW", "linux": "CLOCK_BOOTTIME"}  # Windows' own monotonic clock goes on


def _pick(platform: str) -> Callable[[], float]:
    number = getattr(time, _WITH_SLEEP.get(platform, ""), None)
    if number is None:
        return time.monotonic
    clock = partial(time.clock_gettime, number)
    try:
        clock()
    except OSError:  # a kernel without it
        return time.monotonic
    return clock


age_clock = _pick(sys.platform)
