"""Qwen Code login: the OAuth device flow at auth.qwen.ai, the rotating refresh, and our own credentials file.

Public API: AUTH_BASE, WEB_ORIGIN, CLIENT_ID, SCOPE, REFRESH_EARLY, PLANS, CodeAuthError, NotLoggedIn, SessionExpired,
DeviceExpired, PlanRequired, AuthBlocked, AuthUnavailable, Device, Credentials, CodeAuth, credentials_path,
user_agent.

The protocol is Qwen Code's (packages/core/src/qwen/subscription-oauth-client.ts and subscription-session.ts,
main of 2026-12-17): the public client ``qwen-code-cli`` without PKCE, form-encoded POSTs, a poll at the server's
``interval`` (+5 s on ``slow_down``; on 429/5xx/network the wait doubles and honours ``Retry-After``), a refresh
when 30 s or less remain or once after a 401. The refresh token rotates on every refresh, so refreshes are
serialised (an asyncio lock per loop plus an OS lock on a file next to the credentials) and the file is re-read
under them: whoever refreshed first wins and everyone else uses the new pair. A pair that could not be saved (on
Windows another program holding the file open) is kept in memory and wins over the file until it is saved, or until
another process saved a newer login. Tokens are never logged or printed.

Whatever changes the file runs in a task of its own under both locks (:meth:`CodeAuth._owned`, :meth:`CodeAuth._alone`):
a request that is cancelled only stops waiting, so a rotated pair is saved and no lock is free while a thread still writes.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import logging
import os
import platform
import re
import secrets
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlencode

import aiohttp

from .. import __version__
from ..errors import AuthError, QwenError

__all__ = [
    "AUTH_BASE", "WEB_ORIGIN", "CLIENT_ID", "SCOPE", "REFRESH_EARLY", "PLANS", "CodeAuthError", "NotLoggedIn", "SessionExpired",
    "DeviceExpired", "PlanRequired", "AuthBlocked", "AuthUnavailable", "Device", "Credentials", "CodeAuth",
    "credentials_path", "user_agent",
]

log = logging.getLogger(__name__)

T = TypeVar("T")

AUTH_BASE = "https://auth.qwen.ai"
WEB_ORIGIN = "https://chat.qwen.ai"  # where the person approves a login (Qwen Code's oauth-config.ts webOrigin)
CLIENT_ID = "qwen-code-cli"
SCOPE = "model:invoke profile:read"
REFRESH_EARLY = 30.0
PLANS = ("plus", "pro")  # Qwen Code activates the subscription route only for these (case-insensitive)
_TIMEOUT = 30
_LOCK_WAIT = 45.0
_CLOSE_SECONDS = 4.0  # shutdown waits this long for auth.qwen.ai and other processes; saving what has arrived comes on top
# Waits between tries of the rename over the credentials (about 2 s): on Windows it fails while another program
# (`qwen-proxy code status`, an editor, a virus scanner) has the file open.
_REPLACE_WAITS = (0.05, 0.1, 0.2, 0.4, 0.5, 0.75)
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_ARCH = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64", "x86": "ia32", "i386": "ia32",
         "i686": "ia32"}
LOGIN_HINT = "run `qwen-proxy code login`"


def credentials_path() -> Path:
    """``~/.qwen-proxy/code_credentials.json`` (resolved now, so tests that move HOME see the move). Never Qwen
    Code's own ``~/.qwen/subscription_credentials.json``: sharing it would race its rotating refresh token."""
    from ..settings import config_dir

    return config_dir() / "code_credentials.json"


def user_agent() -> str:
    """QWEN_CODE_USER_AGENT, else an honest ``qwen-proxy/<version> (QwenCode-compatible; <platform>; <arch>)``.

    auth.qwen.ai's firewall answers curl-like agents with a 405 HTML page; Qwen Code's own form is
    ``QwenCode/<version> (<platform>; <arch>)``.
    """
    from ..settings import get_settings

    custom = str(getattr(get_settings(), "code_user_agent", "") or "").strip()
    if custom:
        return custom
    machine = platform.machine().lower()
    return f"qwen-proxy/{__version__} (QwenCode-compatible; {sys.platform}; {_ARCH.get(machine, machine or 'unknown')})"


# ---------------------------------------------------------------------------
# Errors


