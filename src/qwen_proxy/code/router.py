"""Which chat turns go to Qwen Code (QWEN_CODE_MODE), and serving them.

Public API: MODES, PREFIX, DEFAULT_MODELS, DEFAULT_RESERVE, USAGE_MAX_AGE, PCT_MAX_AGE, parse_mode, parse_models,
check_reserve, Route, UseWeb, CodeState, CodeRoute, CODE, should_use_code, inject_instruction.

Modes: ``off``; ``explicit`` (only ``code/<model>`` ids); ``prefer`` (every plain text turn whose model is in
QWEN_CODE_MODELS while the weekly Agent limit is above QWEN_CODE_RESERVE %); ``fallback`` (the same, but only
while the web route has a captcha pending or a hard block). A ``code/`` id always goes to Qwen Code and its
errors reach the client; an automatic turn that fails before the gateway's first event goes back to the web route
(:class:`UseWeb`). After a 402 the route is skipped until ``reset_at``, after a 429 for a cool-down.
The weekly % is ``usage.USAGE``'s last read (the dashboard's "Agent limit ... % left"); when it is older than
:data:`USAGE_MAX_AGE` one background read is started, never one per chat. A % last read more than
:data:`PCT_MAX_AGE` ago is unknown: ``prefer`` then stays on the web route, ``fallback`` (the web route is down
anyway) goes without the reserve.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .. import timing
from ..contracts import DEFAULT_MODEL
from ..errors import InvalidRequest, ProjectError, QwenError, classify
from ..models import parse_model_id
from .auth import CodeAuth
from .backend import CodeAnswer, CodeBackend, CodeQuotaExhausted, CodeRateLimited, drop_reasoning, gateway_body

__all__ = [
    "MODES", "PREFIX", "DEFAULT_MODELS", "DEFAULT_RESERVE", "USAGE_MAX_AGE", "PCT_MAX_AGE", "parse_mode",
    "parse_models", "check_reserve", "Route", "UseWeb", "CodeState", "CodeRoute", "CODE", "should_use_code", "inject_instruction",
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

# The server's project lookup on the web route: None when the request names no project, else (project id, token).
ProjectLookup = Callable[[], Awaitable["tuple[str | None, str | None] | None"]]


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


def remaining_pct() -> float | None:
    """The weekly Agent limit's % left at ``usage.USAGE``'s last good read, or None."""
    from ..usage import USAGE

    agent = USAGE.parts.get("agent") or {}
    value = agent.get("remaining_percent")
    return float(value) if isinstance(value, (int, float)) else None


def remaining_age() -> float | None:
    """Seconds since the weekly % was last read successfully, or None."""
    from ..usage import USAGE

    return USAGE.part_age("agent")


def fresh_pct() -> float | None:
    """:func:`remaining_pct` when it was read within :data:`PCT_MAX_AGE`, else None (unknown)."""
    age = remaining_age()
    return remaining_pct() if age is not None and age <= PCT_MAX_AGE else None


def web_down() -> bool:
    """The web route has a captcha waiting or a hard block (QWEN_CODE_MODE=fallback)."""
    from .. import captcha

    return bool(captcha.CAPTCHA.pending) or captcha.block_error() is not None


# ---------------------------------------------------------------------------
# Decisions


@dataclass(frozen=True)
class Route:
    """Where one chat turn goes. ``model`` is the gateway model id for ``code``."""

    backend: str  # "code" | "web"
    reason: str
    model: str | None = None
    explicit: bool = False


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
        return None  # the gateway takes image_url parts itself
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
                isinstance(part, dict) and part.get("type") not in _TEXT_PARTS for part in content):
            return "images or files in the messages"
    return None


class CodeState:
    """Counters and the 402/429 marks, for /health and the routing."""

    def __init__(self, *, wall: Callable[[], float] = time.time) -> None:
        self._wall = wall
        self.clear()

    def clear(self) -> None:
        self.requests = 0
        self.fallbacks = 0
        self.last_error: str | None = None
        self.exhausted_until: float | None = None
        self.cooldown_until: float | None = None
        self.projects_noted: set[str] = set()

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
    """The route: its login, its gateway client and its state. :data:`CODE` is the server's."""

    def __init__(self, auth: CodeAuth | None = None, backend: CodeBackend | None = None, *,
                 wall: Callable[[], float] = time.time) -> None:
        self.auth = auth or CodeAuth()
        self.backend = backend or CodeBackend(self.auth)
        self.state = CodeState(wall=wall)
        self._wall = wall
        self._usage_task: asyncio.Future[None] | None = None
        self._unknown_warned = False  # one WARNING per stretch without a fresh weekly %

    def clear(self) -> None:
        self.state.clear()

    async def close(self) -> None:
        if self._usage_task is not None and not self._usage_task.done():
            self._usage_task.cancel()
        await self.backend.close()
        await self.auth.close()

    # -- deciding -------------------------------------------------------------------

    def decide(self, body: Mapping[str, Any], *, transport: Any = None) -> Route:
        """Where this ``/v1/chat/completions`` body goes. Raises InvalidRequest only for a ``code/`` id that
        cannot go there. ``transport`` lets a stale weekly % be read again in the background."""
        model = body.get("model") if isinstance(body.get("model"), str) and body.get("model") else DEFAULT_MODEL
        mode = current_mode()
        if model[: len(PREFIX)].lower() == PREFIX:
            ref = parse_model_id(model[len(PREFIX):])
            if mode == "off":
                raise InvalidRequest(f"{model}: the Qwen Code route is off (QWEN_CODE_MODE=off)")
            problem = _off_route(body, ref.chat_type, explicit=True)
            if problem:
                raise InvalidRequest(f"{model}: {problem} cannot go to Qwen Code")
            target = current_models().get(ref.base.casefold(), ref.base)
            return Route("code", "code/ model", target, explicit=True)
        if mode in ("off", "explicit"):
            return Route("web", f"QWEN_CODE_MODE={mode}")
        if self.auth.load() is None:
            return Route("web", "not logged in to Qwen Code")
        ref = parse_model_id(model)
        problem = _off_route(body, ref.chat_type, explicit=False)
        if problem:
            return Route("web", problem)
        target = current_models().get(ref.base.casefold())
        if target is None:
            return Route("web", f"{ref.base} is not in QWEN_CODE_MODELS")
        if self.state.exhausted():
            return Route("web", f"Qwen Code's weekly limit is used up until {_iso(self.state.exhausted_until)}")
        if self.state.cooling():
            return Route("web", f"Qwen Code is rate-limited until {_iso(self.state.cooldown_until)}")
        if mode == "fallback" and not web_down():
            return Route("web", "the web route is up (QWEN_CODE_MODE=fallback)")
        self._read_usage_if_stale(transport)
        left, reserve = fresh_pct(), current_reserve()
        if left is None:
            if mode == "prefer":
                return Route("web", f"usage unknown: no weekly Agent limit read in the last {PCT_MAX_AGE / 60:g} min")
            if not self._unknown_warned:
                self._unknown_warned = True
                log.warning("Qwen Code used without a fresh weekly %%; the reserve is not enforced")
            return Route("code", "web route down, weekly Agent limit unknown: the reserve is not enforced", target)
        self._unknown_warned = False
        if left <= reserve:
            return Route("web", f"weekly Agent limit {left:g}% left, at or below the {reserve}% reserve")
        why = "web route down, " if mode == "fallback" else ""
        return Route("code", f"{why}weekly Agent limit {left:g}% left > {reserve}% reserve", target)

    def _read_usage_if_stale(self, transport: Any) -> None:
        from ..usage import USAGE

        if transport is None or not USAGE.stale_for(USAGE_MAX_AGE):
            return
        if self._usage_task is not None and not self._usage_task.done():
            return

        async def read() -> None:
            from ..usage import login_token

            try:
                await USAGE.read(transport, await login_token(transport), refresh=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the last value stays; the next stale decision tries again
                log.info("could not read Qwen's usage for the Qwen Code route: %s", classify(exc).message)

        self._usage_task = asyncio.ensure_future(read())

    # -- serving --------------------------------------------------------------------

    async def serve(self, body: Mapping[str, Any], *, project_id: str | None = None, transport: Any = None,
                    token: str | None = None, project: ProjectLookup | None = None, request: Any = None) -> Any:
        """The response when Qwen Code serves this turn, else None: the web route goes on (also after an
        automatic turn failed before any byte). A ``code/`` id's errors are raised.

        ``project`` (the server's) is called only for a Qwen Code turn, so deciding never waits on the web route.
        ``request`` (Starlette's) stops a non-streamed turn when its client disconnects."""
        from ..server.eventlog import note

        route = self.decide(body, transport=transport)
        note(backend=route.backend, backend_reason=route.reason)
        if route.backend != "code":
            return None
        try:
            return await self.run(body, route, project_id=project_id, transport=transport, token=token,
                                  project=project, request=request)
        except UseWeb as exc:
            self.state.fallbacks += 1
            note(backend="web", backend_reason=f"Qwen Code failed before output: {exc.reason}")
            log.info("Qwen Code failed before any output (%s); the turn goes to the web route", exc.reason)
            return None

    async def run(self, body: Mapping[str, Any], route: Route, *, project_id: str | None = None,
                  transport: Any = None, token: str | None = None, project: ProjectLookup | None = None,
                  request: Any = None) -> Any:
        """Serve ``route``; an automatic route raises :class:`UseWeb` for a failure before the gateway's first
        event. After it the turn is metered: its errors reach the client and it never runs again on the web route."""
        from ..server.eventlog import note
        from ..settings import get_settings

        effort = body.get("reasoning_effort")
        if not isinstance(effort, str) or not effort:
            model = str(body.get("model") or DEFAULT_MODEL)
            effort = parse_model_id(model[len(PREFIX):] if route.explicit else model).reasoning_effort
        messages = list(body.get("messages") or [])
        self.state.requests += 1
        note(model_used=str(route.model))
        try:
            if project is not None:
                messages = await self._carry_project(messages, project, route, transport)
            elif project_id:
                messages = await self._with_project(messages, project_id, transport, token)
            payload, thinking = gateway_body({**body, "messages": messages}, model=str(route.model), effort=effort)
        except InvalidRequest:
            raise
        except QwenError as exc:
            raise self._failed(exc, route, "the project's instruction could not be read") from None
        reasoning = get_settings().reasoning
        clock = timing.current()
        clock.attempt()
        clock.send(f"code {thinking}")
        headers = {"X-Qwen-Backend": "code", "X-Qwen-Model": str(route.model)}
        streamed = body.get("stream") is True
        answer = None if streamed else CodeAnswer()
        if answer is not None:  # the gateway's own non-streamed answer comes only when finished: no idle limit fits
            payload["stream_options"] = {"include_usage": True}
        observe = _observer(clock, answer)
        try:
            relay = await self.backend.stream(payload, observe=observe, strip_reasoning=streamed and not reasoning)
        except QwenError as exc:
            clock.failed()
            raise self._failed(exc, route, classify(exc).code) from None
        if answer is None:
            return _streaming(self._relay(relay, clock), {**SSE_HEADERS, **headers})
        try:
            await _while_connected(request, _drain(relay))
            if relay.error is not None:
                raise relay.error
        except _ClientGone:
            raise
        except QwenError as exc:
            self.state.note_failure(exc)
            raise
        finally:
            clock.end()
            relay.close()
        value = answer.result()
        if not reasoning:
            drop_reasoning(value)
        return _json_response(value, headers)

    def _failed(self, exc: QwenError, route: Route, reason: str) -> QwenError:
        self.state.note_failure(exc)
        if route.explicit:
            return exc
        return UseWeb(exc, reason)

    async def _relay(self, relay: Any, clock: timing.Timing) -> Any:
        from ..server.errors import sse_error_frame

        noted = False
        try:
            async for chunk in relay:
                if relay.error is not None and not noted:  # the gateway's own error event: relayed, and marked
                    noted = True
                    self.state.note_failure(relay.error)
                yield chunk
            if relay.error is not None and not relay.done:
                yield _DONE
        except Exception as exc:  # after the first byte: the stream ends with an error event, as on the web route
            if isinstance(exc, QwenError):
                self.state.note_failure(exc)
            yield sse_error_frame(exc).encode()
            yield _DONE
        finally:
            clock.end()
            relay.close()

    async def _carry_project(self, messages: list[Any], project: ProjectLookup, route: Route,
                             transport: Any) -> list[Any]:
        """``messages`` with the instruction of the request's project, which only the web route can read. While that
        route has a captcha or a block, or when the lookup fails or takes over :data:`PROJECT_SECONDS` (a logged-out
        tab being logged back in, a captcha showing up), the turn goes without it: this route exists for exactly
        those times. A refused project (:class:`ProjectError`, a 400 on the web route too) is raised."""
        from ..server.eventlog import note

        async def lookup() -> list[Any]:
            if web_down():
                raise _WebDown("the web route has a captcha or a block")
            found = await project()
            if found is None or not found[0]:
                return messages
            return await self._with_project(messages, found[0], transport, found[1])

        task = asyncio.ensure_future(lookup())
        try:
            return await asyncio.wait_for(asyncio.shield(task), PROJECT_SECONDS)
        except ProjectError:
            raise
        except (QwenError, asyncio.TimeoutError) as exc:
            if isinstance(exc, asyncio.TimeoutError):
                why = f"no answer from the web route within {PROJECT_SECONDS:g} s"
                task.add_done_callback(_consume)  # it goes on, and fills the project caches for later turns
            else:
                why = exc.message if isinstance(exc, _WebDown) else f"the web route failed: {classify(exc).message}"
            log.warning("Qwen Code route: this turn goes without its project's instruction (%s)", why)
            note(backend_reason=f"{route.reason}; without the project's instruction: {why}")
            return messages

    async def _with_project(self, messages: list[Any], project_id: str, transport: Any,
                            token: str | None) -> list[Any]:
        from ..projects import PROJECTS

        details = await PROJECTS.details(project_id, transport, token=token)
        if project_id not in self.state.projects_noted:
            self.state.projects_noted.add(project_id)
            name = PROJECTS.name_of(project_id) or project_id
            log.info("Qwen Code route: project %s's instruction goes in the system message; its files are not "
                     "carried (%d)", name, details.files)
        return inject_instruction(messages, details.instruction) if details.instruction.strip() else messages

    # -- reporting -------------------------------------------------------------------

    def model_ids(self) -> list[str]:
        """``code/<id>`` for /v1/models, while the route is not off."""
        if current_mode() == "off":
            return []
        return [PREFIX + model for model in dict.fromkeys(current_models().values())]

    def snapshot(self) -> dict[str, Any]:
        from ..usage import USAGE

        status = self.auth.status()
        exhausted = self.state.exhausted()
        return {
            "mode": current_mode(), "logged_in": status["logged_in"], "plan": status["plan"],
            "reserve": current_reserve(), "remaining_pct": remaining_pct(), "remaining_read_at": _iso(USAGE.updated_at),
            "remaining_pct_age_s": None if (age := remaining_age()) is None else round(age),
            "exhausted_until": _iso(self.state.exhausted_until) if exhausted else None,
            "cooldown_until": _iso(self.state.cooldown_until) if self.state.cooling() else None,
            "requests": self.state.requests, "fallbacks": self.state.fallbacks, "last_error": self.state.last_error,
        }


class _WebDown(QwenError):
    """The web route cannot be asked now (a captcha waits, or a hard block): nothing is sent to it."""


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


def _observer(clock: timing.Timing, answer: CodeAnswer | None = None) -> Callable[[dict], None]:
    """Fill the request's timing (and token counts) from the gateway's events; text is kept only in ``answer``."""
    from ..server.eventlog import note

    def observe(event: dict) -> None:
        if answer is not None:
            answer.add(event)
        now = timing.clock()
        if clock.first_byte is None:
            clock.first_byte = now
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            part = choice.get("delta") if isinstance(choice.get("delta"), dict) else choice.get("message")
            if not isinstance(part, dict):
                continue
            thought, said = part.get("reasoning_content"), part.get("content")
            if isinstance(thought, str) and thought:
                clock.reasoning_chars += len(thought)
                if clock.thought is None:
                    clock.thought = now
            if (isinstance(said, str) and said) or part.get("tool_calls"):
                clock.answer_chars += len(said) if isinstance(said, str) else 0
                if clock.answered is None:
                    clock.answered = now
        usage = event.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens"), int):
            note(tokens={"prompt": usage["prompt_tokens"], "completion": int(usage.get("completion_tokens") or 0)})

    return observe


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
