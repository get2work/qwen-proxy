"""Shared contracts: the transport interface, the backend interface, stream events and request types.

Every layer codes against this module; change it only together with both sides of an interface.

Layers (see docs/ARCHITECTURE.md)::

    server (F) / chat cache (E) / mcp (H)
        -> ChatBackend      (qwen_proxy.client.QwenClient)
            -> Transport    (browser.BrowserTransport; http_transport.HttpTransport + waf)

Errors are raised, never returned, using :mod:`qwen_proxy.errors`. The one
exception is :class:`ErrorEvent`, which carries an error in-band after a stream
has already produced output.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol, TypedDict, Union, runtime_checkable
from urllib.parse import urlsplit

from .errors import InvalidRequest, QwenError

# ---------------------------------------------------------------------------
# Constants (spec §2.1, §2.4, §2.10)

QWEN_BASE_URL = "https://chat.qwen.ai"
DEFAULT_MODEL = "qwen4-max"

CHAT_TYPES: tuple[str, ...] = (
    "t2t", "search", "artifacts", "web_dev", "deep_research",
    "t2i", "image_edit", "t2v", "travel", "learn", "slides",
)
ASPECT_RATIOS: tuple[str, ...] = ("1:1", "4:3", "3:4", "16:9", "9:16")
REASONING_EFFORTS: tuple[str, ...] = ("none", "low", "medium", "high")
THINKING_MODES: tuple[str, ...] = ("Auto", "Thinking", "Fast")
TTS_SAMPLE_RATE = 24000

TransportKind = Literal["browser", "http"]
ChatMode = Literal["guest", "normal"]
HttpMethod = Literal["GET", "POST", "PUT", "DELETE"]

# OpenAI-shaped payloads stay plain dicts: they are passed through, not modelled.
Message = dict[str, Any]
OpenAITool = dict[str, Any]
UploadedFile = dict[str, Any]
"""Qwen's uploaded-file object (spec §2.1), placed in ``messages[0].files``."""

JsonDict = dict[str, Any]


def completion_path(chat_id: str) -> str:
    """Path of the completion SSE endpoint for ``chat_id``."""
    return f"/api/v2/chat/completions?chat_id={chat_id}"


def tts_path(chat_id: str) -> str:
    """Path of the TTS SSE endpoint for ``chat_id``."""
    return f"/api/v2/tts/completions?chat_id={chat_id}"


def refuse_delete_all(method: str, path: str) -> None:
    """Raise InvalidRequest for a DELETE of the chat collection: Qwen deletes EVERY chat of the account for it."""
    if method.upper() != "DELETE":
        return
    segments = [s for s in urlsplit(path).path.split("/") if s]
    if not segments or segments[-1].lower() == "chats":
        raise InvalidRequest(f"refusing DELETE {path}: it would delete all of the account's Qwen chats")


def new_call_id() -> str:
    """A fresh OpenAI tool-call id, ``call_<24 hex>``, unique across turns."""
    return "call_" + uuid.uuid4().hex[:24]


# ---------------------------------------------------------------------------
# Small value types


@dataclass(frozen=True)
class TokenPair:
    """A Qwen access token (JWT, ~15 min) and its refresh token (~30 days, not rotated)."""

    access: str
    refresh: str | None = None


@dataclass(frozen=True)
class RawResponse:
    """A non-JSON HTTP response, from :meth:`Transport.send_raw`."""

    status: int
    headers: Mapping[str, str]
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class CaptchaSnapshot(TypedDict):
    """``/health.captcha`` (spec §2.8)."""

    pending: bool
    since: float | None
    waited: float
    remaining: float
    count: int
    last_outcome: str | None


@dataclass(frozen=True)
class ToolCall:
    """One parsed tool call. ``arguments`` is the decoded JSON object."""

    name: str
    arguments: dict[str, Any]
    id: str = field(default_factory=new_call_id)

    def to_openai(self, index: int | None = None) -> dict[str, Any]:
        """The OpenAI ``tool_calls[]`` item; ``index`` is set for streaming deltas."""
        item: dict[str, Any] = {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": json.dumps(self.arguments, ensure_ascii=False)},
        }
        if index is not None:
            item = {"index": index, **item}
        return item


