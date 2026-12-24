"""Which chat turns go to Qwen Code (QWEN_CODE_MODE), and serving them.

Public API: MODES, PREFIX, DEFAULT_MODELS, DEFAULT_RESERVE, USAGE_MAX_AGE, PCT_MAX_AGE, parse_mode, parse_models,
check_reserve, wanted, Route, Unserved, Instruction, in_time, note_route, UseWeb, CodeState, CodeRoute, CODE, should_use_code,
inject_instruction.

Modes: ``off``; ``explicit`` (only ``code/<model>`` ids); ``prefer`` (every plain text turn whose model is in
QWEN_CODE_MODELS while the weekly Agent limit is above QWEN_CODE_RESERVE %); ``fallback`` (the same, but only
while the web route has a captcha pending or a hard block). A ``code/`` id always goes to Qwen Code and its
errors reach the client; an automatic turn that fails before the gateway's first event, or answers empty twice,
goes back to the web route (:class:`UseWeb`; a streamed one that already began goes on in the same response).
After a 402 the route is skipped until ``reset_at``, after a 429 for a cool-down.
The weekly % is ``usage.USAGE``'s last read (the dashboard's "Agent limit ... % left"); when it is older than
:data:`USAGE_MAX_AGE` one background read is started, never one per chat. A % last read more than
:data:`PCT_MAX_AGE` ago is unknown: ``prefer`` then stays on the web route, ``fallback`` (the web route is down
anyway) goes without the reserve.
Between the accounts of a group ``server.code_moving`` moves a turn, by what :meth:`CodeRoute.attempt` says.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, TypeVar

from .. import accounts, rotation, timing
from ..account_runtime import DEFAULT_WEB
from ..attachments import FILE_PARTS, FilePart, file_part, inline_text_files
from ..contracts import DEFAULT_MODEL
from ..errors import InvalidRequest, ProjectError, QwenError, classify
from ..models import parse_model_id
from ..send_log import CODE as CODE_ROUTE, SENDS
from .auth import CodeAuth
from .backend import (CodeAnswer, CodeBackend, CodeQuotaExhausted, CodeRateLimited, CodeUnavailable,
                      _DONE_EVENT, _events, _payload, _replace_data, dedupe_tool_results, deduping, drop_reasoning,
                      gateway_body)

__all__ = [
    "MODES", "PREFIX", "DEFAULT_MODELS", "DEFAULT_RESERVE", "USAGE_MAX_AGE", "PCT_MAX_AGE", "parse_mode",
    "parse_models", "check_reserve", "wanted", "Route", "Unserved", "Instruction", "in_time", "note_route", "UseWeb",
    "CodeState", "CodeRoute", "CODE", "should_use_code", "inject_instruction",
]

log = logging.getLogger(__name__)

MODES = ("off", "prefer", "fallback", "explicit")
PREFIX = "code/"  # "model@code" already means the Qwen project "code"
DEFAULT_MODELS = "qwen4-max,qwen3.8-max,qwen3.8-flash"
DEFAULT_RESERVE = 20
USAGE_MAX_AGE = 300.0
PCT_MAX_AGE = 1800.0  # reads keep failing while the web route is logged out or blocked; the last % stays
PROJECT_SECONDS = 10.0  # read at use, so tests can shorten it
RATE_COOLDOWN = 60.0
UNKNOWN_RESET = 3600.0
SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}
_DONE = b"data: [DONE]\n\n"
_TEXT_PARTS = ("text", "input_text")

T = TypeVar("T")
# The server's project lookup on the web route: None when the request names no project, else (project id, token).
ProjectLookup = Callable[[], Awaitable["tuple[str | None, str | None] | None"]]
# The web route's turn as SSE frames, for a stream that already began: (the stream's id and model, a role was sent).
WebStream = Callable[["dict[str, str] | None", bool], AsyncIterator[Any]]


# ---------------------------------------------------------------------------
# Settings (read at use; settings.py declares them as QWEN_CODE_*)


def parse_mode(value: str) -> str:
    mode = str(value or "").strip().lower()
    if mode not in MODES:
        raise ValueError(f"must be one of {', '.join(MODES)}")
    return mode


def parse_models(value: str) -> dict[str, str]:
    """``'a,b,web=code'``: web model id (case-insensitive) -> gateway model id; a bare name maps to itself."""
    mapping: dict[str, str] = {}
    for item in str(value or "").split(","):
        item = item.strip()
        if not item:
            continue
        web, _, code = item.partition("=")
        web, code = web.strip(), (code.strip() if _ else web.strip())
        if not web or not code or any(c.isspace() or c in "@/;" for c in web + code):
            raise ValueError(f"bad model item {item!r}: use 'model' or 'web-model=code-model'")
        mapping[web.casefold()] = code
    return mapping


def check_reserve(value: int) -> None:
    if not 0 <= value <= 100:
        raise ValueError("must be a percentage from 0 to 100")


def _setting(attr: str, default: Any) -> Any:
    from ..settings import get_settings

    return getattr(get_settings(), attr, default)


def current_mode() -> str:
    try:
        return parse_mode(_setting("code_mode", "off"))
    except ValueError:
        return "off"


def current_reserve() -> int:
    value = _setting("code_reserve", DEFAULT_RESERVE)
    return value if isinstance(value, int) and 0 <= value <= 100 else DEFAULT_RESERVE


def current_models() -> dict[str, str]:
    try:
        return parse_models(_setting("code_models", DEFAULT_MODELS))
    except ValueError:
        return parse_models(DEFAULT_MODELS)


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone().isoformat(timespec="seconds")


def remaining_pct(usage: Any = None) -> float | None:
    """The weekly Agent limit's % left at the last good read of ``usage`` (default ``usage.USAGE``), or None."""
    from ..usage import USAGE

    agent = (usage or USAGE).parts.get("agent") or {}
    value = agent.get("remaining_percent")
    return float(value) if isinstance(value, (int, float)) else None


