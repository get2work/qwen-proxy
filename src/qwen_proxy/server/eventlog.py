"""In-memory server logs and request summaries for the dashboard (``/ui/api/logs``, ``/ui/api/requests``).

Public API: LogLine, LogBuffer, LOGS, RequestSummary, RequestLog, REQUESTS, RequestRecorder, install, uninstall,
stopping, mask, set_secrets, set_account_secrets, secret_values, current, note, note_upload_limit, note_switch,
note_error, hold, timing_line, timing_health.

:func:`install` (at server start) adds a logging handler that keeps the last :data:`MAX_LINES` lines,
numbered, with secrets masked (:func:`mask`: ``sse.redact`` plus the configured API keys).
:class:`RequestRecorder` keeps one :class:`RequestSummary` per ``/v1/*`` request; the code that serves it
fills in what it knows through :func:`note` (a context variable, so it reaches the tasks the request starts).
A summary holds ids, models, statuses, times and counts, never prompt or reply text. A chat request's
``timing`` (:mod:`qwen_proxy.timing`) is logged at INFO when the request ends (:func:`timing_line`).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import re
import signal
import statistics
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import timing as timings
from ..errors import EmptyReply, classify
from ..mcp.manager import allow_transport_log
from ..sse import redact

__all__ = [
    "MAX_LINES", "MAX_REQUESTS", "LogLine", "LogBuffer", "LOGS", "RequestSummary", "RequestLog", "REQUESTS",
    "RequestRecorder", "install", "uninstall", "stopping", "mask", "set_secrets", "set_account_secrets", "secret_values", "current", "note",
    "note_upload_limit", "note_switch", "note_error", "hold",
    "timing_line", "timing_health",
]

log = logging.getLogger(__name__)

MAX_LINES = 2000
MAX_REQUESTS = 200
HEALTH_TIMINGS = 50  # /health.timing: medians over this many of the latest chat requests
_ERROR_CHARS = 300
_EXTRA = (
    (re.compile(r"(?i)\b((?:authorization|x-api-key|x-qp-token)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]+"), r"\1[redacted]"),
)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


# ---------------------------------------------------------------------------
# Masking

_secrets: tuple[str, ...] = ()
_account_secrets: dict[str, deque[str]] = {}  # an added account's id -> its latest emails and tokens
ACCOUNT_SECRETS = 8


def set_secrets(values: Iterable[str | None]) -> None:
    """Values masked wherever they appear in a log line: each whole value, whatever its length, and the parts of
    an ``access|refresh`` API key of 8 characters or more."""
    global _secrets
    found: set[str] = set()
    for value in values:
        value = (value or "").strip()
        if value:
            found.add(value)
        for part in value.split("|"):
            part = part.strip()
            if len(part) >= 8:
                found.add(part)
    _secrets = tuple(sorted(found, key=len, reverse=True))


def set_account_secrets(account_id: str, values: Iterable[str]) -> None:
    """Mask an added account's login in every log line from now on: the last :data:`ACCOUNT_SECRETS` values, as its
    tokens rotate."""
    kept = _account_secrets.setdefault(account_id, deque(maxlen=ACCOUNT_SECRETS))
    for value in values:
        if value and value not in kept:
            kept.append(value)


def secret_values(settings: Any) -> list[str | None]:
    """For :func:`set_secrets`: the value of every setting declared ``secret`` (API keys, login email and password)."""
    from ..settings import SETTINGS

    values = [getattr(settings, spec.attr, None) for spec in SETTINGS if spec.is_secret]
    if url := getattr(settings, "ntfy_url", None):
        values.append("ntfy://" + url.partition("://")[2])
        topic = url.rpartition("/")[2]
        if len(topic) >= 8:  # a short custom name could be a single letter in every log line
            values.append(topic)
    return values


def mask(text: str) -> str:
    """``text`` with Bearer values, JWTs, cookies, token fields and the configured API keys hidden."""
    for secret in _secrets:
        text = text.replace(secret, "[redacted]")
    for kept in list(_account_secrets.values()):
        for secret in list(kept):
            text = text.replace(secret, "[redacted]")
    text = redact(text)
    for pattern, replacement in _EXTRA:
        text = pattern.sub(replacement, text)
    return text


# ---------------------------------------------------------------------------
# Log lines


@dataclass(frozen=True)
class LogLine:
    seq: int
    t: str
    level: str
    levelno: int
    logger: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "t": self.t, "level": self.level, "logger": self.logger, "message": self.message}


class LogBuffer:
    """The last ``size`` log lines, numbered from 1. Thread-safe; :meth:`wait` wakes on a new line."""

    def __init__(self, size: int = MAX_LINES) -> None:
        self._lines: deque[LogLine] = deque(maxlen=size)
        self._lock = threading.Lock()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = set()
        self.last_seq = 0

    def add(self, level: str, levelno: int, logger: str, message: str, created: float | None = None) -> LogLine:
        with self._lock:
            self.last_seq += 1
            line = LogLine(self.last_seq, _iso(time.time() if created is None else created), level, levelno, logger,
                           message)
            self._lines.append(line)
            waiters = list(self._waiters)
        for loop, future in waiters:
            try:
                loop.call_soon_threadsafe(_wake, future)
            except RuntimeError:  # that loop is closed
                pass
        return line

    def since(self, after: int, *, limit: int = 500, level: int = 0) -> tuple[list[LogLine], int, int]:
        """``(lines, next, dropped)``: up to ``limit`` lines after ``after`` at ``level`` or above, the ``after``
        for the next call, and how many lines after ``after`` the ring buffer already dropped.

        An ``after`` beyond the last line (the server restarted) starts again from the beginning.
        """
        with self._lock:
            lines = list(self._lines)
            last = self.last_seq
        if after > last or after < 0:
            after = 0
        oldest = lines[0].seq if lines else last + 1
        dropped = max(0, oldest - after - 1)
        picked: list[LogLine] = []
        following = after
        for line in lines:
            if line.seq <= after:
                continue
            if len(picked) >= limit:
                break
            following = line.seq
            if line.levelno >= level:
                picked.append(line)
        return picked, following if len(picked) >= limit else max(following, last), dropped

    async def wait(self, after: int, timeout: float) -> bool:
        """True as soon as a line after ``after`` exists; False after ``timeout`` seconds."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        waiter = (loop, future)
        with self._lock:
            if self.last_seq > after:
                return True
            self._waiters.add(waiter)
        try:
            done, _ = await asyncio.wait({future}, timeout=timeout)
            return bool(done)
        finally:
            with self._lock:
                self._waiters.discard(waiter)
            future.cancel()

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self.last_seq = 0


