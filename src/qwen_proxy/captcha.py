"""Captcha detection, the slider auto-solver, and waiting for a human (spec §2.8).

Public API: CAPTCHA, CaptchaState, CHALLENGE_MARKERS, is_challenge, visible_captcha, wait_for_human, solve_attempts,
block_seconds, block_error, clear_block, look_again, LEAVES, AGAIN.

With ``QWEN_PROXY_CAPTCHA_SOLVE`` on, the baxia punish slider (Aliyun NoCaptcha, ``nc_<i>_n1z`` in the
``#baxia-dialog-content`` iframe) is dragged once with CDP mouse events, then left alone: on a pass the
page itself stores ``x5sec`` and resends the original request. Anything else, and any failed drag, goes
to the person as before. Only the slider handle is ever pressed; nothing is typed or clicked.

A hard block (nc.js verdict 300/69634, or the WAF block page) cannot be solved: every waiter, and every request
for ``QWEN_PROXY_BLOCK_BACKOFF`` seconds, fails at once with :class:`QwenBlocked` (503 + Retry-After).

With ``QWEN_PROXY_ROTATE_CAPTCHA`` on, a captcha that a turn of a group met outlives the requests that wait for it: one task
per account keeps it pending until it is solved (:meth:`CaptchaState.keep`), and a turn that another account can take
(:data:`LEAVES`) leaves it at once, or when the captcha is 3 minutes old.

Clients that give up and ask again meet the same captcha again and again: the window comes forward and the phone is alerted once
in 3 minutes, when that got through (:class:`_Way`); the sound plays whenever somebody waits.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import math
import random
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

from . import tab_state, waits
from .breaker import BREAKER
from .contracts import CaptchaSnapshot
from .errors import CaptchaRequired, QwenBlocked, QwenError
from .front_window import FRONT
from .settings import get_settings

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = [
    "CHALLENGE_MARKERS", "is_challenge", "CaptchaState", "CAPTCHA", "visible_captcha", "wait_for_human",
    "solve_attempts", "block_seconds", "block_error", "clear_block", "look_again", "LEAVES", "AGAIN",
]

log = logging.getLogger(__name__)

CaptchaKind = Literal["puzzle", "slider", "block"]

CHALLENGE_MARKERS: tuple[str, ...] = ("FAIL_SYS_USER_VALIDATE", "RGV587", "rgv587", "_____tmd_____", "aliyun_waf_aa")
_HEAD = 800

_POLL = 0.25
_KEEP_POLL = 2.0         # once nobody waits for the captcha any more
_BEEP_EVERY = 30.0
_FOCUS_TIMEOUT = 5.0
_BLOCK_CHECK = 2.0       # during the wait for a person, how often the slider is checked for a hard block
_TELL_EVERY = 180.0      # how often the person is told of the same captcha
_TELL_AGAIN = 15.0       # and when that did not get through

# Solver timing (seconds). _PACE scales every pause of the drag itself; tests shrink it.
_MAX_ATTEMPTS = 2
_WIDGET_WAIT = 8.0       # for the punish page to mount the slider
_VERDICT_WAIT = 10.0     # for nc.js to answer after the drag
_GONE_WAIT = 10.0        # after a pass, for baxia to close its dialog
_ESCALATION_WAIT = 3.0   # after a failed drag, for nc.js to show which harder challenge it chose
_SOLVE_POLL = 0.2
_PACE = 1.0
_OVERSHOOT = 1.0         # px past the end; nc.js clamps to the end, and a fractional clientX would fall short

# nc_pc.js onScaleReadyCallback: every non-zero analyze code escalates; none is a plain retry.
ESCALATIONS = {100: "click the characters", 200: "type the image code", 260: "pick the images", 300: "hard block"}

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
# in top-viewport CSS px, and checks that the handle is what is under it. A failed state carries the harder
# challenge nc.js went on to (nc_pc.js: #nc_<i>_clickCaptcha 100, #nc_<i>_imgCaptcha 200, #nc_<i>_cc's
# .nc-cc-body 260), once it shows; null before.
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
  const shown = (el) => { if (!el) return false; const st = (doc.defaultView || window).getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && (el.offsetWidth > 0 || el.offsetHeight > 0); };
  const escalation = shown(doc.querySelector('[id^="nc_"][id$="_clickCaptcha"]')) ? 100
    : shown(doc.querySelector('[id^="nc_"][id$="_imgCaptcha"]')) ? 200
    : doc.querySelector('[id^="nc_"][id$="_cc"] .nc-cc-body') ? 260 : null;
  let handle = null, index = null;
  for (const el of doc.querySelectorAll('[id^="nc_"][id$="_n1z"]')) {
    const m = /^nc_(\d+)_n1z$/.exec(el.id);
    if (m && el.offsetWidth > 0) { handle = el; index = m[1]; break; }
  }
  if (!handle) return escalation ? out('failed', {escalation}) : out('none');
  const track = doc.getElementById('nc_' + index + '_n1t');
  if (!track) return out('none', {index: +index});
  const cls = ' ' + (handle.className || '') + ' ';
  const parent = ' ' + ((handle.parentNode && handle.parentNode.className) || '') + ' ';
  const base = {index: +index, distance: track.offsetWidth - handle.offsetWidth, left: parseFloat(handle.style.left) || 0};
  if (cls.includes(' btn_ok ')) return out('passed', base);
  if (escalation || cls.includes(' btn_warn ') || parent.includes(' nc_err ')) return out('failed', Object.assign(base, {escalation}));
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


# Set by a turn that may go to another account (``server.moving``): asked with whether this request posted the turn, it
# says how the turn leaves a captcha: ``now``, ``wait``, or None when it stays. Not set: the request cannot move at all.
LEAVES: contextvars.ContextVar[Callable[[bool], str | None] | None] = contextvars.ContextVar("captcha_leaves", default=None)
# Awaited when the captcha is gone and the request goes out again: raises when the account may not have it any more.
AGAIN: contextvars.ContextVar[Callable[[], Awaitable[None]] | None] = contextvars.ContextVar("captcha_again", default=None)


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


def block_seconds() -> int:
    """``QWEN_PROXY_BLOCK_BACKOFF`` (read now): how long a hard block answers 503 at once; 0 = off."""
    try:
        return max(0, int(getattr(get_settings(), "block_backoff", 300)))
    except (TypeError, ValueError):
        return 300


class _Way:
    """One way to tell the person of a captcha, the window or the phone. Only what got through starts the long pause."""

    def __init__(self) -> None:
        self.which: tuple[Any, str] | None = None  # the captcha: its tab and kind
        self.late = False            # that one's time was over already
        self.at = 0.0
        self.reached = False
        self.task: asyncio.Future[Any] | None = None  # on its way

    def due(self, which: tuple[Any, str], late: bool, now: float, came: bool) -> bool:
        """``came``: a request just began to wait there. It tries again at once what failed, and tells once more of a captcha
        whose time is over since."""
        if which != self.which:
            return True
        if self.task is not None:
            return False
        if came and (not self.reached or (late and not self.late)):
            return True
        return not 0 <= now - self.at < (_TELL_EVERY if self.reached else _TELL_AGAIN)

    def start(self, task: asyncio.Future[Any] | None, now: float) -> None:
        """``task`` is True when it got through; None: there is nothing to send."""
        self.task, self.at, self.reached = task, now, task is None
        if task is not None:
            task.add_done_callback(self._over, context=contextvars.Context())

    def _over(self, task: asyncio.Future[Any]) -> None:
        if self.task is task:
            self.task = None
            if not task.cancelled() and task.exception() is None and task.result() is True:
                self.reached = True


class CaptchaState:
    """One account's view of a pending captcha, for ``/health``. :data:`CAPTCHA` is the default account's.

    Refcounted: several requests can wait on the same captcha; ``count`` grows
    only when the first one starts waiting, and the state clears when the last ends.
    The waiters share one auto-solve; ``attempts``/``solved``/``failed`` count drags,
    ``handed_to_human`` the captchas left to a person. ``tab`` counts captchas by how the Qwen tab was when
    they appeared; :meth:`block` starts a hard block, which :attr:`blocked` reports until it ends.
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
        self.tab = {"hidden": 0, "visible": 0, "unknown": 0}
        self.last_tab: dict[str, Any] | None = None
        self.blocks = 0
        self._block: dict[str, Any] | None = None
        self._block_page: CDPPage | None = None
        self._alert: asyncio.Future | None = None
        self._keeper: asyncio.Future[str] | None = None
        self._kept_on: CDPPage | None = None
        self._calls: asyncio.Event | None = None  # the keeper is to wake up
        self._attending = 0          # requests that wait for the person, as long as each of them may
        self._window, self._phone = _Way(), _Way()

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

    def hand_to_human(self) -> bool:
        """True only for the first manual handoff among all current waiters."""
        if self._handed:
            return False
        self._handed = True
        self.handed_to_human += 1
        return True

    @property
    def told(self) -> tuple[Any, str] | None:
        """The captcha the person was told of, until it is seen :meth:`gone`."""
        return self._window.which or self._phone.which

    def gone(self) -> None:
        """The captcha is no longer on the page: the next one is a new one."""
        self._window, self._phone = _Way(), _Way()

    @property
    def since(self) -> float | None:
        return self._since

    def remaining(self) -> float:
        """Seconds until the pending captcha has waited for a person as long as any request does."""
        return self._timeout - (self._clock() - self._since) if self._since is not None else 0.0

    def keep(self, page: CDPPage, kind: CaptchaKind, on_block: Callable[[], None] | None = None) -> None:
        """Keep the captcha pending until it is gone, whatever becomes of the requests."""
        if self.kept:
            return
        self._dismiss()  # its tab is gone, and it would end soon
        self.begin(self._timeout)
        self._kept_on, self._calls = page, asyncio.Event()
        keeper = self._keeper = contextvars.Context().run(asyncio.ensure_future, _keep(page, kind, self, on_block))

        def over(task: asyncio.Future[str]) -> None:
            if self._keeper is keeper:
                self._keeper = None
                self.end("cancelled" if task.cancelled() else "error" if task.exception() else task.result())

        keeper.add_done_callback(over)

    def forget(self) -> None:
        """The browser is closed: nobody can solve the captcha any more."""
        self.gone()
        self._dismiss()

    def _dismiss(self) -> None:
        keeper, self._keeper = self._keeper, None
        if keeper is not None:
            self.end("cancelled")
            with contextlib.suppress(RuntimeError):  # its loop is closed (tests)
                keeper.cancel()

    @property
    def kept(self) -> bool:
        """A keeper sounds and tells the person again, for everybody who waits."""
        return self._keeper is not None and not getattr(self._kept_on, "closed", False)

    @property
    def left_over(self) -> bool:
        """The captcha is only kept (:meth:`keep`): its time is over and nobody waits for it."""
        return self.kept and not self._attending and self.remaining() <= 0

    def attend(self) -> None:
        """A request waits for the person from now on, until :meth:`leave`: the keeper of a :attr:`left_over` captcha sounds
        again."""
        if self.left_over and self._calls is not None:
            self._calls.set()
        self._attending += 1

    def leave(self) -> None:
        self._attending -= 1

    async def until_solved(self, until: float) -> bool:
        """Wait for the person with everybody else: whether the pending captcha went before ``until`` (monotonic) and
        before :meth:`remaining` was over."""
        while self.pending and not self.blocked:
            if self.remaining() <= 0 or time.monotonic() >= until:
                return False
            await asyncio.sleep(_POLL)
        return not self.blocked

    def note_tab(self, tab: dict[str, Any] | None) -> None:
        hidden = tab_state.is_hidden(tab)
        self.tab["unknown" if hidden is None else "hidden" if hidden else "visible"] += 1
        self.last_tab = tab

    def block(self, seconds: float, code: str, detail: str | None = None, *, page: CDPPage | None = None) -> bool:
        """Start a hard block of ``seconds``; False when one is already in force (it is not lengthened)."""
        if self.blocked:
            return False
        now = self._clock()
        self._block = {"since": now, "until": now + seconds, "code": code, "detail": detail}
        self._block_page = page
        self.blocks += 1
        self.gone()
        return True

    def block_started_on(self, page: CDPPage) -> float | None:
        """Start time only for the attachment that actually saw this block, not another waiter."""
        if self._block_page is page and self._block is not None and self.blocked:
            return self._block["since"]
        return None

    def unblock(self) -> None:
        self._block = None
        self._block_page = None
        alert, self._alert = self._alert, None
        if alert is not None:
            alert.cancel()

    @property
    def blocked(self) -> bool:
        return self._block is not None and self._clock() < self._block["until"]

    def block_remaining(self) -> float:
        return max(0.0, self._block["until"] - self._clock()) if self.blocked and self._block else 0.0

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
            state="blocked" if self.blocked else "solving" if self.solving else "waiting" if self.pending else "none",
            blocked={**self._block, "remaining": round(self.block_remaining(), 1)} if self.blocked and self._block else None,
            blocks=self.blocks,
            tab=dict(self.tab),
            last_tab=self.last_tab,
        )
        snap["solver"] = {
            "enabled": solve_attempts() > 0, "solving": self.solving, "attempts": self.attempts,
            "solved": self.solved, "failed": self.failed, "handed_to_human": self.handed_to_human,
            "last": self.last_solve,
        }
        return snap