def remaining_age(usage: Any = None) -> float | None:
    """Seconds since the weekly % was last read successfully, or None."""
    from ..usage import USAGE

    return (usage or USAGE).part_age("agent")


def fresh_pct(usage: Any = None) -> float | None:
    """:func:`remaining_pct` when it was read within :data:`PCT_MAX_AGE`, else None (unknown)."""
    age = remaining_age(usage)
    return remaining_pct(usage) if age is not None and age <= PCT_MAX_AGE else None


def web_down() -> bool:
    """The default account's web route has a captcha waiting or a hard block (QWEN_CODE_MODE=fallback)."""
    from .. import captcha

    return bool(captcha.CAPTCHA.pending) or captcha.block_error() is not None


# ---------------------------------------------------------------------------
# Decisions


@dataclass(frozen=True)
class Route:
    """Where one chat turn goes. ``model`` is the gateway model id for ``code``. ``event``: the limit of this account that
    keeps the turn on the web (``rotation``'s names); None when it would stay there with any account."""

    backend: str  # "code" | "web"
    reason: str
    model: str | None = None
    explicit: bool = False
    event: str | None = None


@dataclass(frozen=True)
class Unserved:
    """Why :meth:`CodeRoute.attempt` did not serve an automatic turn. ``event``: as in :class:`Route`. ``error``: what
    ended the attempt; None when nothing was sent."""

    reason: str
    event: str | None = None
    error: BaseException | None = None


@dataclass(frozen=True)
class Instruction:
    """What a turn's project says, read once for every account the turn is tried on. ``missing``: why it is not known."""

    project: str = ""
    text: str = ""
    files: int = 0
    missing: str | None = None


class UseWeb(QwenError):
    """An automatic Qwen Code turn failed before any byte reached the client: run it on the web route.

    It answers like its ``cause`` if nobody catches it.
    """

    def __init__(self, cause: BaseException, reason: str) -> None:
        info = classify(cause)
        super().__init__(info.message, status=getattr(cause, "status", None))
        self.http_status, self.error_type, self.code = info.http_status, info.error_type, info.code
        self.cause = cause
        self.reason = reason


def inject_instruction(messages: list[Any], instruction: str) -> list[Any]:
    """``messages`` with a project's instruction put in front of the first system message (or as a new one)."""
    out = list(messages)
    for index, message in enumerate(out):
        if not isinstance(message, dict) or message.get("role") not in ("system", "developer"):
            continue
        content = message.get("content")
        if isinstance(content, str):
            out[index] = {**message, "content": f"{instruction}\n\n{content}" if content else instruction}
            return out
        if isinstance(content, list):
            out[index] = {**message, "content": [{"type": "text", "text": instruction}, *content]}
            return out
    return [{"role": "system", "content": instruction}, *out]


def _off_route(body: Mapping[str, Any], chat_type: str | None, *, explicit: bool) -> str | None:
    """Why this turn cannot go to Qwen Code, or None."""
    asked = body.get("chat_type")
    if isinstance(asked, str) and asked and asked != "t2t":
        return f"chat type {asked}"
    if chat_type:
        return f"chat type {chat_type} (model suffix)"
    if body.get("files"):
        return "uploaded files"
    if body.get("conversation_id"):
        return "a Qwen chat named by conversation_id"
    if explicit:
        return None  # the gateway takes image_url parts itself; decide() refuses a file it cannot read
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict) or part.get("type") in _TEXT_PARTS:
                continue
            if part.get("type") not in FILE_PARTS:
                return "images or files in the messages"
            try:
                item = file_part(part)
            except InvalidRequest:
                return "images or files in the messages"  # the web route answers it with its 400
            if item is not None and item.kind != "text":
                return f"a file Qwen Code cannot read ({item.filename})"
    return None


def _unreadable_file(body: Mapping[str, Any]) -> FilePart | None:
    """The first file part Qwen Code cannot take as text (it has no file upload)."""
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            item = file_part(part)
            if item is not None and item.kind != "text":
                return item
    return None


def wanted(body: Mapping[str, Any]) -> Route:
    """What the request and the settings say, whichever account it runs on: ``code`` with the gateway's model, or
    ``web``. Raises InvalidRequest for a ``code/`` id that cannot go to Qwen Code."""
    model = body.get("model") if isinstance(body.get("model"), str) and body.get("model") else DEFAULT_MODEL
    mode = current_mode()
    if model[: len(PREFIX)].lower() == PREFIX:
        ref = parse_model_id(model[len(PREFIX):])
        if mode == "off":
            raise InvalidRequest(f"{model}: the Qwen Code route is off (QWEN_CODE_MODE=off)")
        problem = _off_route(body, ref.chat_type, explicit=True)
        if problem:
            raise InvalidRequest(f"{model}: {problem} cannot go to Qwen Code")
        unreadable = _unreadable_file(body)
        if unreadable is not None:
            raise InvalidRequest(
                f"{model}: {unreadable.filename} ({unreadable.type_name}) cannot go to Qwen Code, which reads "
                f"only text files; the web route takes it: use the model id without {PREFIX}")
        target = current_models().get(ref.base.casefold(), ref.base)
        return Route("code", "code/ model", target, explicit=True)
    if mode in ("off", "explicit"):
        return Route("web", f"QWEN_CODE_MODE={mode}")
    ref = parse_model_id(model)
    problem = _off_route(body, ref.chat_type, explicit=False)
    if problem:
        return Route("web", problem)
    target = current_models().get(ref.base.casefold())
    if target is None:
        return Route("web", f"{ref.base} is not in QWEN_CODE_MODELS")
    return Route("code", f"QWEN_CODE_MODE={mode}", target)


