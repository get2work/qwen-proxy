"""FastAPI app and endpoints, incl. images, video and TTS (spec §3).

Public API: create_app, app.

Per request the server picks the Qwen login (``apikey.pick_key`` and ``KEYS``),
resolves the Qwen project BEFORE any output (so project refusals are real HTTP
400s), then runs the turn on the ChatBackend (``client.QwenClient``), through the chat cache
(``chat_cache.CACHE``) when the turn may continue an earlier chat. An ``AuthError`` raised
before any output refreshes the API key once and retries (spec §2.6).

Streaming (spec §3.3): wait up to :data:`PREFLIGHT_SECONDS` for the first event so
early failures become plain HTTP errors; then commit to SSE, send the role chunk,
one chunk per event and ``: keep-alive`` after :data:`HEARTBEAT_SECONDS` of upstream
silence. A failure after that is one ``data: {"error": ...}`` frame and ``[DONE]``.

A request runs on the default account unless it names an added one (``X-Qwen-Account``) or continues a chat of one
(:func:`_choose`), or its project is in a group of accounts (``accounts.Group``): then the group's first account. Everything
it does, and what it leaves behind, is that account's (``account_runtime``).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import contextvars
import inspect
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.datastructures import UploadFile

from .. import accounts, ending, phone_alert, waits
from ..account_runtime import DEFAULT_WEB, RUNTIMES, Chosen, CodeRuntime, DefaultWeb, WebAccount, not_for_this_caller, web_of
from ..attachments import check_messages
from ..contracts import (
    ASPECT_RATIOS,
    ChatBackend,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    MediaEvent,
    Message,
    ReasoningEvent,
    SpeechRequest,
    StreamEvent,
    ToolCall,
    ToolCallsEvent,
    UploadedFile,
    UploadSource,
    UsageEvent,
)
from ..errors import (
    AccountConflict,
    AccountError,
    AccountForbidden,
    AccountsUnreadable,
    AuthError,
    EmptyReply,
    InvalidRequest,
    KeyExpired,
    KeyRevoked,
    ModelUnavailable,
    ProjectError,
    QwenError,
    UnknownAccount,
    UnknownGroup,
    UnsupportedMediaType,
    UpstreamStalled,
    classify,
)
from ..mcp.http import McpEndpoint, endpoint_url
from ..mlx_support import MLX, MLX_HEADER
from ..model_info import prompt_chars
from ..models import DEFAULT_MODEL, FALLBACK_MODELS, ModelRef, expand_variants, parse_model_id, project_variants
from ..projects import ProjectDetails, ProjectRef
from ..rotation import Ask, Member, moving_groups
from ..settings import check_settings, display_url, get_settings
from ..signin import SIGNINS
from . import code_moving, eventlog, moving, shared
from .dashboard import install_dashboard
from .errors import install_handlers, sse_error_frame
from .eventlog import note
from .guard import RequestGuard

__all__ = ["create_app", "app"]

log = logging.getLogger("qwen_proxy.server")

# Read at use time, so tests can shorten them.
PREFLIGHT_SECONDS = 0.5
CODE_LOGIN_BROWSER_WAIT = 60.0  # the startup's Qwen Code login waits this long at most for the browser step
HEARTBEAT_SECONDS = 10.0
RECORDS_SECONDS = 1.5  # the shutdown writes what was recorded for this long before it closes anything...
LAST_RECORDS_SECONDS = 1.0  # ...and what closing changed for this long
END_SECONDS = 1.5  # then the process has this long to end by itself (ending.process_ends)
SHUTDOWN_SECONDS = 6.5  # the tray ends the process 15 s after it asked for the shutdown (tray_process._STOP_TIMEOUT)

SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}
_KEEPALIVE = ": keep-alive\n\n"
_DONE = "data: [DONE]\n\n"
_REUSABLE_CHAT_TYPES = ("t2t", "search")
_MAX_EMBEDDING_DIMENSIONS = 4096
# OpenAI clients send these on the image/TTS endpoints; Qwen does not know them.
_OPENAI_MEDIA_MODELS = ("dall-e", "gpt-image", "tts-", "gpt-4o-mini-tts", "sora")

BackendFactory = Callable[[], "Awaitable[ChatBackend] | ChatBackend"]
T = TypeVar("T")


class _Marker:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


_WAITING = _Marker("WAITING")
_END = _Marker("END")


# ---------------------------------------------------------------------------
# Request parsing


async def _json_body(request: Request) -> dict[str, Any]:
    # A cross-site page can send text/plain or a form without a CORS preflight, never application/json.
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json" and not media_type.endswith("+json"):
        raise UnsupportedMediaType("Content-Type must be application/json")
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise InvalidRequest("request body must be JSON") from None
    if not isinstance(body, dict):
        raise InvalidRequest("request body must be a JSON object")
    return body


def _opt_str(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidRequest(f"{key} must be a string")
    return value


def _req_str(body: dict[str, Any], key: str) -> str:
    value = _opt_str(body, key)
    if value is None or not value.strip():
        raise InvalidRequest(f"{key} is required")
    return value


def _flag(body: dict[str, Any], key: str) -> bool:
    value = body.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise InvalidRequest(f"{key} must be true or false")
    return value


def _only_one(body: dict[str, Any]) -> None:
    n = body.get("n")
    if n is not None and (isinstance(n, bool) or n != 1):
        raise InvalidRequest("only n=1 is supported")


def _messages(body: dict[str, Any]) -> list[Message]:
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise InvalidRequest("messages must be a non-empty list")
    if not all(isinstance(m, dict) for m in messages):
        raise InvalidRequest("every message must be an object")
    return messages


def _files(body: dict[str, Any]) -> list[UploadedFile]:
    files = body.get("files") or []
    if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
        raise InvalidRequest("files must be a list of uploaded-file objects")
    return files


def _media_model(model: str | None) -> str:
    if not model or model.lower().startswith(_OPENAI_MEDIA_MODELS):
        return DEFAULT_MODEL
    return model


def _aspect_ratio(size: str | None) -> str:
    """OpenAI ``size`` to a Qwen aspect ratio (spec §3.1); a ratio such as ``16:9`` passes through."""
    if not size:
        return "1:1"
    size = size.strip().lower()
    if size in ASPECT_RATIOS:
        return size
    if size == "1024x1792":
        return "9:16"
    if size in ("1792x1024", "1280x720") or size.startswith("1920"):
        return "16:9"
    if size == "1024x768":
        return "4:3"
    if size == "768x1024":
        return "3:4"
    return "1:1"


def _image_source(value: str) -> UploadSource:
    """A JSON ``image`` string: a ``data:`` URL or an http(s) URL. Local paths are refused."""
    if value.startswith("data:"):
        header, _, payload = value.partition(",")
        content_type = header[5:].split(";", 1)[0] or "image/png"
        try:
            data = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise InvalidRequest("image data URL is not valid base64") from None
        extension = content_type.rsplit("/", 1)[-1]
        return UploadSource(data=data, filename=f"image.{extension}", content_type=content_type)
    if value.startswith(("http://", "https://")):
        return UploadSource(url=value)
    raise InvalidRequest("image must be an http(s) URL, a data: URL or a multipart file upload")


# ---------------------------------------------------------------------------
# Account, login, refresh and projects


def _trusted_caller(request: Request, *, reads: bool = False) -> bool:
    """``reads``: nothing is changed, so an address typed into a local browser counts too."""
    from ..mcp.http import _local_request
    from ..wireguard import trusted

    settings = get_settings()
    return _local_request(request.scope, settings.port, typed=reads) or trusted(request.scope, settings)


async def _chosen(request: Request, body_token: Any = None, conversation_id: str | None = None, *,
                  parent_id: str | None = None, ref: ModelRef | None = None, messages: list[Message] | None = None) -> Chosen:
    from ..chat_log import CHATS

    # Both chat reuse and account rotation match a previous assistant reply. A new turn without a project needs no log.
    continuing = conversation_id or parent_id or any(m.get("role") == "assistant" for m in messages or [])
    # Leave validation of an explicit project where it was, after the caller's account permissions.
    header = get_settings().project_header and request.headers.get("x-qwen-project", "").strip()
    project = ref is not None and (ref.project is not None or header or _asked_project(request, ref, messages or []) is not None)
    if continuing or project:
        await CHATS.ready()
    return await shared.once_readable(lambda: _choose(request, body_token, conversation_id, ref=ref, messages=messages))


def _choose(request: Request, body_token: Any = None, conversation_id: str | None = None, *,
            ref: ModelRef | None = None, messages: list[Message] | None = None) -> Chosen:
    """The accounts this request runs on: the one ``X-Qwen-Account`` names, else the one its ``conversation_id``
    belongs to, else those of its group (:func:`_grouped`), else the default. Raises an AccountError rather than answer
    with another account. ``ref`` None: the endpoint has no project."""
    from ..apikey import request_key
    from ..chat_log import CHATS

    named = request.headers.getlist("x-qwen-account")
    record = CHATS.get(conversation_id) if conversation_id else None
    owner = record.account if record is not None and accounts.is_account_id(record.account) else None
    key = request_key(body_token if isinstance(body_token, str) else None, request.headers.get("authorization"),
                      request.headers.get("x-api-key"))
    if not named and owner is None:
        return _grouped(request, bool(key), record is not None, ref, messages or [])
    if len(named) > 1:
        raise InvalidRequest("X-Qwen-Account may be sent once")
    if not _trusted_caller(request):
        raise AccountForbidden("only a client on this computer or a trusted WireGuard peer may choose an account")
    if key:
        raise AccountConflict("a request uses an API key or an account, not both")
    chosen = RUNTIMES.choose(named[0]) if named else None
    if owner is not None:
        try:
            mine = RUNTIMES.choose(None, owner=owner)
        except UnknownAccount:
            raise UnknownAccount(f"chat {conversation_id} belongs to an account that was removed ({owner})") from None
        if chosen is not None and chosen.web is not mine.web:
            raise AccountConflict(f"chat {conversation_id} belongs to account {mine.label}, not {chosen.label}")
        chosen = chosen or mine
    elif record is not None and chosen is not None and not chosen.is_default:
        raise AccountConflict(f"chat {conversation_id} belongs to the default account, not {chosen.label}")
    assert chosen is not None
    if request.headers.getlist("x-qwen-group"):
        group = _named_group(request, accounts.load_groups())
        # One of a linked pair is enough: they are one login.
        if not any(a is not None and (a.id or accounts.DEFAULT) in ids
                   for a, ids in ((chosen.web, group.browser), (chosen.code, group.code))):
            raise AccountConflict(f"account {chosen.label} is not in group {group.name}")
    return chosen


def _named_group(request: Request, known: accounts.Accounts) -> accounts.Group:
    asked = request.headers.getlist("x-qwen-group")
    if len(asked) > 1:
        raise InvalidRequest("X-Qwen-Group may be sent once")
    group = known.group(asked[0])
    if group is None:
        raise UnknownGroup(f"no account group {asked[0].strip()[:60]!r}; `qwen-proxy accounts group list` shows them")
    return group


def _grouped(request: Request, own_key: bool, default_chat: bool, ref: ModelRef | None, messages: list[Message]) -> Chosen:
    """The accounts of a request that names none: its group's (``X-Qwen-Group``, else the one its project is in, else the
    one for other projects), or the default account's without a group. ``own_key``: a login of the caller's own is in no
    group. ``default_chat``: it goes on in a chat of the default account, which only that login has."""
    asked = bool(request.headers.getlist("x-qwen-group"))
    may_choose = _trusted_caller(request)
    if asked and not may_choose:  # before anything is looked up: the answer is the same whether the group exists
        raise not_for_this_caller()
    if own_key:
        if asked:
            raise AccountConflict("a request uses an API key or a group of accounts, not both")
        return RUNTIMES.choose(None)
    if not asked and (default_chat or ref is None):
        return RUNTIMES.choose(None)
    try:
        known = accounts.load_groups()
    except AccountsUnreadable as exc:
        if may_choose:
            raise
        accounts.configured()  # logs the problem, which names the file
        error = AccountsUnreadable("the accounts of this proxy cannot be used now; its log says why")
        error.busy = exc.busy
        raise error from None
    if not asked and not known.groups:
        return RUNTIMES.choose(None)
    group = _named_group(request, known) if asked else None
    if default_chat:
        if group is not None and accounts.DEFAULT not in group.browser:
            raise AccountConflict(f"the chat belongs to the default account, which is not in group {group.name}")
        return RUNTIMES.choose(None)
    project = None if ref is None else _asked_project(request, ref, messages)
    mine = known.group_of(project.name) if project is not None else None
    if group is not None and mine is not None and mine is not group:
        raise AccountConflict(f"project {project.name} is in group {mine.name}, not {group.name}")  # type: ignore[union-attr]
    group = group or mine or known.rest
    if group is None:
        return RUNTIMES.choose(None)
    if not may_choose and accounts.DEFAULT not in group.browser:
        raise not_for_this_caller()
    if project is not None and project.name:
        _note_left_chats(project.name, group)
    return RUNTIMES.of_group(known, group, only_default=not may_choose)


_left_noted: set[tuple[str, str]] = set()


def _note_left_chats(project: str, group: accounts.Group) -> None:
    """One WARNING per project when it has chats on an account outside its group: they do not come along."""
    from ..apikey import default_login
    from ..chat_log import CHATS

    if (project.casefold(), group.name) in _left_noted:
        return
    _left_noted.add((project.casefold(), group.name))
    left = accounts.outside(group, (r.account for r in CHATS.in_project(project)), default_login(get_settings())[0])
    if left:
        log.warning("project %s is in account group %s, but %d recorded chat(s) of it are on other accounts. They stay there: "
                    "a conversation goes on in a new chat of the group with the history its client sends, and only a request "
                    "with the old conversation_id still uses the old account", project, group.name, left)


def _note_account(account: Any) -> None:
    """The account a turn runs on, for the dashboard and the timing line; nothing while no account was added."""
    if account.id is not None or accounts.configured():
        note(account=account.id or accounts.DEFAULT, account_label=account.label)


@dataclass
class _Login:
    """The Qwen login of one request. :meth:`refresh` works at most once per request."""

    key: str | None = None
    token: str | None = None
    account: str | None = None
    refreshed: bool = False

    async def refresh(self, backend: ChatBackend) -> bool:
        if self.refreshed:
            return False
        self.refreshed = True
        if self.key is None:
            # No API key: the transport's own login (the Chrome tab's) is what expired.
            log.info("Qwen answered 401; renewing the transport's own login and retrying once")
            return await backend.transport.renew_login()
        from ..apikey import KEYS

        log.info("Qwen answered 401; refreshing the API key and retrying once")
        pair = await KEYS.access_token(self.key, backend.transport, force_refresh=True)
        self.token = pair.access
        return True


async def _login(request: Request, body_token: Any, backend: ChatBackend) -> _Login:
    from ..apikey import KEYS, account_id, pick_key

    if body_token is not None and not isinstance(body_token, str):
        raise InvalidRequest("token must be a string")
    account = web_of(backend)
    if account.id is not None:
        return _Login(account=account.id)  # its Chrome's own login; QWEN_API_KEY is the default account's
    key = pick_key(body_token or None, request.headers.get("authorization"), request.headers.get("x-api-key"), get_settings())
    if not key:
        return _Login()
    pair = await KEYS.access_token(key, backend.transport)
    return _Login(key=key, token=pair.access, account=account_id(key))


async def _with_refresh(login: _Login, backend: ChatBackend, call: Callable[[str | None], Awaitable[T]]) -> T:
    """Run a one-shot backend call; on AuthError refresh the key once and run it again."""
    try:
        return await call(login.token)
    except KeyExpired:
        raise
    except AuthError:
        if not await login.refresh(backend):
            raise
    return await call(login.token)


def _asked_project(request: Request, ref: ModelRef, messages: list[Message]) -> ProjectRef | None:
    from ..projects import project_from_request

    return project_from_request(
        header=request.headers.get("x-qwen-project"), suffix=ref.project, messages=messages, settings=get_settings(),
    )


async def _look_up_project(
    request: Request, ref: ModelRef, messages: list[Message], login: _Login, backend: ChatBackend,
    look: Callable[[ProjectRef, str | None], Awaitable[T]], without: T,
) -> tuple[ProjectRef | None, T]:
    """The project the request asks for, and what ``look`` finds for it on the account of ``backend``; ``without`` when the
    turn goes without a project there."""
    if ref.project is not None and not ref.project:
        raise ProjectError("the model id ends with '@' but names no project")
    settings = get_settings()
    project = _asked_project(request, ref, messages)
    if project is None:
        return None, without
    # ensure() itself falls back to the default project when a prompt-derived name is unusable: not on an account outside
    # that project's group.
    wanted = project
    if project.source == "prompt" and login.key is None and await shared.once_readable(
            lambda: _elsewhere(settings.project, backend)):
        wanted = replace(project, source="suffix")
    try:
        return project, await _with_refresh(login, backend, lambda token: look(wanted, token))
    except ProjectError as exc:
        if wanted is project:
            raise
        log.info("project %r from the system prompt: %s; the turn goes without a project, as %s is in another account group",
                 project.name, exc.message, settings.project)
        return project, without


async def _resolve_project(
    request: Request, ref: ModelRef, messages: list[Message], login: _Login, backend: ChatBackend,
) -> str | None:
    """Project id for this request, or None (spec §6). Errors here are 400s before any output."""
    projects = web_of(backend).projects
    project, project_id = await _look_up_project(
        request, ref, messages, login, backend,
        lambda wanted, token: projects.ensure(wanted, backend.transport, token=token, account=login.account), None)
    if project is not None and project_id is not None:
        try:
            name = projects.name_of(project_id)
        except Exception:  # the dashboard's summary is bookkeeping; it never fails a request
            name = None
        note(project=name or project.name or project_id, project_source=project.source)
    return project_id


async def _held_project(
    request: Request, ref: ModelRef, messages: list[Message], backend: ChatBackend, login: _Login, *, asked: bool = True,
) -> tuple[ProjectRef | None, ProjectDetails | None]:
    """:func:`_resolve_project` before the turn moves: the project it has on its own account ``backend``."""
    return (await _look_up_project(
        request, ref, messages, login, backend,
        lambda wanted, token: moving.held(wanted, backend, token, login.account, asked=asked), (None, None)))[1]


def _elsewhere(project: str | None, backend: ChatBackend) -> bool:
    """Whether ``project`` is in a group without the account of ``backend``."""
    group = accounts.load_groups().group_of(project)
    return group is not None and (web_of(backend).id or accounts.DEFAULT) not in group.browser


def _code_of_group(
    request: Request, body: dict[str, Any], ref: ModelRef, messages: list[Message], backend: ChatBackend | None,
    chosen: Chosen, default: Callable[[], ChatBackend | None],
) -> code_moving.CodeMoving | code_moving.OneCode | None:
    """What the group of the request means for its Qwen Code turn; None when it runs as without one."""
    rules = code_moving.code_rules(chosen)
    if rules is None:
        return code_moving.OneCode.of(chosen, body, messages)

    async def read() -> ProjectDetails | None:
        assert backend is not None
        login = await _login(request, body.get("token"), backend)
        project_id = await _resolve_project(request, ref, messages, login, backend)
        if project_id is None:
            return None
        return await web_of(backend).projects.details(project_id, backend.transport, token=login.token)

    return code_moving.CodeMoving(chosen, rules, request, body, messages, backend, default=default, enter=_note_account,
                                  asked=lambda: _asked_project(request, ref, messages), read=read)


async def _code_turn(
    request: Request, body: dict[str, Any], ref: ModelRef, messages: list[Message], backend: ChatBackend | None,
    chosen: Chosen, web: Callable[[dict[str, str] | None, bool], AsyncIterator[str]] | None = None,
    of_group: code_moving.CodeMoving | code_moving.OneCode | None = None, *, stalled: bool = False,
    continues: tuple[dict[str, str], bool] | None = None,
) -> Response | None:
    """The Qwen Code route (QWEN_CODE_MODE) first, BEFORE the web route's login and project lookup: those wait on
    the Chrome tab (a captcha, a block, a relogin), which is what this route is meant to get around. None: the web
    route goes on. ``web``: the web route's turn inside a Qwen Code stream that already began. ``stalled``: asked
    again after the web route stalled twice (None: the stall stands), ``continues`` in the web route's stream.
    ``backend`` None: a Qwen Code account without a browser account was chosen. ``of_group``: with ``CodeMoving`` the
    turn can go to another Qwen Code account of its group."""
    from ..code.router import PREFIX

    if isinstance(of_group, code_moving.CodeMoving):
        return await of_group.take(web, stalled=stalled, continues=continues)

    model = _opt_str(body, "model") or DEFAULT_MODEL
    explicit = model.lower().startswith(PREFIX)
    if chosen.code is None:  # never the default account's Qwen Code login instead
        if explicit:
            raise chosen.no_code(model)
        note(backend="web", backend_reason="the account has no Qwen Code account")
        return None
    down = of_group.web_down(stalled=stalled) if of_group is not None else None
    if isinstance(chosen.code, CodeRuntime):
        if chosen.code.route.may_take(body, stalled=stalled, web_down=down):
            try:
                await chosen.code.confirm()
            except AccountError as exc:
                by_browser = chosen.web is not None and (chosen.group is not None or chosen.label == chosen.web.label)
                if explicit or not (by_browser or stalled):
                    raise
                log.warning("Qwen Code route: not used: %s", exc.message)
                note(backend="web", backend_reason="the linked Qwen Code account has another login or cannot be checked")
                return None
    sees_web = backend is not None and chosen.code_sees_web

    async def project() -> tuple[str | None, str | None] | None:
        if _asked_project(request, ref, messages) is None:
            return None  # no project: nothing is asked of the web route
        if not sees_web:
            raise QwenError("no linked browser account that is known to have the same Qwen login")
        login = await _login(request, body.get("token"), backend)
        return await _resolve_project(request, ref, messages, login, backend), login.token

    _note_account(chosen.code)
    served = await chosen.code.route.serve(
        body, transport=backend.transport if sees_web else None, project=project, request=request, web=web,
        stalled=stalled, web_down=down, continues=continues)
    if served is None and of_group is not None:
        of_group.not_served()
    return served


# ---------------------------------------------------------------------------
# Running a turn


async def _aclose(events: Any) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        await close()


async def _turn_events(
    backend: ChatBackend, login: _Login, request: ChatRequest, *, use_cache: bool,
) -> AsyncIterator[StreamEvent]:
    """The backend's events, with the once-per-request refresh retry before any output."""
    from ..fallback import SendBudget

    if request.sends is None:
        request = replace(request, sends=SendBudget())  # the re-run after a 401 shares it
    yielded = False
    while True:
        if use_cache:
            events = web_of(backend).cache.chat(request, backend)
        else:
            events = backend.create_chat(request)
        try:
            async for event in events:
                yielded = True
                if isinstance(event, UsageEvent):
                    note(tokens={"prompt": event.input_tokens, "completion": event.output_tokens})
                elif isinstance(event, DoneEvent):
                    note(chat_id=event.conversation_id)
                yield event
            return
        except KeyExpired:
            raise
        except AuthError:
            if yielded or not await login.refresh(backend):
                raise
            request = replace(request, token=login.token)
        finally:
            await _aclose(events)