CAPTCHA = CaptchaState()


def _account(page: CDPPage) -> str:
    account = getattr(page, "account", None)
    return "default" if account is None else account.id


def _state(page: CDPPage) -> CaptchaState:
    """The captcha state of the account whose tab ``page`` is."""
    account = getattr(page, "account", None)
    return CAPTCHA if account is None else account.captcha


def _chrome(page: CDPPage) -> str:
    """For an error text. Only a caller that may use the added accounts ever waits in the tab of one."""
    account = getattr(page, "account", None)
    return "Chrome" if account is None else f"the Chrome of account {account.label}"


async def visible_captcha(page: CDPPage) -> CaptchaKind | None:
    """Which captcha the page shows right now, if any."""
    kind = await page.evaluate(_VISIBLE_JS, await_promise=False, timeout=10)
    return kind if kind in _KINDS else None


async def look_again(page: CDPPage) -> None:
    """Before a request goes out: nobody looks at a captcha that clients gave up on, so see whether it was solved since."""
    captcha = _state(page)
    told = captcha.told
    if told is None or (captcha.pending and not captcha.left_over):
        return
    with contextlib.suppress(Exception):  # a read only; the request goes on
        if await visible_captcha(page) is None and captcha.told is told:
            captcha.gone()


_raises: set[asyncio.Future[None]] = set()