def note_route(route: Route, *, stalled: bool = False) -> None:
    """The decision, for the request's row in the dashboard."""
    from ..server.eventlog import note

    if not stalled:
        note(backend=route.backend, backend_reason=route.reason)
        return
    note(backend=route.backend,
         backend_reason=route.reason if route.backend == "code" else f"web route stalled; {route.reason}")
    log.info("The web route stalled on this turn; %s (%s)", "Qwen Code takes it" if route.backend == "code"
             else "it cannot go to Qwen Code and ends with the stall", route.reason)


class CodeState:
    """Counters and the 402/429 marks, for /health and the routing."""

    def __init__(self, *, wall: Callable[[], float] = time.time) -> None:
        self._wall = wall
        self.clear()

    def clear(self) -> None:
        self.requests = 0
        self.fallbacks = 0
        self.empty_replies = 0  # gateway attempts that ended with no content and no tool call
        self.prompt_tokens = 0  # every attempt's usage.prompt_tokens, and the part the prompt cache served
        self.cached_tokens = 0
        self.history_chars = 0  # the text of every turn's messages as the client sent them (QWEN_CODE_DEDUPE)
        self.duplicate_chars = 0  # the part of it in tool results that repeat an earlier one, removed or not
        self.deduped_chars = 0  # what the pointers took out
        self.last_error: str | None = None
        self.exhausted_until: float | None = None
        self.cooldown_until: float | None = None
        self.projects_noted: set[str] = set()
        self.passed_over: str | None = None  # why turns of its group do not use this account; one WARNING per reason

    def exhausted(self) -> bool:
        if self.exhausted_until is not None and self._wall() >= self.exhausted_until:
            log.info("Qwen Code's weekly limit should be back now; trying it again")
            self.exhausted_until = None
        return self.exhausted_until is not None

    def cooling(self) -> bool:
        if self.cooldown_until is not None and self._wall() >= self.cooldown_until:
            self.cooldown_until = None
        return self.cooldown_until is not None

    def note_failure(self, exc: BaseException) -> None:
        if isinstance(exc, CodeQuotaExhausted):
            now = self._wall()
            until = exc.reset_at if exc.reset_at is not None and exc.reset_at > now else now + UNKNOWN_RESET
            if self.exhausted_until != until:
                log.warning("Qwen Code's weekly limit is used up until %s; turns go to the web route", _iso(until))
            self.exhausted_until = until
        elif isinstance(exc, CodeRateLimited):
            self.cooldown_until = self._wall() + (exc.retry_after or RATE_COOLDOWN)
        self.last_error = classify(exc).message[:300]