class CodeAuthError(AuthError):
    """auth.qwen.ai said no, or there is no usable Qwen Code login. ``error`` is the OAuth error code."""

    code = "code_auth_error"

    def __init__(self, message: str = "", *, error: str | None = None, status: int | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(message, status=status)
        self.error = error
        self.retry_after = retry_after


class NotLoggedIn(CodeAuthError):
    code = "code_not_logged_in"


class SessionExpired(NotLoggedIn):
    """The refresh token was refused (``invalid_grant``): the credentials are deleted."""

    code = "code_session_expired"


class DeviceExpired(CodeAuthError):
    code = "code_login_expired"


class PlanRequired(CodeAuthError):
    """The account's plan has no Qwen Code access (Qwen Code wants Plus or Pro)."""

    http_status = 403
    code = "code_plan_required"


class AuthBlocked(QwenError):
    """auth.qwen.ai answered without JSON: its firewall, usually over the User-Agent."""

    code = "code_auth_blocked"


class AuthUnavailable(QwenError):
    """auth.qwen.ai could not be reached, timed out, or answered 429/5xx. ``retry_after`` in seconds or None."""

    code = "code_auth_unavailable"

    def __init__(self, message: str = "", *, status: int | None = None, retry_after: float | None = None,
                 error: str | None = None) -> None:
        super().__init__(message, status=status)
        self.retry_after = retry_after
        self.error = error


# ---------------------------------------------------------------------------
# Data


@dataclass(frozen=True)
class Device:
    """A device authorization: the person approves ``user_code`` at ``authorization_url``."""

    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_at: float  # wall clock
    interval: float

    @property
    def authorization_url(self) -> str:
        """The link Qwen Code opens (getQwenSubscriptionAuthorizationUrl, scene ``cli``). The server's
        ``verification_uri_complete`` (``/device?user_code=``) only redirects to the chat, with nothing to approve."""
        query = urlencode({"user_code": self.user_code, "client": "cli", "entry": "qwen_code", "paywallScene": "cli"})
        return f"{WEB_ORIGIN}/authorize?{query}"


@dataclass
class Credentials:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float  # wall clock, seconds
    scope: str = ""
    token_type: str = "Bearer"
    member_type: str | None = None

    def tokens(self) -> dict[str, Any]:
        return {"access_token": self.access_token, "refresh_token": self.refresh_token, "token_type": self.token_type,
                "scope": self.scope, "expires_at": self.expires_at}

    @classmethod
    def from_file(cls, data: Any) -> Credentials | None:
        tokens = data.get("tokens") if isinstance(data, dict) else None
        if not isinstance(tokens, dict):
            return None
        access, refresh, expires = tokens.get("access_token"), tokens.get("refresh_token"), tokens.get("expires_at")
        if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh):
            return None
        if not isinstance(expires, (int, float)) or isinstance(expires, bool):
            return None
        member = data.get("member_type")
        return cls(access, refresh, float(expires), str(tokens.get("scope") or ""),
                   str(tokens.get("token_type") or "Bearer"), member if isinstance(member, str) else None)


def _retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - now)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone().isoformat(timespec="seconds")


# An OS lock, not an O_EXCL file: the OS drops it when its holder exits, so there is no stale lock to judge by age
# and break (where two waiters could each delete the other's fresh lock).
if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


async def _in_thread(work: Callable[..., T], *args: Any) -> T:
    """``asyncio.to_thread``, but it ends only when the thread has: a cancelled ``to_thread`` returns at once, and the
    locks around it would be free while the thread still writes."""
    running = asyncio.get_running_loop().run_in_executor(None, contextvars.copy_context().run, work, *args)
    cancelled = None
    while not running.done():
        try:
            await asyncio.wait({running})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        running.exception()  # retrieved: nobody else will
        raise cancelled
    return running.result()


# ---------------------------------------------------------------------------
# The client