def _wake(future: asyncio.Future[None]) -> None:
    if not future.done():
        future.set_result(None)


LOGS = LogBuffer()


class _Handler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.exc_info:
                message += "\n" + logging.Formatter().formatException(record.exc_info)
            LOGS.add(record.levelname, record.levelno, record.name, mask(message), record.created)
        except Exception:
            self.handleError(record)


_handler = _Handler()
_handler.addFilter(allow_transport_log)
_installed = 0
_attached: list[logging.Logger] = []
_stopping = False
_server: Any = None


def _uvicorn_server() -> Any:
    """The uvicorn Server running this app, found through the signal handler it installs; None if there is none."""
    try:
        owner = getattr(signal.getsignal(signal.SIGINT), "__self__", None)
    except (ValueError, OSError):
        return None
    return owner if hasattr(owner, "should_exit") else None


def install() -> None:
    """Start keeping log lines (server start). Nested calls are counted."""
    global _installed, _stopping, _server
    _installed += 1
    _stopping = False
    if _installed > 1:
        return
    _server = _uvicorn_server()
    targets = [logging.getLogger()]
    uvicorn_log = logging.getLogger("uvicorn")
    if not uvicorn_log.propagate:  # uvicorn configured its own logging: its lines never reach the root
        targets.append(uvicorn_log)
    for logger in targets:
        logger.addHandler(_handler)
    _attached[:] = targets


