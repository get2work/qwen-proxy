"""The Qwen Code gateway (``https://api.qwen.ai/compatible-mode/v1``): OpenAI chat completions, passed through.

Public API: API_BASE, EFFORTS, CodeQuotaExhausted, CodeRateLimited, CodeBadRequest, CodeModelUnknown,
CodeUnavailable, thinking_budget, gateway_body, caching, cache_markers, DEDUPE_MIN, deduping, dedupe_tool_results,
drop_reasoning, CodeStream, CodeAnswer, CodeBackend.

The body goes up almost as the client sent it (``tools``, ``tool_choice``, images, sampling), minus the proxy's own
fields, with the bare model id and Qwen Code's thinking switch (``enable_thinking`` + ``thinking_budget``, never
``reasoning_effort``: pipeline.ts of 2026-12-17). Only visible text loses Qwen's <keep> wrappers; ``tool_calls``
are native, so ``tools.py``'s text parser never runs on this route. A stream is relayed in whole SSE
events; nothing reaches the client before the first one, so every failure up to then can still go elsewhere.
A client that asked for no stream gets the stream put back together (:class:`CodeAnswer`): the gateway sends a
non-streamed answer only when it is finished, which a long thinking turn would not survive.

Prompt caching (QWEN_CODE_CACHE): every send gets Qwen Code's ``cache_control`` markers (:func:`cache_markers`), so a
turn that resends the history of the last one is billed for it as a cache hit.

Duplicate tool results (QWEN_CODE_DEDUPE): a tool result whose text is the same as an earlier one's can go up as a
pointer to it (:func:`dedupe_tool_results`); they are counted either way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping
from copy import copy
from typing import Any

import aiohttp

from ..errors import InvalidRequest, ModelUnavailable, QuotaExhausted, QwenError, RateLimited
from ..keep import KeepFilter
from ..send_log import Send
from .auth import LOGIN_HINT, CodeAuth, CodeAuthError, user_agent

__all__ = [
    "API_BASE", "EFFORTS", "CodeQuotaExhausted", "CodeRateLimited", "CodeBadRequest", "CodeModelUnknown",
    "CodeUnavailable", "thinking_budget", "gateway_body", "caching", "cache_markers", "DEDUPE_MIN", "deduping",
    "dedupe_tool_results", "drop_reasoning", "CodeStream", "CodeAnswer", "CodeBackend",
]

log = logging.getLogger(__name__)

API_BASE = "https://api.qwen.ai/compatible-mode/v1"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Proxy-only fields; reasoning_effort/reasoning are replaced by enable_thinking (Qwen Code deletes them too).
_PROXY_ONLY = ("chat_type", "thinking_mode", "token", "conversation_id", "parent_id", "files", "aspect_ratio",
               "reasoning_effort", "reasoning")
# The proxy's -fast/low/minimal is thinking OFF, as on chat.qwen.ai; Qwen Code's own "low" would be 4096.
_OFF = ("none", "minimal", "low")
_QWEN4_BUDGETS = {"medium": 131072, "high": 131072, "xhigh": 262144, "max": 262144}
_BUDGETS = {"medium": 16384, "high": 32768, "xhigh": 32768, "max": 32768}
ANSWER_ROOM = 8192  # Qwen Code keeps min(8192, max/2) of max_tokens for the answer
QWEN4_NO_THINKING_CAP = 131072
_EVENT_END = re.compile(rb"\r?\n\r?\n")
# A 400 that could be about the markers: it names them, or the content's shape (a string became a list of parts).
# Only a resend without them that succeeds proves it.
_MARKERS_NAMED = re.compile(r"cache_control|ephemeral", re.IGNORECASE)
_CONTENT_SHAPE = re.compile(r"\bcontent\b.{0,60}\b(string|str|array|list)\b|\b(string|array|list)\b.{0,60}\bcontent\b",
                            re.IGNORECASE | re.DOTALL)
_NOT_MARKERS = re.compile(r"image|video|audio|multimodal|download|url|file|inappropriate|policy|safety", re.IGNORECASE)
DEDUPE_MIN = 2000  # shorter tool results stay whole: a pointer would save little
_POINTER = "[Same output as the earlier result of tool call {id} ({name}), {size} characters, unchanged.]"
_NAMEABLE = re.compile(r"[A-Za-z0-9_.:\-]{1,120}")  # an id or name the pointer can carry as it is


class CodeQuotaExhausted(QuotaExhausted):
    """402 ``insufficient_quota``: the weekly credits are used up until ``reset_at`` (epoch s, or None)."""

    code = "insufficient_quota"

    def __init__(self, message: str = "", *, reset_at: float | None = None, status: int | None = 402) -> None:
        super().__init__(message, recovers_at=reset_at, status=status)
        self.reset_at = reset_at


class CodeRateLimited(RateLimited):
    def __init__(self, message: str = "", *, retry_after: float | None = None, status: int | None = 429) -> None:
        super().__init__(message, status=status)
        self.retry_after = retry_after


class CodeBadRequest(InvalidRequest):
    """The gateway refused the body (400), with its message."""


class CodeModelUnknown(ModelUnavailable):
    pass


class CodeUnavailable(QwenError):
    """5xx, a network failure, a timeout or a broken stream."""


def thinking_budget(model: str, effort: str) -> int | None:
    """The ``thinking_budget`` Qwen Code sends for ``effort`` (its medium default included); None = thinking off."""
    if effort in _OFF:
        return None
    table = _QWEN4_BUDGETS if model.lower().startswith("qwen4-max") else _BUDGETS
    return table[effort]


def _output_cap(body: Mapping[str, Any]) -> int | None:
    for key in ("max_tokens", "max_completion_tokens"):
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def gateway_body(body: Mapping[str, Any], *, model: str, effort: str | None) -> tuple[dict[str, Any], str]:
    """The body for the gateway and the thinking it asks for (``off``, ``budget N`` or ``client``).

    A client's own ``enable_thinking``/``thinking_budget`` goes up untouched. Otherwise ``effort`` (None =
    medium) picks the budget, fitted under ``max_tokens`` with room for the answer: a budget at or above it is a 400.
    """
    out = {key: value for key, value in body.items() if key not in _PROXY_ONLY}
    out["model"] = model
    if "enable_thinking" in body or "thinking_budget" in body:
        return out, "client"
    effort = (effort or "medium").lower()
    if effort not in EFFORTS:
        raise InvalidRequest(f"reasoning_effort must be one of {', '.join(EFFORTS)}")
    budget = thinking_budget(model, effort)
    cap = _output_cap(out)
    if budget is not None and cap is not None:
        budget = min(budget, cap - max(1, min(ANSWER_ROOM, cap // 2)))
    if budget is None or budget < 1:
        out["enable_thinking"] = False
        if model.lower().startswith("qwen4-max"):
            for key in ("max_tokens", "max_completion_tokens"):
                if isinstance(out.get(key), int) and out[key] > QWEN4_NO_THINKING_CAP:
                    out[key] = QWEN4_NO_THINKING_CAP
        return out, "off"
    out["enable_thinking"] = True
    out["thinking_budget"] = budget
    return out, f"budget {budget}"


def caching() -> bool:
    """Markers go up: QWEN_CODE_CACHE is not ``off``."""
    from ..settings import get_settings

    return str(getattr(get_settings(), "code_cache", "on")).strip().lower() not in ("off", "0", "false")


def _about_markers(message: str) -> bool:
    if _MARKERS_NAMED.search(message):
        return True
    return bool(_CONTENT_SHAPE.search(message)) and not _NOT_MARKERS.search(message)


def _has_content(content: Any) -> bool:
    return bool(content) and isinstance(content, (str, list))


def _client_marked(message: Mapping[str, Any]) -> bool:
    content = message.get("content")
    return "cache_control" in message or (isinstance(content, list) and any(
        isinstance(part, dict) and "cache_control" in part for part in content))


def cache_markers(body: Mapping[str, Any], *, history: bool) -> dict[str, Any] | None:
    """A copy of ``body`` with Qwen Code's prompt-cache markers, or None when no message takes one.

    As dashscope.ts addDashScopeCacheControl: ``{"type": "ephemeral"}`` on the last block of the system message and,
    with ``history`` (Qwen Code: a streamed request), of the last message with content (an empty tool result or a
    reasoning-only turn has none, so the one before it). String content becomes one text block. ``tools`` and
    messages the client marked itself are left alone; glm models without tools get none (Qwen Code flattens those).
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return None
    model = str(body.get("model") or "").lower()
    if model.startswith("glm-") and not body.get("tools") and not any(
            isinstance(m, dict) and (m.get("role") == "tool" or m.get("tool_calls")) for m in messages):
        return None
    targets = {next((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "system"), None)}
    if history:
        targets.add(next((i for i in range(len(messages) - 1, -1, -1)
                          if isinstance(messages[i], dict) and _has_content(messages[i].get("content"))), None))
    out, changed = list(messages), False
    for index in sorted(i for i in targets if i is not None):
        message = out[index]
        content = message.get("content")
        if not _has_content(content) or _client_marked(message):
            continue
        parts = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
        if not isinstance(parts[-1], dict):
            continue
        parts[-1] = {**parts[-1], "cache_control": {"type": "ephemeral"}}
        out[index] = {**message, "content": parts}
        changed = True
    return {**body, "messages": out} if changed else None


