"""Captcha detection, the slider auto-solver, and waiting for a human (spec §2.8).

Public API: CAPTCHA, CaptchaState, CHALLENGE_MARKERS, is_challenge, visible_captcha, wait_for_human, solve_attempts.

With ``QWEN_PROXY_CAPTCHA_SOLVE`` on, the baxia punish slider (Aliyun NoCaptcha, ``nc_<i>_n1z`` in the
``#baxia-dialog-content`` iframe) is dragged once with CDP mouse events, then left alone: on a pass the
page itself stores ``x5sec`` and resends the original request. Anything else, and any failed drag, goes
to the person as before. Only the slider handle is ever pressed; nothing is typed or clicked.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from .contracts import CaptchaSnapshot
from .errors import CaptchaRequired
from .settings import get_settings

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = [
    "CHALLENGE_MARKERS", "is_challenge", "CaptchaState", "CAPTCHA", "visible_captcha", "wait_for_human",
    "solve_attempts",
]

log = logging.getLogger(__name__)

CaptchaKind = Literal["puzzle", "slider", "block"]

CHALLENGE_MARKERS: tuple[str, ...] = ("FAIL_SYS_USER_VALIDATE", "RGV587", "rgv587", "_____tmd_____", "aliyun_waf_aa")
_HEAD = 800

_POLL = 0.25
_BEEP_EVERY = 30.0
_FOCUS_TIMEOUT = 5.0

# Solver timing (seconds). _PACE scales every pause of the drag itself; tests shrink it.
_MAX_ATTEMPTS = 2
_WIDGET_WAIT = 8.0       # for the punish page to mount the slider
_VERDICT_WAIT = 10.0     # for nc.js to answer after the drag
_GONE_WAIT = 10.0        # after a pass, for baxia to close its dialog
_SOLVE_POLL = 0.2
_PACE = 1.0
_OVERSHOOT = 1.0         # px past the end; nc.js clamps to the end, and a fractional clientX would fall short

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
  if (shown('#baxia-dialog-content') || shown('#baxia-nc-container')) return 'slider';
  if (shown('#waf_nc_block')) return 'block';
  return null;
})()"""
_KINDS = ("puzzle", "slider", "block")

# The NoCaptcha slider as nc.js renders it: in baxia's same-origin iframe, or (renderNC) in the page.
# A = null reads its state; A = {fx, fy} also measures the press point at that fraction of the handle,
# in top-viewport CSS px, and checks that the handle is what is under it.
_NC_JS = r"""((A) => {
  const out = (state, extra) => Object.assign({state}, extra || {});
  const frame = document.getElementById('baxia-dialog-content');
  let doc = null, host = null;
  if (frame && frame.tagName === 'IFRAME') {
    try { doc = frame.contentDocument; } catch (e) { return out('cross'); }
    if (!doc) return out('cross');
    host = frame;
  } else if (document.getElementById('baxia-nc-container')) {
    doc = document;
  }
  if (!doc) return out('none');
  const err = doc.querySelector('.errloading');
  if (err && /\(error:/.test(err.textContent || '')) {
    return out('blocked', {code: ((err.textContent || '').match(/\(error:([^)]*)\)/) || [])[1] || ''});
  }
  let handle = null, index = null;
  for (const el of doc.querySelectorAll('[id^="nc_"][id$="_n1z"]')) {
    const m = /^nc_(\d+)_n1z$/.exec(el.id);
    if (m && el.offsetWidth > 0) { handle = el; index = m[1]; break; }
  }
  if (!handle) return out('none');
  const track = doc.getElementById('nc_' + index + '_n1t');
  if (!track) return out('none', {index: +index});
  const cls = ' ' + (handle.className || '') + ' ';
  const parent = ' ' + ((handle.parentNode && handle.parentNode.className) || '') + ' ';
  const base = {index: +index, distance: track.offsetWidth - handle.offsetWidth, left: parseFloat(handle.style.left) || 0};
  if (cls.includes(' btn_ok ')) return out('passed', base);
  if (cls.includes(' btn_warn ') || parent.includes(' nc_err ')) return out('failed', base);
  if (!A) return out('waiting', base);
  if (base.left !== 0 || cls.includes(' button_move ') || base.distance < 20) return out('busy', base);
  let sx = 1, sy = 1, ox = 0, oy = 0;
  if (host) {
    const fr = host.getBoundingClientRect();
    sx = host.offsetWidth ? fr.width / host.offsetWidth : 1;
    sy = host.offsetHeight ? fr.height / host.offsetHeight : 1;
    ox = fr.left + host.clientLeft * sx;
    oy = fr.top + host.clientTop * sy;
  }
  const hr = handle.getBoundingClientRect();
  const ix = hr.left + hr.width * A.fx, iy = hr.top + hr.height * A.fy;
  const x = ox + ix * sx, y = oy + iy * sy;
  const top = document.elementFromPoint(x, y);
  const hit = host ? (top === host ? doc.elementFromPoint(ix, iy) : null) : top;
  if (!hit || !(hit === handle || handle.contains(hit))) return out('covered', base);
  return out('ready', Object.assign(base, {x, y, scale: sx}));
})(/*nc*/__ARGS__)"""