async def _raise(page: CDPPage) -> None:
    from . import notify

    with contextlib.suppress(Exception):
        await asyncio.wait_for(notify.focus_chrome(page), _FOCUS_TIMEOUT)


def _tell(page: CDPPage, kind: CaptchaKind, captcha: CaptchaState, *, came: bool = False) -> None:
    """Bring the window forward and alert the phone, each when it is due (:meth:`_Way.due`), in tasks of their own: a client that
    leaves at once must not cut them off. ``came``: for a request that just began to wait."""
    from . import notify, phone_alert

    which = (getattr(page, "target_id", page), kind)  # a lost connection to the same tab changes nothing
    late, now = captcha.remaining() <= 0, captcha._clock()
    window, phone = captcha._window, captcha._phone
    if notify.focus_enabled():
        if window.due(which, late, now, came) or (came and window.task is None and FRONT.covered(page)):
            window.which, window.late = which, late
            task = contextvars.Context().run(asyncio.ensure_future, _raise(page))
            _raises.add(task)
            task.add_done_callback(_raises.discard)
            window.start(task, now)
        elif came:
            FRONT.claim(page)  # its window is there already, and keeps its place
    if kind != "block" and not captcha.blocked and phone.due(which, late, now, came):
        phone.which, phone.late = which, late
        phone.start(phone_alert.schedule(get_settings(), getattr(page, "account", None)), now)