def deduping() -> bool:
    """QWEN_CODE_DEDUPE is on: duplicate tool results go up as pointers."""
    from ..settings import get_settings

    return str(getattr(get_settings(), "code_dedupe", False)).strip().lower() in ("on", "1", "true")


def _text_of(message: Mapping[str, Any]) -> str | tuple[str, ...] | None:
    """A tool result's text: its string, or the texts of a list of plain text parts; None for anything else (images,
    a part with more than type and text, a client's own cache marker)."""
    if "cache_control" in message:
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(
            isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            and part.keys() <= {"type", "text"} for part in content):
        return tuple(part["text"] for part in content)
    return None


def _calls_of(message: Mapping[str, Any]) -> list[dict[str, Any]]:
    calls = message.get("tool_calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def _chars(message: Mapping[str, Any]) -> int:
    """The text a message carries: content, reasoning and tool call arguments."""
    content = message.get("content")
    size = len(content) if isinstance(content, str) else 0
    if isinstance(content, list):
        size = sum(len(part["text"]) for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))
    if isinstance(message.get("reasoning_content"), str):
        size += len(message["reasoning_content"])
    for call in _calls_of(message):
        function = call.get("function")
        if isinstance(function, dict) and isinstance(function.get("arguments"), str):
            size += len(function["arguments"])
    return size


