"""SSE framing and Qwen chunk -> StreamEvent decoding (spec §2.5).

Public API: iter_sse_data, iter_sse_json, raise_for_chunk, raise_for_answer, recovery_epoch, RECOVERY_MAX_SECONDS,
quota_error, quota_in, MODEL_LIMIT,
model_limit_name, may_be_model_limit, ChunkDecoder, redact, SseDump.
"""

from __future__ import annotations

import json
import logging
import math
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal

from .contracts import (
    ContentEvent,
    MediaDoneEvent,
    MediaEvent,
    ReasoningEvent,
    StreamEvent,
)
from .errors import (AuthError, ModelQuotaExhausted, ModelUnavailable, QuotaExhausted, QwenError, RateLimited,
                     UpstreamRejected)

logger = logging.getLogger(__name__)

MediaKind = Literal["image", "video"]
_MEDIA_PHASES = {"image_gen", "video_gen", "video"}


# ---------------------------------------------------------------------------
# Framing


def _block_data(block: str) -> str | None:
    """The data of one SSE event block, or the block itself when it is a bare JSON body."""
    data: list[str] = []
    has_field = False
    for line in block.split("\n"):
        if not line or line.startswith(":"):
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        has_field = has_field or name in ("data", "event", "id", "retry")
        if name == "data":
            data.append(value[1:] if value.startswith(" ") else value)
    if data:
        return "\n".join(data)
    stripped = block.strip()
    # Upstream rejections come back as a plain JSON body, not as SSE.
    if not has_field and stripped.startswith(("{", "[")):
        return stripped
    return None


async def iter_sse_data(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
    """Yield the ``data`` of each SSE event in a text stream; stop at ``[DONE]``."""
    buffer = ""
    async for chunk in chunks:
        buffer += chunk.replace("\r\n", "\n").replace("\r", "\n")
        while "\n\n" in buffer:
            block, buffer = buffer.split("\n\n", 1)
            data = _block_data(block)
            if data is None:
                continue
            if data.strip() == "[DONE]":
                return
            yield data
    if buffer.strip():
        data = _block_data(buffer)
        if data is not None and data.strip() != "[DONE]":
            yield data


async def iter_sse_json(chunks: AsyncIterator[str], *, on_skip: Callable[[], None] | None = None) -> AsyncIterator[dict]:
    """:func:`iter_sse_data`, decoded; report skipped events to callers that need an intact stream."""
    async for data in iter_sse_data(chunks):
        try:
            value = json.loads(data)
        except ValueError:
            logger.debug("Skipped a non-JSON SSE event: %.120s", data)
            value = None
        if isinstance(value, dict):
            yield value
        elif on_skip is not None:
            on_skip()


# ---------------------------------------------------------------------------
# In-band errors


def raise_for_chunk(chunk: dict) -> None:
    """Raise when a chunk carries ``error`` or ``success: false``."""
    error = chunk.get("error")
    if error:
        if isinstance(error, dict):
            _raise_quota(error)
            _raise_rejection(error.get("code"), error.get("details") or error.get("message") or error)
        _raise_rejection(None, error)
    if chunk.get("success") is False:
        data = chunk.get("data") if isinstance(chunk.get("data"), dict) else {}
        _raise_quota(data)
        _raise_rejection(data.get("code"), data.get("details") or data.get("message") or str(chunk)[:300])


# Qwen's longest limit window is a week (the weekly Agent limit, 7D reset cards); a reset further away than this is
# bad data, not a limit, and would lock a model out until a restart.
RECOVERY_MAX_SECONDS = 10 * 86400.0


def recovery_epoch(value: Any, now: float | None = None) -> float | None:
    """Epoch seconds of Qwen's ``recovery_time``: epoch ms (its usual form), epoch seconds (10^9..10^11) or, when
    smaller, seconds from now. None (unknown) when missing, not a finite positive number, or more than
    :data:`RECOVERY_MAX_SECONDS` away; a time in the past becomes an hour from now."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    now = time.time() if now is None else now
    if number >= 1e11:
        at = number / 1000
    elif number >= 1e9:
        at = number
    else:
        at = now + number
    if at - now > RECOVERY_MAX_SECONDS:
        return None
    return at if at > now else now + 3600


# Qwen's own text when ONE model's limit is used up (server text: FE 0.3.65 has no such string, it only fills
# {time}). Captured live 2026-12-18 in an answer delta with extra.update_member false; see docs/SPEC.md.
MODEL_LIMIT = re.compile(r"You['\u2019]ve reached the limit for (?P<name>[^\n]{1,80}?)\. Quota resets: [^\n]{1,80}?\. "
                         r"Switch to another model to continue\.?")
_MODEL_LIMIT_OPENING = "You've reached the limit for "
_MODEL_LIMIT_CHARS = 400  # longer than any form of the sentence


def model_limit_name(text: Any) -> str | None:
    """The model name when ``text`` is, as a whole, Qwen's per-model limit sentence; else None."""
    match = MODEL_LIMIT.fullmatch(text.strip()) if isinstance(text, str) else None
    return match["name"] if match else None


def may_be_model_limit(text: str) -> bool:
    """Whether ``text`` could still grow into the whole limit sentence (an answer held while it is True)."""
    start = text.lstrip().replace("\u2019", "'")
    if len(start) > _MODEL_LIMIT_CHARS:
        return False
    if len(start) < len(_MODEL_LIMIT_OPENING):
        return _MODEL_LIMIT_OPENING.startswith(start)
    return start.startswith(_MODEL_LIMIT_OPENING)


def quota_error(said: Any, recovery_ms: Any) -> QuotaExhausted | ModelQuotaExhausted:
    """The error for Qwen's chat limit: ``said`` is Qwen's text (``{time}`` stands for the recovery time, as
    chat.qwen.ai FE 0.3.65 fills it in) and ``recovery_ms`` its ``recovery_time`` (see :func:`recovery_epoch`).
    When the text is the limit of one model (:data:`MODEL_LIMIT`) it is that model's limit, not the account's."""
    recovers_at = recovery_epoch(recovery_ms)
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(recovers_at)) if recovers_at else None
    text = said.strip() if isinstance(said, str) else ""
    name = model_limit_name(text)
    text = text.replace("{time}", when or "later") if text else ""
    if name is not None:
        message = f"Qwen's limit for {name} is reached"
        message += f"; it is back at {when}" if when else "; Qwen did not say when it is back"
        return ModelQuotaExhausted(f"{message}; other models still answer (Qwen: {text[:300]})",
                                   recovers_at=recovers_at, said=text[:300], details={"recovery_time": recovery_ms})
    message = "Qwen's chat limit for this account is reached"
    message += f"; it is back at {when}" if when else "; Qwen did not say when it is back"
    if text and text != message:
        message += f" (Qwen: {text[:300]})"
    return QuotaExhausted(message, recovers_at=recovers_at, details={"recovery_time": recovery_ms})