def _has_backup(model: str, chat_type: str) -> bool:
    from ..fallback import plan

    return plan(model, settings=get_settings(), chat_type=chat_type).has_next("rate_limit")


def _incomplete() -> QwenError:
    return QwenError("stream ended before the reply completed")


class _EventPump:
    """Drains an event iterator in its own task, so the response can wait on it with timeouts."""

    def __init__(self, events: AsyncIterator[StreamEvent]) -> None:
        self._events = events
        self._queue: asyncio.Queue[tuple[Any, BaseException | None]] = asyncio.Queue()
        self._getter: asyncio.Future[tuple[Any, BaseException | None]] | None = None
        self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        try:
            async for event in self._events:
                self._queue.put_nowait((event, None))
            self._queue.put_nowait((_END, None))
        except Exception as exc:
            self._queue.put_nowait((None, exc))
        finally:
            await _aclose(self._events)

    async def next(self, timeout: float) -> Any:
        """The next event, ``_END``, or ``_WAITING`` after ``timeout``; raises the stream's error."""
        if self._getter is None and self._queue.qsize() > 1:
            # The only reader can yield for fairness and cancellation without losing its place.
            await asyncio.sleep(0)
            item, error = self._queue.get_nowait()
        else:
            if self._getter is None:
                # Kept across timeouts, so an item is never lost to a cancelled get().
                self._getter = asyncio.ensure_future(self._queue.get())
            done, _ = await asyncio.wait({self._getter}, timeout=timeout)
            if not done:
                return _WAITING
            item, error = self._getter.result()
            self._getter = None
        if error is not None:
            raise error
        return item

    async def close(self) -> None:
        """Stop upstream (the client left or the reply finished)."""
        for future in (self._getter, self._task):
            if future is not None and not future.done():
                future.cancel()
        # Under a cancelled anyio scope this await re-raises; the cancel above already went out.
        await asyncio.wait({self._task})