def _pointer(first: tuple[int, Any], size: int, results: Mapping[str, int],
             calls: Mapping[str, tuple[int, int, str | None]]) -> str | None:
    """The pointer to the first copy (index, tool_call_id), or None when the messages so far do not name it
    unambiguously: no other message before the repeat carries its id (the repeat itself may: a second result of the
    same call still points at exactly one earlier result), exactly one assistant tool call before it has that id, and
    both id and name can go in the pointer as they are."""
    at, call_id = first
    if not isinstance(call_id, str) or not _NAMEABLE.fullmatch(call_id) or results.get(call_id) != 1:
        return None
    count, where, name = calls.get(call_id, (0, at, None))
    if count != 1 or where >= at or name is None or not _NAMEABLE.fullmatch(name):
        return None
    return _POINTER.format(id=call_id, name=name, size=size)


def dedupe_tool_results(messages: list[Any], *, apply: bool) -> tuple[list[Any] | None, dict[str, int]]:
    """Tool results that repeat an earlier one's text exactly, as pointers to it (``apply``), and the count.

    Returns the new list (None when nothing was replaced; ``messages`` itself is never changed) and
    ``{"chars": the text of every message, "duplicate": the text of the repeats, "deduped": what the pointers took
    out}``. A repeat is a ``tool`` message of at least :data:`DEDUPE_MIN` characters whose text an earlier tool result
    had. It becomes a pointer to the first copy only when the messages before it name that copy unambiguously
    (:func:`_pointer`: tool call ids repeat in real traffic); otherwise it stays whole. Whether a message is replaced
    depends only on it and the messages before it, so a message goes up in the same form on every later turn (the
    prompt cache is a prefix cache)."""
    first: dict[str | tuple[str, ...], tuple[int, Any]] = {}  # text -> (index, tool_call_id) of its first copy
    results: dict[str, int] = {}  # tool_call_id -> how many messages so far carry it
    calls: dict[str, tuple[int, int, str | None]] = {}  # call id -> (calls so far, index of the first, its name)
    out: list[Any] | None = None
    total = duplicate = removed = 0
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        total += _chars(message)
        text = _text_of(message) if message.get("role") == "tool" else None
        size = 0 if text is None else len(text) if isinstance(text, str) else sum(map(len, text))
        if size >= DEDUPE_MIN:
            seen = first.get(text)  # one hash per result (str caches it); equal hashes are compared in full
            if seen is None:
                first[text] = (index, message.get("tool_call_id"))
            else:
                duplicate += size
                pointer = _pointer(seen, size, results, calls) if apply else None
                if pointer is not None:
                    out = out if out is not None else list(messages)
                    out[index] = {**message, "content": pointer}
                    removed += size - len(pointer)
        # what this message adds is seen only by the messages after it
        call_id = message.get("tool_call_id")
        if isinstance(call_id, str):
            results[call_id] = results.get(call_id, 0) + 1
        for call in _calls_of(message):
            if isinstance(call.get("id"), str):
                function = call.get("function")
                name = function.get("name") if isinstance(function, dict) else None
                count, where, known = calls.get(call["id"], (0, index, None))
                if count == 0:
                    known = name if isinstance(name, str) and message.get("role") == "assistant" else None
                calls[call["id"]] = (count + 1, where, known)
    return out, {"chars": total, "duplicate": duplicate, "deduped": removed}