async def _alert_loop() -> None:
    from . import notify

    while True:
        if notify.sound_enabled():
            notify.beep()
        await asyncio.sleep(_BEEP_EVERY)


def block_error(state: CaptchaState | None = None) -> QwenBlocked | None:
    """The error every request of an account gets while its hard block is in force; None when there is none.
    ``state`` defaults to the default account's."""
    state = state or CAPTCHA
    if not state.blocked or state._block is None:
        return None
    remaining = state.block_remaining()
    code = state._block["code"]
    what = "its block page" if code == "waf_nc_block" else f"verdict {code}"
    return QwenBlocked(f"Qwen is blocking requests from this browser for now (a hard block on its captcha, {what}); "
                       f"retry later, in about {math.ceil(remaining)} s", retry_after=remaining,
                       retry_at=state._block["until"], clock=state._clock)


def clear_block(why: str, state: CaptchaState | None = None) -> None:
    """End a hard block early (the Qwen tab was reloaded)."""
    state = state or CAPTCHA
    if state.blocked:
        log.info("captcha hard block cleared: %s; sending to Qwen again", why)
    state.unblock()


async def _block_alert(page: CDPPage) -> None:
    """While a hard block lasts: the browser to the front once, and the beep every ``_BEEP_EVERY`` s."""
    from . import notify

    if notify.focus_enabled():
        with contextlib.suppress(Exception):
            await asyncio.wait_for(notify.focus_chrome(page), _FOCUS_TIMEOUT)
    state = _state(page)
    while state.blocked:
        if notify.sound_enabled():
            notify.beep()
        await asyncio.sleep(_BEEP_EVERY)