# ---------------------------------------------------------------------------
# Stream events (what ChatBackend.create_chat yields)


@dataclass(frozen=True)
class ContentEvent:
    """Answer text. Streams token by token, unless tools are offered (then one event at done)."""

    type: ClassVar[str] = "content"
    text: str


@dataclass(frozen=True)
class ReasoningEvent:
    """Reasoning text (thinking summary or ``think`` phase). ``title`` marks a de-duplicated summary title."""

    type: ClassVar[str] = "reasoning"
    text: str
    title: bool = False


@dataclass(frozen=True)
class UsageEvent:
    """Token usage as Qwen reports it; the server maps it to prompt/completion/total."""

    type: ClassVar[str] = "usage"
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class MediaEvent:
    """A generated image or video URL (phase ``image_gen``/video, status ``typing``)."""

    type: ClassVar[str] = "media"
    url: str
    kind: Literal["image", "video"] = "image"


@dataclass(frozen=True)
class MediaDoneEvent:
    """Media generation finished (status ``finished``)."""

    type: ClassVar[str] = "media_done"
    kind: Literal["image", "video"] = "image"


@dataclass(frozen=True)
class ToolCallsEvent:
    """Tool calls parsed from the full reply. Always followed by a DoneEvent."""

    type: ClassVar[str] = "tool_calls"
    calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class DoneEvent:
    """The reply completed. ``parent_id`` (the reply's response_id) is the next turn's parent.

    ``reusable`` is True only when the reply is the primary (A/B index "0") answer,
    so the chat cache may continue this chat.
    """

    type: ClassVar[str] = "done"
    conversation_id: str
    parent_id: str | None
    reusable: bool = True


@dataclass(frozen=True)
class ErrorEvent:
    """An error after output was already produced (the consumer cannot turn it into an HTTP status)."""

    type: ClassVar[str] = "error"
    error: QwenError


StreamEvent = Union[
    ContentEvent, ReasoningEvent, UsageEvent, MediaEvent, MediaDoneEvent,
    ToolCallsEvent, DoneEvent, ErrorEvent,
]
EVENT_TYPES: tuple[type, ...] = (
    ContentEvent, ReasoningEvent, UsageEvent, MediaEvent, MediaDoneEvent,
    ToolCallsEvent, DoneEvent, ErrorEvent,
)


# ---------------------------------------------------------------------------
# Requests


@dataclass
class ChatRequest:
    """One chat turn as the server/cache/MCP hand it to :meth:`ChatBackend.create_chat`.

    ``model`` is a BASE model id: suffixes (``-thinking``, ``@project``...) are
    already resolved into the other fields by the caller. ``token`` is a Qwen
    access token, or None to use the transport's own login. ``account`` is a
    stable id of the login that survives token refresh (sha256 of the API key;
    None = the browser's login); chat reuse and projects key on it. ``followup`` posts only
    ``messages`` into ``conversation_id`` under ``parent_id`` (chat reuse, spec §4).
    With ``emit_tool_calls`` the backend returns parsed calls instead of running them.
    ``title_text`` replaces the first user line as ``{first}`` of a new chat's title (TTS).
    """

    model: str
    messages: list[Message]
    chat_type: str = "t2t"
    reasoning_effort: str | None = "medium"
    thinking_mode: str | None = None
    tools: list[OpenAITool] | None = None
    token: str | None = None
    account: str | None = None
    project_id: str | None = None
    conversation_id: str | None = None
    parent_id: str | None = None
    files: list[UploadedFile] = field(default_factory=list)
    aspect_ratio: str | None = None
    followup: bool = False
    emit_tool_calls: bool = True
    title_text: str | None = None

    def __post_init__(self) -> None:
        if not self.model:
            raise InvalidRequest("model is required")
        if self.chat_type not in CHAT_TYPES:
            raise InvalidRequest(f"unknown chat_type {self.chat_type!r}; expected one of {', '.join(CHAT_TYPES)}")
        if self.reasoning_effort is not None:
            effort = self.reasoning_effort.lower()
            if effort not in REASONING_EFFORTS:
                raise InvalidRequest(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}")
            self.reasoning_effort = effort
        if self.thinking_mode is not None and self.thinking_mode not in THINKING_MODES:
            raise InvalidRequest(f"thinking_mode must be one of {', '.join(THINKING_MODES)}")
        if self.aspect_ratio is not None and self.aspect_ratio not in ASPECT_RATIOS:
            raise InvalidRequest(f"aspect_ratio must be one of {', '.join(ASPECT_RATIOS)}")
        if self.followup and not self.conversation_id:
            raise InvalidRequest("a follow-up needs conversation_id")