def _error_of(status: int, value: Any, retry: str | None = None, hint: str = LOGIN_HINT) -> QwenError:
    detail = value.get("error") if isinstance(value, dict) else None
    detail = detail if isinstance(detail, dict) else {}
    code = detail.get("code") if isinstance(detail.get("code"), str) else None
    said = detail.get("message") if isinstance(detail.get("message"), str) else None
    text = f"Qwen Code answered HTTP {status}" + (f" {code}" if code else "") + (f": {said[:300]}" if said else "")
    if status == 402 or code == "insufficient_quota":
        quota = detail.get("quota") if isinstance(detail.get("quota"), dict) else {}
        reset = quota.get("reset_at")
        reset_at = float(reset) if isinstance(reset, (int, float)) and not isinstance(reset, bool) and reset > 0 else None
        return CodeQuotaExhausted(text, reset_at=reset_at, status=status)
    if status == 429:
        seconds = None
        if retry:
            try:
                seconds = max(0.0, float(retry))
            except ValueError:
                seconds = None
        return CodeRateLimited(text, retry_after=seconds, status=status)
    if status in (401, 403):
        return CodeAuthError(f"{text}; {hint}", error=code, status=status)
    if status == 404:
        return CodeModelUnknown(text, status=status)
    if not detail:
        return CodeUnavailable(f"Qwen Code answered HTTP {status} without a JSON error (its firewall?)", status=status)
    if 400 <= status < 500:
        return CodeBadRequest(text, status=status)
    return CodeUnavailable(text, status=status)


def _event_error(event: dict) -> QwenError:
    """The gateway's ``{"error": ...}`` event inside a stream (HTTP 200 already sent)."""
    code = event["error"].get("code")
    status = 402 if code == "insufficient_quota" else 429 if code == "rate_limit_exceeded" else 502
    return _error_of(status, event)


def _loads(payload: bytes) -> Any:
    try:
        return json.loads(payload)
    except ValueError:
        return None


_DONE_EVENT = object()


def _events(chunk: bytes, *, final: bool = True) -> list[bytes]:
    """Whole SSE events, each with its blank line."""
    out, start = [], 0
    for end in _EVENT_END.finditer(chunk):
        out.append(chunk[start:end.end()])
        start = end.end()
    if final and start < len(chunk):
        out.append(chunk[start:])
    return out


def _payload(event: bytes) -> Any:
    data = [line[5:].strip() for line in event.splitlines() if line.startswith(b"data:")]
    if data == [b"[DONE]"]:
        return _DONE_EVENT
    return _loads(b"\n".join(data)) if data else None


def _replace_data(raw: bytes, event: dict) -> bytes:
    """Keep the gateway's other SSE fields and line endings, even on a multiline event."""
    data = b"data: " + json.dumps(event, ensure_ascii=False).encode()
    lines = []
    for line in raw.split(b"\n"):
        if not line.startswith(b"data:"):
            lines.append(line)
        elif data:
            lines.append(data + (b"\r" if line.endswith(b"\r") else b""))
            data = b""
    return b"\n".join(lines)


