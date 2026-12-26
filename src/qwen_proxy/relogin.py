"""Logging the Chrome tab back in to chat.qwen.ai by itself (``QWEN_PROXY_AUTO_LOGIN``).

Public API: METHODS, Outcome, ReloginState, RELOGIN, check_method, check_setup, method_of, remember, whose_login,
relogin.

``google`` opens the login page (the logged-out chat page's "Log in", else ``/auth``), clicks "Continue with
Google" and lets the Google session already in the Chrome profile send the tab back: the site does a full-page
redirect (FE 0.3.65 ``window.location.href = <auth>/oauth/google/login?origin=...``); a popup is driven and closed
too. A Google account chooser is clicked: the account last seen logged in to Qwen, else the only one. Nothing is
ever typed on that path. ``password`` fills Qwen's OWN email/password form with ``QWEN_PROXY_LOGIN_EMAIL`` and
``QWEN_PROXY_LOGIN_PASSWORD`` and clicks "Log in"; the page hashes and sends it (baxia signs it). The password
goes only into that input of the Qwen page, and is never logged.

Anything else (a Google password, 2FA, consent or "not secure" page, a wrong password, a code step, a captcha,
a timeout) goes to the person as a captcha does: the window to the front, a beep, then a wait for the login.
At most one attempt per logout, then ``_COOLDOWN`` s with none; a password Qwen refused is not sent again until the
email or password changes. Both hold across restarts and processes: ``relogin_state.json`` next to the config file
keeps the time of the last attempt and a salted fingerprint of each refused email and password (never either).

An added account (``page.account``) has a state and a state file of its own, and only ``google``: the email and
password are the default account's.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from .captcha import visible_captcha
from .cdp import CDPPage
from .clocks import age_clock
from .contracts import AUTHS_URL, QWEN_BASE_URL, Login, read_login
from .errors import ConnectionLost, TransportError, UpstreamTimeout
from .front_window import FRONT
from .settings import config_file_path, get_settings

if TYPE_CHECKING:
    from .settings import Settings

__all__ = ["METHODS", "Outcome", "ReloginState", "RELOGIN", "check_method", "check_setup", "method_of", "remember",
           "whose_login", "tagged_login", "relogin"]

log = logging.getLogger(__name__)

METHODS = ("off", "google", "password")
Result = Literal["logged_in", "by_person", "already", "failed", "off", "cooldown", "no_credentials", "refused"]

# Seconds; read at use, so tests can shorten them.
_COOLDOWN = 600.0        # after an attempt ends, logouts in this window get none
_FLOW_TIMEOUT = 30.0     # from the click on "Continue with Google" / "Log in" to the token
_PAGE_WAIT = 10.0        # for the login page to show what is clicked next
_HAND_OFF_WAIT = 180.0   # for the person, as a captcha
_BEEP_EVERY = 30.0
_FOCUS_TIMEOUT = 5.0
_POLL = 0.25
_ASK_TIMEOUT = 15.0      # for Qwen's answer whose login it is; _AUTH_JS gives up a little earlier
_KEEP_REFUSED = 20      # fingerprints kept in the state file
_ROUNDS = 100_000       # PBKDF2 rounds of a fingerprint

# Selectors are chat.qwen.ai's (FE 0.3.65 index-DphWv-mZ.js, toast from qwen-chat-components-vendor) and Google's;
# Google's are not confirmed. A = {op: 'probe'} reads the page; 'point' scrolls a target into view and measures it,
# 'focus' focuses and selects an input, 'filled' counts its characters. Never returns an input's value.
_PAGE_JS = r"""((A) => {
  const shown = (el) => { if (!el || !el.isConnected) return false; const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const text = (el) => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const all = (sel) => [...document.querySelectorAll(sel)].filter(shown);
  const byText = (sel, re) => all(sel).find((el) => re.test(text(el))) || null;
  const find = {
    google: () => byText('.qwenchat-auth-pc-other-login-button', /google/i)
      || byText('button, [role="button"]', /^(continue|sign in|log in|login) with google$/i),
    login: () => byText('.auth-buttons button', /^(log ?in|sign ?in)$/i) || byText('button', /^(log ?in|sign ?in)$/i),
    to_password: () => byText('.qwenchat-email-otp-panel-return button', /password/i)
      || byText('button', /^log in with a password$/i),
    submit: () => all('.qwenchat-auth-pc-submit-button')[0] || all('form button[type="submit"]')[0] || null,
    email: () => all('input[name="email"]')[0] || null,
    password: () => all('input[name="password"]')[0] || all('input[type="password"]')[0] || null,
  };
  const accounts = () => {
    const seen = new Map();
    for (const el of all('[data-identifier], [data-email]')) {
      const e = (el.getAttribute('data-identifier') || el.getAttribute('data-email') || '').trim().toLowerCase();
      if (e.includes('@') && !seen.has(e)) seen.set(e, el);
    }
    if (!seen.size && A.email) {
      const rows = all('[role="link"], [role="button"], li').filter((x) => text(x).toLowerCase().split(' ').includes(A.email));
      if (rows.length) seen.set(A.email, rows[rows.length - 1]);
    }
    return seen;
  };
  if (A.op === 'point') {
    const el = A.target === 'account' ? accounts().get(A.email) : find[A.target]();
    if (!el) return null;
    el.scrollIntoView({block: 'center', inline: 'center'});
    const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const hit = document.elementFromPoint(x, y);
    return {x, y, hit: !!hit && (hit === el || el.contains(hit) || hit.contains(el))};
  }
  if (A.op === 'focus') {
    const el = find[A.target]();
    if (!el || el.disabled || el.readOnly) return false;
    el.focus();
    try { el.select(); } catch (e) {}
    return document.activeElement === el;
  }
  if (A.op === 'filled') { const el = find[A.target](); return el ? el.value.length : -1; }
  let token = false;
  try { token = !!localStorage.getItem('token'); } catch (e) {}
  const toast = all('.qwen-chat-v2-toast-error')[0];
  return {
    host: location.hostname, path: location.pathname, ready: document.readyState === 'complete', token,
    google: !!find.google(), login: !!find.login(), to_password: !!find.to_password(),
    form: !!(find.email() && find.password() && find.submit()),
    code: all('.qwenchat-verification-code-input, input[autocomplete="one-time-code"]').length > 0,
    error: toast ? text(toast).slice(0, 200) : null,
    confirm: all('.qwenchat-auth-pc-callback-button, .qwenchat-auth-mobile-oauth-button').length > 0,
    accounts: [...accounts().keys()],
    password_field: all('input[type="password"]').length > 0,
    insecure: /may not be secure|couldn.t sign you in/i.test(document.body ? text(document.body).slice(0, 4000) : ''),
  };
})(/*relogin*/__ARGS__)"""

# The auth check (client.logged_in asks the same for an API key), from the page with its token and the site's headers (FE 0.3.74
# V0). Only what read_login needs leaves the page. A redirect must not carry the token to another host.
_AUTH_JS = r"""(async () => {
  let t = null;
  try { t = localStorage.getItem('token'); } catch (e) {}
  if (!t) return {token: false};
  try {
    const tag = window.__qpxCall?.v >= 4 ? window.__qpxCall('login_tag', {matches: x => x === t}) : null;
    const v = document.documentElement.outerHTML.match(/qwen-chat-fe\/([\d.]+)\//);
    const r = await fetch(__URL__, {credentials: 'include', redirect: 'error', headers: {
      Authorization: 'Bearer ' + t, Accept: 'application/json', source: 'web', ...(v ? {Version: v[1]} : {}),
      Timezone: new Date().toString().replace(/\s*\(.*\)\s*$/, ''), 'X-Request-Id': crypto.randomUUID(),
      'x-request-origin': location.origin}, signal: AbortSignal.timeout(13000)});
    const d = await r.json().catch(() => null) || {};
    const u = d.data && typeof d.data === 'object' ? d.data : d;
    return {token: true, tag, status: r.status, answer: {success: d.success, data: {id: !!u.id, email: u.email, code: u.code}}};
  } catch (e) { return {token: true, status: null, answer: {}}; }
})()""".replace("__URL__", json.dumps(AUTHS_URL))

_CONSENT_PATHS = ("/consent", "/oauth/id", "/oauth/legacy")


@dataclass(frozen=True)
class Outcome:
    """What :func:`relogin` did. ``ok``: the tab is logged in now (send once more)."""

    result: Result
    method: str = "off"
    reason: str | None = None       # why it went to the person, or why nothing was tried

    @property
    def ok(self) -> bool:
        return self.result in ("logged_in", "by_person", "already")


class _Stop(Exception):
    """The automated part ends here; ``reason`` is what the person is told."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ReloginState:
    """The Qwen account last seen logged in, the cooldown, the attempt running, refused passwords.

    The cooldown and the refusals are also kept in :meth:`path` and read at every attempt, so a restart or another
    qwen-proxy on the same config folder honours them. :meth:`clear` forgets only what is in memory.
    """

    def __init__(self, clock: Callable[[], float] = age_clock, wall: Callable[[], float] = time.time, *,
                 path: Path | None = None) -> None:
        self._clock = clock
        self._wall = wall
        self._path = path
        self.email: str | None = None
        self.attempts = 0
        self.last: Outcome | None = None
        self._ended: float | None = None
        self._task: asyncio.Future | None = None
        self._refused: set[str] = set()
        self.waiting: float | None = None  # since when a person is asked to log in

    def clear(self) -> None:
        self.__init__(self._clock, self._wall, path=self._path)

    @property
    def running(self) -> bool:
        """An attempt is under way (the activity tick keeps off the tab meanwhile)."""
        return self._task is not None and not self._task.done()

    @staticmethod
    def path() -> Path:
        """``relogin_state.json`` next to the config file (``$QWEN_PROXY_CONFIG``'s folder, else ``~/.qwen-proxy``)."""
        return config_file_path().parent / "relogin_state.json"

    def _file(self) -> Path:
        return self._path or self.path()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("auto-login: could not read %s: %s", self._file(), exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, Any]) -> None:
        from .settings_store import _write_atomic

        try:
            _write_atomic(self._file(), json.dumps(data, indent=1) + "\n")
        except OSError as exc:  # this process still holds it in memory
            log.warning("auto-login: could not write %s: %s", self._file(), exc)

    def cooldown(self) -> float:
        """Seconds left in which a logout gets no attempt (this process's, or the state file's)."""
        left = max(0.0, self._ended + _COOLDOWN - self._clock()) if self._ended is not None else 0.0
        last = self._load().get("last_attempt")
        if isinstance(last, (int, float)):  # clamped: a clock set back must not block for longer
            left = max(left, min(_COOLDOWN, last + _COOLDOWN - self._wall()))
        return left

    def note_attempt(self) -> None:
        """An attempt starts or ends now: the cooldown runs from here, in every process."""
        data = self._load()
        data["last_attempt"] = self._wall()
        self._save(data)

    @staticmethod
    def _key(email: str, password: str) -> str:
        return hashlib.sha256(f"{email.lower()}\0{password}".encode()).hexdigest()

    @staticmethod
    def _fingerprint(salt: str, email: str, password: str) -> str:
        return hashlib.pbkdf2_hmac("sha256", f"{email.lower()}\0{password}".encode(), bytes.fromhex(salt), _ROUNDS).hex()

    @staticmethod
    def _salted(data: dict[str, Any]) -> tuple[str | None, list[str]]:
        """The state file's salt and refused fingerprints; (None, []) when the salt is missing or not hex."""
        salt, kept = data.get("salt"), data.get("refused")
        try:
            if not isinstance(salt, str) or not bytes.fromhex(salt):
                return None, []
        except ValueError:
            return None, []
        return salt, [k for k in kept if isinstance(k, str)] if isinstance(kept, list) else []

    def refuse(self, email: str, password: str) -> None:
        self._refused.add(self._key(email, password))
        data = self._load()
        salt, kept = self._salted(data)
        salt = salt or secrets.token_hex(16)
        mark = self._fingerprint(salt, email, password)
        data.update(salt=salt, refused=[*(k for k in kept if k != mark), mark][-_KEEP_REFUSED:])
        self._save(data)

    def refused(self, email: str, password: str) -> bool:
        if self._key(email, password) in self._refused:
            return True
        salt, kept = self._salted(self._load())
        return salt is not None and self._fingerprint(salt, email, password) in kept

    def snapshot(self) -> dict[str, Any]:
        """For ``/health``: no email, no password."""
        last = self.last
        return {"method": method_of(get_settings()), "attempts": self.attempts,
                "last": last.result if last else None, "reason": last.reason if last else None,
                "cooldown": round(self.cooldown(), 1), "running": self.running, "waiting": self._wait()}

    def _wait(self) -> dict[str, float] | None:
        """The wait for the person, as the captcha's snapshot tells it."""
        if self.waiting is None:
            return None
        waited = max(0.0, self._wall() - self.waiting)
        return {"since": self.waiting, "waited": round(waited, 1), "remaining": round(max(0.0, _HAND_OFF_WAIT - waited), 1)}


RELOGIN = ReloginState()


def _state(page: CDPPage) -> ReloginState:
    """The log-in state of the account whose tab ``page`` is. :data:`RELOGIN` is the default account's."""
    account = getattr(page, "account", None)
    return RELOGIN if account is None else account.relogin


def _signing_in(page: CDPPage) -> bool:
    from .account_runtime import DEFAULT_WEB

    return bool(getattr(getattr(page, "account", None) or DEFAULT_WEB, "signing_in", False))


def method_of(settings: Settings) -> str:
    """``QWEN_PROXY_AUTO_LOGIN`` as one of :data:`METHODS`; anything else counts as off."""
    value = str(getattr(settings, "auto_login", None) or "off").strip().lower()
    return value if value in METHODS else "off"


def check_method(value: str) -> None:
    """For the SettingSpec ``check``: ValueError unless off, google or password."""
    if value.strip().lower() not in METHODS:
        raise ValueError("must be off, google or password")


def _missing(settings: Settings, method: str) -> str | None:
    if method != "password":
        return None
    unset = [key for key, attr in (("QWEN_PROXY_LOGIN_EMAIL", "login_email"), ("QWEN_PROXY_LOGIN_PASSWORD", "login_password"))
             if not str(getattr(settings, attr, None) or "").strip()]
    if not unset:
        return None
    return f"{' and '.join(unset)} {'is' if len(unset) == 1 else 'are'} not set"


def check_setup(settings: Settings | None = None) -> str | None:
    """At startup: a WARNING (and the problem) when ``password`` is chosen without both credentials."""
    settings = settings or get_settings()
    problem = _missing(settings, method_of(settings))
    if problem:
        log.warning("QWEN_PROXY_AUTO_LOGIN=password: %s; qwen-proxy will not log in by itself", problem)
    return problem


async def remember(page: CDPPage) -> None:
    """While the tab is logged in: note its Qwen account, so a Google chooser can pick it later (``google`` only)."""
    if method_of(get_settings()) != "google":
        return
    _seen(page, await whose_login(page))


async def whose_login(page: CDPPage) -> Login:
    """The login in the tab, asked from Qwen with the page's token. Of the errors only ConnectionLost gets out."""
    login, _ = await tagged_login(page)
    return login


async def tagged_login(page: CDPPage) -> tuple[Login, str | None]:
    """The login and, with the browser helper, a random tag for the exact token used to ask."""
    try:
        value = await page.evaluate(_AUTH_JS, await_promise=True, timeout=_ASK_TIMEOUT)
    except ConnectionLost:
        raise
    except (TransportError, UpstreamTimeout):
        value = None
    if not isinstance(value, dict):
        return Login("unknown"), None
    if not value.get("token"):
        return Login("none"), None
    return read_login(value["answer"], value["status"]), value.get("tag")


async def relogin(page: CDPPage, *, base: str = QWEN_BASE_URL, headless: bool = False) -> Outcome:
    """After a logout: log the tab in again with QWEN_PROXY_AUTO_LOGIN's method, else hand it to the person.

    Callers during an attempt share it; after one, logouts within the cooldown get none. ``headless``: Chrome
    cannot show anything to a person, so a hand-off fails at once.
    """
    settings = get_settings()
    method = method_of(settings)
    if method == "off":
        return Outcome("off")
    state = _state(page)
    task = state._task
    if task is None or task.done():
        if _signing_in(page):
            return Outcome("off", method, "somebody is signing in there")
        if method == "password" and getattr(page, "account", None) is not None:
            return Outcome("no_credentials", method, "QWEN_PROXY_LOGIN_EMAIL and its password are the default account's")
        left = state.cooldown()
        if left:
            log.debug("auto-login: no attempt; the last one ended less than %g s ago", _COOLDOWN)
            return Outcome("cooldown", method, f"the last attempt ended {_COOLDOWN - left:.0f} s ago")
        problem = check_setup(settings)
        if problem:
            return Outcome("no_credentials", method, problem)
        email = password = ""
        if method == "password":
            email, password = str(settings.login_email or "").strip(), str(settings.login_password or "")
        if method == "password" and state.refused(email, password):
            return Outcome("refused", method, "Qwen refused this QWEN_PROXY_LOGIN_PASSWORD before; it is not sent "
                                              "again until QWEN_PROXY_LOGIN_EMAIL or the password changes")
        state.attempts += 1
        task = state._task = asyncio.ensure_future(_run(page, method, base, headless, email, password))
    # Shielded: a request that gives up must not cut the login off half-way.
    return await asyncio.shield(task)


async def _run(page: CDPPage, method: str, base: str, headless: bool, email: str, password: str) -> Outcome:
    """:func:`_attempt`, then the cooldown; none after ``already`` (nothing was tried, a real logout may follow)."""
    state = _state(page)
    outcome: Outcome | None = None
    try:
        outcome = await _attempt(page, method, base, headless, email, password)
        return outcome
    finally:
        state.waiting = None
        state.last = outcome or Outcome("failed", method, "cancelled")
        if state.last.result != "already":
            state._ended = state._clock()
            state.note_attempt()


async def _attempt(page: CDPPage, method: str, base: str, headless: bool, email: str, password: str) -> Outcome:
    host = urlsplit(base).hostname or ""
    popups = _Popups(page)
    try:
        state = await _probe(page)
        if state.get("host") == host and state.get("token") and (await whose_login(page)).state == "in":
            return Outcome("already", method)
        _state(page).note_attempt()  # another process meets the cooldown while this one still logs in
        log.info("auto-login: the Qwen tab is logged out; logging in (%s)", method)
        reason = None
        try:
            if method == "google":
                await _google(page, base, host, popups)
            else:
                await _password(page, base, host, email, password)
            login = await _confirm(page, wait=_PAGE_WAIT)
            if login.state != "in":
                raise _Stop(f"the login could not be confirmed: {login.problem}")
        except _Stop as stop:
            reason = stop.reason
        except (TransportError, UpstreamTimeout) as exc:  # the browser went away, hangs or refused a command; never a secret in it
            reason = f"the browser failed: {exc.message}"
        if reason is None:
            _seen(page, login)
            await popups.close(targets=True)
            log.warning("auto-login: logged back in to Qwen (%s)", method)
            return Outcome("logged_in", method)
        await popups.close(targets=False)
        login = await _hand_off(page, host, reason, headless)
        if login is not None:
            _seen(page, login)
            await popups.close(targets=True)
            log.warning("auto-login: logged in to Qwen by a person")
        return Outcome("by_person" if login is not None else "failed", method, reason)
    finally:
        await popups.close(targets=False)


def _seen(page: CDPPage, login: Login) -> None:
    if login.email:
        _state(page).email = login.email.lower()


# -- the page ------------------------------------------------------------------------------------


async def _call(page: CDPPage, args: dict[str, Any]) -> Any:
    try:
        return await page.evaluate(_PAGE_JS.replace("__ARGS__", json.dumps(args)), await_promise=False, timeout=10)
    except ConnectionLost:
        raise
    except (TransportError, UpstreamTimeout):  # a navigation under the read, or a page that hangs
        return None


async def _probe(page: CDPPage | None) -> dict[str, Any]:
    if page is None or page.closed:
        return {}
    value = await _call(page, {"op": "probe"})
    return value if isinstance(value, dict) else {}


async def _until(page: CDPPage, want: Callable[[dict[str, Any]], bool], seconds: float) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        state = await _probe(page)
        if want(state) or loop.time() >= deadline:
            return state
        await asyncio.sleep(_POLL)


async def _mouse(page: CDPPage, kind: str, x: float, y: float) -> None:
    params: dict[str, Any] = {"type": kind, "x": round(x, 1), "y": round(y, 1),
                              "button": "none" if kind == "mouseMoved" else "left",
                              "buttons": 1 if kind == "mousePressed" else 0}
    if kind != "mouseMoved":
        params["clickCount"] = 1
    await page.send("Input.dispatchMouseEvent", params, timeout=5)


async def _click(page: CDPPage, target: str, email: str | None = None) -> bool:
    """One trusted click in the middle of ``target``, when it is what is under that point."""
    point = await _call(page, {"op": "point", "target": target, "email": email})
    if not isinstance(point, dict) or not point.get("hit"):
        return False
    x, y = float(point["x"]), float(point["y"])
    await _mouse(page, "mouseMoved", x, y)
    await asyncio.sleep(0.05)
    await _mouse(page, "mousePressed", x, y)
    await asyncio.sleep(0.05)
    await _mouse(page, "mouseReleased", x, y)
    return True


async def _confirm(page: CDPPage, *, wait: float) -> Login:
    """:func:`whose_login`; asked again for ``wait`` s while the page still navigates."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        login = await whose_login(page)
        if login.state == "in" or loop.time() >= deadline:
            return login
        await asyncio.sleep(_POLL)


def _on_login_page(state: dict[str, Any]) -> bool:
    return bool(state.get("google") or state.get("form") or state.get("to_password"))


async def _open_login(page: CDPPage, base: str, host: str) -> dict[str, Any]:
    """The Qwen login page: already there, or the logged-out chat page's "Log in", or ``/auth``."""
    state = await _probe(page)
    if state.get("host") == host and _on_login_page(state):
        return state
    if state.get("host") == host and state.get("login") and await _click(page, "login"):
        state = await _until(page, _on_login_page, _PAGE_WAIT)
        if _on_login_page(state):
            return state
    await page.send("Page.navigate", {"url": base.rstrip("/") + "/auth"}, timeout=15)
    return await _until(page, lambda s: s.get("host") == host and _on_login_page(s), _PAGE_WAIT)


async def _qwen_trouble(page: CDPPage, state: dict[str, Any]) -> None:
    """Raise _Stop for what on the Qwen page needs the person."""
    if state.get("confirm"):
        raise _Stop("Qwen asks to confirm a new Qwen account for this Google login")
    if state.get("code"):
        raise _Stop("Qwen asks for a verification code")
    if state.get("error"):
        raise _Stop(f"Qwen refused the login: {state['error']}")
    if await visible_captcha(page) is not None:
        raise _Stop("a captcha on the Qwen login page")


# -- google ------------------------------------------------------------------------------------------


async def _google(page: CDPPage, base: str, host: str, popups: _Popups) -> None:
    state = await _open_login(page, base, host)
    if not state.get("google"):
        raise _Stop('no "Continue with Google" button on the Qwen login page')
    await popups.watch()
    if not await _click(page, "google"):
        raise _Stop('the "Continue with Google" button could not be clicked')
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _FLOW_TIMEOUT
    picked = False
    while True:
        await asyncio.sleep(_POLL)
        main = await _probe(page)
        if main.get("host") == host:
            if main.get("token"):
                return
            await _qwen_trouble(page, main)
        popup = await popups.current()
        side = await _probe(popup)
        if popup is not None and side and side.get("host") != host:
            picked = await _google_step(popup, side, picked)
        elif main and main.get("host") != host:
            picked = await _google_step(page, main, picked)
        if loop.time() >= deadline:
            raise _Stop(f'no login within {_FLOW_TIMEOUT:g} s of "Continue with Google"')


async def _google_step(page: CDPPage, state: dict[str, Any], picked: bool) -> bool:
    """One look at a Google page: the chooser is clicked once; anything asking for the person raises _Stop."""
    path = str(state.get("path") or "")
    if state.get("password_field"):
        raise _Stop("Google asks for a password")
    if "/challenge/" in path:
        raise _Stop("Google asks for a verification step")
    if state.get("insecure") or "/rejected" in path:
        raise _Stop("Google says this browser may not be secure")
    accounts = [str(a) for a in state.get("accounts") or []]
    if accounts and not picked:
        wanted = _state(page).email
        choice = wanted if wanted in accounts else accounts[0] if len(accounts) == 1 and not wanted else None
        if choice is None:
            raise _Stop(f"none of the {len(accounts)} accounts Google offers is the Qwen account last seen logged in"
                        if wanted else f"Google offers {len(accounts)} accounts and no Qwen account was seen yet")
        if not await _click(page, "account", choice):
            raise _Stop("the Google account could not be clicked")
        log.info("auto-login: picked a Google account (%d offered)", len(accounts))
        return True
    if not accounts and any(p in path for p in _CONSENT_PATHS):
        raise _Stop("Google asks for consent")
    return picked


class _Popups:
    """Pages the Qwen tab opens while it logs in (a popup sign-in instead of a redirect)."""

    def __init__(self, page: CDPPage) -> None:
        self._page = page
        self._ids: list[str] = []
        self._session: CDPPage | None = None
        self._unsubscribe: list[Callable[[], None]] = []

    async def watch(self) -> None:
        if not self._page.target_id:
            return
        opener = self._page.target_id

        def created(params: dict) -> None:
            info = params.get("targetInfo") or {}
            if info.get("type") == "page" and info.get("openerId") == opener and info.get("targetId") not in self._ids:
                self._ids.append(info["targetId"])

        def destroyed(params: dict) -> None:
            with contextlib.suppress(ValueError):
                self._ids.remove(params.get("targetId"))

        self._unsubscribe = [self._page.on_event("Target.targetCreated", created),
                             self._page.on_event("Target.targetDestroyed", destroyed)]
        try:
            await self._page.send("Target.setDiscoverTargets", {"discover": True}, timeout=5)
        except TransportError as exc:
            log.debug("auto-login: popups are not watched: %s", exc)

    async def current(self) -> CDPPage | None:
        if not self._ids:
            return None
        if self._session is not None and not self._session.closed:
            return self._session
        target = self._ids[-1]
        try:
            self._session = await CDPPage.connect(self._page.ws_url.rsplit("/", 1)[0] + "/" + target,
                                                  _target={"id": target})
            self._session.account = self._page.account
        except ConnectionLost:
            return None
        return self._session

    async def close(self, *, targets: bool) -> None:
        """Stop watching; with ``targets`` also close the popups left open and bring the Qwen tab back."""
        if self._unsubscribe:
            for off in self._unsubscribe:
                off()
            self._unsubscribe = []
            with contextlib.suppress(Exception):
                await self._page.send("Target.setDiscoverTargets", {"discover": False}, timeout=5)
        if self._session is not None:
            await self._session.close()
            self._session = None
        if targets and self._ids:
            for target in self._ids:
                with contextlib.suppress(Exception):
                    await self._page.send("Target.closeTarget", {"targetId": target}, timeout=5)
            self._ids = []
            if FRONT.free(self._page):
                with contextlib.suppress(Exception):
                    await self._page.send("Page.bringToFront", timeout=5)


# -- password ------------------------------------------------------------------------------------------


async def _type(page: CDPPage, field: str, text: str) -> bool:
    """``text`` into the focused Qwen input ``field``, as one insertText (no key events)."""
    if not await _call(page, {"op": "focus", "target": field}):
        return False
    await page.send("Input.insertText", {"text": text}, timeout=10)
    return await _call(page, {"op": "filled", "target": field}) == len(text)


async def _password(page: CDPPage, base: str, host: str, email: str, password: str) -> None:
    state = await _open_login(page, base, host)
    if not state.get("form") and state.get("to_password"):
        # The site opens on the email-code stage; its "Log in with a password" shows the form.
        if not await _click(page, "to_password"):
            raise _Stop('"Log in with a password" could not be clicked')
        state = await _until(page, lambda s: bool(s.get("form")), _PAGE_WAIT)
    if not state.get("form") or state.get("host") != host:
        raise _Stop("no email/password form on the Qwen login page")
    if not await _type(page, "email", email) or not await _type(page, "password", password):
        raise _Stop("the Qwen login form did not take the email and password")
    if not await _click(page, "submit"):
        raise _Stop('the Qwen "Log in" button could not be clicked')
    log.info("auto-login: sent the Qwen login form")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _FLOW_TIMEOUT
    while True:
        await asyncio.sleep(_POLL)
        state = await _probe(page)
        if state.get("host") == host:
            if state.get("token"):
                return
            if state.get("error"):
                _state(page).refuse(email, password)  # never sent again: a retried wrong password can lock the account
            await _qwen_trouble(page, state)
        if loop.time() >= deadline:
            raise _Stop(f"no login within {_FLOW_TIMEOUT:g} s of sending the Qwen login form")


# -- the person ------------------------------------------------------------------------------------------


async def _alert_loop() -> None:
    from . import notify

    while True:
        if notify.sound_enabled():
            notify.beep()
        await asyncio.sleep(_BEEP_EVERY)


async def _hand_off(page: CDPPage, host: str, reason: str, headless: bool) -> Login | None:
    """As for a captcha: the phone alert, the window to the front, a beep every ``_BEEP_EVERY`` s, and a wait for the login."""
    from . import notify, phone_alert

    if headless:
        log.warning("auto-login: %s; headless Chrome cannot show it to a person", reason)
        return None
    log.warning("auto-login: %s; leaving it to a person", reason)
    _state(page).waiting = _state(page)._wall()
    phone_alert.schedule(get_settings(), getattr(page, "account", None), login=True)
    if notify.focus_enabled():
        with contextlib.suppress(Exception):
            await asyncio.wait_for(notify.focus_chrome(page), _FOCUS_TIMEOUT)
    alerts = asyncio.ensure_future(_alert_loop())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _HAND_OFF_WAIT
    login = Login("none")
    try:
        while loop.time() < deadline:
            state = await _probe(page)
            if state.get("host") == host and state.get("token"):
                login = await whose_login(page)
                if login.state == "in":
                    return login
            await asyncio.sleep(_POLL)
        log.warning("auto-login: no login to Qwen within %g s: %s", _HAND_OFF_WAIT, login.problem)
        return None
    finally:
        alerts.cancel()
