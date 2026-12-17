"""Captcha detection and waiting for a human to solve it; never solves one (spec §2.8).

Public API: CAPTCHA, CaptchaState, CHALLENGE_MARKERS, is_challenge, visible_captcha, wait_for_human.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from .contracts import CaptchaSnapshot
from .errors import CaptchaRequired

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["CHALLENGE_MARKERS", "is_challenge", "CaptchaState", "CAPTCHA", "visible_captcha", "wait_for_human"]

CaptchaKind = Literal["puzzle", "slider", "block"]

CHALLENGE_MARKERS: tuple[str, ...] = ("FAIL_SYS_USER_VALIDATE", "RGV587", "rgv587", "_____tmd_____", "aliyun_waf_aa")
_HEAD = 800

_POLL = 0.25
_BEEP_EVERY = 30.0
_FOCUS_TIMEOUT = 5.0

# Selectors are Qwen's/Aliyun's and may change; only verifiable live (spec §15).
_VISIBLE_JS = """(() => {
  const shown = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  if (shown('#aliyunCaptcha-img')) return 'puzzle';
  if (shown('#baxia-dialog-content')) return 'slider';
  if (shown('#waf_nc_block')) return 'block';
  return null;
})()"""
_KINDS = ("puzzle", "slider", "block")


class _NoCaptchaAppeared(CaptchaRequired):
    """No captcha became visible within ``appear_timeout``."""


def is_challenge(body_head: str) -> bool:
    """True when the start of a response body is a WAF/baxia challenge instead of data."""
    head = body_head[:_HEAD]
    return any(marker in head for marker in CHALLENGE_MARKERS)


class CaptchaState:
    """Process-wide view of a pending captcha, for ``/health``.

    Refcounted: several requests can wait on the same captcha; ``count`` grows
    only when the first one starts waiting, and the state clears when the last ends.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._waiters = 0
        self._since: float | None = None
        self._timeout = 0.0
        self.count = 0
        self.last_outcome: str | None = None

    def begin(self, timeout: float = 180) -> None:
        if self._waiters == 0:
            self._since = self._clock()
            self._timeout = timeout
            self.count += 1
        self._waiters += 1

    def end(self, outcome: str) -> None:
        self.last_outcome = outcome
        if self._waiters == 0:
            return
        self._waiters -= 1
        if self._waiters == 0:
            self._since = None
            self._timeout = 0.0

    @property
    def pending(self) -> bool:
        return self._waiters > 0

    def snapshot(self) -> CaptchaSnapshot:
        waited = max(0.0, self._clock() - self._since) if self._since is not None else 0.0
        return CaptchaSnapshot(
            pending=self.pending,
            since=self._since,
            waited=round(waited, 1),
            remaining=round(max(0.0, self._timeout - waited), 1) if self.pending else 0.0,
            count=self.count,
            last_outcome=self.last_outcome,
        )


CAPTCHA = CaptchaState()


async def visible_captcha(page: CDPPage) -> CaptchaKind | None:
    """Which captcha the page shows right now, if any."""
    kind = await page.evaluate(_VISIBLE_JS, await_promise=False, timeout=10)
    return kind if kind in _KINDS else None


async def _alert_loop() -> None:
    from . import notify

    while True:
        if notify.sound_enabled():
            notify.beep()
        await asyncio.sleep(_BEEP_EVERY)


async def wait_for_human(page: CDPPage, *, appear_timeout: float = 5, timeout: float = 180) -> None:
    """Wait for a person to solve the captcha in Chrome. Raises CaptchaRequired when none appears or time runs out."""
    from . import notify, timing

    started = timing.clock()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + appear_timeout
    kind = await visible_captcha(page)
    while kind is None:
        if loop.time() >= deadline:
            raise _NoCaptchaAppeared("the WAF challenged the request but no captcha appeared in Chrome")
        await asyncio.sleep(_POLL)
        kind = await visible_captcha(page)

    CAPTCHA.begin(timeout)
    outcome = "error"
    alerts: asyncio.Task | None = None
    try:
        if notify.focus_enabled():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(notify.focus_chrome(page), _FOCUS_TIMEOUT)
        alerts = asyncio.ensure_future(_alert_loop())
        deadline = loop.time() + timeout
        while await visible_captcha(page) is not None:
            if loop.time() >= deadline:
                outcome = "timeout"
                raise CaptchaRequired(f"a {kind} captcha is waiting in Chrome and was not solved within {timeout:g} s")
            await asyncio.sleep(_POLL)
        outcome = "solved"
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        if alerts is not None:
            alerts.cancel()
        CAPTCHA.end(outcome)
        timing.note_captcha(started)  # from the challenge on; a challenge that never showed a captcha is not counted