def quota_in(text: str) -> QuotaExhausted | ModelQuotaExhausted | None:
    """The chat-limit error in an HTTP error body (``{"error"|"data": {"code": "quota_exhausted", ...}}``), else None."""
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    for info in (value.get("error"), value.get("data"), value):
        if isinstance(info, dict) and str(info.get("code") or "").lower() == "quota_exhausted":
            return quota_error(info.get("details") or info.get("detail") or info.get("message"), info.get("recovery_time"))
    return None


def _raise_quota(info: dict) -> None:
    if str(info.get("code") or "").lower() == "quota_exhausted":
        raise quota_error(info.get("details") or info.get("detail") or info.get("message"), info.get("recovery_time"))


def raise_for_answer(answer: dict, what: str) -> None:
    """Raise for a failed :meth:`Transport.fetch_json` answer (HTTP status or ``success: false``)."""
    status = answer.get("status")
    if answer.get("success") is not False and status is None:
        return
    quota = quota_in(str(answer.get("raw") or ""))  # an HTTP error's body
    if quota is not None:
        raise quota
    if status == 401:
        raise AuthError(f"{what}: Qwen answered 401", status=401)
    if status == 429:
        raise RateLimited(f"{what}: Qwen answered 429", status=429)
    if isinstance(answer.get("data"), dict) or answer.get("error"):
        raise_for_chunk({**answer, "success": False})
    raw = str(answer.get("raw") or answer)[:300]
    if isinstance(status, int) and status >= 500:
        raise QwenError(f"{what}: HTTP {status}: {raw}", status=status)
    raise UpstreamRejected(f"{what}: HTTP {status}: {raw}" if status else f"{what}: {raw}", status=status)