def uninstall() -> None:
    """Stop keeping log lines once every :func:`install` is matched; open log streams end."""
    global _installed, _stopping, _server
    _installed = max(0, _installed - 1)
    if _installed:
        return
    _stopping = True
    _server = None
    for logger in _attached:
        logger.removeHandler(_handler)
    _attached.clear()


def stopping() -> bool:
    """True once the server shuts down: uvicorn caught Ctrl+C (it waits for open streams before the app's own
    shutdown runs, so a log stream must notice this by itself), or the app shut down."""
    return _stopping or bool(getattr(_server, "should_exit", False))


# ---------------------------------------------------------------------------
# Request summaries


@dataclass
class RequestSummary:
    id: str
    t: str
    endpoint: str
    model: str | None = None
    model_used: str | None = None
    project: str | None = None
    project_source: str | None = None
    chat: str | None = None
    chat_id: str | None = None
    stream: bool = False
    status: int = 0
    duration_ms: int = 0
    queued_ms: int = 0
    tokens: dict[str, int] | None = None
    switches: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None
    backend: str | None = None            # "code" or "web" (code.router), and why
    backend_reason: str | None = None
    rollover: str | None = None           # "summary" or "full": the conversation outgrew its chat (chat_cache)
    history: dict[str, int] | None = None  # Qwen Code turns: {chars, duplicate, deduped} (QWEN_CODE_DEDUPE)
    tab: dict[str, Any] | None = None    # the Qwen tab at the last send (browser.py, tab_state)
    account: str | None = None            # once accounts were added: the id ("default" too) and label it ran on
    account_label: str | None = None
    # Only when Qwen refused an upload for a limit: {daily, recovers_at, inlined, shortened, left_out_chars, missing}
    # (client.py)
    upload_limit: dict[str, Any] | None = None
    # Only when the turn went to another account of its group (server/moving.py): {from, to, event, ms}, and ``backup``
    # or ``project`` when there is something to say.
    moves: list[dict[str, Any]] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic, repr=False)
    timing: timings.Timing = field(default_factory=timings.Timing, repr=False)

    @property
    def chat_timing(self) -> dict[str, Any] | None:
        """The timing object, for requests that sent a chat turn to Qwen; None for the rest."""
        return self.timing.as_dict(self.duration_ms) if self.timing.attempts else None

    def as_dict(self, *, accounts: bool = True) -> dict[str, Any]:
        """``accounts`` False: for a caller who may not know of them. Texts name them too, so an error is only its code then."""
        row = asdict(self)
        del row["started"]
        if not accounts:
            row["backend_reason"], row["error"] = None, self.error and self.error.split(":", 1)[0]
        if self.account is None or not accounts:
            del row["account"], row["account_label"]
        if self.upload_limit is None:
            del row["upload_limit"]
        else:
            row["upload_limit"]["uploads"] = self.timing.uploads  # here too: a refused request has no timing
        if not self.moves or not accounts:
            del row["moves"]
        row["timing"] = self.chat_timing
        return row


class RequestLog:
    """The last ``size`` request summaries and the number of tool calls returned since startup."""

    def __init__(self, size: int = MAX_REQUESTS) -> None:
        self._items: deque[RequestSummary] = deque(maxlen=size)
        self._open: dict[str, RequestSummary] = {}
        self._lock = threading.Lock()
        self._tool_calls = 0
        self.running = 0  # requests whose answer is not complete; counted on the event loop

    @property
    def tool_calls(self) -> int:
        with self._lock:
            return self._tool_calls

    def begin(self, summary: RequestSummary) -> None:
        with self._lock:
            self._open[summary.id] = summary

    def answering(self, account_id: str) -> bool:
        """Whether a request that is not over yet is on this account."""
        with self._lock:
            return any(summary.account == account_id for summary in self._open.values())

    def add(self, summary: RequestSummary) -> None:
        with self._lock:
            self._open.pop(summary.id, None)
            self._items.append(summary)
            if summary.endpoint == "/v1/chat/completions" and 200 <= summary.status < 300 and summary.error is None:
                self._tool_calls += summary.timing.tool_calls

    def recent(self, limit: int = MAX_REQUESTS) -> list[RequestSummary]:
        """Newest first."""
        with self._lock:
            items = list(self._items)
        return items[::-1][:limit]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._tool_calls = 0