class _NoCaptchaAppeared(CaptchaRequired):
    """No captcha became visible within ``appear_timeout``."""


def is_challenge(body_head: str) -> bool:
    """True when the start of a response body is a WAF/baxia challenge instead of data."""
    head = body_head[:_HEAD]
    return any(marker in head for marker in CHALLENGE_MARKERS)


def solve_attempts() -> int:
    """Drags per captcha from ``QWEN_PROXY_CAPTCHA_SOLVE`` / ``_ATTEMPTS`` (read now); 0 = the solver is off."""
    cfg = get_settings()
    if not getattr(cfg, "captcha_solve", False):
        return 0
    try:
        wanted = int(getattr(cfg, "captcha_solve_attempts", 1))
    except (TypeError, ValueError):
        wanted = 1
    return max(1, min(_MAX_ATTEMPTS, wanted))


class CaptchaState:
    """Process-wide view of a pending captcha, for ``/health``.

    Refcounted: several requests can wait on the same captcha; ``count`` grows
    only when the first one starts waiting, and the state clears when the last ends.
    The waiters share one auto-solve; ``attempts``/``solved``/``failed`` count drags,
    ``handed_to_human`` the captchas left to a person.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._waiters = 0
        self._since: float | None = None
        self._timeout = 0.0
        self.count = 0
        self.last_outcome: str | None = None
        self.attempts = 0
        self.solved = 0
        self.failed = 0
        self.handed_to_human = 0
        self.last_solve: str | None = None
        self._drags = 0              # this captcha's
        self._handed = False
        self._solve: asyncio.Future | None = None

    def begin(self, timeout: float = 180) -> None:
        if self._waiters == 0:
            self._since = self._clock()
            self._timeout = timeout
            self.count += 1
            self._drags = 0
            self._handed = False
        self._waiters += 1

    def end(self, outcome: str) -> None:
        self.last_outcome = outcome
        if self._waiters == 0:
            return
        self._waiters -= 1
        if self._waiters == 0:
            self._since = None
            self._timeout = 0.0

    def hand_to_human(self) -> None:
        if not self._handed:
            self._handed = True
            self.handed_to_human += 1

    def record(self, result: str) -> None:
        self.attempts += 1
        self.last_solve = result
        if result == "solved":
            self.solved += 1
        else:
            self.failed += 1

    @property
    def pending(self) -> bool:
        return self._waiters > 0

    @property
    def solving(self) -> bool:
        """An auto-solve is running; nothing else may move the mouse in the tab meanwhile."""
        return self._solve is not None and not self._solve.done()

    def snapshot(self) -> CaptchaSnapshot:
        waited = max(0.0, self._clock() - self._since) if self._since is not None else 0.0
        snap = CaptchaSnapshot(
            pending=self.pending,
            since=self._since,
            waited=round(waited, 1),
            remaining=round(max(0.0, self._timeout - waited), 1) if self.pending else 0.0,
            count=self.count,
            last_outcome=self.last_outcome,
        )
        snap["solver"] = {
            "enabled": solve_attempts() > 0, "solving": self.solving, "attempts": self.attempts,
            "solved": self.solved, "failed": self.failed, "handed_to_human": self.handed_to_human,
            "last": self.last_solve,
        }
        return snap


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
    """Wait for the captcha to go: auto-solved when that is on and it is the slider, else by a person in Chrome.

    Raises CaptchaRequired when none appears or time runs out.
    """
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
        deadline = loop.time() + timeout
        attempts = solve_attempts()
        if kind == "slider" and attempts and await _auto_solve(page, attempts):
            outcome = "auto-solved"
            return
        CAPTCHA.hand_to_human()
        if notify.focus_enabled():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(notify.focus_chrome(page), _FOCUS_TIMEOUT)
        alerts = asyncio.ensure_future(_alert_loop())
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


# -- the slider auto-solver --------------------------------------------------------------


async def _auto_solve(page: CDPPage, attempts: int) -> bool:
    """True when the shared solve of this captcha got it closed. Waiters join the running one."""
    task = CAPTCHA._solve
    if task is None or task.done():
        if CAPTCHA._drags >= attempts:
            return False
        task = CAPTCHA._solve = asyncio.ensure_future(_solve(page, attempts))
    # Shielded: a waiter that gives up must not cut a drag off with the button held.
    return await asyncio.shield(task) == "solved"


async def _solve(page: CDPPage, attempts: int) -> str:
    from . import notify

    loop = asyncio.get_running_loop()
    result = "no_widget"
    try:
        if notify.focus_enabled():
            with contextlib.suppress(Exception):
                await page.send("Page.bringToFront", timeout=5)
        while CAPTCHA._drags < attempts:
            rng = random.Random()
            widget = await _find_widget(page, rng)
            if widget.get("state") != "ready":
                state = str(widget.get("state"))
                result = {"none": "no_widget"}.get(state, state if state in ("gone", "blocked", "failed") else f"skipped:{state}")
                if result != "gone":
                    log.warning("captcha auto-solve: no drag (%s); leaving it to a person", result)
                break
            CAPTCHA._drags += 1
            began = loop.time()
            try:
                result = await _attempt(page, widget, rng)
            except Exception as exc:
                log.warning("captcha auto-solve: the drag failed: %s", exc)
                result = "error"
            CAPTCHA.record(result)
            log.warning("captcha auto-solve: %s (slider nc_%s, distance %d px, %.1f s)%s", result, widget["index"],
                        widget["distance"], loop.time() - began,
                        "" if result == "solved" else "; leaving it to a person" if CAPTCHA._drags >= attempts else "")
            if result == "solved":
                CAPTCHA._drags = 0  # that widget is gone; a later one gets its own attempt
                break
            if result not in ("short", "failed"):   # only those leave a widget worth a second drag
                break
    except Exception as exc:
        log.warning("captcha auto-solve failed: %s; leaving it to a person", exc)
        result = "error"
    return result


async def _probe(page: CDPPage, args: dict[str, float] | None) -> dict[str, Any]:
    value = await page.evaluate(_NC_JS.replace("__ARGS__", json.dumps(args)), await_promise=False, timeout=10)
    return value if isinstance(value, dict) else {"state": "none"}


async def _find_widget(page: CDPPage, rng: random.Random) -> dict[str, Any]:
    """The slider ready to drag, measured; else the last state seen within ``_WIDGET_WAIT``."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _WIDGET_WAIT
    point = {"fx": round(rng.uniform(0.32, 0.68), 3), "fy": round(rng.uniform(0.3, 0.7), 3)}
    while True:
        if await visible_captcha(page) is None:
            return {"state": "gone"}
        widget = await _probe(page, point)
        state = widget.get("state")
        if state in ("ready", "blocked", "cross"):
            return widget
        if state == "passed":       # someone else got there first
            return {"state": "gone"}
        if loop.time() >= deadline:
            return widget
        await asyncio.sleep(_SOLVE_POLL)