def _raise_rejection(code: Any, details: Any) -> None:
    code_text = str(code or "")
    text = details if isinstance(details, str) else json.dumps(details, ensure_ascii=False)
    message = f"Qwen rejected the request: {code_text}: {text}" if code_text else f"Qwen rejected the request: {text}"
    low = code_text.lower()
    if low == "not_found" and "model" in text.lower():
        raise ModelUnavailable(message, details=details)
    if low in ("unauthorized", "unauthenticated", "token_expired"):
        raise AuthError(message, details=details)
    if "rate" in low or "too_many" in low:
        raise RateLimited(message, details=details)
    raise UpstreamRejected(message, details=details)


# ---------------------------------------------------------------------------
# Chunk decoding


def _response_id(chunk: dict) -> str | None:
    created = chunk.get("response.created")
    rid = chunk.get("response_id")
    if not rid and isinstance(created, dict):
        rid = created.get("response_id")
    return str(rid) if rid else None


def _response_index(chunk: dict) -> str | None:
    created = chunk.get("response.created")
    if isinstance(created, dict) and created.get("response_index") is not None:
        return str(created["response_index"])
    return None


class ChunkDecoder:
    """Turns decoded Qwen v2 chunks into events for ONE reply.

    Qwen may answer a turn twice (A/B comparison): each answer has its own
    ``response_id`` and a ``response.created`` with ``response_index``; "0" is the
    primary. The decoder locks onto the first id it sees, switches to the primary
    when the locked one turns out to be an alternative and nothing was emitted
    yet (replaying the primary's held chunks), and drops every other response.

    ``usage`` holds the latest usage of the reply (``reported``: as Qwen sent it); ``events`` counts what was emitted.
    ``useful`` says whether the last chunk fed gave the reply something (an event, a tool call delta, media generation); ``empty_chunks`` counts
    the chunks of the reply that gave it nothing, ``alternative_chunks`` those set aside for another response.

    Qwen's own function calling is recorded, not emitted: ``function_calls`` holds
    ``[name, arguments]`` as streamed, and ``function_results`` the names Qwen then
    tried to run itself (its ``role: function`` answer is dropped). ``video_task`` is
    the task id of a video still rendering when the stream ends; ``generating`` is
    True once an image or video phase started.
    """

    def __init__(self, *, media_kind: MediaKind = "image") -> None:
        self.media_kind: MediaKind = media_kind
        self.response_id: str | None = None
        self.usage: dict[str, int] = {}
        self.reported: dict[str, Any] = {}
        self.events = 0
        self.useful = False
        self.empty_chunks = 0
        self.alternative_chunks = 0
        self._primary: str | None = None
        self._alternatives: set[str] = set()
        self._held: dict[str, list[dict]] = {}
        self._kept_alternative = False
        self._warned_foreign = False
        self._summary: list[str] = []
        self._titles: set[str] = set()
        self._media: set[str] = set()
        self.function_calls: list[list[str]] = []
        self.function_results: list[str] = []
        self._call_open = False
        self._call_key: tuple[Any, Any] = (None, None)
        self.video_task: str | None = None
        self.generating = False  # an image or video phase started
        self._answer_status: str | None = None
        self._incomplete = False

    def mark_incomplete(self) -> None:
        self._incomplete = True

    @property
    def answer_finished(self) -> bool:
        """The selected answer ended explicitly. EOF and [DONE] alone say nothing about its generation."""
        return not self._incomplete and self._answer_status == "finished"

    @property
    def reusable(self) -> bool:
        """True when the reply is the primary answer (or no A/B was announced)."""
        return self.response_id not in self._alternatives

    def feed(self, chunk: dict) -> list[StreamEvent]:
        """Events for one chunk. Raises on an in-band error."""
        raise_for_chunk(chunk)
        self.useful = False
        rid = _response_id(chunk)
        index = _response_index(chunk)
        if self.response_id is None and rid:
            self.response_id = rid
        if rid and index is not None:
            if index != "0":
                if rid not in self._alternatives:
                    self._alternatives.add(rid)
                    if rid == self.response_id and self._primary is None:
                        logger.warning("Qwen announced only alternative response %s so far; using it.", rid)
            elif self._primary is None:
                self._primary = rid

        events: list[StreamEvent] = []
        if (
            self.response_id in self._alternatives
            and self._primary
            and self._primary != self.response_id
            and not self._kept_alternative
        ):
            if self.events:
                self._kept_alternative = True
                logger.warning(
                    "Qwen's alternative response %s streamed before it was announced; kept it, "
                    "since it was already passed on, instead of %s.", self.response_id, self._primary,
                )
            else:
                self.response_id = self._primary
                self._answer_status = None
                self.usage = {}
                self.reported = {}
                self._summary = []
                self.function_calls, self.function_results, self.video_task = [], [], None
                for held in self._held.pop(self._primary, []):
                    events.extend(self._decode(held))

        if rid and rid != self.response_id:
            if rid not in self._alternatives:
                self._held.setdefault(rid, []).append(chunk)
                if rid != self._primary and not self._warned_foreign:
                    self._warned_foreign = True
                    logger.warning("Dropped chunks of a foreign response %s (reply is %s).", rid, self.response_id)
            self.alternative_chunks += 1
            return events
        events.extend(self._decode(chunk))
        if not self.useful:
            self.empty_chunks += 1
        return events

    def _decode(self, chunk: dict) -> list[StreamEvent]:
        usage = chunk.get("usage")
        if isinstance(usage, dict) and usage:
            self.reported = usage
            self.usage = {k: int(usage.get(k) or 0) for k in ("input_tokens", "output_tokens", "total_tokens")}
        choice = next(
            (c for c in chunk.get("choices") or [] if isinstance(c, dict) and str(c.get("index", 0)) == "0"),
            None,
        )
        if choice is None:
            return []
        delta = choice.get("delta") or {}
        phase = delta.get("phase")
        content = delta.get("content")
        extra = delta.get("extra") or {}
        # Qwen finishes each phase separately, often with an empty final answer delta and no [DONE].
        status = delta.get("status")
        if self._answer_status == "finished" and (content or delta.get("reasoning") or status == "typing"):
            self.mark_incomplete()  # generation resumed after the apparent end
        if phase in (None, "answer") and delta.get("role") in (None, "assistant") and not delta.get("reasoning"):
            if status not in (None, "typing", "finished"):
                self.mark_incomplete()
            elif status is not None:
                self._answer_status = status
            elif choice.get("finish_reason") == "stop" and self._answer_status is None:
                self._answer_status = "finished"
        if isinstance(extra.get("update_member"), bool) and phase in (None, "answer"):
            # FE 0.3.65 makes ANY boolean update_member its quota_exhausted error (the value seems to say whether to
            # offer an upgrade); a Pro account's per-model limit came with false (live capture 2026-12-18). Also after
            # reasoning or answer text: the FE turns the whole message into the error, so its text is never emitted.
            raise quota_error(content, extra.get("recovery_time"))
        events: list[StreamEvent] = []
        if delta.get("role") == "function":
            # Qwen tried to run a client tool itself ("Tool X does not exists."): never answer text.
            if delta.get("name"):
                self.function_results.append(str(delta["name"]))
            self._call_open = False
        elif phase in _MEDIA_PHASES:
            self.useful = True
            events.extend(self._media_events(delta, extra))
        elif isinstance(delta.get("function_call"), dict) and delta["function_call"].get("name"):
            self.useful = True
            self._function_call(delta["function_call"])
            if content:
                events.append(ContentEvent(str(content)))
        elif phase == "thinking_summary":
            paragraphs = (extra.get("summary_thought") or {}).get("content") or []
            if paragraphs:
                text = self._summary_delta([str(p) for p in paragraphs])
                if text:
                    events.append(ReasoningEvent(text))
            else:
                title = "".join(str(p) for p in (extra.get("summary_title") or {}).get("content") or [])
                if title and title not in self._titles:
                    self._titles.add(title)
                    events.append(ReasoningEvent(title, title=True))
        elif delta.get("reasoning"):
            events.append(ReasoningEvent(str(delta["reasoning"])))
        elif content and phase in (None, "answer"):
            events.append(ContentEvent(str(content)))
        elif content and phase == "think":
            events.append(ReasoningEvent(str(content)))
        self.events += len(events)
        self.useful = self.useful or bool(events)
        return events

    def _media_events(self, delta: dict, extra: dict) -> list[StreamEvent]:
        # A finished image can arrive as ONE chunk; its URL is in content and in the tool result.
        self.generating = True
        status = delta.get("status")
        content = str(delta.get("content") or "").strip()
        urls = [content] if content and (status == "typing" or _is_url(content)) else []
        wanx = extra.get("wanx") if isinstance(extra.get("wanx"), dict) else {}
        for result in (extra.get("tool_result"), wanx.get("tool_result")):
            urls.extend(_result_urls(result))
        events: list[StreamEvent] = []
        for url in urls:
            if url not in self._media:
                self._media.add(url)
                events.append(MediaEvent(url, self.media_kind))
        result = extra.get("tool_result") if isinstance(extra.get("tool_result"), dict) else {}
        task = wanx.get("task_id") or result.get("record_id")
        if self.media_kind == "video":
            self.video_task = None if self._media else str(task) if task else self.video_task
        if status == "finished":
            events.append(MediaDoneEvent(self.media_kind))
        return events

    def _function_call(self, call: dict) -> None:
        name, arguments = str(call["name"]), str(call.get("arguments") or "")
        key = (call.get("id"), call.get("index"))
        last = self.function_calls[-1] if self._call_open and self.function_calls else None
        same = last is not None and last[0] == name and (key == self._call_key or key == (None, None))
        if same and last is not None and arguments.startswith(last[1]):
            last[1] = arguments  # arguments arrive cumulative
        elif same and last is not None and not _complete_json(last[1]):
            last[1] += arguments  # a chunk that carries just the new part
        else:
            # A new id/index, or the previous call's arguments are already a whole object.
            self.function_calls.append([name, arguments])
            self._call_open = True
            self._call_key = key

    def _summary_delta(self, paragraphs: list[str]) -> str:
        # The summary arrives cumulative: every chunk repeats all paragraphs so far.
        seen = self._summary
        parts: list[str] = []
        if seen and (len(paragraphs) < len(seen) or not paragraphs[0].startswith(seen[0])):
            if not seen[-1].endswith("\n"):
                parts.append("\n\n")
            seen.clear()
        for i, paragraph in enumerate(paragraphs):
            if i >= len(seen):
                if i and not seen[i - 1].endswith("\n"):
                    parts.append("\n\n")
                seen.append(paragraph)
                parts.append(paragraph)
            elif paragraph != seen[i]:
                if paragraph.startswith(seen[i]):
                    parts.append(paragraph[len(seen[i]):])
                seen[i] = paragraph
        return "".join(parts)