class CodeRoute:
    """The route: its login, its gateway client and its state. :data:`CODE` is the default account's. ``web``: the web
    login (``account_runtime``) with the same weekly limit and projects, whose trouble QWEN_CODE_MODE=fallback is for.
    ``account``: whose sends its turns are (``send_log``)."""

    def __init__(self, auth: CodeAuth | None = None, backend: CodeBackend | None = None, *,
                 wall: Callable[[], float] = time.time, web: Any = DEFAULT_WEB, account: str = accounts.DEFAULT) -> None:
        self.web = web
        self.account = account
        self.auth = auth or CodeAuth()
        self.backend = backend or CodeBackend(self.auth)
        self.state = CodeState(wall=wall)
        self._wall = wall
        self._usage_task: asyncio.Future[None] | None = None
        self._unknown_warned = False  # one WARNING per stretch without a fresh weekly %
        self._dedupe_warned = False  # one WARNING per process when the duplicate scan fails

    def clear(self) -> None:
        self.state.clear()
        self.backend.markers = True

    async def close(self) -> None:
        if self._usage_task is not None and not self._usage_task.done():
            self._usage_task.cancel()
        await self.backend.close()
        await self.auth.close()

    def _web_down(self) -> bool:
        if self.web is DEFAULT_WEB:
            return web_down()
        return bool(self.web.captcha.pending or self.web.captcha.blocked)

    # -- deciding -------------------------------------------------------------------

    def may_take(self, body: Mapping[str, Any], *, stalled: bool = False, web_down: bool | None = None) -> bool:
        """False when the mode alone keeps this turn off Qwen Code, so nothing need be asked about its login."""
        mode = current_mode()
        if mode == "off":
            return False
        if str(body.get("model") or "")[: len(PREFIX)].lower() == PREFIX or mode == "prefer":
            return True
        return mode == "fallback" and (stalled or (self._web_down() if web_down is None else web_down))

    def decide(self, body: Mapping[str, Any], *, transport: Any = None, stalled: bool = False,
               web_down: bool | None = None) -> Route:
        """Where this ``/v1/chat/completions`` body goes. Raises InvalidRequest only for a ``code/`` id that
        cannot go there. ``transport`` lets a stale weekly % be read again in the background. ``stalled``: the web
        route stalled on this turn (QWEN_PROXY_STALL_TIMEOUT), which counts as down, like a captcha. ``web_down``: that of
        a whole group of accounts, instead of this one's."""
        route, mode = wanted(body), current_mode()
        if route.explicit or mode in ("off", "explicit"):
            return route
        if self.auth.load() is None:
            return Route("web", "not logged in to Qwen Code")
        if route.backend == "web":
            return route
        target = route.model
        if self.state.exhausted():
            return Route("web", f"Qwen Code's weekly limit is used up until {_iso(self.state.exhausted_until)}",
                         event="code_quota")
        if self.state.cooling():
            return Route("web", f"Qwen Code is rate-limited until {_iso(self.state.cooldown_until)}", event="code_rate")
        if mode == "fallback" and not (stalled or (self._web_down() if web_down is None else web_down)):
            return Route("web", "the web route is up (QWEN_CODE_MODE=fallback)")
        self._read_usage_if_stale(transport)
        left, reserve = fresh_pct(self.web.usage), current_reserve()
        down = "web route stalled" if stalled else "web route down"
        if left is None:
            if mode == "prefer":
                return Route("web", f"usage unknown: no weekly Agent limit read in the last {PCT_MAX_AGE / 60:g} min",
                             event=rotation.RESERVE)
            if not self._unknown_warned:
                self._unknown_warned = True
                log.warning("Qwen Code used without a fresh weekly %%; the reserve is not enforced")
            return Route("code", f"{down}, weekly Agent limit unknown: the reserve is not enforced", target)
        self._unknown_warned = False
        if left <= reserve:
            return Route("web", f"weekly Agent limit {left:g}% left, at or below the {reserve}% reserve",
                         event=rotation.RESERVE)
        why = f"{down}, " if mode == "fallback" else ""
        return Route("code", f"{why}weekly Agent limit {left:g}% left > {reserve}% reserve", target)

    def _read_usage_if_stale(self, transport: Any) -> None:
        web = self.web
        if transport is None or not web.usage.stale_for(USAGE_MAX_AGE):
            return
        if self._usage_task is not None and not self._usage_task.done():
            return

        async def read() -> None:
            try:
                await web.usage.read(transport, await web.login_token(transport), refresh=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the last value stays; the next stale decision tries again
                log.info("could not read Qwen's usage for the Qwen Code route: %s", classify(exc).message)

        self._usage_task = asyncio.ensure_future(read())

    # -- serving --------------------------------------------------------------------

    async def serve(self, body: Mapping[str, Any], *, stalled: bool = False, **how: Any) -> Any:
        """The response when Qwen Code serves this turn, else None: the web route goes on (also after an
        automatic turn failed before any byte). ``how``: :meth:`attempt`'s."""
        found = await self.attempt(body, stalled=stalled, **how)
        if not isinstance(found, Unserved):
            return found
        if found.error is not None:
            self.leave_to_web(found, stalled=stalled)
        return None

    async def attempt(self, body: Mapping[str, Any], *, project_id: str | None = None, transport: Any = None,
                      token: str | None = None, project: ProjectLookup | None = None,
                      instruction: Callable[[], Awaitable[Instruction]] | None = None, request: Any = None,
                      web: WebStream | None = None, stalled: bool = False, web_down: bool | None = None,
                      continues: tuple[dict[str, str], bool] | None = None, posting: Callable[[], None] | None = None) -> Any:
        """The response when this account serves the turn, else an :class:`Unserved`. A ``code/`` id's errors are raised.

        ``project`` (the server's) is called only for a Qwen Code turn, so deciding never waits on the web route;
        ``instruction`` too, which gives the instruction itself, from whichever account it was read. ``web_down``: see
        :meth:`decide`.
        ``request`` (Starlette's) stops a non-streamed turn when its client disconnects. ``web`` runs a streamed
        turn on the web route inside the response already begun, after empty replies. ``stalled``: the web route
        stalled on this turn twice; None then means the turn fails with that stall. ``continues``: the web
        route's stream this turn goes on in (its id and model, whether a role went out). ``posting`` is called right
        before the turn goes out to the gateway."""
        route = self.decide(body, transport=transport, stalled=stalled, web_down=web_down)
        note_route(route, stalled=stalled)
        if route.backend != "code":
            return Unserved(route.reason, route.event)
        try:
            return await self.run(body, route, project_id=project_id, transport=transport, token=token,
                                  project=project, instruction=instruction, request=request, web=web, continues=continues,
                                  posting=posting)
        except UseWeb as exc:
            return Unserved(exc.reason, rotation.event_of(exc.cause, CODE_ROUTE), exc.cause)

    def leave_to_web(self, failed: Unserved, *, stalled: bool = False) -> None:
        """Count and say that a turn which failed here goes to the web route, or ends with the stall it came from."""
        from ..server.eventlog import note

        self.state.fallbacks += 1
        if stalled:
            note(backend="web", backend_reason=f"web route stalled; Qwen Code failed before output: {failed.reason}")
            log.info("Qwen Code failed before any output (%s); the turn ends with the web route's stall", failed.reason)
            return
        note(backend="web", backend_reason=f"Qwen Code failed before output: {failed.reason}")
        log.info("Qwen Code failed before any output (%s); the turn goes to the web route", failed.reason)

    async def run(self, body: Mapping[str, Any], route: Route, *, project_id: str | None = None,
                  transport: Any = None, token: str | None = None, project: ProjectLookup | None = None,
                  instruction: Callable[[], Awaitable[Instruction]] | None = None, request: Any = None,
                  web: WebStream | None = None, continues: tuple[dict[str, str], bool] | None = None,
                  posting: Callable[[], None] | None = None) -> Any:
        """Serve ``route``; an automatic route raises :class:`UseWeb` for a failure before the gateway's first
        event. After it the turn is metered: its errors reach the client.

        An empty reply (no content and no tool call, reasoning only included) is asked again once, unless it ended
        on ``finish_reason: length`` (it would again); then an automatic turn goes to the web route and a ``code/``
        id's client gets it as it came. A streamed turn begins at the gateway's first event and goes on in that
        response (:meth:`_stream`), or in the web route's (``continues``, see :meth:`serve`)."""
        from ..server.eventlog import note
        from ..settings import get_settings

        model = str(body.get("model") or DEFAULT_MODEL)
        asked = parse_model_id(model[len(PREFIX):] if route.explicit else model)
        effort = body.get("reasoning_effort")
        if not isinstance(effort, str) or not effort:
            effort = asked.reasoning_effort
        messages = inline_text_files(list(body.get("messages") or []))
        self.state.requests += 1
        note(model_used=str(route.model))
        try:
            if instruction is not None:
                messages = self._instructed(messages, await instruction(), route)
            elif project is not None:
                messages = await self._carry_project(messages, project, route, transport)
            elif project_id:
                messages = await self._with_project(messages, project_id, transport, token)
            payload, thinking = gateway_body({**body, "messages": messages}, model=str(route.model), effort=effort)
            counts = self._dedupe(payload)
        except InvalidRequest:
            raise
        except QwenError as exc:
            raise self._failed(exc, route, "the project's instruction could not be read") from None
        reasoning = get_settings().reasoning
        clock = timing.current()
        headers = {"X-Qwen-Backend": "code", "X-Qwen-Model": str(route.model)}
        send = clock.sending = SENDS.send(
            account=self.account, route=CODE_ROUTE, model=route.model, asked=asked.base, after=clock.sending,
            chat_type="t2t", chars=None if counts is None else counts["chars"] - counts["deduped"])
        if body.get("stream") is True:
            clock.attempt()
            clock.send(f"code {thinking}")
            watch = _Watch(clock, None, self.state)
            try:
                # Qwen Code marks the conversation for the cache only on streamed requests: the others are one-offs.
                relay = await self.backend.stream(payload, observe=watch, strip_reasoning=not reasoning, send=send,
                                                  posting=posting)
            except QwenError as exc:
                clock.failed()
                raise self._failed(exc, route, classify(exc).code) from None
            self._count(counts)
            turn = self._stream(relay, watch, route, payload, thinking, strip=not reasoning, web=web, counts=counts,
                                continues=continues)
            return _streaming(turn, {**SSE_HEADERS, **headers})
        payload["stream_options"] = {"include_usage": True}  # the gateway's own answer comes only when finished
        for tries in (1, 2):
            clock.attempt()
            clock.send(f"code {thinking}")
            if tries > 1:
                send = clock.sending = send.repeat()
            answer = CodeAnswer()
            watch = _Watch(clock, answer, self.state)
            try:
                relay = await self.backend.stream(payload, observe=watch, history=False, send=send, posting=posting)
            except QwenError as exc:
                clock.failed()
                failed = self._failed(exc, route, classify(exc).code)
                if tries > 1 and isinstance(failed, UseWeb):
                    self._count(counts, served=False)
                raise failed from None
            if tries == 1:
                self._count(counts)
            try:
                await _while_connected(request, _drain(relay))
                if relay.error is not None:
                    raise relay.error
            except BaseException as exc:
                if isinstance(exc, QwenError) and not isinstance(exc, _ClientGone):
                    self.state.note_failure(exc)
                raise
            finally:
                clock.end()
                if relay.done and relay.error is None and not watch.answering():
                    relay.finish("empty_reply")
                relay.close()
            if watch.answering():
                break
            then = self._empty(clock, watch, route, tries, web=True)
            if then == "keep":
                break
            if then == "web":
                self._count(counts, served=False)
                raise UseWeb(CodeUnavailable("Qwen Code sent an empty reply"), _empty_reason(clock))
        value = answer.result()
        if not reasoning:
            drop_reasoning(value)
        # The assembled reply can join fragments or omit message-only events seen by the watch.
        clock.tool_calls = sum(len(c["message"].get("tool_calls", ())) for c in value["choices"])
        return _json_response(value, headers)

    def _dedupe(self, payload: dict[str, Any]) -> dict[str, int] | None:
        """With QWEN_CODE_DEDUPE, replace the duplicate tool results of ``payload``; their counts either way. Once
        per turn: the retry after an empty reply sends the same payload. A failing scan leaves ``payload`` as it came
        and returns None (the turn is not counted): an optional counter must never fail a turn."""
        try:
            shorter, counts = dedupe_tool_results(payload["messages"], apply=deduping())
        except Exception as exc:
            if not self._dedupe_warned:
                self._dedupe_warned = True
                log.warning("the duplicate tool result scan failed (%s); turns go up as they came, uncounted",
                            type(exc).__name__)
            return None
        if shorter is not None:
            payload["messages"] = shorter
        return counts

    def _count(self, counts: dict[str, int] | None, *, served: bool = True) -> None:
        """Add a turn's history counts once the gateway has answered it, or take them back (``served`` False) when
        the turn then goes to the web route: a web-route record has no ``history``."""
        from ..server.eventlog import note

        if counts is None:
            return
        sign = 1 if served else -1
        self.state.history_chars += sign * counts["chars"]
        self.state.duplicate_chars += sign * counts["duplicate"]
        self.state.deduped_chars += sign * counts["deduped"]
        note(history=counts if served else None)

    def _failed(self, exc: QwenError, route: Route, reason: str) -> QwenError:
        self.state.note_failure(exc)
        if route.explicit:
            return exc
        return UseWeb(exc, reason)

    def _empty(self, clock: timing.Timing, watch: _Watch, route: Route, tries: int, *, web: bool) -> str:
        """Count and log an empty reply; what comes next: ``retry`` (the gateway once more), ``web`` (the web
        route) or ``keep`` (the client gets it as it came: a code/ id, or no web route to go to)."""
        from ..server.eventlog import note

        self.state.empty_replies += 1
        length = clock.finish_reason == "length"
        then = "retry" if tries == 1 and not length else "keep" if route.explicit or not web else "web"
        why = {"retry": "asking again", "web": "the turn goes to the web route", "keep": "the client gets it"}[then]
        log.warning("Qwen Code sent an empty reply: no content and no tool call (finish_reason %s, %s completion "
                    "tokens, %d reasoning chars); %s%s", clock.finish_reason,
                    "?" if watch.completion is None else watch.completion, clock.reasoning_chars, why,
                    " without asking again: it ran out of tokens and would again" if length and tries == 1 else "")
        if then != "keep":
            clock.failed()
            note(tokens=None)
        if then == "retry":
            note(backend_reason=f"{route.reason}; asked again after an empty reply")
        return then

    async def _stream(self, relay: Any, watch: _Watch, route: Route, payload: dict[str, Any], thinking: str, *,
                      strip: bool, web: WebStream | None, counts: dict[str, int] | None = None,
                      continues: tuple[dict[str, str], bool] | None = None) -> AsyncIterator[Any]:
        """A streamed turn, from the gateway's first event: thinking goes out live and ``: keep-alive`` comments
        fill every silence of the web route's interval. An empty reply is asked again, then run on the web route
        (``web``), in this same response: one stream with the first attempt's id and model, one role, one [DONE].
        With ``continues`` every attempt is rewritten to go on in the web route's stream instead."""
        from ..server.errors import sse_error_frame
        from ..server.eventlog import note

        clock = watch.clock
        sent = _Sent(*continues) if continues is not None else _Sent()
        opening: asyncio.Future[Any] | None = None
        why = "empty reply"
        try:
            for tries in (1, 2):
                outcome: dict[str, list[bytes]] = {}
                async for chunk in self._attempt(relay, sent, outcome, later=tries > 1 or continues is not None):
                    yield chunk
                if "empty" in outcome:
                    relay.finish("empty_reply")
                relay.close()
                if "empty" not in outcome:
                    clock.end()
                    return
                then = self._empty(clock, watch, route, tries, web=web is not None)
                if then == "keep":
                    yield b"".join(outcome["empty"])
                    clock.end()
                    return
                if then == "web":
                    why = _empty_reason(clock)
                    break
                clock.attempt()
                clock.send(f"code {thinking}")
                watch = _Watch(clock, None, self.state)
                clock.sending = clock.sending.repeat()
                opening = asyncio.ensure_future(self.backend.stream(payload, observe=watch, strip_reasoning=strip,
                                                                    send=clock.sending))
                async for beat in _beats(opening):
                    yield beat
                try:
                    relay = opening.result()
                except QwenError as exc:
                    clock.failed()
                    self.state.note_failure(exc)
                    if route.explicit or web is None:
                        yield sse_error_frame(exc).encode()
                        yield _DONE
                        return
                    why = f"the retry after an empty reply failed: {classify(exc).code}"
                    break
            assert web is not None
            self.state.fallbacks += 1
            self._count(counts, served=False)
            note(backend="web", backend_reason=f"Qwen Code failed before output: {why}")
            log.info("Qwen Code sent no answer (%s); the turn goes on on the web route in the same response", why)
            async with contextlib.aclosing(web(sent.head, sent.role)) as frames:
                async for frame in frames:
                    yield frame
        except Exception as exc:  # after the first byte: the stream ends with an error event, as on the web route
            log.warning("the Qwen Code stream failed: %s", classify(exc).message)
            yield sse_error_frame(exc).encode()
            yield _DONE
        finally:
            if opening is not None and not opening.done():
                opening.cancel()
            relay.close()

    async def _attempt(self, relay: Any, sent: _Sent, outcome: dict[str, list[bytes]], *,
                       later: bool) -> AsyncIterator[Any]:
        """One gateway attempt into the client's stream. Until its first content or tool call, an event that ends
        it (a finish_reason, usage, [DONE]) is held: ``outcome["empty"]`` gets what was held when none came. A
        ``later`` attempt is rewritten to continue the first one (:meth:`_Sent.continued`)."""
        from ..server.errors import sse_error_frame
        from ..server.eventlog import note

        held: list[bytes] = []
        live = noted = False
        chunk: bytes | None = relay.first
        reading: asyncio.Future[bytes | None] | None = None
        try:
            while True:
                out: list[bytes] = []
                for event in _events(chunk or b""):
                    value = _payload(event)
                    event = sent.continued(event, value) if later else sent.see(event, value)
                    if not live:
                        kind = _kind(value)
                        if kind in ("answer", "error"):
                            live, out, held = True, out + held, []
                        elif kind == "end" or held:  # held from the first end on, so the order stays
                            held.append(event)
                            continue
                    out.append(event)
                if relay.error is not None and not noted:  # the gateway's own error event: relayed, and marked
                    noted = True
                    self.state.note_failure(relay.error)
                    note(error="Qwen Code returned an error in the stream")
                if out:
                    yield b"".join(out)
                beat, keepalive = _heartbeat()
                reading = reading or asyncio.ensure_future(relay.read())
                done, _ = await asyncio.wait({reading}, timeout=beat)
                if not done:
                    chunk = None
                    yield keepalive
                    continue
                finished, reading = reading, None
                chunk = finished.result()
                if chunk is None:
                    break
        except CodeUnavailable as exc:  # a break: after what came, as an error event
            self.state.note_failure(exc)
            yield b"".join(held) + sse_error_frame(exc).encode() + _DONE
            return
        finally:
            if reading is not None:
                reading.cancel()
        if not live and relay.done:
            outcome["empty"] = held
            return
        tail = b"".join(held)
        if relay.error is not None:
            yield tail + (b"" if relay.done else _DONE)
        elif not relay.done:
            exc = CodeUnavailable("the Qwen Code stream ended before [DONE]")
            self.state.note_failure(exc)
            yield tail + sse_error_frame(exc).encode() + _DONE
        elif tail:
            yield tail

    async def _carry_project(self, messages: list[Any], project: ProjectLookup, route: Route,
                             transport: Any) -> list[Any]:
        """``messages`` with the instruction of the request's project, which only the web route can read. While that
        route has a captcha or a block, or when the lookup fails or takes over :data:`PROJECT_SECONDS` (a logged-out
        tab being logged back in, a captcha showing up), the turn goes without it: this route exists for exactly
        those times. A refused project (:class:`ProjectError`, a 400 on the web route too) is raised."""
        from ..server.eventlog import note

        async def lookup() -> list[Any]:
            if self._web_down():
                raise _WebDown("the web route has a captcha or a block")
            found = await project()
            if found is None or not found[0]:
                return messages
            return await self._with_project(messages, found[0], transport, found[1])

        found, why = await in_time(lookup())
        if why is None:
            return found or messages
        log.warning("Qwen Code route: this turn goes without its project's instruction (%s)", why)
        note(backend_reason=f"{route.reason}; without the project's instruction: {why}")
        return messages

    def _instructed(self, messages: list[Any], found: Instruction, route: Route) -> list[Any]:
        from ..server.eventlog import note

        if found.missing is not None:
            note(backend_reason=f"{route.reason}; without the project's instruction: {found.missing}")
        elif found.project:
            self._note_files(found.project, found.project, found.files)
        return inject_instruction(messages, found.text) if found.text.strip() else messages

    async def _with_project(self, messages: list[Any], project_id: str, transport: Any,
                            token: str | None) -> list[Any]:
        projects = self.web.projects
        details = await projects.details(project_id, transport, token=token)
        self._note_files(project_id, projects.name_of(project_id) or project_id, details.files)
        return inject_instruction(messages, details.instruction) if details.instruction.strip() else messages

    def _note_files(self, key: str, name: str, files: int) -> None:
        if key not in self.state.projects_noted:
            self.state.projects_noted.add(key)
            log.info("Qwen Code route: project %s's instruction goes in the system message; its files are not "
                     "carried (%d)", name, files)

    # -- reporting -------------------------------------------------------------------

    def model_ids(self) -> list[str]:
        """``code/<id>`` for /v1/models, while the route is not off."""
        if current_mode() == "off":
            return []
        return [PREFIX + model for model in dict.fromkeys(current_models().values())]

    def snapshot(self) -> dict[str, Any]:
        usage = self.web.usage
        status = self.auth.status()
        exhausted = self.state.exhausted()
        return {
            "mode": current_mode(), "logged_in": status["logged_in"], "plan": status["plan"],
            "reserve": current_reserve(), "remaining_pct": remaining_pct(usage), "remaining_read_at": _iso(usage.updated_at),
            "remaining_pct_age_s": None if (age := remaining_age(usage)) is None else round(age),
            "exhausted_until": _iso(self.state.exhausted_until) if exhausted else None,
            "cooldown_until": _iso(self.state.cooldown_until) if self.state.cooling() else None,
            "requests": self.state.requests, "fallbacks": self.state.fallbacks,
            "empty_replies": self.state.empty_replies, "last_error": self.state.last_error,
            "prompt_tokens": self.state.prompt_tokens, "cached_tokens": self.state.cached_tokens,
            "history_chars": self.state.history_chars, "duplicate_chars": self.state.duplicate_chars,
            "deduped_chars": self.state.deduped_chars,
        }


class _WebDown(QwenError):
    """The web route cannot be asked now (a captcha waits, or a hard block): nothing is sent to it."""


async def in_time(lookup: Coroutine[Any, Any, T], seconds: float | None = None) -> tuple[T | None, str | None]:
    """What ``lookup`` reads through the web route within ``seconds`` (:data:`PROJECT_SECONDS`), else why there is nothing.
    A refused project (:class:`ProjectError`) is raised."""
    seconds = PROJECT_SECONDS if seconds is None else seconds
    task = asyncio.ensure_future(lookup)
    try:
        return await asyncio.wait_for(asyncio.shield(task), seconds), None
    except ProjectError:
        raise
    except asyncio.TimeoutError:
        task.add_done_callback(_consume)  # it goes on, and fills the project caches for later turns
        return None, f"no answer from the web route within {seconds:.3g} s"
    except QwenError as exc:
        return None, exc.message if isinstance(exc, _WebDown) else f"the web route failed: {classify(exc).message}"


class _ClientGone(QwenError):
    """The client of a non-streamed turn disconnected; the gateway stream was dropped."""


async def _drain(relay: Any) -> None:
    async for _ in relay:
        pass


async def _while_connected(request: Any, work: Awaitable[None]) -> None:
    """``work``, cancelled when the client leaves: app._collect_while_connected for the Qwen Code route."""
    if request is None:
        await work
        return
    working = asyncio.ensure_future(work)
    # The body is read already: receive() returns only when the client disconnects (or the response is done).
    leaving = asyncio.ensure_future(request.receive())
    try:
        await asyncio.wait({working, leaving}, return_when=asyncio.FIRST_COMPLETED)
        if not working.done() and leaving.result().get("type") == "http.disconnect":
            working.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await working
            raise _ClientGone("the client disconnected")
        await working
    finally:
        for task in (working, leaving):
            task.cancel()


def _consume(task: asyncio.Future[Any]) -> None:
    if not task.cancelled():
        task.exception()


class _Watch:
    """One gateway attempt, event by event: fills the request's timing and token counts (counts, never text); the
    text goes only into ``answer``. :meth:`answering`: content or a tool call has come."""

    def __init__(self, clock: timing.Timing, answer: CodeAnswer | None = None, state: CodeState | None = None) -> None:
        self.clock = clock
        self.answer = answer
        self.state = state
        self.calls: dict[int, dict[int, str | None]] = {}  # per choice: provisional id or None for a confirmed index
        self.ids: dict[tuple[int, str], int] = {}
        self.completion: int | None = None
        self._answering = False

    def answering(self) -> bool:
        return self._answering

    def __call__(self, event: dict) -> None:
        from ..server.eventlog import note

        clock = self.clock
        if self.answer is not None:
            self.answer.add(event)
        now = timing.clock()
        if clock.first_byte is None:
            clock.first_byte = now
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                clock.finish_reason = choice["finish_reason"]
            part = choice.get("delta") if isinstance(choice.get("delta"), dict) else choice.get("message")
            if not isinstance(part, dict):
                continue
            thought, said, calls = part.get("reasoning_content"), part.get("content"), part.get("tool_calls")
            if isinstance(thought, str) and thought:
                clock.reasoning_chars += len(thought)
                if clock.thought is None:
                    clock.thought = now
            if isinstance(calls, list):
                self._count(choice.get("index"), calls)
            if (isinstance(said, str) and said) or calls:
                self._answering = True
                clock.answer_chars += len(said) if isinstance(said, str) else 0
                if clock.answered is None:
                    clock.answered = now
        usage = event.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens"), int):
            self.completion = int(usage.get("completion_tokens") or 0)
            tokens = {"prompt": usage["prompt_tokens"], "completion": self.completion}
            details = usage.get("prompt_tokens_details")
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            if isinstance(cached, int) and not isinstance(cached, bool):
                tokens["cached"] = cached  # DashScope's prompt-cache hits
            if self.state is not None:
                self.state.prompt_tokens += tokens["prompt"]
                self.state.cached_tokens += tokens.get("cached", 0)
            note(tokens=tokens)

    def _count(self, choice: Any, calls: list[Any]) -> None:
        """A stream can give the id only on the first fragment and the index only on later ones."""
        choice = choice if isinstance(choice, int) else 0
        slots = self.calls.setdefault(choice, {})
        before = len(slots)
        for call in calls:
            if not isinstance(call, dict):
                continue
            index, ident = call.get("index"), call.get("id")
            if not isinstance(ident, str) or not ident:
                if isinstance(index, int):
                    slots[index] = None
                elif not slots:  # otherwise more of the last call
                    slots[0] = None
                continue
            prior = self.ids.get((choice, ident))
            if isinstance(index, int):
                if prior is not None and slots.get(prior) == ident:
                    del slots[prior]
                # Explicit indices can arrive in a different order than the ids.
                displaced = slots.get(index)
                slots[index] = None
                self.ids[choice, ident] = index
                if displaced is None:
                    continue
                ident = displaced
            elif prior is not None:
                continue
            slot = len(slots)
            if slot in slots:  # sparse indices
                slot = next(i for i in range(slot) if i not in slots)
            slots[slot] = ident
            self.ids[choice, ident] = slot
        self.clock.tool_calls += len(slots) - before


class _Sent:
    """What a streamed turn's client has had: the stream's ``id`` and ``model`` (of its first event that names
    them) and whether a role came. A later attempt's events are made to continue that stream."""

    def __init__(self, head: dict[str, str] | None = None, role: bool = False) -> None:
        self.head = head
        self.role = role

    def see(self, event: bytes, value: Any) -> bytes:
        if isinstance(value, dict):
            if self.head is None and isinstance(value.get("id"), str):
                self.head = {key: value[key] for key in ("id", "model") if isinstance(value.get(key), str)}
            self.role = self.role or any(isinstance(c, dict) and isinstance(c.get("delta"), dict) and "role" in c["delta"]
                                         for c in value.get("choices") or [])
        return event

    def continued(self, event: bytes, value: Any) -> bytes:
        if not isinstance(value, dict) or "choices" not in value or (self.head is None and not self.role):
            return self.see(event, value)  # an error event (or anything but a chunk) goes as it came
        head = self.head or {}
        changed = any(value.get(k) != v for k, v in head.items())
        for choice in value.get("choices") or []:
            if (self.role and isinstance(choice, dict) and isinstance(choice.get("delta"), dict)
                    and "role" in choice["delta"]):
                choice["delta"] = {k: v for k, v in choice["delta"].items() if k != "role"}
                changed = True
        if not changed:
            return event
        return _replace_data(event, {**value, **head})


def _kind(value: Any) -> str:
    """``answer`` (content or a tool call, as :meth:`_Watch.answering` counts them), ``error``, ``end`` ([DONE], a
    finish_reason or usage) or ``thinking`` (a role, reasoning, a comment: safe to send before the reply is known)."""
    if value is _DONE_EVENT:
        return "end"
    if not isinstance(value, dict):
        return "thinking"
    if isinstance(value.get("error"), dict):
        return "error"
    choices = [c for c in value.get("choices") or [] if isinstance(c, dict)]
    for choice in choices:
        part = choice.get("delta") if isinstance(choice.get("delta"), dict) else choice.get("message")
        if isinstance(part, dict) and ((isinstance(part.get("content"), str) and part["content"]) or part.get("tool_calls")):
            return "answer"
    if value.get("usage") is not None or any(c.get("finish_reason") for c in choices) or ("choices" in value and not choices):
        return "end"
    return "thinking"


def _empty_reason(clock: timing.Timing) -> str:
    return "empty reply" + (", finish_reason length" if clock.finish_reason == "length" else "")


def _heartbeat() -> tuple[float, str]:
    """The web route's keep-alive: its interval (read at use, so tests can shorten it) and its comment."""
    from ..server import app

    return app.HEARTBEAT_SECONDS, app._KEEPALIVE


async def _beats(task: asyncio.Future[Any]) -> AsyncIterator[str]:
    """Keep-alive comments until ``task`` is done."""
    while not task.done():
        beat, keepalive = _heartbeat()
        done, _ = await asyncio.wait({task}, timeout=beat)
        if not done:
            yield keepalive


def _streaming(body: Any, headers: dict[str, str]) -> Any:
    from fastapi.responses import StreamingResponse

    return StreamingResponse(body, media_type="text/event-stream", headers=headers)


def _json_response(value: dict[str, Any], headers: dict[str, str]) -> Any:
    from fastapi.responses import JSONResponse

    return JSONResponse(value, headers=headers)


CODE = CodeRoute()


def should_use_code(body: Mapping[str, Any]) -> tuple[bool, str]:
    """``(True, why)`` when :data:`CODE` would send this body to Qwen Code, else ``(False, why)``."""
    route = CODE.decide(body)
    return route.backend == "code", route.reason
