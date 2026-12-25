"""The sign-ins the server waits for: somebody signs in in an account's Chrome, or approves a Qwen Code login.

Public API: SignIn, SignIns, SIGNINS.

One per account at a time, each in a task of its own: no request waits for one, whoever asked may leave, and only a cancel, a
removed account or the server's shutdown ends it early. It keeps the rules of ``qwen-proxy accounts login``: Qwen says whose login
it is (``warmup.wait_for_login``, ``CodeRuntime.confirm``) and ``accounts.check_login`` compares it with the others before
anything is kept. The Chrome is the account's own (``BrowserTransport.open_window``), so a turn that needs it at the same time
starts no second one.

A message is for the person: never an email, a token or a path.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal

import aiohttp

from . import accounts
from .errors import AccountError, ConfigError, QwenError, SameLogin, TransportError, WrongLogin

if TYPE_CHECKING:
    from .account_runtime import CodeRuntime, DefaultWeb, WebAccount
    from .browser import BrowserTransport

__all__ = ["SignIn", "SignIns", "SIGNINS"]

log = logging.getLogger(__name__)

KEEP_SECONDS = 600.0  # how long the page can still read how one ended
_FRONT_SECONDS = 10.0  # for bringing the window forward
_DEFAULT_SECONDS = 20.0  # for asking who the default account is

State = Literal["opening", "waiting", "confirmed", "failed"]
Reason = Literal["timeout", "cancelled", "closed", "wrong_login", "same_login", "no_answer", "no_chrome", "refused"]


class _Over(Exception):
    def __init__(self, reason: Reason, message: str) -> None:
        super().__init__(message)
        self.reason, self.message = reason, message


class SignIn:
    """One sign-in; times in epoch seconds. ``url`` and ``code``: what a Qwen Code login is approved with."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.state: State = "opening"
        self.reason: Reason | None = None
        self.message: str | None = None
        self.since = time.time()
        self.until: float | None = None
        self.url: str | None = None
        self.code: str | None = None
        self.task: asyncio.Future[None]
        self._ended = 0.0

    @property
    def open(self) -> bool:
        return self.state in ("opening", "waiting")

    @property
    def old(self) -> bool:
        return not self.open and time.monotonic() - self._ended > KEEP_SECONDS

    def wait(self, until: float | None, message: str | None = None) -> None:
        self.state, self.until, self.message = "waiting", until, message

    def end(self, reason: Reason | None = None, message: str | None = None) -> None:
        if self.open:
            self.state, self.reason, self.message = "failed" if reason else "confirmed", reason, message
            self.until = self.url = self.code = None
            self._ended = time.monotonic()