@dataclass
class _Reply:
    """A whole turn, for non-streaming responses."""

    content: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    media: list[MediaEvent] = field(default_factory=list)
    usage: UsageEvent | None = None
    done: DoneEvent | None = None

    @property
    def text(self) -> str:
        return "".join(self.content)

    def urls(self, kind: str) -> list[str]:
        return [m.url for m in self.media if m.kind == kind]


def _media_markdown(event: MediaEvent) -> str:
    return f"![image]({event.url})\n\n" if event.kind == "image" else f"[video]({event.url})\n\n"


async def _collect(events: AsyncIterator[StreamEvent]) -> _Reply:
    reply = _Reply()
    try:
        async for event in events:
            if isinstance(event, ErrorEvent):
                raise event.error
            if isinstance(event, ContentEvent):
                reply.content.append(event.text)
            elif isinstance(event, ReasoningEvent):
                reply.reasoning.append(event.text)
            elif isinstance(event, MediaEvent):
                reply.media.append(event)
                reply.content.append(_media_markdown(event))
            elif isinstance(event, UsageEvent):
                reply.usage = event
            elif isinstance(event, ToolCallsEvent):
                reply.calls.extend(event.calls)
            elif isinstance(event, DoneEvent):
                reply.done = event
                return reply
    finally:
        await _aclose(events)
    raise _incomplete()


def _usage(event: UsageEvent | None) -> dict[str, int]:
    if event is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    total = event.total_tokens or event.input_tokens + event.output_tokens
    return {"prompt_tokens": event.input_tokens, "completion_tokens": event.output_tokens, "total_tokens": total}


def _done_fields(done: DoneEvent | None) -> dict[str, Any]:
    # Not OpenAI fields: they let a client continue the Qwen chat explicitly, and name the model that answered.
    if done is None:
        return {}
    fields = {"conversation_id": done.conversation_id, "parent_id": done.parent_id}
    if done.model:
        fields["qwen_model"] = done.model
    return fields