REQUESTS = RequestLog()
_CURRENT: contextvars.ContextVar[RequestSummary | None] = contextvars.ContextVar("qwen_proxy_request", default=None)
_HOLDS: contextvars.ContextVar[contextlib.ExitStack | None] = contextvars.ContextVar("qwen_proxy_holds", default=None)


def current() -> RequestSummary | None:
    """The summary of the request being served, or None outside one."""
    return _CURRENT.get()


def note(**fields: Any) -> None:
    """Set fields of the summary of the request being served (none: nothing happens)."""
    summary = _CURRENT.get()
    if summary is not None:
        for name, value in fields.items():
            setattr(summary, name, value)


def hold(what: contextlib.AbstractContextManager[Any]) -> None:
    """Enter ``what`` until the request being served is over: its response complete, failed, or its client gone."""
    holds = _HOLDS.get()
    if holds is not None:
        holds.enter_context(what)


def note_upload_limit(**fields: Any) -> None:
    """Add ``fields`` to the current request's ``upload_limit``."""
    summary = _CURRENT.get()
    if summary is not None:
        summary.upload_limit = {**(summary.upload_limit or {}), **fields}


def note_switch(from_model: str, to_model: str, reason: str) -> None:
    summary = _CURRENT.get()
    if summary is not None:
        summary.switches.append({"from": from_model, "to": to_model, "reason": reason})


def note_error(exc: BaseException) -> None:
    summary = _CURRENT.get()
    if summary is not None:
        summary.error = _error_text(exc)


def timing_line(summary: RequestSummary) -> str | None:
    """``timing MODEL@PROJECT: total 35.2s = wait 0.0 + first byte 0.8 + waiting 3.3 + thinking 18.7 + answer 12.4
    + other 0.0 (attempts 1, captcha 0.0, mode Auto)``; ``mode`` is the thinking mode sent (left out when no turn was
    sent), ``retry`` joins the sum when an earlier attempt failed, ``rollover`` when the old chat was asked for a
    summary (``rollover summary`` or ``rollover full`` goes in the brackets when the conversation moved), ``upload``
    when the turn uploaded files (their count goes in the brackets, and ``not attached N`` for files Qwen's
    per-message caps left out; ``upload limit (N as text, M shortened, K missing)`` when Qwen took no more uploads), ``setup`` from 0.05 s on (chat creation, a
    captcha on ``chats/new``); ``stalls N`` goes in the brackets when the stall guard ended an attempt. ``other`` is what no phase covers (the login and project lookup, the end of the
    response), as on the page. ``account LABEL (ID)`` ends the brackets once accounts were added. None for a request that sent no chat turn."""
    times = summary.chat_timing
    if times is None:
        return None
    s = {key: times[key] / 1000 for key in times if key.endswith("_ms")}
    phases = ("queued_ms", "retry_ms", "rollover_ms", "upload_ms", "setup_ms", "first_byte_ms", "waiting_ms",
              "thinking_ms", "answer_ms")
    other = max(0, times["total_ms"] - sum(times[key] for key in phases)) / 1000
    model = summary.model_used or summary.model or "?"
    where = f"{model}@{summary.project}" if summary.project else model
    retry = f" + retry {s['retry_ms']:.1f}" if times["retry_ms"] else ""
    retry += f" + rollover {s['rollover_ms']:.1f}" if times["rollover_ms"] else ""
    retry += f" + upload {s['upload_ms']:.1f}" if times["uploads"] else ""
    retry += f" + setup {s['setup_ms']:.1f}" if times["setup_ms"] >= 50 else ""
    uploads = f", uploads {times['uploads']}" if times["uploads"] else ""
    uploads += f", not attached {times['not_attached']}" if times["not_attached"] else ""
    if summary.upload_limit is not None:
        met = summary.upload_limit
        more = "".join(f", {met[key]} {key}" for key in ("shortened", "missing") if met.get(key))
        uploads += f", upload {'limit' if met.get('daily') else 'rate limit'} ({met.get('inlined', 0)} as text{more})"
    uploads += f", stalls {times['stalls']}" if times["stalls"] else ""
    mode = f", mode {times['thinking_mode']}" if times["thinking_mode"] else ""
    mode += f", rollover {summary.rollover}" if summary.rollover else ""
    mode += f", account {summary.account_label} ({summary.account})" if summary.account else ""
    mode += f", moves {len(summary.moves)}" if summary.moves else ""
    return (f"timing {where}: total {s['total_ms']:.1f}s = wait {s['queued_ms']:.1f}{retry} + first byte "
            f"{s['first_byte_ms']:.1f} + waiting {s['waiting_ms']:.1f} + thinking {s['thinking_ms']:.1f} + answer "
            f"{s['answer_ms']:.1f} + other {other:.1f} (attempts {times['attempts']}{uploads}, captcha "
            f"{s['captcha_ms']:.1f}{mode})")