class SignIns:
    def __init__(self) -> None:
        self._all: dict[str, SignIn] = {}

    def clear(self) -> None:
        """Forget all of them without ending them (tests)."""
        self._all.clear()

    def get(self, account_id: str) -> SignIn | None:
        found = self._all.get(account_id)
        if found is not None and found.old:
            del self._all[account_id]
            return None
        return found

    def waits(self, account_id: str) -> bool:
        found = self._all.get(account_id)
        return found is not None and found.open

    def labels(self) -> list[str]:
        """The accounts somebody is signing in to now."""
        return [found.label for found in self._all.values() if found.open]

    def tasks(self) -> list[asyncio.Future[None]]:
        return [found.task for found in self._all.values() if not found.task.done()]

    async def cancel(self, account_id: str) -> None:
        """End the waiting for this account; what it had is kept."""
        found = self._all.get(account_id)
        if found is None or not found.open:
            return
        found.end("cancelled", "Stopped waiting. The account is kept; you can sign in again at any time.")
        found.task.cancel()
        await asyncio.wait({found.task})
        log.info("account %s: the sign-in is no longer waited for", found.label)

    def forget(self, account_id: str) -> None:
        self._all.pop(account_id, None)

    def browser(self, web: DefaultWeb | WebAccount, transport: BrowserTransport, *, default: Callable[[], Any] = lambda: None,
                ready: Callable[[], None] = lambda: None) -> SignIn:
        """Open the Chrome of ``web`` and wait until Qwen names a login there. While that goes on already, the window only comes
        forward again. ``default``: the default account's backend, when there is one. ``ready``: called once it is confirmed."""
        account_id = web.id or accounts.DEFAULT
        if self.waits(account_id):
            contextvars.Context().run(asyncio.ensure_future, _to_front(web, transport))
            return self._all[account_id]
        return self._begin(account_id, web.label, lambda signin: _browser(signin, web, transport, default, ready))

    def code(self, runtime: CodeRuntime) -> SignIn:
        """Have the login of a Qwen Code account approved, unless Qwen confirms the one it has."""
        if self.waits(runtime.id):
            return self._all[runtime.id]
        return self._begin(runtime.id, runtime.label, lambda signin: _code(signin, runtime))

    def _begin(self, account_id: str, label: str, work: Callable[[SignIn], Awaitable[str | None]]) -> SignIn:
        signin = self._all[account_id] = SignIn(label)
        # An empty context: it is not part of the request that asked for it.
        signin.task = contextvars.Context().run(asyncio.ensure_future, _run(signin, work))
        signin.task.add_done_callback(lambda task: signin.end("cancelled", "The sign-in was stopped."))  # before it began, too
        return signin


async def _run(signin: SignIn, work: Callable[[SignIn], Awaitable[str | None]]) -> None:
    try:
        signin.end(message=await work(signin))
    except _Over as exc:
        signin.end(exc.reason, exc.message)
        log.warning("account %s: the sign-in was not confirmed (%s)", signin.label, exc.reason)
    except Exception as exc:
        signin.end("no_answer", "Something went wrong during the sign-in. Try again; the log has more.")
        log.warning("account %s: the sign-in failed (%s)", signin.label, type(exc).__name__)
        log.debug("traceback", exc_info=exc)
    else:
        log.info("account %s: Qwen confirmed the sign-in", signin.label)


# ---------------------------------------------------------------------------
# A browser account


async def _browser(signin: SignIn, web: DefaultWeb | WebAccount, transport: BrowserTransport, default: Callable[[], Any],
                   ready: Callable[[], None]) -> str | None:
    from . import warmup
    from .cdp import probe

    await _open(web, transport)
    with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError, ValueError):  # they can open it there themselves
        await warmup._open_qwen_tab(transport.port)
    signin.wait(time.time() + warmup.LOGIN_WAIT)
    front = asyncio.ensure_future(_to_front(web, transport))
    try:
        login = await warmup.wait_for_login(transport)
        await front  # what is wrong with a login is put right in that window
    finally:
        front.cancel()
    if login.email is not None:
        message = await _keep(web, login.email, default)
        web.switches.logged_in, web.switches.login_problem = True, None
        ready()
        return message
    web.switches.logged_in, web.switches.login_problem = False if login.state in ("none", "over") else None, login.problem
    if await probe(transport.port) is None:
        raise _Over("closed", "The Chrome window was closed before Qwen confirmed the sign-in.")
    if login.state in ("none", "over"):
        raise _Over("timeout", f"Nobody signed in within {warmup.LOGIN_WAIT / 60:g} minutes.")
    raise _Over("no_answer", f"{login.problem}. Your sign-in may be fine; try again.")


async def _open(web: DefaultWeb | WebAccount, transport: BrowserTransport) -> None:
    from .browser import WindowMissing
    from .cdp import BrowserExited, BrowserMissing, probe

    if await _taken(transport.port) and await probe(transport.port) is None:
        raise _Over("refused", f"Another program uses port {transport.port}, which this account's Chrome needs. Close that program and "
                    "try again.")
    try:
        await transport.open_window()
    except BrowserMissing:
        raise _Over("no_chrome", "No Chrome, Chromium, Edge or Brave that qwen-proxy can use was found on that computer. Install Chrome, "
                    "or check the browser in the settings.") from None
    except BrowserExited:
        raise _Over("no_chrome", "Chrome closed again at once. Most likely another Chrome window has this account's profile open: quit it "
                    "and try again.") from None
    except WindowMissing:
        raise _Over("refused", "This account's Chrome runs without a window now, so nobody can sign in there. Try again when it is not "
                    "answering a request, or restart qwen-proxy.") from None
    except TransportError as exc:
        log.debug("account %s: %s", web.label, exc.message)
        raise _Over("no_chrome", "Chrome could not be started on that computer, or took too long. Try again.") from None