class _Frame:
    def __init__(self, raw: bytes, event: Any) -> None:
        self.raw, self.event = raw, event
        self.changed = False
        self.pending: dict[int, tuple[dict, str]] = {}


def _resolve(held: list[_Frame], index: int, visible: str, *, pending: str = "", text: str = "") -> str | None:
    """Return a false prefix to its original frames. None means the prefix is still growing."""
    frames = [frame for frame in held if index in frame.pending]
    prefix = "".join(frame.pending[index][1] for frame in frames)
    if pending and not visible and pending == prefix + text:
        return None
    literal = visible.startswith(prefix)
    for frame in frames:
        part, suffix = frame.pending.pop(index)
        if not literal:
            part["content"] = part["content"][:-len(suffix)]
            frame.changed = True
    return visible.removeprefix(prefix)


def _clean_content(frame: _Frame, filters: dict[int, KeepFilter], held: list[_Frame]) -> None:
    """Filter only assistant text, before both the empty-reply check and CodeAnswer see it."""
    choices = frame.event.get("choices")
    if not isinstance(choices, list):
        return
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        index = choice["index"] if isinstance(choice.get("index"), int) else 0
        message = not isinstance(choice.get("delta"), dict) and isinstance(choice.get("message"), dict)
        key = "message" if message else "delta"
        part = choice.get(key)
        if part is None:
            part = {}
        if not isinstance(part, dict) or part.get("role") not in (None, "", "assistant"):
            continue
        text = part.get("content")
        if text is not None and not isinstance(text, str):
            continue
        final = message or choice.get("finish_reason")
        if not text and not final:
            continue
        if index not in filters:
            filters[index] = KeepFilter()
        visible = filters[index].feed(text) if text else ""
        if final:
            visible += filters.pop(index).finish()
        if not held and visible == (text or ""):
            continue
        # Peek without consuming the prefix or depending on the filter's private state.
        pending = "" if final else copy(filters[index]).finish()
        visible = _resolve(held, index, visible, pending=pending, text=text or "")
        if visible is None:
            frame.pending[index] = part, text
        elif pending and visible + pending == text:
            frame.pending[index] = part, pending
        elif visible != (text or ""):
            choice[key] = {**part, "content": visible}
            frame.changed = True