async def _hard_block(page: CDPPage, kind: CaptchaKind) -> bool:
    """True when a hard block is in force, or the captcha on the page is one (which starts it)."""
    captcha = _state(page)
    if captcha.blocked:
        return True
    seconds = block_seconds()
    if not seconds or kind == "puzzle":
        return False
    detail = None
    if kind == "slider":
        try:
            state = await _probe(page, None)
        except Exception:  # a read only; the wait goes on
            return False
        if state.get("state") != "blocked":
            return False
        code, detail = "300", str(state.get("code") or "") or None
    else:
        code = "waf_nc_block"
    if captcha.block(seconds, code, detail, page=page):
        log.warning("captcha: Qwen hard-blocked it (%s%s); every request gets 503 at once for %d s, or until the "
                    "Qwen tab is reloaded", "its block page" if code == "waf_nc_block" else "verdict 300/69634",
                    f", error:{detail}" if detail else "", seconds)
        captcha._alert = asyncio.ensure_future(_block_alert(page))
        BREAKER.note(_account(page))
    return True


async def _note_tab(page: CDPPage, kind: CaptchaKind) -> None:
    tab = await tab_state.read(page)
    _state(page).note_tab(tab)
    log.info("captcha (%s) appeared: %s", kind, tab_state.describe(tab))


def _kept() -> bool:
    settings = get_settings()
    return bool(getattr(settings, "rotate", False)) and str(getattr(settings, "rotate_captcha", "never")).lower() != "never"


