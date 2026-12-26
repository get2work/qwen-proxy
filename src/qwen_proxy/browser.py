"""BrowserTransport: contracts.Transport over CDP in a chat.qwen.ai tab (spec §2.2, §2.7).

Public API: BrowserTransport (also REFRESH_URL).

Every request runs as ``fetch()`` inside a real chat.qwen.ai tab, so Qwen's own
page signs it (baxia) and holds the cookies. All page-side work goes through one
small helper, ``window.__qpxCall(name, args)`` (non-enumerable, its state in a
closure), re-installed on demand because a navigation wipes it. Python starts a
fetch, then polls the page for its state.

The tab's own login (``localStorage.token``) is renewed BEFORE a request when it
is expired or close to it: a request sent with an expired token makes the SPA
reload itself, which loses the request. A request lost to a reload anyway is
sent once more if no answer had started (never a video, nor a POST that creates
or changes chats or projects). After a captcha, or two
lost requests within 5 min, requests are spaced QWEN_PROXY_BACKOFF s apart.

Like the site, no request to chat.qwen.ai starts before the page's anti-bot module (baxia, which signs
our in-page fetch) is ready, and each carries the headers the site's own client adds. While the tab is
open, a few mouse movements a minute keep baxia's behaviour log fed (QWEN_PROXY_ACTIVITY), never into a hidden
tab, and focus emulation keeps the page reporting focus. Every send records how the tab was (``tab_state``).
During a captcha hard block nothing is sent: requests fail at once with QwenBlocked.
A logged-out tab is logged back in by ``relogin`` (QWEN_PROXY_AUTO_LOGIN), when that is on.

An added account (``account_runtime``) has a transport of its own, with its own Chrome profile and port. Before its tab
is used, and again whenever the tab's login changes, Qwen is asked who is signed in: requests on another login, or on
one that another account has, are refused, and so are a tab nobody is signed in to (no request runs as a guest) and one
whose login Qwen does not say.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import itertools
import json
import logging
import math
import random
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, TypeVar
from urllib.parse import urlsplit

from . import accounts, captcha, cdp, tab_state, timing as timings, waits
from .account_runtime import DEFAULT_WEB, DefaultWeb, WebAccount
from .apikey import REFRESH_MARGIN, jwt_expiry, refusal_details, refusal_text
from .breaker import BREAKER
from .captcha import AGAIN, _NoCaptchaAppeared, block_error, clear_block, is_challenge, look_again, visible_captcha, wait_for_human
from .cdp import DEFAULT_PORT, CDPPage
from .contracts import (
    AUTHS_URL,
    MEMBER_HOST,
    QWEN_BASE_URL,
    ChatMode,
    HttpMethod,
    JsonDict,
    Login,
    RawResponse,
    TokenPair,
    TransportKind,
    entitlement_url,
    refuse_destructive,
    request_url,
)
from .errors import (
    AccountError,
    AccountNotSignedIn,
    AuthError,
    CaptchaRequired,
    ChromeNotRunning,
    ConnectionLost,
    InvalidRequest,
    KeyExpired,
    LoginUnchecked,
    QwenBlocked,
    QwenError,
    RateLimited,
    TransportError,
    UpstreamRejected,
    UpstreamTimeout,
    WafBlocked,
    WrongLogin,
)
from .relogin import relogin, remember, tagged_login, whose_login
from .settings import Settings, get_settings
from .sse import quota_in

__all__ = ["BrowserTransport", "REFRESH_URL", "RUNNING_ONLY"]

log = logging.getLogger(__name__)

REFRESH_URL = "https://auth.qwen.ai/api/v2/auths/refresh"
_REFRESH_PARAM = "qwen_proxy_refresh"
# Used until the page tells us its own FE version (the live SPA sent 0.3.65 on 2026-12-17).
_FE_VERSION = "0.3.65"
_HEAD = 800
# An open tab keeps its helper across proxy restarts; a new version makes it re-install.
_HELPER_VERSION = 4
# What Chrome answers when an evaluate races a navigation.
_NAVIGATION_ERRORS = ("navigated or closed", "context was destroyed", "Cannot find context")
_RELOGIN = "open the browser window of qwen-proxy and log in to chat.qwen.ai again"
# Chat and project management (new, rename, batch_delete, add_chat, create project...): such a
# request lost to a reload may already have been carried out, so it is never sent again.
_NO_RESEND = re.compile(r"/api/v\d+/(chats|projects)(/|$)")
# The page sends ``X-Accel-Buffering: no`` on these: the completion and its stop (FE 0.3.65 Kz callers).
_COMPLETIONS = re.compile(r"/api/v\d+/chat/completions(/stop)?")
_LOCALE = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

T = TypeVar("T")

# Deleting recorded chats must neither start a Chrome nor log back in, even after a wait.
RUNNING_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("running_only", default=False)

_HELPER_JS = r"""(() => {
  const S = {};
  let marked, tag;
  const loginTag = t => {
    if (marked !== t) { marked = t; tag = crypto.randomUUID(); }
    return t ? tag : null;
  };
  const b64 = (u8) => { let s = ''; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); };
  const unb64 = (t) => Uint8Array.from(atob(t), (c) => c.charCodeAt(0));
  const ops = {
    ready: () => document.readyState === 'complete' && typeof fetch === 'function',
    logged_in: () => !!localStorage.getItem('token'),
    token: () => localStorage.getItem('token'),
    login_tag: (a) => {
      const t = localStorage.getItem('token');
      return a.matches && !a.matches(t) ? null : loginTag(t);
    },
    set_token: (a) => { localStorage.setItem('token', a.token); return true; },
    version: () => { const m = document.documentElement.outerHTML.match(/qwen-chat-fe\/([\d.]+)\//); return m ? m[1] : null; },
    scroll: (a) => { window.scrollBy(0, a.dy); return true; },
    start: (a) => {
      const t = a.local_token && localStorage.getItem('token');
      const same = !a.owner_tag || loginTag(t) === a.owner_tag;
      if (a.require_owner && (!a.owner_tag || !same)) return false;
      const st = S[a.id] = {done: false, status: 0, ct: '', text: '', err: null, bufs: [], headers: {}, body: null, ctl: new AbortController()};
      const h = Object.assign({}, a.headers || {});
      if (t) h['Authorization'] = 'Bearer ' + t;
      if (a.refresh) { h['Timezone'] = new Date().toString().replace(/\s*\(.*\)\s*$/, ''); h['x-request-origin'] = location.origin; }
      const init = {method: a.method, headers: h, credentials: a.credentials || 'include', signal: st.ctl.signal};
      if (a.redirect) init.redirect = a.redirect;
      if (a.body_b64 != null) init.body = unb64(a.body_b64); else if (a.body != null) init.body = a.body;
      const big = () => { st.big = true; st.ctl.abort(); throw new Error('too_large'); };
      (async () => {
        try {
          const r = await fetch(a.url, init);
          st.status = r.status; st.ct = r.headers.get('content-type') || '';
          r.headers.forEach((v, k) => { st.headers[k] = v; });
          if (a.mode === 'stream') {
            const rd = r.body.getReader(); const dec = new TextDecoder();
            for (;;) { const x = await rd.read(); if (x.done) break; st.bufs.push(dec.decode(x.value, {stream: true})); }
            const tail = dec.decode(); if (tail) st.bufs.push(tail);
          } else if (a.mode === 'raw' && a.max != null) {
            if (+(r.headers.get('content-length') || 0) > a.max) big();
            const parts = []; let n = 0;
            const rd = r.body ? r.body.getReader() : null;
            for (;;) { if (!rd) break; const x = await rd.read(); if (x.done) break; n += x.value.length; if (n > a.max) big(); parts.push(x.value); }
            const u8 = new Uint8Array(n); let o = 0; for (const p of parts) { u8.set(p, o); o += p.length; }
            st.body = b64(u8);
          } else if (a.mode === 'raw') { st.body = b64(new Uint8Array(await r.arrayBuffer())); }
          else { st.text = await r.text(); }
        } catch (e) { st.err = st.big ? 'too_large' : st.ctl.signal.aborted ? 'aborted' : String((e && e.message) || e); }
        st.done = true;
      })();
      return same;
    },
    poll: (a) => { const st = S[a.id]; if (!st) return null;
      return st.done ? {done: true, status: st.status, ct: st.ct, text: st.text, err: st.err, headers: st.headers, body: st.body} : {done: false, status: st.status}; },
    drain: (a) => { const st = S[a.id]; if (!st) return null;
      return {done: st.done, status: st.status, ct: st.ct, err: st.err, chunk: st.bufs.splice(0).join('')}; },
    abort: (a) => { const st = S[a.id]; delete S[a.id]; if (st && !st.done) { try { st.ctl.abort(); } catch (e) {} } return true; },
    drop: (a) => { delete S[a.id]; return true; },
  };
  const call = (name, args) => ops[name](args || {});
  call.v = __QPX_VERSION__;
  try { delete window.__qpxState; } catch (e) {}
  Object.defineProperty(window, '__qpxCall', {value: call, configurable: true, enumerable: false, writable: false});
  return call;
})()""".replace("__QPX_VERSION__", str(_HELPER_VERSION))


# Read outside the helper, so a qwen-proxy of another version sharing the tab keeps its own helper (and requests).
LOCALE_JS = ("(() => ({la: localStorage.getItem('locale') || navigator.language || 'en-US', "
             "tz: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'}))()")
# chat.qwen.ai's X-DeviceId: the cna cookie, else its stored device id (FE 0.3.65 ST/xT).
DEVICE_JS = ("(() => { const c = document.cookie.split(';').map((x) => x.trim()).find((x) => x.startsWith('cna=')); "
             "let d = c ? c.slice(4) : ''; try { d = decodeURIComponent(d); } catch (e) {} "
             "return d.trim() || localStorage.getItem('qwen_chat_device_id') || ''; })()")
# The site's own gate before a protected call (FE 0.3.65 Pm(), awaited by Fm()): AWSC, baxia loaded and initialised,
# and a uid token. ``page`` (performance.timeOrigin) tells one page load from the next. Outside the helper, like LOCALE_JS.
# ``tab`` (tab_state.TAB_JS) rides along, so recording the tab at each send costs no round trip.
BAXIA_READY_JS = ("(() => { const load = performance.timeOrigin, tab = " + tab_state.TAB_JS + "; "
                  "try { const b = window.__baxia__, fy = b && b.getFYModule; "
                  "return {page: load, tab, ready: typeof (window.AWSC && window.AWSC.configFYEx) === 'function' "
                  "&& !!window.baxiaCommon && !!(b && b.baxiaPromptInit) && !!window.baxiaInitialized "
                  "&& !!(fy && fy.getUidToken && fy.getUidToken())}; } catch (e) { return {page: load, tab, ready: false}; } })()")
# One document, one read: the same load marker as the send gate, without its listeners or token checks.
_RECHECK_JS = ("(() => { const origin = location.origin; "
               "if (location.protocol !== 'https:' || window.origin !== origin) return null; "
               "const ready = document.readyState === 'complete' && typeof fetch === 'function'; "
               "if (!ready || origin !== " + json.dumps(QWEN_BASE_URL) + ") return null; "
               "return {origin, ready, page: performance.timeOrigin, verification: " + captcha._VISIBLE_JS +
               " !== null}; })()")
# The site's Accept-Language locale (its Kz()) and the UTC offset its Timezone header shows, read once per page load.
PAGE_ENV_JS = ("(() => ({locale: localStorage.getItem('locale') || navigator.language || 'en-US', "
               "offset: -new Date().getTimezoneOffset()}))()")
# A trusted focus event on the chat input, only when nothing else on the page has the focus.
FOCUS_JS = ("(() => { const t = document.querySelector('textarea'), a = document.activeElement; "
            "if (!t || (a && a !== document.body && a !== t)) return false; "
            "if (a === t) t.blur(); t.focus({preventScroll: true}); return true; })()")


def _valid_load(load: Any) -> bool:
    return type(load) in (int, float) and 0 < load < math.inf


def _expr(name: str, args: Mapping[str, Any] | None = None) -> str:
    # The /*qpx*/ marker separates the (constant) helper from the call, for logs and test fakes.
    installed = f"window.__qpxCall && window.__qpxCall.v === {_HELPER_VERSION}"
    return f"(({installed}) ? window.__qpxCall : {_HELPER_JS})(/*qpx*/{json.dumps(name)}, {json.dumps(args or {})})"


def _posting_again(why: Exception) -> None:
    """``stream`` posts its turn a second time: a send of its own in the record (``send_log``)."""
    send = timings.current().sending
    if send is not None:
        send.end(why)
        send.begin()


class WindowMissing(TransportError):
    """The Chrome that runs cannot show a person anything."""


class _PageLost(ConnectionLost):
    """The tab navigated or reloaded under a running request; ``answered``: a response had started."""

    def __init__(self, message: str, *, answered: bool) -> None:
        super().__init__(message)
        self.answered = answered


def _met(exc: QwenError, taken: bool | None) -> QwenError:
    """``exc`` of the request that posts a turn, with whether Qwen may have the turn: a challenge instead of an answer means
    that it does not, unless an earlier post was lost."""
    if taken is False and isinstance(exc, (CaptchaRequired, WafBlocked)):
        exc.taken = False
    return exc


def _navigated(exc: TransportError) -> bool:
    return not isinstance(exc, ConnectionLost) and any(m in exc.message for m in _NAVIGATION_ERRORS)


def _date_string(offset: int, now: float) -> str:
    """``new Date().toString()`` without its ``(zone name)``, as the site's Timezone header: ``Wed Dec 16 2026 15:11:03 GMT+0100``."""
    t = time.gmtime(now + offset * 60)
    sign, (hours, minutes) = "-" if offset < 0 else "+", divmod(abs(offset), 60)
    return (f"{_DAYS[t.tm_wday]} {_MONTHS[t.tm_mon - 1]} {t.tm_mday:02d} {t.tm_year} "
            f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d} GMT{sign}{hours:02d}{minutes:02d}")


def _local_offset() -> int:
    offset = time.localtime().tm_gmtoff
    return int(offset // 60) if offset is not None else 0


def _expiring(token: str) -> bool:
    expiry = jwt_expiry(token)
    return expiry is not None and expiry - time.time() <= REFRESH_MARGIN


def _is_video(payload: JsonDict) -> bool:
    messages = payload.get("messages")
    return any(isinstance(m, dict) and m.get("chat_type") == "t2v" for m in messages or [])


def _resendable(method: str, path: str) -> bool:
    return method == "GET" or not _NO_RESEND.match(urlsplit(path).path)


def _is_qwen(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == "qwen.ai" or host.endswith(".qwen.ai")


def _status_error(status: int, content_type: str, text: str) -> QwenError:
    snippet = text[:300].strip()
    quota = quota_in(text)
    if quota is not None:
        return quota
    if status == 429:
        return RateLimited(f"Qwen rate limit (HTTP 429): {snippet}", status=status)
    if status == 401:
        return AuthError(f"Qwen refused the login (HTTP 401): {snippet}", status=status)
    if "text/html" in content_type:
        return WafBlocked(f"WAF blocked the request (HTTP {status})", status=status, details=snippet)
    if 400 <= status < 500:
        return UpstreamRejected(f"HTTP {status}: {snippet}", status=status)
    return QwenError(f"HTTP {status}: {snippet}", status=status)


def _rejection(data: JsonDict, what: str) -> QwenError:
    quota = quota_in(str(data.get("raw") or "") or json.dumps(data))
    if quota is not None:
        return quota  # the account's or the model's limit, not a rejection another model could answer
    status = data.get("status")
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    code = str(inner.get("code") or "")
    message = inner.get("details") or inner.get("message") or str(data.get("raw") or "")[:300] or code or "success:false"
    text = f"{what} failed: {message}"
    if status == 401 or code.lower() == "unauthorized":
        return AuthError(text, status=status, details=data)
    if status == 429:
        return RateLimited(text, status=status, details=data)
    return UpstreamRejected(text, status=status, details=data)


class BrowserTransport:
    """Transport that runs every Qwen request inside a chat.qwen.ai tab (``kind == "browser"``).

    Chrome is found on ``port`` or launched with the ``QWEN_BROWSER_PROFILE``
    profile (default ``~/.qwen/browser-profile``, so an existing login carries
    over). A closed tab or a restarted Chrome is reconnected on the next call;
    only safe operations are retried after a lost connection. ``account``: the added
    account whose profile, login and state this is.
    """

    kind: TransportKind = "browser"

    # Timing, in seconds or poll ticks; tests shrink them per instance.
    _JSON_TICK = 0.15
    _JSON_TIMEOUT = 60.0
    _RAW_TIMEOUT = 300.0
    _STREAM_TICK = 0.1
    _IDLE_SECONDS = 60.0          # a stream with no bytes at all for this long (timing.clock) is given up
    _IDLE_AFTER_SOLVE = 15.0
    _CAPTCHA_EVERY = 5
    _MAX_SOLVES = 3
    _REFRESH_TIMEOUT = 30.0
    _READY_TIMEOUT = 20.0
    _WARMUP_PAUSE = 0.06
    _RENEW_EVERY = 30.0       # never renew the tab's login more often
    _TROUBLE_WINDOW = 300.0   # two lost requests within this start the back-off
    _SLOW_FOR = 300.0         # how long the back-off lasts
    _BAXIA_TIMEOUT = 10.0     # longest wait for the page's anti-bot module before a request
    _BAXIA_POLL = 0.2
    _ENV_EVERY = 3600.0       # the page's UTC offset is read again after this (a DST change)
    _ACTIVITY_OFF_CHECK = 30.0  # QWEN_PROXY_ACTIVITY=0: how often the setting is looked at again
    _ACTIVITY_RECHECK = 1.0   # a tick waits this long, again and again, while a request or a captcha runs

    def __init__(self, settings: Settings | None = None, *, port: int = DEFAULT_PORT,
                 account: WebAccount | None = None) -> None:
        self._settings = settings
        self.port = port
        self.account: DefaultWeb | WebAccount = account or DEFAULT_WEB
        self._who: tuple[str, str] | None = None         # (the tab's token, the email Qwen said it is)
        self._checked: tuple[str, int] | None = None     # (token, accounts.logins_version()) that passed the check
        self._who_lock = asyncio.Lock()
        self._last_owner: tuple[str, str] | None = None  # tab tag, login fingerprint
        self.deleting: contextvars.ContextVar[str | None] = contextvars.ContextVar("deleting", default=None)
        self._page: CDPPage | None = None
        self._proc: Any = None
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._version = _FE_VERSION
        self._announced = False
        self._ids = itertools.count(1)
        self._prefix = uuid.uuid4().hex[:6]
        self._renewed_at: float | None = None
        self._renew_failed: QwenError | None = None
        self._losses: list[float] = []
        self._slow_until = 0.0
        self._last_send = 0.0
        self._pace_lock = asyncio.Lock()
        self._unready_load: Any = None
        self._env_load: Any = None
        self._env_at = 0.0
        self._locale = "en-US"
        self._utc_offset: int | None = None
        self._busy = 0            # in-page requests running
        self._humans = 0          # captcha waits running
        self._activity: asyncio.Task | None = None
        self._closed = False      # set under _lock by close(): no activity tick starts after it
        self._pointer = (400, 300)
        self._sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep
        self._load: Any = None            # the page load the gate saw last
        self._tab: dict[str, Any] | None = None   # and how the tab was then
        self._last_input: float | None = None     # monotonic time of our last synthetic input
        self._focus_for: tuple[Any, Any] = (None, None)  # (page, load) focus emulation was sent for
        self._block_load: Any = None      # the page load a hard block came on; a reload ends the block
        self._block_generation: int | None = None

    def _cfg(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    @property
    def fe_version(self) -> str:
        """The ``version`` header value: the page's FE version, or a fallback before the page is read."""
        return self._version

    # -- connection -----------------------------------------------------------

    async def start(self) -> None:
        await self._ensure()

    async def running(self) -> bool:
        """Whether the account's Chrome runs: a request would not start one."""
        page = self._page
        return (page is not None and not page.closed) or await cdp.probe(self.port) is not None

    async def open_window(self) -> None:
        """Make sure that the account's Chrome runs with a window, whatever QWEN_BROWSER_HEADLESS says: somebody is to sign in
        there. One without a window is started anew when it is the proxy's own and does nothing now."""
        async with self._lock:
            info = await cdp.probe(self.port)
            if info is not None and cdp.has_window(info):
                return
            if self._closed:
                raise TransportError("the proxy's browser connection is closed")
            if info is not None and (self._proc is None or self._busy):
                raise WindowMissing("a Chrome without a window runs on the account's port")
            await self._drop_page()
            await asyncio.to_thread(self._stop_process)
            cfg = self._cfg()
            self._proc = await cdp.launch_chrome(port=self.port, profile=self.account.profile or cfg.browser_profile, headless=False,
                                                 executable=cfg.browser_choice)

    async def _ensure(self) -> CDPPage:
        self.account.check_usable()
        page = self._page
        if page is not None and not page.closed:
            return page
        async with self._lock:
            if self._page is not None and not self._page.closed:
                return self._page
            await self._drop_page()
            cfg = self._cfg()
            info = await cdp.probe(self.port)
            launched = info is None
            if launched and self._closed:  # by the shutdown: nobody would end this Chrome
                raise TransportError("the proxy's browser connection is closed")
            if launched and RUNNING_ONLY.get():
                raise ChromeNotRunning(f"the Chrome of account {self.account.label} is not running")
            if launched:
                log.info("no browser on DevTools port %s; launching one", self.port)
                self._stop_process()
                self._proc = await cdp.launch_chrome(
                    port=self.port, profile=self.account.profile or cfg.browser_profile, headless=cfg.browser_headless,
                    executable=cfg.browser_choice,
                )
                info = await cdp.probe(self.port)
            elif cfg.browser_choice and not self._announced:
                log.info("attaching to the browser already on port %s; QWEN_PROXY_BROWSER_PATH=%s is not used",
                         self.port, cfg.browser_choice)
            if not self._announced:
                self._announced = True
                log.info("using %s (DevTools port %s)", (info or {}).get("Browser") or "an unknown browser", self.port)
                if not launched:
                    log.info("tip: keep the chat.qwen.ai tab in a window of its own and do not minimise it: Chrome "
                             "slows down hidden tabs, and Qwen's anti-bot checks run in that tab")
            page = await CDPPage.attach(self.port)
            page.account = self.account if self.account.id is not None else None
            page.process = self._proc
            try:
                if "chat.qwen.ai" not in page.url:
                    await self._open_qwen(page)
                version = await self._call(page, "version")
                if isinstance(version, str) and version:
                    self._version = version
                await self._await_baxia(page)
            except BaseException:
                await page.close()
                raise
            self._page = page
            if not self._closed and (self._activity is None or self._activity.done()):
                self._activity = contextvars.Context().run(asyncio.ensure_future, self._keep_active())
            return page

    async def focus(self) -> bool:
        """Bring the browser window with the Qwen tab to the front (the dashboard's captcha button).

        False when no tab is open: this never launches a browser.
        """
        page = self._page
        if page is None or page.closed:
            return False
        from .notify import focus_chrome

        await focus_chrome(page, asked=True)
        return True

    async def recheck_captcha(self, current: Callable[[], bool]) -> str:
        """A dashboard click after a manual reload. Inspect only the already attached document."""
        page = self._page
        if self._closed or page is None or page.closed:
            return "unavailable"
        state, login = self.account.captcha, self.account.relogin
        if self._humans or state.pending or state.solving:
            return "verification"
        generation, waits, original = state.blocks, state.count, self._block_load
        if login.running or (state.blocked and state.block_started_on(page) is None):
            return "unavailable"
        try:
            # CDPPage.evaluate grants a user gesture. A status read must not.
            reply = await page.send("Runtime.evaluate", {
                "expression": _RECHECK_JS, "returnByValue": True, "userGesture": False,
            }, timeout=5)
            snapshot = reply["result"]["value"]
        except Exception:
            return "unavailable"
        if (not current() or self._closed or self._page is not page or page.closed or login.running
                or state is not self.account.captcha or state.blocks != generation or self._block_load != original
                or "exceptionDetails" in reply or not isinstance(snapshot, dict)
                or snapshot.get("origin") != QWEN_BASE_URL or snapshot.get("ready") is not True):
            return "unavailable"
        if self._humans or state.pending or state.solving or state.count != waits or snapshot.get("verification") is True:
            return "verification"
        load = snapshot.get("page")
        if snapshot.get("verification") is not False or not _valid_load(load):
            return "unavailable"
        if not state.blocked:
            return "clear"
        since = state.block_started_on(page)
        if since is None or self._block_generation != generation or not _valid_load(original):
            return "unavailable"
        # The last send gate can predate a reload onto the block page itself (see _recover).
        if load <= original or load <= since * 1000:
            return "cooldown"
        self._check_block_load(load)
        return "clear"

    async def _drop_page(self) -> None:
        page, self._page = self._page, None
        if page is not None:
            await page.close()

    async def _open_qwen(self, page: CDPPage) -> None:
        await page.send("Network.setCookie", {
            "name": "qwen_age_verification", "value": "passed", "domain": ".qwen.ai", "path": "/", "secure": True,
        })
        await page.send("Page.navigate", {"url": QWEN_BASE_URL + "/"})
        await self._wait_ready(page)
        await self._warm_up(page)

    async def _wait_ready(self, page: CDPPage) -> None:
        """Wait until the tab has loaded (after a navigation or reload); the helper re-installs itself."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._READY_TIMEOUT
        while True:
            with contextlib.suppress(TransportError):
                if await self._call(page, "ready", timeout=5):
                    return
            if page.closed:
                raise ConnectionLost("the chat.qwen.ai tab closed while loading")
            if loop.time() >= deadline:
                raise TransportError(f"chat.qwen.ai did not finish loading within {self._READY_TIMEOUT:g} s")
            await asyncio.sleep(0.2)

    async def _warm_up(self, page: CDPPage) -> None:
        # A fresh tab that fires API calls with no user activity is likelier to be challenged.
        for _ in range(10):
            await page.send("Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": random.randint(80, 900), "y": random.randint(80, 600),
            })
            self._last_input = time.monotonic()
            await asyncio.sleep(self._WARMUP_PAUSE)
        await self._call(page, "scroll", {"dy": 260})
        await asyncio.sleep(self._WARMUP_PAUSE)
        await self._call(page, "scroll", {"dy": -260})

    async def _await_baxia(self, page: CDPPage) -> None:
        """Wait, as the site does before a protected call, until the page's anti-bot module is ready.

        Polls :data:`BAXIA_READY_JS` every ``_BAXIA_POLL`` s for up to ``_BAXIA_TIMEOUT`` s. Never fails: a page
        load that does not get ready is logged once and not waited for again, and the request goes on.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._BAXIA_TIMEOUT
        self._tab = None
        while not page.closed:
            try:
                state = await page.evaluate(BAXIA_READY_JS, await_promise=False, timeout=5)
            except TransportError:
                state = None
            state = state if isinstance(state, dict) else {}
            load = state.get("page")
            self._load = load
            self._tab = state.get("tab") if isinstance(state.get("tab"), dict) else None
            if self._focus_for != (page, load):
                await self._emulate_focus(page, load)
            if load is not None and (load != self._env_load or time.monotonic() - self._env_at >= self._ENV_EVERY):
                await self._read_env(page, load)
            if state.get("ready") or (load is not None and load == self._unready_load):
                return
            if loop.time() >= deadline:
                self._unready_load = load
                log.warning("chat.qwen.ai's anti-bot module was not ready after %g s; sending the request anyway",
                            self._BAXIA_TIMEOUT)
                return
            await asyncio.sleep(self._BAXIA_POLL)

    async def _emulate_focus(self, page: CDPPage, load: Any) -> None:
        """Make the page see itself focused (``document.hasFocus()``, focus/blur), on every new attach and page load.
        Our session's setting only: it ends when the session closes, and does not change ``document.hidden``."""
        self._focus_for = (page, load)
        try:
            await page.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=5)
        except TransportError as exc:
            log.debug("focus emulation not set: %s", exc)

    def _note_tab(self, url: str) -> None:
        """The tab as the gate just read it, on the request's dashboard record and in the DEBUG log."""
        from .server.eventlog import note  # the dashboard's request summary, when a server request runs this

        tab = dict(self._tab or {})
        tab["tick_s"] = round(time.monotonic() - self._last_input, 1) if self._last_input is not None else None
        log.debug("sending %s: %s", urlsplit(url).path, tab_state.describe(tab))
        note(tab=tab)

    async def _read_env(self, page: CDPPage, load: Any) -> None:
        """The page's locale and UTC offset, for the Accept-Language and Timezone headers."""
        try:
            value = await page.evaluate(PAGE_ENV_JS, await_promise=False, timeout=5)
        except TransportError:
            return
        if not isinstance(value, dict):
            return
        self._env_load, self._env_at = load, time.monotonic()
        locale, offset = value.get("locale"), value.get("offset")
        if isinstance(locale, str) and _LOCALE.fullmatch(locale):
            self._locale = locale
        if isinstance(offset, (int, float)) and not isinstance(offset, bool) and abs(offset) < 24 * 60:
            self._utc_offset = int(offset)

    # -- keeping the behaviour log fed ----------------------------------------------

    def _activity_rate(self) -> int:
        return max(0, int(getattr(self._cfg(), "activity", 0) or 0))

    def _captcha_up(self) -> bool:
        # A stray mouse move during the auto-solver's drag (or a person's) breaks the drag.
        # The auto-login, too: it clicks. Its own state, as a request that gave up leaves it running.
        state = self.account.captcha
        return bool(self._humans or state.pending or state.solving or self.account.relogin.running or self.account.signing_in)

    async def _keep_active(self) -> None:
        """Until :meth:`close`: QWEN_PROXY_ACTIVITY mouse movements a minute over the tab, and a focus event
        about once a minute. Never a click or a key. A tick waits while a request, a captcha wait or an auto-solve
        runs (and stops a movement when one starts), skips a captcha another qwen-proxy waits on, and never opens
        or reconnects a tab."""
        ticks = 0
        while True:
            rate = self._activity_rate()
            await self._sleep(60.0 / rate * random.uniform(0.75, 1.25) if rate else self._ACTIVITY_OFF_CHECK)
            rate = self._activity_rate()
            if not rate:
                continue
            while self._busy or self._captcha_up():
                await self._sleep(self._ACTIVITY_RECHECK)
            page = self._page
            if page is None or page.closed:
                continue
            try:
                if await visible_captcha(page):
                    continue
                # A person cannot move the mouse in a hidden tab; the window state also covers a minimised one.
                tab = await tab_state.read(page)
                if tab_state.is_hidden(tab):
                    log.debug("activity tick skipped: %s", tab_state.describe(tab))
                    continue
                await self._move(page)
                if ticks % rate == 0 and not self._captcha_up():
                    await page.evaluate(FOCUS_JS, await_promise=False, timeout=5)
                ticks += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the next tick tries again
                log.debug("activity tick skipped: %s", exc)

    async def _move(self, page: CDPPage) -> None:
        """One short, slightly uneven mouse movement from where the last one ended."""
        (x0, y0), x1, y1 = self._pointer, random.randint(80, 900), random.randint(80, 600)
        steps = random.randint(4, 8)
        for i in range(1, steps + 1):
            if self._captcha_up():
                return
            jitter = 0 if i == steps else random.randint(-3, 3)
            point = (x0 + (x1 - x0) * i // steps + jitter, y0 + (y1 - y0) * i // steps + jitter)
            await page.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point[0], "y": point[1]})
            self._pointer = point
            self._last_input = time.monotonic()
            await self._sleep(random.uniform(0.02, 0.08))

    async def _retry_once(self, op: Callable[[], Awaitable[T]]) -> T:
        """Run a SAFE operation; after a lost connection reconnect and run it once more."""
        try:
            return await op()
        except ConnectionLost as exc:
            log.info("Chrome connection lost (%s); reconnecting", exc)
            await self._drop_page()
            return await op()

    def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            cdp._terminate(proc)

    async def close(self) -> None:
        self.account.captcha.forget()
        # Under the lock, so an attach still running cannot start a tick after this.
        async with self._lock:
            self._closed = True
            activity, self._activity = self._activity, None
            if activity is not None:
                activity.cancel()
                with contextlib.suppress(BaseException):
                    await activity
            await self._drop_page()
            if self._proc is not None:
                await asyncio.to_thread(self._stop_process)

    # -- page helper ------------------------------------------------------------

    async def _call(self, page: CDPPage, name: str, args: Mapping[str, Any] | None = None, *, timeout: float = 30) -> Any:
        return await page.evaluate(_expr(name, args), await_promise=False, timeout=timeout)

    def _new_id(self) -> str:
        return f"{self._prefix}-{next(self._ids)}"

    def _headers(self, token: str | None, path: str = "") -> dict[str, str]:
        """The headers chat.qwen.ai's own client sends (FE 0.3.65 Nz/Kz), new for every send. Never ``bx-ua``:
        baxia skips signing a request that already has it."""
        offset = self._utc_offset if self._utc_offset is not None else _local_offset()
        headers = {
            "content-type": "application/json", "source": "web", "version": self._version,
            "Accept": "application/json", "Accept-Language": f"{self._locale},{self._locale.split('-')[0]};q=0.9",
            "X-Request-Id": str(uuid.uuid4()), "Timezone": _date_string(offset, time.time()),
        }
        if _COMPLETIONS.fullmatch(urlsplit(path).path):
            headers["X-Accel-Buffering"] = "no"
        if path == AUTHS_URL:
            headers["x-request-origin"] = QWEN_BASE_URL
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _url(path: str) -> str:
        return path if path.startswith(("https://", "http://")) else QWEN_BASE_URL + path

    async def _human(self, page: CDPPage, *, seen: bool = False, taken: bool | None = None) -> None:
        """Wait for a person; ``seen`` = we already saw the captcha, so if it is gone now it was solved. ``taken``: for the
        request that posts a turn, whether Qwen may have it."""
        self._note_trouble("captcha")
        if self._cfg().browser_headless:
            BREAKER.note(self.account.id or accounts.DEFAULT, "captcha")
            raise _met(CaptchaRequired("the WAF wants a captcha, which headless Chrome cannot show; run once without headless and solve it"), taken)
        self._humans += 1
        try:
            with waits.person():
                await wait_for_human(page, appear_timeout=0.5 if seen else 5, taken=taken, on_block=self._note_block)
        except QwenBlocked as exc:
            self._note_block()
            raise _met(exc, taken)
        except _NoCaptchaAppeared as exc:
            if not seen:
                raise _met(exc, taken)
        except CaptchaRequired as exc:
            raise _met(exc, taken)
        finally:
            self._humans -= 1
        check = AGAIN.get()
        if check is not None and not taken:
            await check()

    def _note_block(self) -> None:
        self._block_load = self._load
        self._block_generation = self.account.captcha.blocks

    async def _run_request(
        self, page: CDPPage, args: dict[str, Any], *, timeout: float, captcha: bool = True, rid: str | None = None,
        before_send: Callable[[], Awaitable[None] | None] | None = None,
    ) -> dict[str, Any]:
        """Start an in-page fetch and poll until it completes; the page entry is always removed."""
        rid = rid or self._new_id()
        await self._start(page, {**args, "id": rid}, before_send)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        solves = ticks = 0
        done = answered = False
        self._busy += 1
        try:
            while True:
                await asyncio.sleep(self._JSON_TICK)
                state = await self._state(page, "poll", rid)
                if state is None:
                    raise _PageLost("the page lost the request (tab reloaded?)", answered=answered)
                answered = answered or bool(state.get("status"))
                if state.get("done"):
                    done = True
                    return state
                ticks += 1
                if captcha and ticks % self._CAPTCHA_EVERY == 0 and await visible_captcha(page):
                    solves += 1
                    if solves > self._MAX_SOLVES:
                        raise WafBlocked("the WAF keeps re-challenging after captcha solves")
                    if before_send is None:
                        await self._human(page, seen=True)
                    else:
                        # The page sends a parked request by itself once the captcha is solved: take it back first.
                        await self._call(page, "abort", {"id": rid}, timeout=5)
                        await self._human(page, seen=True)
                        rid = self._new_id()
                        await self._start(page, {**args, "id": rid}, before_send)
                    deadline = loop.time() + timeout
                    continue
                if loop.time() >= deadline:
                    raise UpstreamTimeout(f"no answer from {args['url']} within {timeout:g} s")
        finally:
            self._busy -= 1
            with contextlib.suppress(Exception):
                await self._call(page, "drop" if done else "abort", {"id": rid}, timeout=5)

    async def _start(self, page: CDPPage, args: dict[str, Any], before_send: Callable[[], Awaitable[None] | None] | None = None) -> None:
        from .chat_log import CREATOR, OWNER_WAIT

        # Every in-page request starts here, so the destructive-call guard cannot be bypassed.
        body = base64.b64decode(args["body_b64"]) if "body_b64" in args else args.get("body")
        url = str(request_url(args["method"], args["url"], body=body))
        if _is_qwen(url):
            # The page gets the URL already normalised; other hosts (signed OSS URLs) keep their exact bytes.
            args = {**args, "url": url}
            await self._check_block(page)
            await self._await_baxia(page)
            self._note_tab(url)
            await self._pace()
            await look_again(page)

        expected = self.deleting.get()
        creating = args.get("local_token") and url == QWEN_BASE_URL + "/api/v2/chats/new"
        if expected:
            owner, tag = await self._chat_owner(page)
            if owner != expected:
                raise WrongLogin("this is not the Qwen login that created the chat")
            self.account.check_usable()
            args.update(owner_tag=tag, require_owner=True)
        elif creating:
            CREATOR.set(None)
            with contextlib.suppress(Exception):  # unknown ownership never refuses an ordinary turn
                owner, tag = await asyncio.wait_for(self._chat_owner(page), OWNER_WAIT)
                args.update(owner_tag=tag)
                CREATOR.set(owner)
        if before_send is not None:
            guard = before_send()
            if guard is not None:
                await guard
                if expected:
                    self.account.check_usable()
        same = await self._call(page, "start", args)
        if same is not True:
            if expected:
                raise WrongLogin("the Qwen login changed before the request could be sent")
            if creating:
                CREATOR.set(None)

    async def _chat_owner(self, page: CDPPage) -> tuple[str, str]:
        """Ask Qwen after the waits. The helper compares the tag again in the same JS call that starts the fetch."""
        await self._call(page, "login_tag")  # install the helper also after a reload
        login, tag = await tagged_login(page)
        self._last_owner = None
        if login.status == 429:
            raise RateLimited("Qwen answered 429 checking the login", status=429)
        if login.state in ("none", "over"):
            raise AccountNotSignedIn(login.problem)
        if not login.email or not tag:
            raise LoginUnchecked(login.problem)
        owner = accounts._fingerprint(self.account.id or accounts.DEFAULT, login.email)
        self._last_owner = tag, owner
        if self.account.id is not None:
            known = await asyncio.to_thread(accounts.confirmed_login, self.account.id)
            if not known:
                raise LoginUnchecked("the account's login has not been confirmed")
            if known != owner:
                raise WrongLogin("another Qwen login is signed in in this Chrome")
        return owner, tag

    async def known_owner(self) -> str | None:
        """The last confirmed login if still in this tab. Never attach or ask Qwen for a list."""
        page, last = self._page, self._last_owner
        if page is not None and not page.closed:
            with contextlib.suppress(QwenError):
                if last and await self._call(page, "login_tag", timeout=2) == last[0]:
                    return last[1]
                who = self._who
                if who and await self._call(page, "token", timeout=2) == who[0]:
                    return accounts._fingerprint(self.account.id or accounts.DEFAULT, who[1])
        return None

    async def _check_block(self, page: CDPPage) -> None:
        """During a captcha hard block nothing goes to Qwen: raise QwenBlocked, unless the tab was reloaded since."""
        active = self.account.captcha
        if not active.blocked:
            return
        generation = active.blocks
        load = None
        if self._block_load is not None:
            with contextlib.suppress(TransportError):
                state = await page.evaluate(BAXIA_READY_JS, await_promise=False, timeout=5)
                if (isinstance(state, dict) and active is self.account.captcha and generation == active.blocks
                        and generation == self._block_generation and active.block_started_on(page) is not None
                        and page is self._page and not page.closed):
                    load = state.get("page")
        self._check_block_load(load)

    def _check_block_load(self, load: Any) -> None:
        # The cooldown may have elapsed or been replaced while DevTools was answering.
        error = block_error(self.account.captcha)
        if error is None:
            return
        if _valid_load(self._block_load) and _valid_load(load) and load != self._block_load:
            self._block_load = None
            self._block_generation = None
            clear_block("the Qwen tab was reloaded", self.account.captcha)
            return
        error.sent = False
        raise error

    async def _state(self, page: CDPPage, op: str, rid: str) -> Any:
        """``poll``/``drain`` of one request; None when the page no longer has it (it navigated)."""
        try:
            return await self._call(page, op, {"id": rid})
        except TransportError as exc:
            if _navigated(exc):
                return None
            raise

    # -- back-off, reloads, the tab's login -------------------------------------------

    async def _pace(self) -> None:
        """During a back-off, keep QWEN_PROXY_BACKOFF seconds between requests to Qwen."""
        async with self._pace_lock:
            gap = float(self._cfg().backoff or 0)
            wait = self._last_send + gap - time.monotonic()
            if time.monotonic() < self._slow_until and wait > 0:
                await asyncio.sleep(wait)
            self._last_send = time.monotonic()

    def _note_trouble(self, kind: str) -> None:
        """A captcha, or the second lost request within 5 min, slows requests down for 5 min."""
        now = time.monotonic()
        if kind == "lost":
            self._losses = [t for t in self._losses if now - t < self._TROUBLE_WINDOW] + [now]
            if len(self._losses) < 2:
                return
        gap = float(self._cfg().backoff or 0)
        if gap <= 0:
            return
        if now >= self._slow_until:
            why = "a captcha" if kind == "captcha" else "the chat.qwen.ai tab reloaded twice"
            log.warning("%s: spacing Qwen requests %g s apart for the next %g min", why, gap, self._SLOW_FOR / 60)
        self._slow_until = now + self._SLOW_FOR

    async def _recover(
        self, page: CDPPage, lost: _PageLost, what: str, *, refuse: str | None,
        error: type[TransportError] = TransportError, taken: bool | None = None,
    ) -> None:
        """After the tab reloaded under a request: wait for it (and a person, for a captcha).

        Returns when the request may be sent once more; ``refuse`` is why it may not (raised as ``error``).
        """
        self._note_trouble("lost")
        await self._wait_ready(page)
        if await visible_captcha(page):
            await self._human(page, seen=True, taken=taken)
        if lost.answered:
            refuse = "Qwen had already started answering"
        if refuse:
            raise error(f"{what}: the chat.qwen.ai tab reloaded while the request ran, and it was not "
                        f"sent again ({refuse}); check the browser window and try again")
        log.warning("%s: the chat.qwen.ai tab reloaded under the request; sending it once more", what)

    async def _check_login(self, page: CDPPage) -> None:
        """Before a request on the tab's own login: renew ``localStorage.token`` if it is (nearly) expired, and
        log a logged-out tab back in (QWEN_PROXY_AUTO_LOGIN; nothing when it is off or cooling down)."""
        token = await self._call(page, "token")
        if not token:
            await self._log_back_in(page)
        elif _expiring(str(token)):
            await self._renew_or_log_in(page)
        await self._check_who(page)

    async def _check_who(self, page: CDPPage) -> None:
        """An added account's tab must be signed in with that account's own login (``accounts.check_login``). The
        default account's login is never refused, only noted while there are added accounts to compare with it."""
        if not self.account.watches_login():
            return
        if self.account.id is not None:
            await self._compare_login(page)
            return
        with contextlib.suppress(TransportError, UpstreamTimeout):  # its request goes on, and reports a lost or hanging tab itself
            await self._compare_login(page)

    async def _compare_login(self, page: CDPPage) -> None:
        account, login = self.account, Login("none")
        async with self._who_lock:
            token = str(await self._call(page, "token") or "")
            if token and self._checked == (token, accounts.logins_version()):
                return
            if token and (self._who is None or self._who[0] != token):
                if account.captcha.blocked:  # nothing goes to Qwen then, not even this
                    if account.id is None:
                        return
                    await self._check_block(page)
                login = await whose_login(page)
                self._who = (token, login.email) if login.email else None
            if token and self._who is not None:
                account.switches.login_problem = None
                self._checked = (token, await account.check_login(self._who[1]))
                return
            if account.id is None:
                self._checked = (token, accounts.logins_version())  # not asked again for this token
                if token and account.switches.login_problem is None:
                    log.warning("default account: %s. Its chats go on, so it may be the check that fails and not the sign-in. "
                                "Until it works, added accounts can be refused, and one with the same login goes unnoticed",
                                login.problem)
                account.switches.login_problem = login.problem if token else None
                return
            raise self._no_login(account, login)

    @staticmethod
    def _no_login(account: WebAccount, login: Login) -> AccountError:
        account.switches.login_problem = login.problem
        if login.state in ("in", "unknown"):
            account.switches.logged_in = None
            error: AccountError = LoginUnchecked(
                f"account {account.label}: {login.problem}, so nothing was sent; its sign-in may be fine, and the next request "
                "asks again")
            error.said = "could not be checked"
            return error
        account.switches.logged_in = False
        text = (f"account {account.label}: {login.problem} in its Chrome; Sign in on the dashboard's Accounts page or "
                f"`qwen-proxy accounts login {account.id}` opens it")
        if login.state == "over":
            text += ", sign in again there"
            if login.problem == DEFAULT_WEB.switches.login_problem:
                text += ". Qwen says the same of the default account, so it may be the check that fails and not the sign-in"
        error = AccountNotSignedIn(text)
        error.said = "is not signed in"
        return error

    async def _log_back_in(self, page: CDPPage) -> bool:
        """True when the tab is logged in again (by ``relogin`` or a person it called)."""
        outcome = await relogin(page, headless=self._cfg().browser_headless)
        if outcome.ok:
            self._renewed_at = self._renew_failed = None
        return outcome.ok

    async def _renew_or_log_in(self, page: CDPPage) -> None:
        """:meth:`_renew`; when Qwen refuses it (the login is over), log back in, else raise its error."""
        try:
            await self._renew(page)
        except AuthError:
            if not await self._log_back_in(page):
                raise

    async def _renew(self, page: CDPPage) -> None:
        """Renew the tab's login the way the page does (its httpOnly ``refresh_token`` cookie).

        Single-flight, and at most once per ``_RENEW_EVERY`` s: within that, a still
        expired token raises the last failure instead of asking again.
        """
        async with self._refresh_lock:
            token = await self._call(page, "token")
            if not token or not _expiring(str(token)):
                return  # renewed meanwhile, or logged out
            now = time.monotonic()
            if self._renewed_at is not None and now - self._renewed_at < self._RENEW_EVERY:
                failed = self._renew_failed
                if failed is not None:
                    raise type(failed)(failed.message, status=failed.status)
                raise AuthError(f"the Chrome tab's Qwen login is still expired after a renewal; {_RELOGIN}")
            self._renewed_at, self._renew_failed = now, None
            try:
                state = await self._run_request(page, {
                    "url": REFRESH_URL, "method": "GET", "headers": {"source": "web", "Version": self._version},
                    "mode": "json", "credentials": "include", "refresh": True, "local_token": False,
                }, timeout=self._REFRESH_TIMEOUT, captcha=False)
                pair = _refresh_result(
                    state, None, "the Chrome tab's Qwen login expired and could not be renewed (HTTP {status}); " + _RELOGIN,
                )
            except (AuthError, CaptchaRequired) as exc:
                self._renew_failed = exc
                raise
            except QwenError as exc:
                self._renew_failed = AuthError(f"the Chrome tab's Qwen login expired and renewing it failed "
                                               f"({exc.message}); {_RELOGIN}")
                raise self._renew_failed from exc
            await self._call(page, "set_token", {"token": pair.access})
        log.info("renewed the Qwen login of the Chrome tab")

    # -- Transport ----------------------------------------------------------------

    async def fetch_json(
        self, path: str, payload: JsonDict | None = None, *, method: HttpMethod = "POST", token: str | None = None,
        before_send: Callable[[], Awaitable[None] | None] | None = None,
    ) -> JsonDict:
        refuse_destructive(method, path, payload if method != "GET" else None)
        op = lambda: self._fetch_json(path, payload, method, token, before_send)  # noqa: E731
        return await (self._retry_once(op) if method == "GET" else op())

    async def _fetch_json(self, path: str, payload: JsonDict | None, method: HttpMethod, token: str | None,
                          before_send: Callable[[], Awaitable[None] | None] | None = None) -> JsonDict:
        page = await self._ensure()
        args: dict[str, Any] = {
            "url": self._url(path), "method": method, "mode": "json", "local_token": token is None,
        }
        if payload is not None and method != "GET":
            args["body"] = json.dumps(payload, ensure_ascii=False)
        if path == AUTHS_URL:
            args["redirect"] = "error"  # none may carry the token to another host
        challenged = reloaded = False
        while True:
            if token is None and not RUNNING_ONLY.get():
                await self._check_login(page)
            args["headers"] = self._headers(token, path)
            try:
                state = await self._run_request(page, args, timeout=self._JSON_TIMEOUT, before_send=before_send)
            except _PageLost as lost:
                if not _resendable(method, path):
                    await self._recover(page, lost, path, error=ConnectionLost,
                                        refuse="it creates or changes chats or projects on Qwen, which may already have happened")
                await self._recover(page, lost, path, refuse="it was already sent twice" if reloaded else None)
                reloaded = True
                continue
            text = state.get("text") or ""
            status = int(state.get("status") or 0)
            if state.get("err") and not status:
                raise TransportError(f"in-page fetch of {path} failed: {state['err']}")
            if is_challenge(text):
                if challenged:
                    raise WafBlocked(f"{path}: the WAF challenged again after the captcha", status=status)
                # The WAF refused it before Qwen saw it, so sending again is safe.
                await self._human(page)
                challenged = True
                continue
            if status == 200:
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    return data
                if "text/html" in (state.get("ct") or ""):
                    raise WafBlocked(f"{path}: WAF answered with HTML", status=status, details=text[:300])
            return {"success": False, "status": status, "raw": text}

    async def locale(self) -> dict[str, str]:
        """The page's ``la`` (language) and ``tz`` (IANA time zone), as chat.qwen.ai puts them on its usage requests."""
        value = await (await self._ensure()).evaluate(LOCALE_JS, await_promise=False, timeout=10)
        return {k: str(value.get(k) or "") for k in ("la", "tz")} if isinstance(value, dict) else {"la": "en-US", "tz": "UTC"}

    async def fetch_entitlement(
        self, method: HttpMethod, url: str, payload: JsonDict | None = None, *, token: str | None = None,
    ) -> JsonDict:
        """One of Qwen's usage and reset-card requests (``contracts.ENTITLEMENT_CALLS`` only), sent from the page
        as chat.qwen.ai sends it: with its cookies, ``Authorization: Bearer`` (the page's login when ``token`` is
        None) and, to the member host, ``X-DeviceId``. Never sent twice. A 200 JSON object is returned as is; any
        other answer as ``{"success": False, "status": n, "raw": text, "body": <the JSON object or None>}``.
        """
        url = entitlement_url(method, url)
        page = await self._ensure()
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if urlsplit(url).hostname == MEMBER_HOST:
            device = await page.evaluate(DEVICE_JS, await_promise=False, timeout=10)
            if isinstance(device, str) and device:
                headers["X-DeviceId"] = device
        args: dict[str, Any] = {
            "url": url, "method": method, "headers": headers, "mode": "json", "credentials": "include",
            "local_token": token is None,
            # A redirect must never re-send a reset POST or carry the Bearer to another host.
            "redirect": "error",
        }
        if payload is not None and method != "GET":
            args["body"] = json.dumps(payload, ensure_ascii=False)
        if token is None:
            await self._check_login(page)
        where = urlsplit(url).path
        try:
            state = await self._run_request(page, args, timeout=self._JSON_TIMEOUT, captcha=False)
        except _PageLost:
            raise ConnectionLost(f"{where}: the chat.qwen.ai tab reloaded while the request ran; it was not sent again")
        text = state.get("text") or ""
        status = int(state.get("status") or 0)
        if state.get("err") and not status:
            raise TransportError(f"in-page fetch of {where} failed: {state['err']}")
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if status == 200 and isinstance(data, dict):
            return data
        return {"success": False, "status": status, "raw": text[:300], "body": data if isinstance(data, dict) else None}

    async def create_chat(
        self, *, model: str, chat_type: str, chat_mode: ChatMode, token: str | None, project_id: str | None,
    ) -> str:
        body = {
            "chatId": "", "models": [model], "project_id": project_id or "",
            "timestamp": int(time.time() * 1000), "chat_type": chat_type, "chat_mode": chat_mode,
        }
        data = await self.fetch_json("/api/v2/chats/new", body, token=token)
        inner = data.get("data")
        if data.get("success") and isinstance(inner, dict) and inner.get("id"):
            return str(inner["id"])
        raise _rejection(data, "create chat")

    async def stream(self, path: str, payload: JsonDict, *, token: str | None = None) -> AsyncIterator[str]:
        try:
            page = await self._ensure()
        except QwenError as exc:
            exc.posted = False
            raise
        args: dict[str, Any] = {
            "url": self._url(path), "method": "POST", "mode": "stream",
            "local_token": token is None, "body": json.dumps(payload, ensure_ascii=False),
        }
        video = _is_video(payload)
        resent = reloaded = False
        while True:
            if token is None:
                await self._check_login(page)
            rid = self._new_id()
            await self._start(page, {**args, "headers": self._headers(token, path), "id": rid})
            finished = resend = answered = False
            lost: _PageLost | None = None
            self._busy += 1
            try:
                held = ""
                checked = False
                idle = solves = 0
                limit = self._IDLE_SECONDS
                quiet = timings.clock()
                while True:
                    await asyncio.sleep(self._STREAM_TICK)
                    st = await self._state(page, "drain", rid)
                    if st is None:
                        raise _PageLost("the page lost the stream (tab reloaded?)", answered=answered)
                    chunk = st.get("chunk") or ""
                    got = bool(chunk)
                    status = int(st.get("status") or 0)
                    answered = answered or got or bool(status)
                    if st.get("done") and not status:
                        raise TransportError(f"in-page stream failed: {st.get('err') or 'no response'}")
                    if not checked:
                        held += chunk
                        decided = status and (st.get("done") or len(held) >= _HEAD or held.lstrip().startswith("data:"))
                        if decided:
                            if is_challenge(held):
                                if resent:
                                    raise _met(WafBlocked(f"{path}: the WAF challenged again after the captcha", status=status), reloaded)
                                resend = True
                                break
                            if status >= 400:
                                raise _met(_status_error(status, st.get("ct") or "", held), reloaded)
                            if "text/html" in (st.get("ct") or ""):
                                raise _met(WafBlocked(f"{path}: WAF answered with HTML", status=status, details=held[:300]), reloaded)
                            checked = True
                            chunk, held = held, ""
                        else:
                            chunk = ""
                    if chunk:
                        yield chunk
                    if st.get("done"):
                        if st.get("err"):
                            raise ConnectionLost(f"the stream broke: {st['err']}")
                        finished = True
                        return
                    if got:
                        idle = 0
                        quiet = timings.clock()
                        continue
                    idle += 1
                    if idle % self._CAPTCHA_EVERY == 0 and await visible_captcha(page):
                        solves += 1
                        if solves > self._MAX_SOLVES:
                            raise WafBlocked("the WAF keeps re-challenging after captcha solves")
                        # Parked behind the captcha: Qwen may already hold the message, so never re-send.
                        await self._human(page, seen=True, taken=True)
                        limit = self._IDLE_AFTER_SOLVE
                        idle = 0
                        quiet = timings.clock()
                        continue
                    if timings.clock() - quiet >= limit:
                        raise UpstreamTimeout(f"no data from Qwen for {limit:g} s")
            except _PageLost as exc:
                lost = exc
            finally:
                self._busy -= 1
                if not finished:
                    with contextlib.suppress(Exception):
                        await self._call(page, "abort", {"id": rid}, timeout=5)
                else:
                    with contextlib.suppress(Exception):
                        await self._call(page, "drop", {"id": rid}, timeout=5)
            if lost is not None:
                refuse = ("it was already sent twice" if reloaded
                          else "a video request may already be paid for" if video else None)
                await self._recover(page, lost, path.split("?", 1)[0], refuse=refuse, taken=True)
                reloaded = True
                _posting_again(lost)
                continue
            if resend:
                # Challenged before Qwen accepted it: solve, then send exactly once more.
                await self._human(page, taken=reloaded)
                resent = True
                _posting_again(CaptchaRequired("challenged before Qwen took it"))

    async def send_raw(
        self, method: HttpMethod, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None,
        max_bytes: int | None = None, follow_redirects: bool = True,
    ) -> RawResponse:
        page = await self._ensure()
        args: dict[str, Any] = {
            "url": self._url(url), "method": method, "headers": dict(headers or {}),
            "mode": "raw", "credentials": "omit", "local_token": False,
        }
        if body is not None:
            args["body_b64"] = base64.b64encode(body).decode("ascii")
        if max_bytes is not None:
            args["max"] = max_bytes
        if not follow_redirects:
            args["redirect"] = "error"
        state = await self._run_request(page, args, timeout=self._RAW_TIMEOUT, captcha=False)
        status = int(state.get("status") or 0)
        if state.get("err") == "too_large":
            raise InvalidRequest(f"{url.split('?', 1)[0]} is larger than {max_bytes} bytes")
        if state.get("err") and not follow_redirects and not status:
            raise TransportError(f"in-page {method} {url.split('?', 1)[0]} failed: {state['err']} "
                                 "(redirects are not followed for this URL; pass the final URL)")
        if state.get("err") or not status:
            raise TransportError(f"in-page {method} {url.split('?', 1)[0]} failed: {state.get('err') or 'no response'}")
        return RawResponse(status, dict(state.get("headers") or {}), base64.b64decode(state.get("body") or ""))

    async def logged_in(self, *, relogin: bool = False) -> bool:
        async def op() -> tuple[CDPPage, bool]:
            page = await self._ensure()
            return page, bool(await self._call(page, "logged_in"))

        page, logged_in = await self._retry_once(op)
        if not logged_in:
            if not relogin or not await self._log_back_in(page):
                return False
            await self._check_who(page)
            return True
        await self._check_who(page)
        if self.account.relogin.email is None:  # once: this runs before every new chat
            with contextlib.suppress(TransportError):
                await remember(page)
        return True

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        async with self._refresh_lock:
            async def open_session() -> CDPPage:
                return await CDPPage.connect((await self._ensure()).ws_url)

            session = await self._retry_once(open_session)
            nonce = uuid.uuid4().hex
            url = f"{REFRESH_URL}?{_REFRESH_PARAM}={nonce}"

            async def on_paused(params: dict) -> None:
                request = params.get("request") or {}
                cont: dict[str, Any] = {"requestId": params.get("requestId")}
                if request.get("method", "GET") == "GET" and nonce in request.get("url", ""):
                    # The refresh endpoint reads ONLY the httpOnly cookie, so ours replaces the page's.
                    pairs = [{"name": k, "value": v} for k, v in (request.get("headers") or {}).items() if k.lower() != "cookie"]
                    pairs.append({"name": "Cookie", "value": f"refresh_token={refresh_token}"})
                    cont["headers"] = pairs
                await session.send("Fetch.continueRequest", cont, timeout=10)

            unsubscribe = session.on_event("Fetch.requestPaused", on_paused)
            try:
                await session.send("Fetch.enable", {"patterns": [{"urlPattern": url, "requestStage": "Request"}]})
                state = await self._run_request(session, {
                    "url": url, "method": "GET", "headers": {"source": "web", "Version": self._version},
                    "mode": "json", "credentials": "omit", "refresh": True, "local_token": False,
                }, timeout=self._REFRESH_TIMEOUT, captcha=False, rid=nonce)
            finally:
                unsubscribe()
                with contextlib.suppress(Exception):
                    await session.send("Fetch.disable", timeout=5)
                await session.close()
        return _refresh_result(
            state, refresh_token, "the refresh token was refused (HTTP {status}); get a new API key with the bookmarklet on chat.qwen.ai",
        )

    async def renew_login(self) -> bool:
        """After a 401 without an API key: renew the tab's own login (spec §2.7).

        Re-reads ``localStorage.token``. A token that is still valid is simply used
        again (the page may have renewed it meanwhile); an expired one is renewed
        with :meth:`_renew` (the same single-flight, rate-limited path as before a request).
        """
        async def read() -> tuple[CDPPage, Any]:
            page = await self._ensure()
            return page, await self._call(page, "token")

        page, token = await self._retry_once(read)
        if not token:
            return await self._log_back_in(page)
        await self._renew_or_log_in(page)
        return True


def _refresh_result(state: dict[str, Any], refresh_token: str | None, refused: str) -> TokenPair:
    """The token pair from an in-page refresh fetch; ``refused`` (with ``{status}``) is the KeyExpired message."""
    text = state.get("text") or ""
    status = int(state.get("status") or 0)
    if state.get("err") and not status:
        raise TransportError(f"token refresh failed in the page: {state['err']}")
    if is_challenge(text):
        raise CaptchaRequired("auth.qwen.ai answered the refresh with a WAF challenge; open chat.qwen.ai in Chrome and retry")
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    inner = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
    if isinstance(data, dict) and data.get("success") and inner.get("access_token"):
        return TokenPair(str(inner["access_token"]), str(inner.get("refresh_token") or refresh_token or "") or None)
    said = refusal_details(data)
    raise KeyExpired(refused.format(status=f"{status}{refusal_text(said)}"), status=status, details=said)