class _Answering:
    """``ChatRequest.on_model``: the model of the latest attempt, for the ``X-Qwen-Model`` header."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.account: str | None = None  # only for a turn that may go to another account of its group
        note(model_used=model)

    def __call__(self, model: str) -> None:
        self.model = model
        note(model_used=model)

    def header(self, done: DoneEvent | None = None) -> dict[str, str]:
        names = {"X-Qwen-Model": (done.model if done is not None and done.model else None) or self.model}
        return names if self.account is None else {**names, "X-Qwen-Account": self.account}

    def fields(self) -> dict[str, str]:
        return {} if self.account is None else {"qwen_account": self.account}


def _frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class _ChatChunks:
    """Renders events as ``chat.completion.chunk`` SSE frames."""

    def __init__(self, model: str, *, reasoning: bool = True) -> None:
        self.base = {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion.chunk",
                     "created": int(time.time()), "model": model}
        self.tool_calls = 0
        self.reasoning = reasoning  # QWEN_PROXY_REASONING
        self.reasoned = False  # a reasoning chunk went out
        self.answering: _Answering | None = None

    def _chunk(self, delta: dict[str, Any], finish: str | None = None, **extra: Any) -> str:
        return _frame({**self.base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra})

    def start(self) -> list[str]:
        # AI SDK / OpenCode need the role before any content.
        return [self._chunk({"role": "assistant", "content": ""})]

    def render(self, event: StreamEvent) -> tuple[list[str], bool]:
        if isinstance(event, ContentEvent):
            return [self._chunk({"content": event.text})], False
        if isinstance(event, ReasoningEvent):
            self.reasoned = self.reasoned or self.reasoning
            return ([self._chunk({"reasoning_content": event.text})] if self.reasoning else []), False
        if isinstance(event, MediaEvent):
            return [self._chunk({"content": _media_markdown(event)})], False
        if isinstance(event, UsageEvent):
            return [_frame({**self.base, "choices": [], "usage": _usage(event)})], False
        if isinstance(event, ToolCallsEvent):
            frames = [
                self._chunk({"tool_calls": [call.to_openai(index=self.tool_calls + i)]})
                for i, call in enumerate(event.calls)
            ]
            self.tool_calls += len(event.calls)
            return frames, False
        if isinstance(event, DoneEvent):
            finish = "tool_calls" if self.tool_calls else "stop"
            more = self.answering.fields() if self.answering is not None else {}
            return [self._chunk({}, finish, **_done_fields(event), **more)], True
        return [], False  # MediaDoneEvent says nothing new


class _TextChunks:
    """Renders events as ``text_completion`` SSE frames (``/v1/completions``)."""

    def __init__(self, model: str) -> None:
        self.base = {"id": "cmpl-" + uuid.uuid4().hex, "object": "text_completion",
                     "created": int(time.time()), "model": model}

    def _chunk(self, text: str, finish: str | None = None, **extra: Any) -> str:
        choice = {"text": text, "index": 0, "logprobs": None, "finish_reason": finish}
        return _frame({**self.base, "choices": [choice], **extra})

    def start(self) -> list[str]:
        return []

    def render(self, event: StreamEvent) -> tuple[list[str], bool]:
        if isinstance(event, ContentEvent):
            return [self._chunk(event.text)], False
        if isinstance(event, MediaEvent):
            return [self._chunk(_media_markdown(event))], False
        if isinstance(event, UsageEvent):
            return [_frame({**self.base, "choices": [], "usage": _usage(event)})], False
        if isinstance(event, DoneEvent):
            return [self._chunk("", "stop", **_done_fields(event))], True
        return [], False


@dataclass
class _Raised:
    """The event stream raised after the response began."""

    error: BaseException


# Qwen Code's turn after the web route stalled, in the stream already begun: (the stall, the stream's id and model,
# whether a role went out, whether reasoning went out) -> its frames.
Rescue = Callable[[UpstreamStalled, dict[str, str], bool, bool], AsyncIterator[Any]]


async def _before_reasoning(frames: AsyncIterator[Any], marker: str) -> AsyncIterator[Any]:
    """Qwen Code's SSE ``frames`` with ``marker`` before the first event that carries reasoning."""
    from ..code.router import _events, _payload

    async with contextlib.aclosing(frames):
        async for frame in frames:
            if marker and isinstance(frame, bytes):
                events = _events(frame)
                at = next((i for i, event in enumerate(events) if _reasons(_payload(event))), None)
                if at is not None:
                    frame = b"".join(events[:at]) + marker.encode() + b"".join(events[at:])
                    marker = ""
            yield frame


def _reasons(value: Any) -> bool:
    choices = value.get("choices") if isinstance(value, dict) else None
    if not isinstance(choices, list):
        return False
    deltas = [c["delta"] for c in choices if isinstance(c, dict) and isinstance(c.get("delta"), dict)]
    return any(isinstance(d.get("reasoning_content"), str) and d["reasoning_content"] for d in deltas)


async def _sse_body(pump: _EventPump, first: Any, renderer: _ChatChunks | _TextChunks, *,
                    start: bool = True, rescue: Rescue | None = None, late: bool = False) -> AsyncIterator[Any]:
    """``late``: the role goes out with the first event, not before. Until then the turn can go to another account, and
    the client has got nothing of a reply: only the headers and keep-alive comments."""
    waits = start and late and first is _WAITING
    try:
        if waits:
            yield _KEEPALIVE
        else:
            for frame in renderer.start() if start else ():
                yield frame
        item = first
        while True:
            while item is _WAITING:
                try:
                    item = await pump.next(HEARTBEAT_SECONDS)
                except Exception as exc:
                    item = _Raised(exc)
                if item is _WAITING:
                    yield _KEEPALIVE
            if item is _END or isinstance(item, (ErrorEvent, _Raised)):
                error = _incomplete() if item is _END else item.error
                if rescue is not None and isinstance(error, UpstreamStalled) and not error.output:
                    # Nothing of the answer went out: Qwen Code may take the turn on in this stream.
                    head = {key: renderer.base[key] for key in ("id", "model")}
                    reasoned = bool(getattr(renderer, "reasoned", False))
                    async with contextlib.aclosing(rescue(error, head, start and not waits, reasoned)) as frames:
                        async for frame in frames:
                            yield frame
                    return
                yield sse_error_frame(error)
                yield _DONE
                return
            frames, finished = renderer.render(item)
            if waits:
                waits, frames = False, [*renderer.start(), *frames]
            for frame in frames:
                yield frame
            if finished:
                yield _DONE
                return
            item = _WAITING
    finally:
        await pump.close()


async def _sse(
    events: AsyncIterator[StreamEvent], renderer: _ChatChunks | _TextChunks, answering: _Answering | None = None,
    rescue: Rescue | None = None,
) -> StreamingResponse:
    """Preflight, then commit to SSE (spec §3.3). ``X-Qwen-Model`` names the model answering at that moment;
    the final chunk's ``qwen_model`` names the one that finished (a refusal can switch it later). ``rescue``: see
    :func:`_sse_body`."""
    pump = _EventPump(events)
    try:
        first = await pump.next(PREFLIGHT_SECONDS)
        if first is _END:
            raise _incomplete()
        if isinstance(first, ErrorEvent):
            raise first.error
    except BaseException:
        await pump.close()
        raise
    headers = {**SSE_HEADERS, **(answering.header() if answering is not None else {})}
    late = answering is not None and answering.account is not None
    return StreamingResponse(_sse_body(pump, first, renderer, rescue=rescue, late=late), media_type="text/event-stream",
                             headers=headers)