@dataclass(frozen=True)
class UploadSource:
    """Something to upload: a local path, a URL, or in-memory bytes (with a filename)."""

    path: Path | None = None
    url: str | None = None
    data: bytes | None = None
    filename: str | None = None
    content_type: str | None = None

    def __post_init__(self) -> None:
        given = sum(x is not None for x in (self.path, self.url, self.data))
        if given != 1:
            raise InvalidRequest("an upload needs exactly one of path, url or data")
        if self.data is not None and not self.filename:
            raise InvalidRequest("uploading bytes needs a filename")


@dataclass(frozen=True)
class SpeechRequest:
    """Text to speech: run one chat turn that repeats ``text``, then voice that reply (spec §2.1 TTS)."""

    text: str
    model: str = DEFAULT_MODEL
    voice: str | None = None
    token: str | None = None
    project_id: str | None = None
    wav: bool = True
    account: str | None = None

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise InvalidRequest("input text is required")


@dataclass(frozen=True)
class SpeechResult:
    """Audio from TTS: PCM16 mono, or that wrapped in a WAV header when ``format == "wav"``."""

    audio: bytes
    format: Literal["wav", "pcm16"]
    sample_rate: int = TTS_SAMPLE_RATE


# ---------------------------------------------------------------------------
# Interfaces


