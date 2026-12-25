"""A Qwen Code device login the server runs in the background (startup offer, dashboard button).

Public API: LoginFlow, LOGIN, STATES.

:meth:`LoginFlow.start` asks auth.qwen.ai for a device code, opens the approval page (:mod:`.tab`) and polls in a
task through :meth:`CodeAuth.login` (its back-off, save and plan check). One flow per login; a second start while
one is pending returns that one. The snapshot holds the user code and link only while pending, and never a token or
the device code.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from ..errors import QwenError, classify
from .auth import CodeAuth, Device, DeviceExpired

__all__ = ["STATES", "LoginFlow", "LOGIN"]

log = logging.getLogger(__name__)

STATES = ("idle", "pending", "ok", "failed", "expired")


class LoginFlow:
    """``auth``: an added account's login; by default that of the server's route (router.CODE.auth, read at start).
    ``port``: the Chrome its approval page opens in (``tab.open_in_chrome``; None = the proxy's, 0 = none)."""

    def __init__(self, auth: CodeAuth | None = None, *, port: int | None = None) -> None:
        self._auth = auth
        self.port = port
        self._task: asyncio.Future[None] | None = None
        self._shown: asyncio.Event | None = None
        self.clear()

    def clear(self) -> None:
        """Forget everything (tests); a running poll is cancelled."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            with contextlib.suppress(RuntimeError):  # its loop may be closed already
                task.cancel()
        self._state = "idle"
        self._device: Device | None = None
        self._opened: str | None = None
        self._plan: str | None = None
        self._error: str | None = None
        self.failure: BaseException | None = None  # what the last login ended with, if not in a login

    def _login(self) -> CodeAuth:
        if self._auth is not None:
            return self._auth
        from .router import CODE

        return CODE.auth

    def snapshot(self) -> dict[str, Any]:
        pending = self._state == "pending"
        device = self._device if pending else None
        return {
            "state": self._state,
            "user_code": device.user_code if device else None,
            "authorization_url": device.authorization_url if device else None,
            "expires_at": device.expires_at if device else None,
            "opened": self._opened, "plan": self._plan, "error": self._error,
        }

    async def start(self, open_tab: bool = True) -> dict[str, Any]:
        """Start a login, or return the pending one. Returns once the code is shown (or the flow ended)."""
        if self._task is None or self._task.done():
            auth = self._login()
            credentials = auth.load()
            if credentials is not None:  # the file only: no request
                self.clear()
                self._state, self._plan = "ok", credentials.member_type
                return self.snapshot()
            self.clear()
            self._state = "pending"
            self._shown = asyncio.Event()
            self._task = asyncio.ensure_future(self._run(auth, open_tab, self._shown))
        task, shown = self._task, self._shown
        waiting = asyncio.ensure_future(shown.wait()) if shown is not None else None
        try:
            await asyncio.wait({task, *([waiting] if waiting else [])}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if waiting is not None:
                waiting.cancel()
        return self.snapshot()

    async def finished(self) -> dict[str, Any]:
        """The snapshot once no login is pending. Whoever leaves this wait does not end the login."""
        if self._task is not None:
            await asyncio.wait({self._task})
        return self.snapshot()

    async def cancel(self) -> dict[str, Any]:
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            log.info("Qwen Code login cancelled")
        return self.snapshot()

    async def close(self) -> None:
        """Server shutdown: a pending login is dropped."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    async def _run(self, auth: CodeAuth, open_tab: bool, shown: asyncio.Event) -> None:
        async def show(device: Device) -> None:
            self._device = device
            if open_tab:
                from . import tab

                try:
                    chrome = {} if self.port is None else {"port": self.port}
                    self._opened = await tab.open_in_chrome(device.authorization_url, **chrome)
                except Exception as exc:  # the link is in the snapshot either way
                    log.debug("could not open the approval page (%s)", type(exc).__name__)
                    self._opened = "none"
            shown.set()

        try:
            plan = await auth.login(show)
        except asyncio.CancelledError:
            self._state, self._device = "idle", None
            raise
        except DeviceExpired as exc:
            self._end("expired", exc.message, exc)
            log.warning("Qwen Code login: %s", exc.message)
        except QwenError as exc:
            self._end("failed", exc.message, exc)
            log.warning("Qwen Code login failed: %s; to try again, %s", exc.message, auth.hint)
        except Exception as exc:
            message = classify(exc).message
            self._end("failed", message, exc)
            log.warning("Qwen Code login failed: %s; to try again, %s", message, auth.hint)
        else:
            self._state, self._plan, self._device = "ok", plan, None
        finally:
            shown.set()

    def _end(self, state: str, error: str, failure: BaseException) -> None:
        self._state, self._error, self._device, self.failure = state, error, None, failure


LOGIN = LoginFlow()