class CodeStream:
    """An open gateway stream, relayed in whole SSE events. :meth:`prime` reads up to the first one."""

    def __init__(self, response: aiohttp.ClientResponse, *, observe: Callable[[dict], None] | None = None,
                 strip_reasoning: bool = False, send: Send | None = None) -> None:
        self.response = response
        self.headers = response.headers
        self.first = b""
        self._buffer = b""
        self._source = response.content.iter_any()
        self._observe = observe
        self._strip = strip_reasoning
        self._filters: dict[int, KeepFilter] = {}
        self._held: list[_Frame] = []
        self._broken: CodeUnavailable | None = None
        self._head: dict[str, Any] = {}
        self._newline = b"\n"
        self.done = False  # saw data: [DONE]
        self.error: QwenError | None = None  # the first {"error": ...} event; it is relayed like any other
        self.ended = False  # the gateway's stream is read to its end
        self._send = send   # its row in the record of sends (send_log)
        self._usage: dict[str, Any] | None = None
        self._began = False

    def _release(self) -> bytes:
        out = []
        while self._held and not self._held[0].pending:
            frame = self._held.pop(0)
            if isinstance(frame.event, dict):
                self._began = self._began or not isinstance(frame.event.get("error"), dict)
                if isinstance(frame.event.get("usage"), dict):
                    self._usage = frame.event["usage"]
                if self._observe is not None:
                    self._observe(frame.event)
                if self._strip and drop_reasoning(frame.event):
                    frame.changed = True
            out.append(_replace_data(frame.raw, frame.event) if frame.changed else frame.raw)
        return b"".join(out)

    def _flush(self) -> bytes:
        """A gateway can end without a finish_reason delta to carry an unfinished literal prefix."""
        choices = [{"index": i, "delta": {"content": tail}, "finish_reason": None}
                   for i, keep in self._filters.items() if (tail := _resolve(self._held, i, keep.finish()))]
        self._filters.clear()
        ready = self._release()
        if not choices:
            return ready
        event = {**self._head, "choices": choices}
        if self._observe is not None:
            self._observe(event)
        return ready + b"data: " + json.dumps(event).encode() + self._newline * 2

    def _process(self, raw: bytes) -> bytes:
        event = _payload(raw)
        self._newline = b"\r\n" if raw.endswith(b"\r\n") else b"\n"
        if event is _DONE_EVENT:
            self.done = True
            return self._flush() + raw
        frame = _Frame(raw, event)
        ready = b""
        if isinstance(event, dict):
            error = isinstance(event.get("error"), dict)
            if error or (event.get("usage") is not None and not event.get("choices")):
                ready = self._flush()
            if error:
                if self.error is None:
                    self.error = _event_error(event)
            else:
                for key in ("id", "object", "created", "model", "system_fingerprint"):
                    if key not in self._head and event.get(key) is not None:
                        self._head[key] = event[key]
                _clean_content(frame, self._filters, self._held)
        self._held.append(frame)
        # A silent choice must not hold an unbounded run of other choices or reasoning.
        if len(self._held) > 16:
            for index in list(self._held[0].pending):
                _resolve(self._held, index, "")
        return ready + self._release()

    async def prime(self) -> None:
        """Read until the first whole event. Raises before any byte is out: an empty stream, a broken one, or a
        first event that is the gateway's ``{"error": ...}``."""
        self.first = await self.read() or b""
        if not self.first.strip() and not self._held:
            raise CodeUnavailable("Qwen Code ended the stream before any output")
        if self.error is not None:
            # A later error can arrive in the very same socket read as the first delta.
            for raw in _events(self.first):
                event = _payload(raw)
                if isinstance(event, dict):
                    if isinstance(event.get("error"), dict):
                        raise self.error
                    break

    async def read(self) -> bytes | None:
        """The next whole events after :attr:`first`, processed; None once the stream has ended. A break raises."""
        if self._broken is not None:
            raise self._broken
        while not self.ended:
            try:
                piece = await self._source.__anext__()
            except StopAsyncIteration:
                self.ended = True
                ready = b""
                if self._buffer:
                    raw, self._buffer = self._buffer, b""
                    if _payload(raw) is not _DONE_EVENT:
                        raw += self._newline if raw.endswith(b"\n") else self._newline * 2
                    ready = self._process(raw)
                return ready + self._flush() or None
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as exc:
                self._broken = CodeUnavailable(f"the Qwen Code stream broke ({type(exc).__name__})")
                if ready := self._flush():
                    return ready  # the next read reports the break, after the last whole event
                raise self._broken from None
            self._buffer += piece
            events = _events(self._buffer, final=False)
            if events:
                self._buffer = self._buffer[sum(map(len, events)):]
                # An ambiguous first event still starts the route's heartbeat.
                return b"".join(self._process(raw) for raw in events)
        return None

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.first:
            yield self.first
        while (ready := await self.read()) is not None:
            if ready:
                yield ready
        if not self.done and self.error is None:
            raise CodeUnavailable("the Qwen Code stream ended before [DONE]")

    def finish(self, how: str | BaseException) -> None:
        """How this send ended, for the record of sends; the first call counts."""
        if self._send is not None:
            self._send.end(how, usage=self._usage, began=self._began)

    def close(self) -> None:
        broken = self.error or self._broken
        if broken is None and self.ended and not self.done:
            broken = CodeUnavailable("the Qwen Code stream ended before [DONE]")
        self.finish(broken or ("ok" if self.done else asyncio.CancelledError()))
        self.response.release()