class CodeAuth:
    """One Qwen Code login; the default account's without arguments. ``path``: an added account's credentials file,
    ``hint``: how its person logs in again, ``seen``: gets each access and refresh token used, to be masked in logs.
    ``base``/``clock``/``sleep`` exist for tests."""

    def __init__(
        self,
        *,
        base: str = AUTH_BASE,
        client_id: str = CLIENT_ID,
        path: Path | None = None,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        hint: str = LOGIN_HINT,
        seen: Callable[[str, str], None] | None = None,
    ) -> None:
        self.hint = hint
        self._seen = seen
        self.base = base.rstrip("/")
        self.client_id = client_id
        self._path = path
        self._session_factory = session_factory
        self._session: aiohttp.ClientSession | None = None
        self._session_loop: asyncio.AbstractEventLoop | None = None
        self._clock = clock
        self._sleep = sleep
        self._locks: dict[int, asyncio.Lock] = {}
        self._cache: tuple[tuple[str, int, int], Credentials | None] | None = None
        self._unsaved: Credentials | None = None  # newer than the file, which could not be replaced
        self._older: frozenset[str] | None = None  # refresh tokens the file had then (None: it could not be read)
        self._tasks: set[asyncio.Future[Any]] = set()    # what changes the file now, or waits to
        self._waiting: set[asyncio.Future[Any]] = set()  # those of them that wait for a lock
        self._asking: dict[asyncio.Future[Any], str] = {}  # their requests that are not answered yet, and what for
        self._held_file: tuple[str, int, int] | None = None  # (path, mtime_ns, size) of a file clear() could not delete
        self.refreshes = 0

    @property
    def path(self) -> Path:
        return self._path or credentials_path()

    # -- HTTP ---------------------------------------------------------------------

    async def _http(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if self._session is None or self._session.closed or self._session_loop is not loop:
            # A session belongs to the loop it was made on (the CLI, the server and each test run their own).
            self._session = self._session_factory() if self._session_factory else aiohttp.ClientSession()
            self._session_loop = loop
        return self._session

    async def close(self) -> None:
        """Shutdown: what has begun to change the file ends first (a rotation lost here would log out), what still
        waits for its turn is dropped, and an unsaved pair is tried once more. A request auth.qwen.ai has not answered
        in :data:`_CLOSE_SECONDS` is given up; a pair that has arrived is always saved."""
        loop = asyncio.get_running_loop()
        until = time.monotonic() + _CLOSE_SECONDS
        late = {task for task in self._tasks if task.get_loop() is loop}
        for task in late & self._waiting:
            task.cancel()
        if late:
            _, late = await asyncio.wait(late, timeout=_CLOSE_SECONDS)
        if late and "refresh" in self._asking.values():
            log.warning("auth.qwen.ai did not answer a token refresh before the shutdown; if Qwen Code asks for a login at "
                        "the next start, %s", self.hint)
        while late:
            for asking in list(self._asking):
                asking.cancel()
            _, late = await asyncio.wait(late, timeout=0.2)  # what is left writes, or is about to ask
        if self._unsaved is not None:
            with contextlib.suppress(CodeAuthError):  # another process keeps the lock
                await self._owned(self._save_unsaved(max(0.5, until - time.monotonic()), _REPLACE_WAITS))
            if self._unsaved is not None:
                log.warning("the Qwen Code login could not be saved to %s and ends with this process; %s", self.path.name,
                            self.hint)
        if self._session is not None and not self._session.closed and self._session_loop is asyncio.get_running_loop():
            await self._session.close()
        self._session = None

    async def _call(self, path: str, what: str, *, form: dict[str, str] | None = None, token: str | None = None,
                    want_json: bool = True) -> dict[str, Any]:
        headers = {"Accept": "application/json", "User-Agent": user_agent()}
        data = None
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urlencode(form)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        session = await self._http()
        try:
            async with session.request(
                "POST" if form is not None else "GET", f"{self.base}/api/oauth/{path}", data=data, headers=headers,
                timeout=aiohttp.ClientTimeout(total=_TIMEOUT), allow_redirects=False,
            ) as response:
                status, raw = response.status, await response.read()
                retry = _retry_after(response.headers.get("Retry-After"), self._clock())
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as exc:
            raise AuthUnavailable(f"{what}: auth.qwen.ai could not be reached ({type(exc).__name__})") from None
        try:
            value = json.loads(raw) if raw.strip() else None
        except ValueError:
            value = None
        if 200 <= status < 300:
            if not want_json:
                return {}
            if isinstance(value, dict):
                return value
            raise AuthBlocked(f"{what}: auth.qwen.ai answered HTTP {status} without a JSON object", status=status)
        if isinstance(value, dict) and isinstance(value.get("error"), str):
            error = value["error"]
            said = value.get("error_description")
            text = f"{what}: auth.qwen.ai answered HTTP {status} {error}" + (
                f" ({str(said)[:200]})" if isinstance(said, str) and said.strip() else "")
            if status == 429 or status >= 500:
                raise AuthUnavailable(text, status=status, retry_after=retry, error=error)
            raise CodeAuthError(text, error=error, status=status, retry_after=retry)
        if status == 429 or status >= 500:
            raise AuthUnavailable(f"{what}: auth.qwen.ai answered HTTP {status}", status=status, retry_after=retry)
        raise AuthBlocked(f"{what}: auth.qwen.ai answered HTTP {status} without JSON (its firewall); "
                          "QWEN_CODE_USER_AGENT sets the User-Agent it sees", status=status)

    def _tokens(self, data: dict[str, Any], member_type: str | None = None) -> Credentials:
        access, refresh, expires = data.get("access_token"), data.get("refresh_token"), data.get("expires_in")
        kind = data.get("token_type")
        if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh
                and isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires > 0
                and isinstance(kind, str) and kind.lower() == "bearer"):
            raise CodeAuthError("auth.qwen.ai sent a token answer without the expected fields", error="invalid_response")
        return Credentials(access, refresh, self._clock() + float(expires), str(data.get("scope") or ""), "Bearer",
                           member_type)

    # -- the device flow -------------------------------------------------------------

    async def device_code(self) -> Device:
        issued = self._clock()
        data = await self._call("device/code", "login", form={"client_id": self.client_id, "scope": SCOPE})
        try:
            expires, interval = float(data["expires_in"]), float(data["interval"])
            device = Device(str(data["device_code"]), str(data["user_code"]), str(data["verification_uri"]),
                            str(data["verification_uri_complete"]), issued + expires, interval)
        except (KeyError, TypeError, ValueError):
            raise CodeAuthError("auth.qwen.ai sent a device code answer without the expected fields",
                                error="invalid_response") from None
        if expires <= 0 or interval <= 0 or not device.device_code or not device.user_code:
            raise CodeAuthError("auth.qwen.ai sent an unusable device code answer", error="invalid_response")
        return device

    async def poll(self, device: Device) -> Credentials:
        """Wait for the person to approve ``device``; saves and returns the credentials."""
        interval = delay = device.interval
        while True:
            left = device.expires_at - self._clock()
            if left <= 0:
                raise DeviceExpired(f"the login code expired before it was approved; {self.hint} again",
                                    error="expired_token")
            await self._sleep(min(delay, left))
            if self._clock() >= device.expires_at:
                continue
            form = {"grant_type": _DEVICE_GRANT, "client_id": self.client_id, "device_code": device.device_code}
            try:
                data = await self._call("token", "login", form=form)
            except AuthUnavailable as exc:
                delay = max(interval, delay * 2, exc.retry_after or 0.0)
                continue
            except CodeAuthError as exc:
                if exc.error == "authorization_pending":
                    delay = interval
                    continue
                if exc.error == "slow_down":
                    interval += 5
                    delay = interval
                    continue
                if exc.error == "expired_token":
                    raise DeviceExpired(f"the login code expired before it was approved; {self.hint} again",
                                        error=exc.error, status=exc.status) from None
                if exc.error == "access_denied":
                    raise CodeAuthError("the login was declined in the browser", error=exc.error,
                                        status=exc.status) from None
                raise
            credentials = self._tokens(data)
            await self._owned(self._store(credentials))
            return credentials

    async def login(self, show: Callable[[Device], Any]) -> str:
        """The whole login: device code, ``show(device)`` (may be async), poll, plan check. Returns member_type.

        A plan without Qwen Code access is logged out again (revoked) and raises :class:`PlanRequired`.
        """
        device = await self.device_code()
        shown = show(device)
        if inspect.isawaitable(shown):
            await shown
        await self.poll(device)
        info = await self.userinfo()
        plan = str(info.get("member_type") or "")
        if plan.lower() not in PLANS:
            with contextlib.suppress(QwenError):
                await self.logout()
            raise PlanRequired(f"the account's plan is {plan or 'unknown'}; Qwen Code needs Plus or Pro",
                               error="plan_required")
        await self._owned(self._store_plan(plan))
        log.info("logged in to Qwen Code (plan %s)", plan)
        return plan

    # -- tokens --------------------------------------------------------------------

    def _lock(self) -> asyncio.Lock:
        key = id(asyncio.get_running_loop())
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks = {key: lock}
        return lock

    async def _owned(self, work: Coroutine[Any, Any, T]) -> T:
        """Run ``work`` in a task of its own: when the caller is cancelled, it goes on to its end."""
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.add_done_callback(self._unheard)
            raise
        if task.cancelled():
            raise AuthUnavailable("qwen-proxy is stopping")
        return task.result()

    def _unheard(self, task: asyncio.Future[Any]) -> None:
        """Its caller is gone, so the log is where a failure is told. Never its text: that quotes the server."""
        exc = None if task.cancelled() else task.exception()
        if exc is not None:
            log.warning("a change of the Qwen Code login failed after its request had left: %s%s", type(exc).__name__,
                        f" ({exc.error})" if re.fullmatch("[a-z_]{1,40}", getattr(exc, "error", None) or "") else "")

    async def _ask(self, path: str, what: str, **kwargs: Any) -> dict[str, Any]:
        """:meth:`_call` as part of an :meth:`_owned` change: :meth:`close` can give it up."""
        asking = asyncio.ensure_future(self._call(path, what, **kwargs))
        self._asking[asking] = what
        asking.add_done_callback(self._asking.pop)
        return await asking

    @contextlib.asynccontextmanager
    async def _alone(self, wait: float | None = None, retries: tuple[float, ...] = ()) -> AsyncIterator[None]:
        """Nobody else changes the file: this process's lock, then the one between processes. Only inside :meth:`_owned`.
        An unsaved pair is dealt with first (:meth:`_settle`), so that :meth:`load` gives the newest login there is."""
        task = asyncio.current_task()
        assert task in self._tasks
        self._waiting.add(task)
        try:
            async with self._lock(), self._file_lock(_LOCK_WAIT if wait is None else wait):
                self._waiting.discard(task)
                if self._unsaved is not None:
                    await _in_thread(self._settle, retries)
                yield
        finally:
            self._waiting.discard(task)

    async def _save_unsaved(self, wait: float, retries: tuple[float, ...] = ()) -> None:
        async with self._alone(wait, retries):
            pass

    async def _store(self, credentials: Credentials) -> None:
        async with self._alone():
            await _in_thread(self.save, credentials)

    def _lock_file(self) -> int:
        """The open lock file. It stays: deleting it would let a waiter that already opened it lock a file nobody else
        sees."""
        lock = self.path.with_name(self.path.name + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        return os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)

    @contextlib.asynccontextmanager
    async def _file_lock(self, wait: float) -> AsyncIterator[None]:
        """Another qwen-proxy process using the same file must not refresh at the same time (rotation)."""
        fd = self._lock_file()
        try:
            deadline = time.monotonic() + wait
            while not _try_lock(fd):
                if time.monotonic() >= deadline:
                    raise CodeAuthError(f"another qwen-proxy holds {self.path.name}.lock; try again", error="locked")
                await asyncio.sleep(0.1)
            try:
                yield
            finally:
                _unlock(fd)
        finally:
            os.close(fd)

    def _stale(self, credentials: Credentials, rejected: str | None) -> bool:
        return credentials.access_token == rejected or credentials.expires_at - self._clock() <= REFRESH_EARLY

    async def access_token(self, rejected: str | None = None) -> str:
        """A usable access token: refreshed when 30 s or less remain, or when it is ``rejected`` (a 401)."""
        if self._unsaved is not None and not self._lock().locked():  # locked: whoever has it saves the pair
            with contextlib.suppress(CodeAuthError):  # so does another process: the token here is good meanwhile
                await self._owned(self._save_unsaved(0.0))
        credentials = self.load()
        if credentials is None:
            raise NotLoggedIn(f"not logged in to Qwen Code: {self.hint}")
        if not self._stale(credentials, rejected):
            return credentials.access_token
        return await self._owned(self._renewed(rejected))

    async def _renewed(self, rejected: str | None) -> str:
        async with self._alone():
            credentials = self.load(fresh=True)  # whoever held the locks before us may have refreshed already
            if credentials is None:
                raise NotLoggedIn(f"not logged in to Qwen Code: {self.hint}")
            if self._stale(credentials, rejected):
                credentials = await self._refresh(credentials)
            return credentials.access_token

    async def refresh(self) -> Credentials:
        """Refresh now, whatever the expiry (the live check)."""
        return await self._owned(self._refreshed())

    async def _refreshed(self) -> Credentials:
        async with self._alone():
            credentials = self.load(fresh=True)
            if credentials is None:
                raise NotLoggedIn(f"not logged in to Qwen Code: {self.hint}")
            return await self._refresh(credentials)

    async def _refresh(self, credentials: Credentials) -> Credentials:
        """Inside :meth:`_alone`: from the request on, the pair on disk may be dead at the server."""
        form = {"grant_type": "refresh_token", "client_id": self.client_id, "refresh_token": credentials.refresh_token}
        try:
            data = await self._ask("token", "refresh", form=form)
        except CodeAuthError as exc:
            if exc.error != "invalid_grant":
                raise
            await _in_thread(self.clear)
            log.warning("Qwen Code refused the refresh token; logged out of Qwen Code (%s)", self.hint)
            raise SessionExpired(f"the Qwen Code login expired or was revoked: {self.hint}", error=exc.error,
                                 status=exc.status) from None
        fresh = self._tokens(data, credentials.member_type)
        # Before anyone uses it: the old refresh token is dead now. In a thread: a held file is retried for ~2 s.
        await _in_thread(self.save, fresh)
        self.refreshes += 1
        log.info("Qwen Code access token refreshed (valid %d s)", round(fresh.expires_at - self._clock()))
        return fresh

    async def userinfo(self) -> dict[str, Any]:
        """``{sub, name, email, member_type}``; a 401 refreshes once. Stores ``member_type`` with the login."""
        token = await self.access_token()
        try:
            info = await self._call("userinfo", "userinfo", token=token)
        except CodeAuthError as exc:
            if exc.status != 401:
                raise
            info = await self._call("userinfo", "userinfo", token=await self.access_token(rejected=token))
        plan = info.get("member_type")
        if isinstance(plan, str):
            await self._owned(self._store_plan(plan))
        return info

    async def _store_plan(self, plan: str) -> None:
        """Store ``plan`` with the login there is now: a pair rotated meanwhile is never written over with an older one,
        and one that was logged out meanwhile does not come back."""
        async with self._alone():
            credentials = self.load(fresh=True)
            if credentials is not None and credentials.member_type != plan:
                await _in_thread(self.save, replace(credentials, member_type=plan))

    async def logout(self) -> bool:
        """Forget the login, then revoke the refresh token. False when there was no login.

        The login is forgotten even when the revoke fails (that error is raised after); a file that cannot be deleted
        never stops the revoke (see :meth:`clear`).
        """
        return await self._owned(self._logout())

    async def _logout(self) -> bool:
        async with self._alone():  # a refresh running now must not save its new pair after this
            credentials = self.load(fresh=True)
            await _in_thread(self.clear)
        if credentials is None:
            return False
        form = {"client_id": self.client_id, "token": credentials.refresh_token, "token_type_hint": "refresh_token"}
        await self._ask("revoke", "logout", form=form, want_json=False)
        log.info("logged out of Qwen Code")
        return True

    # -- the file ------------------------------------------------------------------

    def load(self, *, fresh: bool = False) -> Credentials | None:
        if self._unsaved is not None:
            return self._unsaved  # the file still has the refresh token the server already rotated away
        path = self.path
        try:
            stat = path.stat()
        except OSError:
            self._cache = self._held_file = None
            return None
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key == self._held_file:  # the logged-out file clear() could not delete: never read, deleted when let go
            self._delete_held(key)
            return None
        self._held_file = None  # replaced since: a new login
        if not fresh and self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        try:
            credentials = self._read()
        except (OSError, ValueError) as exc:
            log.warning("cannot read %s (%s); log in to Qwen Code again", path.name, type(exc).__name__)
            return None
        self._cache = (key, credentials)
        self._note(credentials)
        return credentials

    def _read(self) -> Credentials | None:
        """What the file holds; None for another client's or no login."""
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("client_id") == self.client_id and data.get("auth_base") == self.base:
            return Credentials.from_file(data)
        return None

    def _delete_held(self, key: tuple[str, int, int]) -> None:
        """Not while another process has the lock: it may be saving a new login there."""
        with contextlib.suppress(OSError):
            fd = self._lock_file()
            try:
                if _try_lock(fd):
                    try:
                        stat = self.path.stat()
                        if (str(self.path), stat.st_mtime_ns, stat.st_size) == key:
                            self._unlink(())
                    finally:
                        _unlock(fd)
            finally:
                os.close(fd)

    def _note(self, credentials: Credentials | None) -> None:
        if self._seen is not None and credentials is not None:
            self._seen(credentials.access_token, credentials.refresh_token)

    def save(self, credentials: Credentials) -> bool:
        """Atomic: a temp file (mode 0600 where the OS has modes) renamed over the old one.

        When that fails (Windows, the file open elsewhere; a full disk) ``credentials`` stay in memory, win over
        the file, and are saved again at the next token use and at :meth:`close`: False then."""
        self._note(credentials)
        try:
            why = None if self._write(credentials, _REPLACE_WAITS) else "another program has it open"
        except OSError as exc:
            why = type(exc).__name__
        if why is None:
            self._unsaved = None
            return True
        if self._unsaved is None:
            log.warning("could not save the Qwen Code login to %s (%s); it is kept in memory and saved again at the next "
                        "use and at shutdown", self.path.name, why)
        self._older = self._tokens_on_disk()
        self._unsaved = credentials
        return False

    def _tokens_on_disk(self) -> frozenset[str] | None:
        """The refresh token the file has, as last read when it cannot be read now; None when nobody knows."""
        try:
            found = self._read()
        except FileNotFoundError:
            found = None
        except (OSError, ValueError):
            if self._cache is None:
                return None
            found = self._cache[1]
        return frozenset([found.refresh_token] if found else [])

    def _settle(self, waits: tuple[float, ...] = ()) -> None:
        """Under the locks: save the unsaved pair, or forget it for a login another process saved since, which is newer."""
        unsaved = self._unsaved
        if unsaved is None:
            return
        with contextlib.suppress(OSError, ValueError):
            found = self._read()
            if found is not None and self._older is not None and found.refresh_token not in {*self._older, unsaved.refresh_token}:
                self._unsaved = self._cache = None
                log.info("another qwen-proxy saved a newer Qwen Code login to %s; it is used", self.path.name)
                return
        with contextlib.suppress(OSError):  # it stays in memory
            if self._write(unsaved, waits):
                self._unsaved = None
                log.info("the Qwen Code login is saved to %s again", self.path.name)

    def _write(self, credentials: Credentials | None, waits: tuple[float, ...]) -> bool:
        """``None`` writes a record without a login."""
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({
            "version": 1, "auth_base": self.base, "client_id": self.client_id,
            "tokens": credentials.tokens() if credentials else None,
            "member_type": credentials.member_type if credentials else None, "saved_at": round(self._clock(), 3),
        }, indent=2)
        temp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            for wait in (*waits, None):
                try:
                    os.replace(temp, path)
                    break
                except PermissionError:
                    if wait is None:
                        with contextlib.suppress(OSError):
                            temp.unlink()
                        return False
                    time.sleep(wait)
        except BaseException:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        stat = path.stat()
        self._cache = ((str(path), stat.st_mtime_ns, stat.st_size), credentials)
        self._held_file = None
        return True

    def clear(self) -> None:
        """Forget the login: in memory always, and the file. While another program holds the file open (Windows) the
        delete is retried for ~2 s (async callers run this in a thread); then the file is overwritten without the
        login, or else ignored by this process and deleted at a later :meth:`load`. Never raises OSError."""
        self._cache = self._held_file = self._unsaved = None
        if self._unlink(_REPLACE_WAITS):
            return
        path = self.path
        written = False
        with contextlib.suppress(OSError):
            written = self._write(None, ())
        if not written:
            with contextlib.suppress(OSError):
                stat = path.stat()
                self._held_file = (str(path), stat.st_mtime_ns, stat.st_size)
        log.warning("could not delete %s (another program has it open); %s", path.name,
                    "it is overwritten without the login" if written else "this process ignores it and deletes it later")

    def _unlink(self, waits: tuple[float, ...]) -> bool:
        """True when the file is gone."""
        for wait in (*waits, None):
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            except PermissionError:
                if wait is None:
                    return False
                time.sleep(wait)
                continue
            except OSError:
                return False
            self._held_file = None
            return True
        return False

    def status(self) -> dict[str, Any]:
        """``{logged_in, plan, expires_at, expires_in, path}`` from the file; no request, never a token."""
        credentials = self.load()
        if credentials is None:
            return {"logged_in": False, "plan": None, "expires_at": None, "expires_in": None, "path": str(self.path)}
        return {"logged_in": True, "plan": credentials.member_type, "expires_at": _iso(credentials.expires_at),
                "expires_in": round(credentials.expires_at - self._clock()), "path": str(self.path)}