async def _keep(page: CDPPage, kind: CaptchaKind, captcha: CaptchaState, on_block: Callable[[], None] | None) -> str:
    """How the captcha ended. The sound goes on, and the person is told again when it is due, until the captcha's time is over and
    nobody waits any more."""
    calls, late = captcha._calls, False
    assert calls is not None
    alerts: asyncio.Task | None = None
    checked = time.monotonic()
    try:
        while True:
            try:
                if await visible_captcha(page) is None:
                    BREAKER.solved(_account(page))
                    captcha.gone()
                    return "solved"
                blocked = captcha.blocked
                if not blocked and time.monotonic() - checked >= _BLOCK_CHECK:
                    checked = time.monotonic()
                    blocked = await _hard_block(page, kind)
                if blocked:
                    if on_block is not None:
                        on_block()
                    return "blocked"
            except QwenError:
                if page.closed:
                    return "error"
            calls.clear()
            if captcha.left_over:
                if alerts is not None:
                    alerts.cancel()
                    alerts = None
            else:
                _tell(page, kind, captcha)
                if alerts is None:
                    alerts = asyncio.ensure_future(_alert_loop())
            if not late and captcha.remaining() <= 0:
                late = True
                log.warning("the captcha in the Chrome of account %s was not solved in time%s", _account(page), "" if BREAKER.open
                            else ": until it is, turns that another account can take go there at once")
            if alerts is not None:
                await asyncio.sleep(_POLL)
            else:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(calls.wait(), _KEEP_POLL)
    finally:
        if alerts is not None:
            alerts.cancel()


async def wait_for_human(page: CDPPage, *, appear_timeout: float = 5, timeout: float = 180, taken: bool | None = None,
                         on_block: Callable[[], None] | None = None) -> None:
    """Wait for the captcha to go: auto-solved when that is on and it is the slider, else by a person in Chrome.

    Raises CaptchaRequired when none appears or time runs out, QwenBlocked at once during a hard block, and CaptchaRequired
    when the turn leaves it to another account (:data:`LEAVES`). ``taken``: this request posted the turn, and whether Qwen
    may have it (None: it did not post it). Such a turn stays. ``on_block``: for a block that comes later.
    """
    from . import timing

    captcha = _state(page)
    blocked = block_error(captcha)
    if blocked is not None:
        raise blocked
    started = timing.clock()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + appear_timeout
    kind = await visible_captcha(page)
    while kind is None:
        if loop.time() >= deadline:
            raise _NoCaptchaAppeared("the WAF challenged the request but no captcha appeared in Chrome")
        await asyncio.sleep(_POLL)
        kind = await visible_captcha(page)

    first = not captcha.pending
    captcha.begin(timeout)
    outcome = "error"
    attends = False
    alerts: asyncio.Task | None = None
    try:
        if first:  # read before anything here brings the window forward
            await _note_tab(page, kind)
        deadline = loop.time() + timeout
        attempts = solve_attempts()
        if await _hard_block(page, kind):
            raise _blocked(captcha)
        if kind == "slider" and attempts:
            if await _auto_solve(page, attempts):
                outcome = "auto-solved"
                captcha.gone()
                return
            if await _hard_block(page, kind):
                raise _blocked(captcha)
        handed = captcha.hand_to_human()
        if handed:
            BREAKER.note(_account(page), "captcha")
        leaves = LEAVES.get() if _kept() else None
        how = leaves(taken is not None) if leaves is not None and not taken else None
        if leaves is not None:
            captcha.keep(page, kind, on_block)
            deadline = min(deadline, loop.time() + waits.person_left(moves=how is not None))
        if how is None:  # the person is all it has
            captcha.attend()
            attends = True
        if handed or how is None:
            _tell(page, kind, captcha, came=True)
        if how == "now":
            outcome = "left"
            raise CaptchaRequired(f"a {kind} captcha waits for you in {_chrome(page)}")
        if not captcha.kept:
            if captcha._window.task is not None:
                await asyncio.wait({captcha._window.task})  # the window first, then the sound
            alerts = asyncio.ensure_future(_alert_loop())
        checked = loop.time()
        while await visible_captcha(page) is not None:
            if captcha.blocked:  # another waiter saw it
                raise _blocked(captcha)
            if loop.time() - checked >= _BLOCK_CHECK:  # a person's drag can end in a block too
                checked = loop.time()
                if await _hard_block(page, kind):
                    raise _blocked(captcha)
            if loop.time() >= deadline or (how == "wait" and captcha.remaining() <= 0):
                outcome = "timeout"
                raise CaptchaRequired(f"a {kind} captcha is waiting in {_chrome(page)} and was not solved within {timeout:g} s")
            if not captcha.kept:
                _tell(page, kind, captcha)
            await asyncio.sleep(_POLL)
        outcome = "solved"
        captcha.gone()
        BREAKER.solved(_account(page))
    except QwenBlocked:
        outcome = "blocked"
        raise
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    finally:
        if alerts is not None:
            alerts.cancel()
        if attends:
            captcha.leave()
        captcha.end(outcome)
        timing.note_captcha(started)  # from the challenge on; a challenge that never showed a captcha is not counted