class CodeAnswer:
    """A gateway stream put back together as one ``chat.completion``: :meth:`add` each event, then :meth:`result`.

    Tool calls are joined by their ``index``: the first fragment carries ``id`` and ``name``, the rest more
    ``arguments``."""

    def __init__(self) -> None:
        self.head: dict[str, Any] = {}
        self.choices: dict[int, dict[str, Any]] = {}
        self.usage: dict[str, Any] | None = None

    def add(self, event: dict) -> None:
        if isinstance(event.get("error"), dict):
            return
        for key in ("id", "created", "model", "system_fingerprint"):
            if event.get(key) is not None and key not in self.head:
                self.head[key] = event[key]
        if isinstance(event.get("usage"), dict):
            self.usage = event["usage"]
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            index = choice["index"] if isinstance(choice.get("index"), int) else 0
            into = self.choices.setdefault(index, {"role": "assistant", "content": [], "reasoning": [], "calls": {},
                                                   "finish_reason": None})
            delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
            if isinstance(delta.get("role"), str) and delta["role"]:
                into["role"] = delta["role"]
            for key, out in (("content", "content"), ("reasoning_content", "reasoning")):
                if isinstance(delta.get(key), str):
                    into[out].append(delta[key])
            for call in delta.get("tool_calls") or []:
                if isinstance(call, dict):
                    self._call(into["calls"], call)
            if choice.get("finish_reason"):
                into["finish_reason"] = choice["finish_reason"]

    @staticmethod
    def _call(calls: dict[int, dict[str, Any]], call: dict[str, Any]) -> None:
        index = call.get("index")
        if not isinstance(index, int):  # no index: a new call when it brings an id, else more of the last one
            index = len(calls) if call.get("id") or not calls else max(calls)
        slot = calls.setdefault(index, {"id": None, "type": "function", "name": "", "arguments": []})
        if isinstance(call.get("id"), str) and call["id"] and not slot["id"]:
            slot["id"] = call["id"]
        if isinstance(call.get("type"), str) and call["type"]:
            slot["type"] = call["type"]
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name, arguments = function.get("name"), function.get("arguments")
        if isinstance(name, str) and name and name != slot["name"]:
            slot["name"] += name
        if isinstance(arguments, str):
            slot["arguments"].append(arguments)

    def result(self) -> dict[str, Any]:
        choices = []
        for index in sorted(self.choices):
            into = self.choices[index]
            text = "".join(into["content"])
            message: dict[str, Any] = {"role": into["role"], "content": text if text or not into["calls"] else None}
            if into["reasoning"]:
                message["reasoning_content"] = "".join(into["reasoning"])
            if into["calls"]:
                message["tool_calls"] = [
                    {"id": slot["id"] or f"call_{index}_{n}", "type": slot["type"],
                     "function": {"name": slot["name"], "arguments": "".join(slot["arguments"])}}
                    for n, slot in sorted(into["calls"].items())]
            choices.append({"index": index, "message": message, "finish_reason": into["finish_reason"]})
        head = self.head
        out: dict[str, Any] = {"id": head.get("id") or "chatcmpl-code", "object": "chat.completion",
                               "created": head.get("created") or int(time.time()), "model": head.get("model"),
                               "choices": choices}
        if "system_fingerprint" in head:
            out["system_fingerprint"] = head["system_fingerprint"]
        if self.usage is not None:
            out["usage"] = self.usage
        return out


def drop_reasoning(event: dict) -> bool:
    """Remove ``reasoning_content`` from an event's or answer's choices (QWEN_PROXY_REASONING=0)."""
    found = False
    for choice in event.get("choices") or []:
        if isinstance(choice, dict):
            for part in (choice.get("delta"), choice.get("message")):
                if isinstance(part, dict) and "reasoning_content" in part:
                    del part["reasoning_content"]
                    found = True
    return found