def _drag_path(distance: float, rng: random.Random) -> list[tuple[float, float, float]]:
    """``(dx, dy, pause before)`` samples of a hand drag to ``distance``: quick, then a slow settle onto the end.

    ``dx`` never goes back and never passes ``distance``; the last sample is exactly at it.
    """
    steps = max(22, min(38, round(distance / 8) + rng.randint(-2, 3)))
    knee = distance * rng.uniform(0.86, 0.92)
    hesitate = rng.randint(steps // 3, 2 * steps // 3) if rng.random() < 0.6 else -1
    path: list[tuple[float, float, float]] = []
    dx = dy = 0.0
    for i in range(1, steps + 1):
        q = (i / steps) ** 0.8
        eased = q * q * (3 - 2 * q)
        dx = max(dx, min(knee, knee * eased + rng.uniform(-0.6, 0.6)))
        dy = max(-2.5, min(2.5, dy + rng.uniform(-0.7, 0.7)))
        pause = rng.uniform(0.024, 0.04) if i <= 3 else rng.uniform(0.008, 0.02)
        if i == hesitate:
            pause += rng.uniform(0.04, 0.09)
        path.append((round(dx, 1), round(dy, 1), pause))
    settle = rng.randint(6, 10)
    start = dx
    for i in range(1, settle + 1):
        eased = 1 - (1 - i / settle) ** 2.2
        dx = max(dx, min(distance, start + (distance - start) * eased))
        dy *= 0.6
        path.append((round(dx, 1), round(dy, 1), rng.uniform(0.02, 0.045)))
    path.append((round(distance, 1), 0.0, rng.uniform(0.02, 0.04)))
    return path


async def _mouse(page: CDPPage, kind: str, x: float, y: float, *, held: bool) -> None:
    params: dict[str, Any] = {"type": kind, "x": round(x, 1), "y": round(y, 1),
                              "button": "left" if held or kind == "mouseReleased" else "none",
                              "buttons": 1 if held else 0}
    if kind != "mouseMoved":
        params["clickCount"] = 1
    await page.send("Input.dispatchMouseEvent", params, timeout=5)


async def _pause(seconds: float) -> None:
    await asyncio.sleep(seconds * _PACE)


async def _attempt(page: CDPPage, widget: dict[str, Any], rng: random.Random) -> str:
    """One drag of the measured handle, then nc.js's verdict. Never anything but the handle is pressed."""
    x0, y0 = float(widget["x"]), float(widget["y"])
    scale = float(widget.get("scale") or 1)
    end = (float(widget["distance"]) + _OVERSHOOT) * scale
    ax, ay = x0 - rng.uniform(40, 120), y0 + rng.uniform(20, 70)
    approach = rng.randint(4, 8)
    for i in range(1, approach + 1):
        f = 1 - (1 - i / approach) ** 2
        await _mouse(page, "mouseMoved", ax + (x0 - ax) * f, ay + (y0 - ay) * f, held=False)
        await _pause(rng.uniform(0.012, 0.03))
    await _pause(rng.uniform(0.09, 0.25))
    pressed, at = False, (x0, y0)
    try:
        await _mouse(page, "mousePressed", x0, y0, held=True)
        pressed = True
        await _pause(rng.uniform(0.07, 0.18))
        for dx, dy, pause in _drag_path(end, rng):
            await _pause(pause)
            at = (x0 + dx, y0 + dy)
            await _mouse(page, "mouseMoved", *at, held=True)
        await _pause(rng.uniform(0.15, 0.35))
        await _mouse(page, "mouseReleased", *at, held=False)
        pressed = False
    finally:
        if pressed:
            with contextlib.suppress(Exception):
                await _mouse(page, "mouseReleased", *at, held=False)
    return await _verdict(page)


async def _verdict(page: CDPPage) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _VERDICT_WAIT
    while True:
        await asyncio.sleep(_SOLVE_POLL)
        state = await _probe(page, None)
        kind = state.get("state")
        if kind == "passed":
            return await _closed(page)
        if kind in ("failed", "blocked"):
            return str(kind)
        if kind == "waiting" and float(state.get("left") or 0) <= 0:
            return "short"            # released before the end: nc.js snapped the handle back
        if kind == "none" and await visible_captcha(page) is None:
            return "solved"
        if loop.time() >= deadline:
            return "timeout"


async def _closed(page: CDPPage) -> str:
    """After nc.js's pass: baxia closes the dialog and resends the request itself."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _GONE_WAIT
    while await visible_captcha(page) is not None:
        if loop.time() >= deadline:
            return "stuck"
        await asyncio.sleep(_SOLVE_POLL)
    return "solved"