async def _taken(port: int) -> bool:
    """Whether something listens there. Not by binding it: a Chrome that just ended keeps that from working for a while."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 0.5)  # Windows needs 2 s to say no
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def _to_front(web: DefaultWeb | WebAccount, transport: BrowserTransport) -> None:
    """Best-effort, as for a captcha button. The tab in which somebody is at Google counts too."""
    from . import notify, warmup
    from .cdp import CDPPage

    async def bring() -> None:
        if await transport.focus():
            return
        tab = await warmup._qwen_tab(transport.port) or next(iter(await warmup._tabs(transport.port)), None)
        if tab is None:
            return
        page = await CDPPage.connect(tab["webSocketDebuggerUrl"], _target=tab)
        page.account, page.process = web if web.id is not None else None, transport._proc
        try:
            await notify.bring_forward(page, asked=True)
        finally:
            await page.close()

    with contextlib.suppress(QwenError, asyncio.TimeoutError, OSError):
        await asyncio.wait_for(bring(), _FRONT_SECONDS)


async def _keep(web: DefaultWeb | WebAccount, email: str, default: Callable[[], Any]) -> str | None:
    """The login Qwen named becomes the account's, unless it is another's; what there is to say about it."""
    from .account_runtime import WebAccount

    if not isinstance(web, WebAccount):
        if web.watches_login():
            await web.check_login(email)
        with contextlib.suppress(ConfigError):
            if (other := await asyncio.to_thread(accounts.same_as, email)) is not None:
                return f"This is the same Qwen login as {other}. {other} is not used until one of the two has another login."
        return None
    # First the default account: the wrong login people take most is the one they always use.
    known = await _default_known(default)
    web.config = await _still_there(web.config)
    try:
        await web.check_login(email)
    except AccountError as exc:
        raise _refused(web.label, exc) from None
    return None if known else ("Whether the default account has another login could not be checked yet. qwen-proxy checks it when it "
                               "uses both.")


async def _still_there(config: Any) -> Any:
    """The account as accounts.json has it now: the command line can have removed or renamed it."""
    try:
        known = await asyncio.to_thread(accounts.load)
    except ConfigError:
        raise _Over("no_answer", "accounts.json cannot be read right now, so the login was not kept. Try again.") from None
    found = next((a for a in known if a.id == config.id), None)
    if found is None:
        raise _Over("refused", "The account was removed meanwhile.")
    return found


async def _default_known(default: Callable[[], Any]) -> bool:
    """Whether it is known which login the default account has: asked when its Chrome runs, which is never started for this."""
    transport = getattr(default(), "transport", None)
    running = getattr(transport, "running", None)
    with contextlib.suppress(QwenError, asyncio.TimeoutError):
        if running is not None and await running():
            await asyncio.wait_for(transport.logged_in(), _DEFAULT_SECONDS)
    with contextlib.suppress(ConfigError):
        return await asyncio.to_thread(accounts.known_login, accounts.DEFAULT) is not None
    return False


def _refused(label: str, exc: AccountError, *, code: bool = False) -> _Over:
    """``code``: a Qwen Code login, which was dropped again."""
    if isinstance(exc, SameLogin):
        what = ("It was dropped again: approve the code where the other login is signed in." if code else
                "Sign out in that Chrome window, sign in with the other login and try again.")
        return _Over("same_login", f"This is the same Qwen login as {exc.other}. Every account needs a login of its own. {what}")
    if isinstance(exc, WrongLogin) and exc.other is not None:
        return _Over("wrong_login", f"This is another Qwen login than that of {exc.other}, which {label} is linked to. Both need the same "
                     "one: sign in again with it, or remove the account with the wrong login and add it again.")
    if isinstance(exc, WrongLogin):
        return _Over("wrong_login", f"This is another Qwen login than {label} had before. Sign in with that one again, or add another "
                     "account for this login.")
    return _Over("no_answer", "The login could not be compared with the other accounts right now. Try again.")


# ---------------------------------------------------------------------------
# A Qwen Code account


async def _code(signin: SignIn, runtime: CodeRuntime) -> str | None:
    from . import account_changes
    from .code.auth import DeviceExpired, _in_thread

    config, auth, flow = runtime.config, runtime.route.auth, runtime.flow
    if auth.load() is not None and await _whose(runtime, again=True):
        return None
    try:
        if await asyncio.to_thread(account_changes.foreign_file, config):
            raise _Over("refused", "The file that accounts.json names for this account's login is not one of qwen-proxy's, so nothing is "
                        "written there. Remove the account and add it again.")
        await _in_thread(accounts.mark_unverified, config.id)  # before the new login is saved: this may be stopped any time
    except ConfigError:
        raise _Over("no_answer", "The record of this account's login cannot be changed right now. Try again.") from None
    linked = runtime._linked
    if linked is not None:  # where the right login approves it
        with contextlib.suppress(QwenError):
            linked.unread = linked.unread or not linked.started
            transport = linked.client().transport
            if not await transport.running():
                await transport.open_window()
    try:
        shown = await flow.start()
        if shown["state"] == "pending":
            signin.url, signin.code = shown["authorization_url"], shown["user_code"]
            signin.wait(shown["expires_at"], (
                f"Approve the login in the Chrome window of {linked.label}." if shown["opened"] == "chrome" and linked is not None else
                "Open the link where you are signed in to Qwen as this account, or in a private window, and approve the code."))
        ended = await flow.finished()
    finally:
        await flow.cancel()
    if ended["state"] != "ok":
        failure = flow.failure
        if isinstance(failure, DeviceExpired):
            raise _Over("timeout", "The code was not approved in time.")
        raise _refused_code(failure)
    if await _whose(runtime):
        return None
    raise _Over("no_answer", "Logged in, but Qwen did not say whose login it is. That is checked again when it is first used.")


async def _whose(runtime: CodeRuntime, *, again: bool = False) -> bool:
    """Whether Qwen confirms the login the account has. One that is another account's is dropped. ``again``: it is about to be
    replaced, so why it is not confirmed does not matter, unless Qwen just does not say."""
    config = await _still_there(runtime.config)
    if config.path != runtime.route.auth.path:
        raise _Over("refused", "The file for this account's login was changed in accounts.json meanwhile. Sign in again.")
    runtime.config = config
    runtime._retry_at = 0.0  # somebody asks for it now
    try:
        await runtime.confirm()
    except WrongLogin as exc:
        with contextlib.suppress(QwenError):
            await runtime.route.auth.logout()
        if again:
            return False
        raise _refused(runtime.label, exc, code=True) from None
    except AccountError as exc:
        raise _refused(runtime.label, exc) from None
    if again and not runtime.confirmed and runtime.route.auth.load() is not None:
        raise _Over("no_answer", "The account is logged in, but Qwen does not say whose login it is right now. Try again later.")
    return runtime.confirmed


def _refused_code(failure: BaseException | None) -> _Over:
    from .code.auth import PlanRequired

    if isinstance(failure, PlanRequired):
        return _Over("refused", "The plan of this Qwen login has no Qwen Code. It needs Plus or Pro.")
    if getattr(failure, "error", None) == "access_denied":
        return _Over("refused", "The login was declined in the browser.")
    return _Over("no_answer", "Qwen's login service did not answer as expected. Try again.")


SIGNINS = SignIns()