@runtime_checkable
class Transport(Protocol):
    """How bytes reach chat.qwen.ai. Two implementations:

    * ``BrowserTransport`` (default): in-page ``fetch()`` in a real chat.qwen.ai
      tab over CDP; Qwen's own page signs requests and holds the cookies.
    * ``HttpTransport`` (``QWEN_BROWSER=0``): aiohttp with locally forged
      WAF headers/cookies from :mod:`qwen_proxy.waf`.

    Uploads (STS + OSS PUT) and TTS go through the SAME transport as chat, so in
    browser mode they run in the page too (spec §15).

    Paths are relative to :data:`QWEN_BASE_URL`; an absolute ``https://`` URL is
    also accepted. ``token`` is a Qwen access token sent as ``Authorization:
    Bearer``; None means "use the transport's own login" (browser localStorage),
    or guest.

    Concurrency: every method may be called concurrently from many requests.
    Only safe operations (``logged_in``, GET ``fetch_json``) may be retried
    internally after a reconnect; POSTs and streams are never re-sent.
    """

    kind: TransportKind

    async def start(self) -> None:
        """Connect/launch. Idempotent; methods call it lazily, so callers need not."""
        ...

    async def fetch_json(
        self,
        path: str,
        payload: JsonDict | None = None,
        *,
        method: HttpMethod = "POST",
        token: str | None = None,
    ) -> JsonDict:
        """Send a JSON request and return the decoded body.

        A 200 JSON answer is returned as is (normally ``{"success": ..., "data": ...}``).
        Any other status returns ``{"success": False, "status": n, "raw": text}``.
        Raises CaptchaRequired, WafBlocked, UpstreamTimeout or TransportError, and
        InvalidRequest for ``DELETE /api/v2/chats/`` (:func:`refuse_delete_all`).
        """
        ...

    async def create_chat(
        self,
        *,
        model: str,
        chat_type: str,
        chat_mode: ChatMode,
        token: str | None,
        project_id: str | None,
    ) -> str:
        """POST ``/api/v2/chats/new`` and return the new chat id. Raises on ``success:false``."""
        ...

    def stream(self, path: str, payload: JsonDict, *, token: str | None = None) -> AsyncIterator[str]:
        """POST ``payload`` and yield the response body as decoded text chunks (SSE, unparsed).

        Used for completions (:func:`completion_path`) and TTS (:func:`tts_path`).
        Status >= 400 raises before the first chunk: 429 RateLimited, 401 AuthError,
        ``text/html`` WafBlocked, other UpstreamRejected (4xx) / QwenError.
        Closing the iterator early aborts the upstream request.
        """
        ...

    async def send_raw(
        self,
        method: HttpMethod,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        max_bytes: int | None = None,
        follow_redirects: bool = True,
    ) -> RawResponse:
        """Send an arbitrary request (no Qwen auth headers added), e.g. the OSS upload PUT.

        A response body over ``max_bytes`` raises InvalidRequest while it streams;
        ``follow_redirects=False`` fails on a redirect (for user-supplied URLs).
        """
        ...

    async def logged_in(self) -> bool:
        """Whether the transport has its own Qwen login (browser: ``localStorage.token``)."""
        ...

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """Trade a refresh token for a new pair via ``auth.qwen.ai/api/v2/auths/refresh``.

        Raises KeyExpired when refused, CaptchaRequired when challenged.
        """
        ...

    async def renew_login(self) -> bool:
        """After a 401 on the transport's own login (``token=None``): make it usable again.

        True means "send once more"; False means there is no own login to renew
        (a guest, or the HTTP transport). Raises KeyExpired when the renewal is refused.
        """
        ...

    async def close(self) -> None:
        """Release connections (and a Chrome we launched). Idempotent."""
        ...


@runtime_checkable
class ChatBackend(Protocol):
    """The Qwen client as the server, chat cache and tests see it (``client.QwenClient`` implements it)."""

    def create_chat(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Run one turn and yield events, ending with DoneEvent (or raising).

        Errors before any event are RAISED (so the server can return an HTTP status).
        Implements the 429 retry of spec §2.6. A 401 is raised as AuthError; the
        caller (the server, with ``apikey.KEYS``) refreshes and retries once.
        """
        ...

    async def fetch_models(self, token: str | None = None) -> list[str]:
        """Live model ids. Raises on failure; the caller falls back to the built-in list."""
        ...

    async def logged_in(self, token: str | None = None) -> bool:
        """True if ``token`` (or the transport's own login) is a logged-in account."""
        ...

    async def upload(self, source: UploadSource, *, token: str | None = None) -> UploadedFile:
        """Upload a file (STS token + OSS PUT through the transport) and return Qwen's file object."""
        ...

    async def speech(self, request: SpeechRequest) -> SpeechResult:
        """Text to speech (chat turn + ``/api/v2/tts/completions``)."""
        ...

    async def tts_config(self, token: str | None = None) -> JsonDict:
        """``GET /api/v2/tts/config`` ``data`` (speakers, languages)."""
        ...

    @property
    def transport(self) -> Transport:
        """The underlying transport (projects and API-key refresh use it directly)."""
        ...

    async def close(self) -> None:
        """Close the transport."""
        ...


def is_terminal(event: StreamEvent) -> bool:
    """True for events that end a stream (done or error)."""
    return isinstance(event, (DoneEvent, ErrorEvent))


def collect_text(events: Sequence[StreamEvent]) -> tuple[str, str]:
    """Join (content, reasoning) from a list of events; handy for non-stream responses and tests."""
    content = "".join(e.text for e in events if isinstance(e, ContentEvent))
    reasoning = "".join(e.text for e in events if isinstance(e, ReasoningEvent))
    return content, reasoning
