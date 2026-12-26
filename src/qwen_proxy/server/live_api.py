"""Live checks from the dashboard. One worker, one outstanding question, no terminal input or captured output.

The worker alone holds the kit (including the lock shared with the CLI). It never waits for the server, the person or disk
under the condition lock. The page sees directions and, separately, the shareable report. No API reads a file of results.
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections import deque
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Request

from .. import accounts, phone_alert
from ..errors import ConfigError, InvalidRequest, QwenError
from ..mcp.http import _loopback_ip
from ..settings import get_settings
from . import eventlog

__all__ = ["add_routes", "Live"]

QUESTION_SECONDS = 15 * 60
RUN_SECONDS = 60 * 60
_ACTIVE = ("running", "asking", "stopping")
_NAMES = ("look", "chrome", "all", "restart", "after-restart", "move", "alerts", "code", "summary", "happened", "undo",
          "accounts", "side-by-side", "followup")
_TITLES = {"all": "look, accounts, side-by-side and followup (6 short messages)",
           "restart": "before the restart (1 short message)", "after-restart": "after the restart (2 short messages)"}


class Changed(QwenError):
    http_status = 409
    error_type = "invalid_request_error"
    code = "live_check_changed"


def _changed() -> Changed:
    return Changed("The live check or its question has changed. Look again before you answer.")


class Live:
    """The current run of one server. Its id stays until the next start, even if this run is over."""

    def __init__(self) -> None:
        self.server = secrets.token_hex(16)
        self.id = secrets.token_hex(16)
        self.check: str | None = None
        self.state = "idle"
        self.lines: deque[str] = deque(maxlen=500)
        self.report: str | None = None
        self.question: dict[str, Any] | None = None
        self._lock = threading.Condition()
        self._answer = ""
        self._end = self._due = 0.0
        self._closed = False
        self._restart_at: float | None = None

    def restart_saved(self, at: float) -> None:
        with self._lock:
            self._restart_at = at

    def snapshot(self) -> dict[str, Any]:
        from ..live_check import CHECKS, TERMS

        checks = [{"name": name, "title": _TITLES.get(name) or CHECKS[name][0]} for name in _NAMES]
        with self._lock:
            ready = (self.check == "restart" and self.state == "done" and self._restart_at is not None
                     and 0 <= time.time() - self._restart_at < 3600)
            return {"id": self.id, "check": self.check, "state": self.state, "lines": list(self.lines), "question": self.question,
                    "report": self.report, "checks": checks, "terms": TERMS, "restart_ready": ready}

    def start(self, body: dict[str, Any], token: str) -> None:
        check, second = body.get("check"), body.get("second")
        if (body.keys() - {"id", "check", "second", "confirm"} or body.get("confirm") is not True or check not in _NAMES
                or "second" in body and not (accounts.is_account_id(second) and second.startswith("browser-"))):
            raise InvalidRequest("Choose a live check and confirm it. Only a browser account id can name account 2.")
        settings = get_settings()
        host = settings.host if _loopback_ip(settings.host) else "127.0.0.1"
        if ":" in host or settings.host == "::":
            host = "[::1]"
        url = f"http://{host}:{settings.port}"
        with self._lock:
            if self._closed or eventlog.stopping() or self.state in _ACTIVE:
                raise Changed("A live check is already running or qwen-proxy is stopping. Try again when it is ready.")
            if body.get("id") != self.id:
                raise _changed()
            self.id, self.check, self.state = secrets.token_hex(16), check, "running"
            self.lines.clear()
            self.report = None
            self._restart_at = None
            self._end = time.monotonic() + RUN_SECONDS
            try:
                threading.Thread(target=self._work, args=(url, second, token), daemon=True, name="live-check").start()
            except RuntimeError:
                self.state = "failed"
                self.lines.append("Could not start the live check.")

    def answer(self, body: dict[str, Any]) -> None:
        if body.keys() != {"id", "question", "answer"}:
            raise InvalidRequest("Name the check, its question and one answer.")
        with self._lock:
            question = self.question
            if (body["id"] != self.id or not question or question["id"] != body["question"] or time.monotonic() >= self._due
                    or eventlog.stopping()):
                raise _changed()
            if body["answer"] not in [item["value"] for item in question["choices"]]:
                raise InvalidRequest("Choose one of the offered answers.")
            self._answer, self.question, self.state = body["answer"], None, "running"
            self._lock.notify_all()

    def cancel(self, body: dict[str, Any] | None = None) -> None:
        with self._lock:
            if body is None:  # shutdown
                self._closed = True
            elif body.keys() != {"id"}:
                raise InvalidRequest("Name only the live check to stop.")
            elif body["id"] != self.id or self.state not in _ACTIVE:
                raise _changed()
            if self.state in _ACTIVE:
                self.state, self.question = "stopping", None
                self._lock.notify_all()

    # The worker side. KeyboardInterrupt follows the kit's Ctrl+C path; it is never sent to another thread.
    def pause(self, seconds: float = 0) -> None:
        until = time.monotonic() + seconds
        with self._lock:
            while True:
                now = time.monotonic()
                if self.state == "stopping" or eventlog.stopping() or now >= self._end:
                    raise KeyboardInterrupt
                if now >= until:
                    return
                self._lock.wait(min(until - now, 1))

    def show(self, text: str) -> None:
        with self._lock:
            self.lines.append(text)

    def ask(self, text: str, **choices: str) -> str:
        with self._lock:
            self.pause()
            self._due = min(self._end, time.monotonic() + QUESTION_SECONDS)
            self._answer, self.state = "", "asking"
            self.question = {"id": secrets.token_hex(16), "text": text,
                             "choices": [{"value": key, "label": label} for key, label in choices.items()]}
            while not self._answer:
                self.pause()
                left = self._due - time.monotonic()
                if left <= 0:
                    self.show("This question waited too long. Start the check again when you are ready.")
                    self.cancel({"id": self.id})
                    raise KeyboardInterrupt
                self._lock.wait(min(left, 1))
            self.pause()
            return self._answer

    def test_alert(self) -> bool | None:
        if self.ask("Send a CAPTCHA test to the configured phone alert address?", send="Send test alert", skip="Skip") != "send":
            return None
        return asyncio.run(phone_alert.send(get_settings(), test=True))

    def _work(self, url: str, second: str | None, token: str) -> None:
        state, report = "failed", None
        try:
            from ..live_check import from_page

            code, report = from_page(self, url, second, token)
            state = "cancelled" if code == 130 else "failed" if code == 2 else "done"
        except KeyboardInterrupt:
            state = "cancelled"
        except ConfigError:
            self.show("Another live check may be running. Finish it first, or check access to the live test folder.")
        except Exception:  # paths, logins and upstream replies must not go into a response or a log
            self.show("The live check could not finish. Check the local server and the live test folder.")
        finally:
            with self._lock:
                if self.state == "stopping":
                    state = "cancelled"
                if state != "done":
                    self.show("Messages on their way may still count. Use undo to check settings and test chats.")
                self.report, self.question, self.state = report, None, state


def add_routes(router: APIRouter, writes: Sequence[Any], live: Live) -> None:
    from .app import _trusted_caller
    from .dashboard import Forbidden, _body

    def allowed(request: Request) -> None:
        if not _trusted_caller(request, reads=request.method == "GET"):
            raise Forbidden("Only this computer or a trusted WireGuard peer can use live checks.")

    @router.get("/ui/api/live-check")
    async def current(request: Request) -> dict[str, Any]:
        allowed(request)
        return live.snapshot()

    @router.post("/ui/api/live-check/start", dependencies=list(writes))
    async def start(request: Request) -> dict[str, Any]:
        allowed(request)
        live.start(await _body(request), request.app.state.ui.token)
        return live.snapshot()

    @router.post("/ui/api/live-check/answer", dependencies=list(writes))
    async def answer(request: Request) -> dict[str, Any]:
        allowed(request)
        live.answer(await _body(request))
        return live.snapshot()

    @router.post("/ui/api/live-check/cancel", dependencies=list(writes))
    async def cancel(request: Request) -> dict[str, Any]:
        allowed(request)
        live.cancel(await _body(request))
        return live.snapshot()