def _blocked(state: CaptchaState) -> QwenBlocked:
    error = block_error(state)
    # The block can only have ended in between when its whole backoff passed; that still answers like a block.
    return error if error is not None else QwenBlocked("Qwen blocked its captcha; retry later", retry_after=1)


# -- the slider auto-solver --------------------------------------------------------------


async def _auto_solve(page: CDPPage, attempts: int) -> bool:
    """True when the shared solve of this captcha got it closed. Waiters join the running one."""
    captcha = _state(page)
    task = captcha._solve
    if task is None or task.done():
        if captcha._drags >= attempts:
            return False
        task = captcha._solve = asyncio.ensure_future(_solve(page, attempts))
    # Shielded: a waiter that gives up must not cut a drag off with the button held.
    return await asyncio.shield(task) == "solved"


async def _solve(page: CDPPage, attempts: int) -> str:
    from . import notify

    captcha = _state(page)
    loop = asyncio.get_running_loop()
    result = "no_widget"
    try:
        if notify.focus_enabled() and FRONT.free(page):
            with contextlib.suppress(Exception):
                await page.send("Page.bringToFront", timeout=5)
        while captcha._drags < attempts:
            rng = random.Random()
            widget = await _find_widget(page, rng)
            if widget.get("state") != "ready":
                state = str(widget.get("state"))
                result = ("no_widget" if state == "none" else "blocked:300" if state == "blocked"
                          else _failed(widget) if state == "failed" else state if state == "gone" else f"skipped:{state}")
                if result != "gone":
                    log.warning("captcha auto-solve: no drag (%s)%s", _said(result),
                                "" if result.startswith("blocked") else "; leaving it to a person")
                break
            captcha._drags += 1
            began = loop.time()
            try:
                result = await _attempt(page, widget, rng)
            except Exception as exc:
                log.warning("captcha auto-solve: the drag failed: %s", exc)
                result = "error"
            captcha.record(result)
            log.warning("captcha auto-solve: %s (slider nc_%s, distance %d px, %.1f s)%s", _said(result), widget["index"],
                        widget["distance"], loop.time() - began,
                        "" if result == "solved" or result.startswith("blocked")
                        else "; leaving it to a person" if captcha._drags >= attempts else "")
            if result == "solved":
                captcha._drags = 0  # that widget is gone; a later one gets its own attempt
                break
            if result not in ("short", "failed"):   # only those leave a widget worth a second drag
                break
    except Exception as exc:
        log.warning("captcha auto-solve failed: %s; leaving it to a person", exc)
        result = "error"
    return result


def _failed(state: dict[str, Any]) -> str:
    """``escalated:<code>`` for the harder challenge nc.js went on to; ``failed`` while none shows."""
    code = state.get("escalation")
    return f"escalated:{code}" if code in ESCALATIONS else "failed"


def _said(result: str) -> str:
    """A solver result for the log: ``escalated:260 (pick the images)``."""
    _, _, code = result.partition(":")
    return f"{result} ({ESCALATIONS[int(code)]})" if code.isdigit() and int(code) in ESCALATIONS else result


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
        if kind == "blocked":
            return "blocked:300"
        if kind == "failed":
            return await _escalation(page, state)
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


async def _escalation(page: CDPPage, state: dict[str, Any]) -> str:
    """After nc.js said no: which harder challenge it shows (it loads it first), within ``_ESCALATION_WAIT``."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _ESCALATION_WAIT
    while not state.get("escalation") and loop.time() < deadline:
        await asyncio.sleep(_SOLVE_POLL)
        state = await _probe(page, None)
        if state.get("state") == "blocked":
            return "blocked:300"
    return _failed(state)