def _complete_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def _is_url(text: str) -> bool:
    return text.startswith(("https://", "http://"))


def _result_urls(result: Any) -> list[str]:
    """Generated media URLs in a ``tool_result``; reference inputs (``ref_image``) are skipped."""
    infos = result.get("resource_infos") if isinstance(result, dict) else None
    urls = []
    for info in infos if isinstance(infos, list) else []:
        if not isinstance(info, dict) or str(info.get("type") or "").startswith("ref"):
            continue
        for key in ("image", "video", "url"):
            value = info.get(key)
            if isinstance(value, str) and _is_url(value.strip()):
                urls.append(value.strip())
                break
    return urls


# ---------------------------------------------------------------------------
# Redaction and raw dumps

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[redacted]"),
    (re.compile(r"(?im)^((?:set-)?cookie\s*:\s*).*$"), r"\1[redacted]"),
    (re.compile(r'(?i)("(?:access_token|refresh_token|token|security_token|access_key_secret|access_key_id|'
                r'authorization|cookie)"\s*:\s*)"[^"]*"'), r'\1"[redacted]"'),
    (re.compile(r"(?i)\b((?:refresh_token|token|ssxmod_itna2?|acw_tc|cna|isg|tfstk)=)[^;\s\"']+"), r"\1[redacted]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "[redacted-jwt]"),
)


def redact(text: str) -> str:
    """Hide Bearer tokens, cookie values, JWTs and token-like JSON values."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


class SseDump:
    """Writes one raw stream to ``<folder>/sse-<ts>-<hex8>.txt``, redacted (QWEN_PROXY_DUMP_SSE)."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.path = self.folder / f"sse-{stamp}-{secrets.token_hex(4)}.txt"
        self._file: Any = None

    def write(self, text: str) -> None:
        """Append ``text`` (redacted). Failures are logged, never raised."""
        try:
            if self._file is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                self._file = self.path.open("a", encoding="utf-8", newline="")
            self._file.write(redact(text))
            self._file.flush()
        except OSError as exc:
            logger.warning("SSE dump to %s failed: %s", self.path, exc)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