class CodeBackend:
    """POSTs ``/chat/completions`` with the Qwen Code login; a 401 refreshes the token once and sends again."""

    def __init__(self, auth: CodeAuth, *, base: str = API_BASE,
                 session_factory: Callable[[], aiohttp.ClientSession] | None = None,
                 idle_timeout: float = 300.0) -> None:
        self.auth = auth
        self.base = base.rstrip("/")
        self.idle_timeout = idle_timeout
        self.markers = True  # False for the rest of the process once the gateway refused them to this account
        self._session_factory = session_factory
        self._session: aiohttp.ClientSession | None = None
        self._session_loop: asyncio.AbstractEventLoop | None = None

    async def _http(self) -> aiohttp.ClientSession:
        loop = asyncio.get_running_loop()
        if self._session is None or self._session.closed or self._session_loop is not loop:
            self._session = self._session_factory() if self._session_factory else aiohttp.ClientSession()
            self._session_loop = loop
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed and self._session_loop is asyncio.get_running_loop():
            await self._session.close()
        self._session = None

    async def _send(self, body: dict[str, Any], *, stream: bool, history: bool, send: Send | None = None,
                    posting: Callable[[], None] | None = None) -> aiohttp.ClientResponse:
        """POST ``body`` with the cache markers. A 400 that could be about them sends it once more without; only
        when that goes through are the markers turned off. When it fails too, its error is raised."""
        marked = cache_markers(body, history=history) if self.markers and caching() else None
        if marked is None:
            return await self._post(body, stream=stream, send=send, posting=posting)
        try:
            return await self._post(marked, stream=stream, send=send, posting=posting)
        except CodeBadRequest as exc:
            if not _about_markers(exc.message):
                raise
            if send is not None:
                send.end(exc)
            refused = exc.message
        response = await self._post(body, stream=stream, send=send)
        if self.markers:
            self.markers = False
            log.warning("Qwen Code refused the prompt-cache markers (%s); sending without them until the "
                        "server restarts", refused)
        return response

    async def _post(self, body: dict[str, Any], *, stream: bool, send: Send | None = None,
                    posting: Callable[[], None] | None = None) -> aiohttp.ClientResponse:
        """Every request for an answer goes out here, each one a row of ``send`` (``send_log``)."""
        session = await self._http()
        data = json.dumps({**body, "stream": stream}, ensure_ascii=False).encode()
        token = await self.auth.access_token()
        if posting is not None:
            posting()
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=self.idle_timeout)
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {token}", "User-Agent": user_agent(),
                       "Content-Type": "application/json",
                       "Accept": "text/event-stream" if stream else "application/json"}
            if send is not None:
                send.begin()
            try:
                response = await session.post(f"{self.base}/chat/completions", data=data, headers=headers,
                                              timeout=timeout, allow_redirects=False)
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as exc:
                raise CodeUnavailable(f"api.qwen.ai could not be reached ({type(exc).__name__})") from None
            if response.status == 401 and attempt == 1:
                response.release()
                if send is not None:
                    send.end(CodeAuthError(status=401))
                token = await self.auth.access_token(rejected=token)
                continue
            content_type = response.headers.get("Content-Type", "")
            if response.status >= 300 or "text/html" in content_type:
                try:
                    raw = await response.read()
                except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError):
                    raw = b""
                finally:
                    response.release()
                status = response.status if response.status >= 300 else 502
                raise _error_of(status, _loads(raw), response.headers.get("Retry-After"), self.auth.hint)
            return response
        raise AssertionError("unreachable")

    async def stream(self, body: dict[str, Any], *, observe: Callable[[dict], None] | None = None,
                     strip_reasoning: bool = False, history: bool = True, send: Send | None = None,
                     posting: Callable[[], None] | None = None) -> CodeStream:
        """An open stream whose first event is already read: any error raised here reached no client. ``history``:
        mark the conversation for the prompt cache too, not only the system message (a turn whose history comes
        again). ``send``: its row in the record of sends, which ends with the stream. ``posting`` is called right before
        it goes out."""
        try:
            response = await self._send(body, stream=True, history=history, send=send, posting=posting)
        except BaseException as exc:
            if send is not None:
                send.end(exc)
            raise
        relay = CodeStream(response, observe=observe, strip_reasoning=strip_reasoning, send=send)
        try:
            await relay.prime()
        except BaseException as exc:
            relay.finish(exc)
            relay.close()
            raise
        return relay

    async def complete(self, body: dict[str, Any]) -> tuple[dict[str, Any], Mapping[str, str]]:
        """A non-streamed completion: the gateway's JSON object and its headers."""
        response = await self._send(body, stream=False, history=False)
        try:
            raw = await response.read()
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError) as exc:
            raise CodeUnavailable(f"the Qwen Code answer broke off ({type(exc).__name__})") from None
        finally:
            response.release()
        value = _loads(raw)
        if not isinstance(value, dict):
            raise CodeUnavailable("Qwen Code answered without a JSON object")
        if isinstance(value.get("error"), dict):
            raise _error_of(502, value)
        _clean_content(_Frame(b"", value), {}, [])
        return value, response.headers