def timing_health(limit: int = HEALTH_TIMINGS) -> dict[str, Any]:
    """``/health.timing``: medians in ms over the latest ``limit`` chat requests (None when there is none yet)."""
    rows = [t for t in (s.chat_timing for s in REQUESTS.recent()) if t is not None][:limit]
    keys = {"total": "total_ms", "first_byte": "first_byte_ms", "waiting": "waiting_ms", "thinking": "thinking_ms",
            "answer": "answer_ms", "wait": "queued_ms", "setup": "setup_ms", "upload": "upload_ms"}
    medians = {name: round(statistics.median(r[key] for r in rows)) if rows else None for name, key in keys.items()}
    return {"requests": len(rows), **medians}


def _error_text(exc: BaseException) -> str:
    info = classify(exc)
    message = info.message
    if isinstance(exc, EmptyReply):
        message = message.split(": ", 1)[0]  # what follows is Qwen's reply text
    return mask(f"{info.code}: {message}")[:_ERROR_CHARS]


class RequestRecorder:
    """ASGI middleware: one :class:`RequestSummary` per ``/v1/*`` request, kept when its response is complete."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self.app(scope, receive, send)
            return
        summary = RequestSummary(uuid.uuid4().hex[:12], _iso(time.time()), scope["path"])
        kept = False
        REQUESTS.begin(summary)

        def keep(*, complete: bool) -> None:
            nonlocal kept
            if kept:
                return
            kept = True
            # A disconnected stream can return normally after sending HTTP 200 but no final body.
            if not complete and summary.error is None:
                summary.error = "the response ended early"
            summary.duration_ms = int((time.monotonic() - summary.started) * 1000)
            if summary.chat is None:
                summary.chat = "new" if summary.chat_id else "none"
            REQUESTS.add(summary)
            line = timing_line(summary)
            if line is not None:
                log.info("%s", line)

        async def recording(message: Message) -> None:
            if message["type"] == "http.response.start":
                summary.status = int(message["status"])
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                keep(complete=True)

        token = _CURRENT.set(summary)
        timed = timings.CURRENT.set(summary.timing)
        holds = contextlib.ExitStack()
        held = _HOLDS.set(holds)
        REQUESTS.running += 1
        try:
            await self.app(scope, receive, recording)
        except asyncio.CancelledError:
            summary.status = summary.status or 499
            summary.error = summary.error or "the client disconnected"
            raise
        except Exception as exc:
            summary.status = summary.status or 500
            summary.error = summary.error or _error_text(exc)
            raise
        finally:
            REQUESTS.running -= 1
            holds.close()
            _HOLDS.reset(held)
            timings.CURRENT.reset(timed)
            _CURRENT.reset(token)
            keep(complete=False)