async def _collect_while_connected(request: Request, events: AsyncIterator[StreamEvent]) -> _Reply:
    """:func:`_collect`, stopped (and its concurrency slot or queue place given up) when the client leaves."""
    collecting = asyncio.ensure_future(_collect(events))
    # Once the body is read, receive() returns only when the client disconnects (or the response is done).
    leaving = asyncio.ensure_future(request.receive())
    try:
        await asyncio.wait({collecting, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not collecting.done() and leaving.result().get("type") == "http.disconnect":
            collecting.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await collecting
            raise QwenError("the client disconnected")
        return await collecting
    finally:
        for task in (collecting, leaving):
            task.cancel()


# ---------------------------------------------------------------------------
# /health parts


def _health_part(name: str, read: Callable[[], dict[str, Any]], fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        return dict(read())
    except Exception as exc:  # /health must answer even when one part is broken
        log.warning("/health: %s unavailable: %s", name, exc)
        return fallback


def _captcha_snapshot() -> dict[str, Any]:
    from ..captcha import CAPTCHA

    return dict(CAPTCHA.snapshot())


def _login_health() -> dict[str, Any]:
    from ..relogin import RELOGIN

    return RELOGIN.snapshot()


def _cache_health() -> dict[str, Any]:
    from ..chat_cache import CACHE

    return CACHE.health()


def _project_health() -> dict[str, Any]:
    from ..projects import PROJECTS

    return PROJECTS.health()


def _refusal_health() -> dict[str, Any]:
    from ..client import REFUSALS

    return REFUSALS.health()


def _fallback_health() -> dict[str, Any]:
    from ..fallback import FALLBACKS

    return FALLBACKS.health()


def _models_health() -> dict[str, Any]:
    from ..model_info import LIVE, largest_context, overrides_from

    model_id, tokens = largest_context(LIVE.entries(), overrides=overrides_from(get_settings()))
    return {"largest": {"id": model_id, "context": tokens}}


def _concurrency_health() -> dict[str, Any]:
    from ..concurrency import TURNS

    return TURNS.health()


def _account_health() -> dict[str, Any]:
    from ..account import ACCOUNT

    return ACCOUNT.health()


def _usage_health() -> dict[str, Any]:
    from ..usage import USAGE

    return USAGE.health()


def _update_health() -> dict[str, Any]:
    from ..updates import UPDATES

    return UPDATES.status()


def _code_health() -> dict[str, Any]:
    from .. import code

    return code.snapshot()


def _accounts_health() -> dict[str, Any]:
    found = RUNTIMES.health()
    return {} if found is None else {"accounts": found}


def _rotation_health() -> dict[str, Any]:
    moves = moving.MOVES.moves or moving_groups()  # those of before stay, also when the second account was switched off since
    return {"rotation": moving.MOVES.health()} if get_settings().rotate and moves else {}


def _model_cards(ids: list[str], backend: ChatBackend | None, *, with_projects: bool = False) -> list[dict[str, Any]]:
    from ..model_info import model_card, overrides_from
    from ..projects import configured_names

    settings = get_settings()
    overrides = overrides_from(settings)
    created = int(time.time())
    listed = expand_variants(ids)
    if with_projects and settings.project_header and settings.list_project_models:
        # Clients such as Enma Studio offer only listed ids, so model@project must be listed to be usable.
        listed += project_variants(ids, configured_names(settings))
    live = web_of(backend).live
    return [model_card(model_id, live.entry(model_id), overrides=overrides, created=created) for model_id in listed]


def health_body(trusted: bool = True) -> dict[str, Any]:
    """What ``/health`` returns (the dashboard's status shows the same object). Which accounts there are, and what moves
    between them, only for a ``trusted`` caller."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": "qwen-proxy",
        "mcp_url": endpoint_url(settings),
        "tool_calls": eventlog.REQUESTS.tool_calls,
        "mlx": MLX.snapshot(),
        "captcha": _health_part("captcha", _captcha_snapshot, {
            "pending": False, "since": None, "waited": 0.0, "remaining": 0.0, "count": 0, "last_outcome": None,
        }),
        "login": _health_part("login", _login_health, {
            "method": "off", "attempts": 0, "last": None, "reason": None, "cooldown": 0.0, "running": False,
        }),
        "chat_reuse": _health_part("chat_reuse", _cache_health, {
            "enabled": settings.reuse_chats, "cached_chats": 0, "reused": 0, "new": 0, "last_reason": None,
            "rollovers": {"summary": 0, "full": 0},
        }),
        "project": _health_part("project", _project_health, {
            "name": settings.project, "id": settings.project_id, "warning": None, "last": None,
        }),
        "refusals": _health_part("refusals", _refusal_health, {
            "seen": 0, "tool": 0, "text": 0, "retried": 0, "recovered": 0, "undo_in_chat": True,
            "branch_rejected": 0, "undo_back_in": None,
        }),
        "fallback": _health_part("fallback", _fallback_health, {"by_reason": {}, "retries": 0, "last": None}),
        "models": _health_part("models", _models_health, {"largest": None}),
        "concurrency": _health_part("concurrency", _concurrency_health, {
            "limit": settings.max_concurrent, "active": 0, "queued": 0, "peak": 0,
            "min_interval": settings.min_interval, "per_minute": {"limit": settings.max_per_minute, "used": 0},
            "waited_ms_avg": 0,
        }),
        "account": _health_part("account", _account_health, {
            "memory": "unknown", "custom_instruction": "unknown", "tools_on": None,
        }),
        "usage": _health_part("usage", _usage_health, {
            "available": None, "plan": None, "agent": None, "credits": None, "reset_cards": None,
            "chat": {"exhausted": False, "recovers_at": None}, "models": [],
            "uploads": {"exhausted": False, "recovers_at": None, "seen_at": None, "message": None},
            "updated_at": None, "errors": {},
        }),
        "update": _health_part("update", _update_health, {
            "enabled": settings.update_check, "installed": None, "latest": None, "behind": None, "checked_at": None,
            "command": None,
        }),
        "code": _health_part("code", _code_health, {
            "mode": "off", "logged_in": False, "plan": None, "reserve": None, "remaining_pct": None,
            "remaining_read_at": None, "remaining_pct_age_s": None, "exhausted_until": None, "cooldown_until": None,
            "requests": 0, "fallbacks": 0, "empty_replies": 0, "last_error": None, "prompt_tokens": 0,
            "cached_tokens": 0, "history_chars": 0, "duplicate_chars": 0, "deduped_chars": 0,
        }),
        "timing": _health_part("timing", eventlog.timing_health, {
            "requests": 0, "total": None, "first_byte": None, "waiting": None, "thinking": None, "answer": None,
            "wait": None, "setup": None, "upload": None,
        }),
        **(_health_part("accounts", _accounts_health, {}) if trusted else {}),  # only once accounts were added
        **(_health_part("rotation", _rotation_health, {}) if trusted else {}),  # only where a turn can move
    }


async def _default_backend() -> ChatBackend:
    from ..client import get_backend

    return await get_backend()


async def _start_browser() -> None:
    """At startup: attach to or launch the browser and report the login; when logged in, read the live
    model list and the account settings (GETs only). Sends nothing to Qwen's chat."""
    try:
        backend = await _default_backend()
        transport = backend.transport
        if transport.kind != "browser":
            return
        from ..relogin import check_setup, method_of

        check_setup()  # the WARNING for password without credentials
        await transport.start()
        logged_in = await transport.logged_in()  # no auto-login here: the first chat request does it
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # serving goes on; the first request tries again
        log.error("could not start the browser: %s; it is tried again on the first request", exc)
        return
    from ..account import ACCOUNT

    ACCOUNT.logged_in = logged_in
    if not logged_in:
        method = method_of(get_settings())
        if method != "off":
            log.warning("not logged in: the first chat request logs the tab back in (QWEN_PROXY_AUTO_LOGIN=%s)", method)
        else:
            log.warning("not logged in: open the browser window and sign in; requests run as guest until then")
        return
    log.info("browser ready: logged in as user")
    await _read_account(backend)
    await _read_usage(backend)


async def _read_usage(backend: ChatBackend) -> None:
    """Qwen's usage and limits once at start, so the dashboard has them (GETs and the plan query). Only logged."""
    account = web_of(backend)
    try:
        await account.usage.read(backend.transport, await account.login_token(backend.transport))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.info("could not read Qwen's usage at start: %s", classify(exc).message)


async def _read_account(backend: ChatBackend) -> None:
    """The live model list (context windows, so chat reuse caps are right from the first turn) and the
    account's memory switches. A failure is only logged."""
    try:
        await backend.fetch_models()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("could not read the live model list at start: %s", classify(exc).message)
    await web_of(backend).switches.check(backend.transport)


async def _first_use(backend: ChatBackend) -> None:
    """What the start reads for the default account, for an added one when a request first needs it."""
    try:
        if await backend.transport.logged_in():
            await _read_account(backend)
            await _read_usage(backend)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # the request reports it
        log.info("account %s is not ready: %s", web_of(backend).label, classify(exc).message)


async def _watch_account() -> None:
    """After the start, every ``account.CHECK_EVERY`` s: read the account switches again while the browser is logged in."""
    from ..account import ACCOUNT, CHECK_EVERY

    while True:
        await asyncio.sleep(CHECK_EVERY)
        try:
            transport = (await _default_backend()).transport
            if transport.kind == "browser":
                ACCOUNT.logged_in = await transport.logged_in()
                if ACCOUNT.logged_in:
                    await ACCOUNT.check(transport, force=True)  # the loop keeps the hour; a sleep may wake a hair early
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the next hour tries again
            log.debug("account check skipped: %s", exc)


async def _background(browser_done: asyncio.Event) -> None:
    try:
        await _start_browser()
    finally:
        browser_done.set()
    await _watch_account()


async def _offer_code_login(browser_done: asyncio.Event) -> None:
    """At startup, once: with the Qwen Code route on and no login in its credentials file, start a device login and
    open its approval page (in the proxy's Chrome, so after the browser step). The code goes to the terminal only."""
    from ..code import router
    from ..code.login_flow import LOGIN

    mode = router.current_mode()
    if mode == "off" or router.CODE.auth.load() is not None:
        return
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(browser_done.wait(), CODE_LOGIN_BROWSER_WAIT)
    try:
        flow = await LOGIN.start()
    except Exception as exc:
        log.warning("Qwen Code is not logged in, and starting a login failed: %s", classify(exc).message)
        return
    if flow["state"] != "pending":
        return  # already over: its own line says how
    opened = {"chrome": "the approval page is open in a new window of the proxy's Chrome",
              "browser": "the approval page is open in your browser"}.get(str(flow["opened"]),
                                                                         "open the link printed below")
    log.warning("Qwen Code is not logged in (QWEN_CODE_MODE=%s): %s", mode, opened)
    lines = [f"Qwen Code login: approve the code {flow['user_code']} "
             f"(valid {max(0, round((flow['expires_at'] - time.time()) / 60))} min)"]
    if flow["opened"] not in ("chrome", "browser"):
        lines.append(f"  at {flow['authorization_url']}")
    lines.append("  in a browser signed in to chat.qwen.ai with the Plus or Pro account")
    with contextlib.suppress(OSError, AttributeError, ValueError):  # no console (pythonw)
        print("\n".join(lines), flush=True)


async def _watch_updates() -> None:
    from ..updates import UPDATES

    await UPDATES.watch()


# ---------------------------------------------------------------------------
# The app


def create_app(backend_factory: BackendFactory | None = None) -> FastAPI:
    """Build the server. ``backend_factory`` (sync or async) replaces ``client.get_backend``, for tests."""

    mcp = McpEndpoint()
    first_uses: set[asyncio.Future[None]] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from ..chat_log import CHATS

        CHATS.start()
        settings = get_settings()
        if settings.ui:
            eventlog.install()
            eventlog.set_secrets(eventlog.secret_values(settings))
        for problem in check_settings(settings):
            log.error("bad setting %s", problem)
        if settings.ui:
            log.info("dashboard: %s/ui", display_url(settings))
        if groups := moving_groups():
            log.info("a turn that meets a limit goes to the next account of its group (%s); `qwen-proxy config set QWEN_PROXY_ROTATE 0` "
                     "and a restart switch that off", ", ".join(group.name for group in groups))
        # In the background, so the server answers at once; a request meanwhile waits for the same browser.
        browser_done = asyncio.Event()
        starting = asyncio.ensure_future(_background(browser_done)) if backend_factory is None else None
        if starting is None:
            browser_done.set()
        checking = asyncio.ensure_future(_watch_updates()) if backend_factory is None else None
        code_login = asyncio.ensure_future(_offer_code_login(browser_done))
        try:
            async with mcp.run(settings):
                MLX.start(settings)
                try:
                    yield
                finally:
                    app.state.ui.live.cancel()
                    await write_records(RECORDS_SECONDS)  # first: the process may be ended before the rest is done
        finally:
            if settings.ui:
                eventlog.uninstall()
            await shutdown(app, starting, checking, code_login)

    async def write_records(seconds: float) -> None:
        """The records of chats and sends, for ``seconds`` at most: a disk that hangs keeps nothing from being closed."""
        from ..chat_log import CHATS
        from ..send_log import SENDS

        written = await asyncio.gather(CHATS.flush_apart(seconds), ending.within(seconds, SENDS.flush, seconds))
        if not all(written):
            log.warning("the last records of %s are not on disk yet; the shutdown goes on", " and ".join(
                what for what, ok in zip(("chats", "sends"), written, strict=True) if not ok))

    async def shutdown(app: FastAPI, *tasks: asyncio.Future[None] | None) -> None:
        """Close everything at once, in SHUTDOWN_SECONDS at most."""
        from .. import code
        from ..chat_log import CHATS
        from ..code.login_flow import LOGIN

        async def ended(*running: asyncio.Future[Any] | None) -> None:
            for task in running:
                if task is not None:
                    task.cancel()
            await asyncio.gather(*(t for t in running if t is not None), return_exceptions=True)

        signins = asyncio.ensure_future(ended(*SIGNINS.tasks()))

        async def added_accounts() -> None:
            await asyncio.wait({signins})  # they may be starting a Chrome
            await ended(*first_uses, *shared.STARTS.tasks())
            await RUNTIMES.close()

        async def web() -> None:
            await asyncio.wait({signins})
            await ended(*tasks)  # one of them may be starting the browser, another a login
            if backend_factory is None:
                from ..client import close_backend

                await close_backend()
            elif app.state.backend is not None:
                await app.state.backend.close()

        async def qwen_code() -> None:
            await LOGIN.close()
            await code.close()

        closing = {asyncio.ensure_future(work): what for what, work in (
            ("the local assistant", MLX.close()), ("the phone alerts", phone_alert.close()),
            ("the added accounts", added_accounts()), ("the Qwen backend", web()), ("the Qwen Code route", qwen_code()))}
        done, late = await asyncio.wait(closing, timeout=SHUTDOWN_SECONDS)
        for part in done:
            if not part.cancelled() and part.exception() is not None:
                log.warning("closing %s failed: %s", closing[part], part.exception())
        if late:
            log.warning("closing %s took more than %g s; it ends with the process",
                        ", ".join(closing[part] for part in late), SHUTDOWN_SECONDS)
            for part in late:
                part.cancel()
            await asyncio.wait(late, timeout=0.5)
        await write_records(LAST_RECORDS_SECONDS)  # what closing changed
        CHATS.flush_here()
        ending.process_ends(END_SECONDS)

    app = FastAPI(title="qwen-proxy", lifespan=lifespan)
    app.state.backend = None
    install_handlers(app)
    app.add_middleware(eventlog.RequestRecorder)
    app.add_middleware(mcp.middleware)
    app.add_middleware(RequestGuard)

    async def get_backend() -> ChatBackend:
        result = (backend_factory or _default_backend)()
        backend = await result if inspect.isawaitable(result) else result
        app.state.backend = backend
        return backend

    async def backend_of(chosen: Chosen) -> ChatBackend | None:
        """The web backend of the chosen account; None for a Qwen Code account without one."""
        account = chosen.web
        if account is None:
            return None
        if account is DEFAULT_WEB:
            return await get_backend()
        return backend_in_use(account)

    def backend_in_use(account: WebAccount) -> ChatBackend:
        first = not account.started or account.unread
        backend, account.unread = account.client(), False
        if first:
            read_first(backend)
        return backend

    def read_first(backend: ChatBackend) -> None:
        # An empty context: these reads are not the request's.
        reading = contextvars.Context().run(asyncio.ensure_future, _first_use(backend))
        first_uses.add(reading)
        reading.add_done_callback(first_uses.discard)

    def signed_in(account: DefaultWeb | WebAccount, backend: ChatBackend) -> None:
        """Somebody just signed in there: turns may go to it at once, and what a first use reads is read."""
        shared.STARTS.forget(account.id or accounts.DEFAULT)
        if account is DEFAULT_WEB:
            read_first(backend)
        else:
            backend_in_use(account)

    async def opened(member: Member) -> None:
        """``moving.usable``: the Chrome of an account to move to is started for whoever needs it."""
        account = member.runtime
        if account is DEFAULT_WEB:
            await moving.open_account(member, await get_backend())
            return
        account.unread = account.unread or not account.started  # read once it runs, not by a second start
        await moving.open_account(member, account.client())
        backend_in_use(account)

    async def web_backend(request: Request, body_token: Any = None, ref: ModelRef | None = None,
                          messages: list[Message] | None = None) -> ChatBackend:
        """The backend for an endpoint that only the web route has."""
        chosen = await _chosen(request, body_token, ref=ref, messages=messages)
        backend = await backend_of(chosen)
        if backend is None:
            raise chosen.no_web()
        _note_account(chosen.web)
        return backend

    def current_backend() -> ChatBackend | None:
        if backend_factory is not None:
            return app.state.backend
        # Startup and the account watcher use the process client without going through this app's getter.
        from ..client import existing_backend

        return existing_backend()

    install_dashboard(app, get_backend, current_backend, signed_in)  # after the guard: cover its refusals too

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health(request: Request) -> dict[str, Any]:
        return health_body(_trusted_caller(request, reads=True))

    async def model_ids(request: Request) -> tuple[list[str], ChatBackend | None]:
        """Live base model ids, or the built-in list when they cannot be read, and the backend they came from."""
        backend = None
        try:
            backend = await web_backend(request)
            login = await _login(request, None, backend)
            ids = list(await _with_refresh(login, backend, backend.fetch_models))
            if not ids:
                raise EmptyReply("the live model list is empty")
            if DEFAULT_MODEL not in ids:
                log.warning("the live model list lacks %s: the account is probably not logged in", DEFAULT_MODEL)
        except (KeyRevoked, AccountError):
            raise  # every chat would fail the same way, so say so instead of a stale list
        except AuthError as exc:
            log.warning(
                "Qwen refused the login while listing models (%s); serving the built-in list. Log in to "
                "chat.qwen.ai in the proxy's Chrome again or use a fresh QWEN_API_KEY", exc.message,
            )
            ids = list(FALLBACK_MODELS)
        except Exception as exc:
            if classify(exc).is_bug:
                raise
            log.warning("live model list unavailable (%s); serving the built-in list", classify(exc).message)
            ids = list(FALLBACK_MODELS)
        return ids, backend

    @app.get("/v1/usage")
    async def usage(request: Request) -> dict[str, Any]:
        """Qwen's usage and limits of the server's login, cached 3 min (``?refresh=1`` reads now)."""
        refresh = (request.query_params.get("refresh") or "").lower() in ("1", "true", "yes")
        backend = await web_backend(request)
        account, transport = web_of(backend), backend.transport
        return await account.usage.read(transport, await account.login_token(transport), refresh=refresh)

    @app.post("/v1/usage/reset")
    async def usage_reset(request: Request) -> dict[str, Any]:
        """Spend one reset card: only while QWEN_PROXY_ALLOW_API_RESET is on, and with ``confirm: true``."""
        from ..usage import AGENT_ONLY, ResetDisabled

        body = await _json_body(request)
        if not get_settings().allow_api_reset:
            log.warning("refused POST /v1/usage/reset: QWEN_PROXY_ALLOW_API_RESET is off")
            raise ResetDisabled("using reset cards through the API is off; turn it on with `qwen-proxy config set "
                                "QWEN_PROXY_ALLOW_API_RESET 1` (or use `qwen-proxy usage reset` or the dashboard). "
                                + AGENT_ONLY)
        grant_id = _req_str(body, "grant_id")
        if body.get("confirm") is not True:
            raise InvalidRequest("confirm must be true: this spends one of the account's reset cards. " + AGENT_ONLY)
        if "x-qwen-group" in request.headers:
            raise InvalidRequest("a reset card is spent on one login: name the account (X-Qwen-Account), not a group")
        backend = await web_backend(request)
        account, transport = web_of(backend), backend.transport
        result = await account.usage.use_reset_card(transport, grant_id, await account.login_token(transport))
        return {**result, "restored": "the weekly Agent limit only"}

    @app.get("/v1/models")
    async def list_models(request: Request) -> dict[str, Any]:
        return {"object": "list", "data": _model_cards(*await model_ids(request), with_projects=True)}

    @app.get("/v1/models/{model_id:path}")
    async def get_model(request: Request, model_id: str) -> dict[str, Any]:
        ref = parse_model_id(model_id)
        if ref.project is not None and not ref.project:
            raise ModelUnavailable(f"model {model_id!r} ends with '@' but names no project")
        ids, backend = await model_ids(request)
        base = ref.base.lower()
        if not any(known.lower() == base for known in ids):
            raise ModelUnavailable(f"model {model_id!r} is not in Qwen's model list")
        return _model_cards([model_id], backend)[0]

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Response:
        from ..chat_log import CHATS

        if MLX_HEADER in request.headers:
            raise InvalidRequest("MLX requests must go to a local MLX-VLM server, not qwen-proxy")
        body = await _json_body(request)
        model = _opt_str(body, "model") or DEFAULT_MODEL
        ref = parse_model_id(model)
        messages = _messages(body)
        check_messages(messages)  # both routes: a bad file is a 400 before Qwen Code or the web login is asked
        stream = _flag(body, "stream")
        waits.begin(stream, running=False)
        note(model=model, stream=stream)
        files = _files(body)
        tools = body.get("tools") or None
        if tools is not None and not isinstance(tools, list):
            raise InvalidRequest("tools must be a list")
        if body.get("tool_choice") == "none":
            tools = None
        # An explicit chat_type other than t2t beats the suffix, and so does an explicit reasoning_effort.
        explicit_type = _opt_str(body, "chat_type")
        chat_type = explicit_type if explicit_type and explicit_type != "t2t" else ref.chat_type or "t2t"
        effort = _opt_str(body, "reasoning_effort") or ref.reasoning_effort or "medium"

        conversation_id = _opt_str(body, "conversation_id")
        parent_id = _opt_str(body, "parent_id")
        eventlog.hold(CHATS.running(conversation_id))  # its login and project can take minutes before the turn begins
        chosen = await _chosen(request, body.get("token"), conversation_id, parent_id=parent_id, ref=ref, messages=messages)
        backend = await backend_of(chosen)
        of_group = _code_of_group(request, body, ref, messages, backend, chosen, current_backend)
        reasoning = get_settings().reasoning

        def asked_turn(**of_the_account: Any) -> ChatRequest:
            return ChatRequest(
                model=ref.base, messages=messages, chat_type=chat_type, reasoning_effort=effort,
                thinking_mode=_opt_str(body, "thinking_mode"), tools=tools, conversation_id=conversation_id,
                parent_id=parent_id, files=files, aspect_ratio=_opt_str(body, "aspect_ratio"),
                **of_the_account,
            )

        async def prepared(backend: ChatBackend, answering: _Answering | None = None, member: Member | None = None,
                           home: Member | None = None, carried: moving.Carried | None = None) -> moving.Prepared:
            """The turn for one account: its login and its project. ``home``: the account it moves to ``member`` from."""
            login = await _login(request, body.get("token"), backend)
            if member is None or home is None:
                project_id = await _resolve_project(request, ref, messages, login, backend)
                project = moving.Placed(project_id, None if member is None else web_of(backend).projects.name_of(project_id))
            else:
                await moving.signed_in(member, backend, login, opener)
                assert chosen.group is not None
                await moving.in_group(chosen.group.name, home, member)  # before its project gets anything
                held, details = own_project
                project = moving.Placed() if held is None or details is None else await _with_refresh(
                    login, backend, lambda token: moving.place(held, details, carried, backend, token, login.account))
            answering = answering or _Answering(ref.base)
            chat = asked_turn(token=login.token, account=login.account, project_id=project.id, on_model=answering)
            use_cache = chat.chat_type in _REUSABLE_CHAT_TYPES and not chat.files and not chat.conversation_id
            return moving.Prepared(backend, login, chat, use_cache, answering, project, None if home is None else own_side)

        def run(ready: moving.Prepared) -> AsyncIterator[StreamEvent]:
            return _turn_events(ready.backend, ready.login, ready.chat, use_cache=ready.use_cache)

        async def backend_on(member: Member) -> ChatBackend:
            return await get_backend() if member.id == accounts.DEFAULT else backend_in_use(member.runtime)

        async def prepared_on(member: Member, answering: _Answering | None, home: Member | None,
                              carried: moving.Carried | None) -> moving.Prepared:
            return await prepared(await backend_on(member), answering, member, home, carried)

        own_project: tuple[ProjectRef | None, ProjectDetails | None] = (None, None)
        own_side: tuple[ChatBackend, _Login] | None = None
        opener: Callable[[Member], Awaitable[None]] | None = opened

        async def reach(member: Member, home: Member, fits: Callable[[int], None], start: bool = True) -> None:
            nonlocal own_project, own_side, opener
            opener = opened if start else None
            assert chosen.group is not None
            asked = await moving.still_on(chosen.group.name, home)  # else only what is known of it counts
            there = await backend_on(home) if asked else home.runtime.client()  # first: a turn that must stay opens no Chrome
            login = await _login(request, body.get("token"), there)
            own_side = (there, login) if asked else None
            own_project = await _held_project(request, ref, messages, there, login, asked=asked)
            fits(prompt_chars(own_project[1].instruction) if own_project[1] is not None else 0)
            await moving.in_group(chosen.group.name, home, member)
            await moving.usable(member, get_backend, opener)

        async def web_turn(role_sent: bool = False) -> tuple[AsyncIterator[StreamEvent], _Answering]:
            if backend is None:
                raise chosen.no_web()
            waits.go_on()
            rules = moving.web_rules(chosen)
            if (rules is None or chat_type not in _REUSABLE_CHAT_TYPES or files or body.get("conversation_id")
                    or body.get("parent_id")):  # ids of one login
                _note_account(chosen.web)
                ready = await prepared(backend)
                return run(ready), ready.answering
            if role_sent:
                rules = replace(rules, on=False)  # part of the reply is out: only where the conversation is
            turn = moving.Moving(chosen, rules, Ask(ref.base, backup=_has_backup(ref.base, chat_type)), messages,
                                 request=asked_turn, prepare=prepared_on, run=run, enter=lambda member: _note_account(member.runtime),
                                 reach=reach, answering=_Answering(ref.base))
            if of_group is not None:
                of_group.web, turn.from_code = turn, bool(of_group.troubles)
            await turn.begin()
            return turn.events(), turn.answering

        async def web_frames(head: dict[str, str] | None, started: bool) -> AsyncIterator[str]:
            """The web route's turn after Qwen Code's empty replies, in the stream they began: its id and model,
            no second role chunk. Errors, the login's and the project's too, end it as an error frame."""
            from ..code.router import _beats

            renderer = _ChatChunks(model, reasoning=reasoning)
            renderer.base.update(head or {})
            turn = asyncio.ensure_future(web_turn(started))
            try:
                async for beat in _beats(turn):  # the login and the project lookup can wait on the tab
                    yield beat
                events, renderer.answering = turn.result()
            except Exception as exc:
                yield sse_error_frame(exc)
                yield _DONE
                return
            finally:
                turn.cancel()  # the client left while it waited
            late = renderer.answering.account is not None
            async with contextlib.aclosing(_sse_body(
                    _EventPump(events), _WAITING, renderer, start=not started, late=late)) as frames:
                async for frame in frames:
                    yield frame

        async def code_frames(stall: UpstreamStalled, head: dict[str, str], role: bool,
                              reasoned: bool) -> AsyncIterator[Any]:
            """Qwen Code's turn after the web route stalled twice, in the web route's stream (its id and model, no
            second role; after the web route's reasoning, a ``[switched to code/MODEL]`` line before Qwen Code's,
            as the web route marks its own resends); the stall's error frame when Qwen Code does not take it."""
            from ..code.router import _beats

            turn = asyncio.ensure_future(_code_turn(request, body, ref, messages, backend, chosen, None, of_group,
                                                    stalled=True, continues=(head, role)))
            served = None
            try:
                async for beat in _beats(turn):
                    yield beat
                served = turn.result()
            except Exception as exc:
                log.warning("Qwen Code could not take the turn the web route stalled on: %s", classify(exc).message)
            finally:
                turn.cancel()  # the client left while it waited
            if served is None:
                yield sse_error_frame(stall)
                yield _DONE
                return
            frames_of = served.body_iterator
            if reasoned:
                from ..code.router import PREFIX

                marker = _ChatChunks(model)
                marker.base.update(head)
                frames_of = _before_reasoning(frames_of, marker._chunk({"reasoning_content": (
                    f"\n\n[switched to {PREFIX}{served.headers.get('X-Qwen-Model', '')}]\n\n")}))
            async with contextlib.aclosing(frames_of) as frames:
                async for frame in frames:
                    yield frame

        async def after_stall(stall: UpstreamStalled) -> Response:
            """Qwen Code's turn after the web route stalled twice before anything went out; else the stall stands."""
            served = await _code_turn(request, body, ref, messages, backend, chosen, None, of_group, stalled=True)
            if served is None:
                raise stall
            return served

        served = await _code_turn(request, body, ref, messages, backend, chosen, web_frames if stream else None, of_group)
        if served is not None:
            return served
        events, answering = await (web_turn() if of_group is None else of_group.then(web_turn))
        if stream:
            renderer = _ChatChunks(model, reasoning=reasoning)
            renderer.answering = answering
            try:
                return await _sse(events, renderer, answering, code_frames)
            except UpstreamStalled as exc:
                return await after_stall(exc)
        try:
            reply = await _collect_while_connected(request, events)
        except UpstreamStalled as exc:
            return await after_stall(exc)  # nothing went out yet, whatever the backend had passed on
        message: dict[str, Any] = {
            "role": "assistant", "content": reply.text or None,
            "reasoning_content": ("".join(reply.reasoning) or None) if reasoning else None,
        }
        if reply.calls:
            message["tool_calls"] = [call.to_openai() for call in reply.calls]
        return JSONResponse({
            "id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if reply.calls else "stop"}],
            "usage": _usage(reply.usage), "qwen_model": answering.model, **_done_fields(reply.done),
            **answering.fields(),
        }, headers=answering.header(reply.done))

    @app.post("/v1/completions")
    async def completions(request: Request) -> Response:
        body = await _json_body(request)
        prompt = body.get("prompt")
        if isinstance(prompt, list):
            if len(prompt) != 1:
                raise InvalidRequest("only one prompt per request is supported")
            prompt = prompt[0]
        if not isinstance(prompt, str) or not prompt.strip():
            raise InvalidRequest("prompt must be a non-empty string")
        _only_one(body)
        model = _opt_str(body, "model") or DEFAULT_MODEL
        ref = parse_model_id(model)
        stream = _flag(body, "stream")
        note(model=model, stream=stream)
        messages: list[Message] = [{"role": "user", "content": prompt}]

        backend = await web_backend(request, body.get("token"), ref, messages)
        login = await _login(request, body.get("token"), backend)
        project_id = await _resolve_project(request, ref, messages, login, backend)
        answering = _Answering(ref.base)
        chat = ChatRequest(
            model=ref.base, messages=messages, chat_type=ref.chat_type or "t2t", reasoning_effort="none",
            token=login.token, account=login.account, project_id=project_id, on_model=answering,
        )
        events = _turn_events(backend, login, chat, use_cache=False)
        if stream:
            return await _sse(events, _TextChunks(model), answering)
        reply = await _collect_while_connected(request, events)
        return JSONResponse({
            "id": "cmpl-" + uuid.uuid4().hex, "object": "text_completion", "created": int(time.time()), "model": model,
            "choices": [{"text": reply.text, "index": 0, "logprobs": None, "finish_reason": "stop"}],
            "usage": _usage(reply.usage), "qwen_model": answering.model, **_done_fields(reply.done),
        }, headers=answering.header(reply.done))

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> dict[str, Any]:
        body = await _json_body(request)
        items = body.get("input")
        if isinstance(items, str):
            items = [items]
        if not isinstance(items, list) or not items:
            raise InvalidRequest("input must be a string or a non-empty list")
        dimensions = body.get("dimensions", 1536)
        if isinstance(dimensions, bool) or not isinstance(dimensions, int) or not 1 <= dimensions <= _MAX_EMBEDDING_DIMENSIONS:
            raise InvalidRequest(f"dimensions must be an integer from 1 to {_MAX_EMBEDDING_DIMENSIONS}")
        encoding = body.get("encoding_format") or "float"
        if encoding not in ("float", "base64"):
            raise InvalidRequest("encoding_format must be float or base64")
        # Qwen has no embeddings; zero vectors keep clients that probe this endpoint from failing.
        vector: Any = [0.0] * dimensions if encoding == "float" else base64.b64encode(bytes(4 * dimensions)).decode()
        return {
            "object": "list",
            "data": [{"object": "embedding", "index": i, "embedding": vector} for i in range(len(items))],
            "model": _opt_str(body, "model") or DEFAULT_MODEL,
            "usage": {"prompt_tokens": 0, "total_tokens": 0},
        }

    async def media_turn(
        request: Request, *, prompt: str, model: str | None, chat_type: str, kind: str, token: Any,
        aspect_ratio: str | None, upload: UploadSource | UploadedFile | None = None,
    ) -> dict[str, Any]:
        """One image/video turn; returns ``{created, data: [{url}]}``."""
        ref = parse_model_id(_media_model(model))
        note(model=model or ref.base, model_used=ref.base)
        messages: list[Message] = [{"role": "user", "content": prompt}]
        backend = await web_backend(request, token, ref, messages)
        login = await _login(request, token, backend)
        project_id = await _resolve_project(request, ref, messages, login, backend)
        files: list[UploadedFile] = []
        if isinstance(upload, UploadSource):
            source = upload
            files.append(await _with_refresh(login, backend, lambda t: backend.upload(source, token=t)))
        elif upload is not None:
            files.append(upload)
        chat = ChatRequest(
            model=ref.base, messages=messages, chat_type=chat_type, token=login.token, account=login.account,
            project_id=project_id, files=files, aspect_ratio=aspect_ratio,
        )
        reply = await _collect_while_connected(request, _turn_events(backend, login, chat, use_cache=False))
        urls = reply.urls(kind)
        if not urls:
            said = reply.text.strip()
            raise EmptyReply(f"Qwen returned no {kind}" + (f": {said[:300]}" if said else ""))
        return {"created": int(time.time()), "data": [{"url": url} for url in urls]}

    @app.post("/v1/images/generations")
    async def image_generations(request: Request) -> dict[str, Any]:
        body = await _json_body(request)
        prompt = _req_str(body, "prompt")
        _only_one(body)
        if body.get("response_format") not in (None, "url"):
            raise InvalidRequest("only response_format=url is supported")
        return await media_turn(
            request, prompt=prompt, model=_opt_str(body, "model"), chat_type="t2i", kind="image",
            token=body.get("token"), aspect_ratio=_aspect_ratio(_opt_str(body, "size")),
        )

    @app.post("/v1/images/edits")
    async def image_edits(request: Request) -> dict[str, Any]:
        upload: UploadSource | UploadedFile | None = None
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            form = await request.form()
            body: dict[str, Any] = {k: v for k, v in form.items() if isinstance(v, str)}
            image = form.get("image") or form.get("image[]")
            if isinstance(image, UploadFile):
                upload = UploadSource(
                    data=await image.read(), filename=image.filename or "image.png", content_type=image.content_type,
                )
            elif isinstance(image, str) and image.strip():
                upload = _image_source(image.strip())
        else:
            body = await _json_body(request)
            image = body.get("image")
            if isinstance(image, dict):
                upload = image
            elif isinstance(image, str) and image.strip():
                upload = _image_source(image.strip())
        if upload is None:
            raise InvalidRequest("image is required")
        prompt = _req_str(body, "prompt")
        size = _opt_str(body, "size")
        return await media_turn(
            request, prompt=prompt, model=_opt_str(body, "model"), chat_type="image_edit", kind="image",
            token=body.get("token"), aspect_ratio=_aspect_ratio(size) if size else None, upload=upload,
        )

    @app.post("/v1/videos/generations")
    async def video_generations(request: Request) -> dict[str, Any]:
        body = await _json_body(request)
        prompt = _req_str(body, "prompt")
        size = _opt_str(body, "size")
        return await media_turn(
            request, prompt=prompt, model=_opt_str(body, "model"), chat_type="t2v", kind="video",
            token=body.get("token"), aspect_ratio=_aspect_ratio(size) if size else None,
        )

    @app.post("/v1/audio/speech")
    async def audio_speech(request: Request) -> Response:
        body = await _json_body(request)
        text = _req_str(body, "input")
        audio_format = _opt_str(body, "response_format") or "wav"
        if audio_format not in ("wav", "pcm"):
            raise InvalidRequest("response_format must be wav or pcm")
        ref = parse_model_id(_media_model(_opt_str(body, "model")))
        note(model=_opt_str(body, "model") or ref.base, model_used=ref.base)
        messages: list[Message] = [{"role": "user", "content": text}]
        backend = await web_backend(request, body.get("token"), ref, messages)
        login = await _login(request, body.get("token"), backend)
        project_id = await _resolve_project(request, ref, messages, login, backend)
        speech = SpeechRequest(
            text=text, model=ref.base, voice=_opt_str(body, "voice"), token=login.token,
            project_id=project_id, wav=audio_format == "wav", account=login.account,
        )
        result = await _with_refresh(login, backend, lambda t: backend.speech(replace(speech, token=t)))
        media_type = "audio/wav" if result.format == "wav" else "audio/pcm"
        return Response(result.audio, media_type=media_type, headers={"X-Sample-Rate": str(result.sample_rate)})

    @app.get("/v1/audio/voices")
    async def audio_voices(request: Request) -> dict[str, Any]:
        backend = await web_backend(request)
        login = await _login(request, None, backend)
        return dict(await _with_refresh(login, backend, backend.tts_config))

    return app


app = create_app()
