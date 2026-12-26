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
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, NotRequired, Protocol, TypedDict, Union, runtime_checkable
from urllib.parse import unquote

from yarl import URL

from .errors import InvalidRequest, QwenError

# ---------------------------------------------------------------------------
# Constants (spec §2.1, §2.4, §2.10)

QWEN_BASE_URL = "https://chat.qwen.ai"
# Whose login a token is, as chat.qwen.ai itself asks (FE 0.3.74). Its own /api/v1/auths/ refuses good logins
# and its /api/v2/auths/ names nobody (seen 2026-12-24).
AUTHS_URL = "https://auth.qwen.ai/api/v2/auths/"
DEFAULT_MODEL = "qwen4-max"

CHAT_TYPES: tuple[str, ...] = (
    "t2t", "search", "artifacts", "web_dev", "deep_research",
    "t2i", "image_edit", "t2v", "travel", "learn", "slides",
)
ASPECT_RATIOS: tuple[str, ...] = ("1:1", "4:3", "3:4", "16:9", "9:16")
REASONING_EFFORTS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high")
THINKING_MODES: tuple[str, ...] = ("Auto", "Thinking", "Fast")
# ``user_action`` of a user message, as chat.qwen.ai's front end sends it (FE 0.3.65).
USER_ACTIONS: tuple[str, ...] = ("recommendation", "chat", "retry", "edit", "ask", "explain", "translate")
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

# Anything put into a URL as a chat id; deleting takes only the UUID form real Qwen chat ids have.
CHAT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
CHAT_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
BATCH_DELETE_MAX = 200
# Collections a DELETE without an id would wipe as a whole.
_COLLECTIONS = ("chats", "projects", "files", "folders", "memories")
# Not modelled by the normalisation below (%uXXXX, invisible and look-alike characters): refused instead.
_UNMODELLED = re.compile(r"%u|[^\x21-\x7e]", re.IGNORECASE)
_ARCHIVE_ALL = ["chats", "archive", "all"]
_BATCH_DELETE = ["chats", "batch_delete"]
# What a browser's URL parser drops anywhere in a URL, and trims from its ends.
_URL_DROPPED = re.compile(r"[\t\n\r]")
_URL_TRIMMED = "".join(map(chr, range(0x21)))
_IGNORABLE = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")


def is_chat_id(value: object) -> bool:
    """True for a Qwen chat id: 8-64 of ``A-Z a-z 0-9 _ -``."""
    return isinstance(value, str) and CHAT_ID.fullmatch(value) is not None


def is_chat_uuid(value: object) -> bool:
    """True for a UUID-shaped chat id (8-4-4-4-12 hex), the only kind that may be deleted."""
    return isinstance(value, str) and CHAT_UUID.fullmatch(value) is not None


def check_chat_id(value: object) -> str:
    """``value`` if :func:`is_chat_id`, else InvalidRequest."""
    if not is_chat_id(value):
        raise InvalidRequest(f"not a Qwen chat id: {value!r}")
    return value  # type: ignore[return-value]


def completion_path(chat_id: str) -> str:
    """Path of the completion SSE endpoint for ``chat_id``."""
    return f"/api/v2/chat/completions?chat_id={check_chat_id(chat_id)}"


def tts_path(chat_id: str) -> str:
    """Path of the TTS SSE endpoint for ``chat_id``."""
    return f"/api/v2/tts/completions?chat_id={check_chat_id(chat_id)}"


def _parse_url(target: str, base_url: str) -> URL:
    text = _URL_DROPPED.sub("", target).strip(_URL_TRIMMED)
    if not text.lower().startswith(("http://", "https://")):
        text = base_url.rstrip("/") + text
    try:
        return URL(text)
    except (TypeError, ValueError) as exc:
        raise InvalidRequest(f"not a valid URL: {target!r} ({exc})") from None


def request_url(method: str, target: str, base_url: str = QWEN_BASE_URL, body: Any = None) -> URL:
    """The absolute URL a transport sends for ``target`` (a path or a URL), as aiohttp would build it.

    Tabs and line breaks are dropped first, as a browser does. Raises InvalidRequest
    for an unparsable URL and for a destructive request :func:`refuse_destructive` refuses.
    """
    refuse_destructive(method, target, body, base_url)
    return _parse_url(target, base_url)


def _written_path(target: str) -> str:
    # Not urlsplit: it silently drops tabs and line breaks, which must count as a changed path here.
    if target.lower().startswith(("http://", "https://")):
        rest = target.split("://", 1)[1]
        target = rest[rest.find("/"):] if "/" in rest else "/"
    return re.split(r"[?#]", target, maxsplit=1)[0]


def _lenient_segments(path: str) -> list[str]:
    """The path as the most lenient server could read it: percent-decoded until stable, whitespace and
    controls dropped, ``\\`` as ``/``, query and ``;params`` cut, dot segments resolved, empty segments dropped."""
    for _ in range(5):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    path = _IGNORABLE.sub("", path).replace("\\", "/")
    segments: list[str] = []
    for segment in re.split(r"[?#]", path, maxsplit=1)[0].split("/"):
        segment = segment.split(";", 1)[0]
        if segment == "..":
            if segments:
                segments.pop()
        elif segment not in ("", "."):
            segments.append(segment)
    return segments


def _verb(method: str) -> str:
    return unicodedata.normalize("NFKC", method).strip().upper()


def _loose_segments(path: str) -> list[str]:
    """Lower-cased :func:`_lenient_segments` after also decoding ``%uXXXX``, NFKC and dropping invisible characters.

    Only used to RECOGNISE a bulk endpoint behind such tricks; a path that needs any of it is refused.
    """
    for _ in range(5):
        decoded = re.sub(r"%u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), path, flags=re.IGNORECASE)
        decoded = unicodedata.normalize("NFKC", unquote(decoded))
        decoded = "".join(c for c in decoded if unicodedata.category(c) not in ("Cc", "Cf"))
        if decoded == path:
            break
        path = decoded
    return [s.lower() for s in _lenient_segments(path)]


def _segments(path: str, base_url: str) -> tuple[list[str], list[str], bool]:
    """(segments as written and read leniently, as yarl sends them, whether the path is plain)."""
    written = _written_path(path)
    lenient = _lenient_segments(written)
    sent = _lenient_segments(_parse_url(path, base_url).raw_path)
    plain = lenient == sent and [s for s in written.split("/") if s] == lenient and not _UNMODELLED.search(path)
    return lenient, sent, plain


def refuse_delete_all(method: str, path: str, base_url: str = QWEN_BASE_URL) -> None:
    """Raise InvalidRequest for a request that could delete or archive a whole collection at once.

    * a DELETE of a collection root (``/api/v2/chats/`` deletes EVERY chat of the account;
      likewise projects, files, folders, memories), judged as yarl/aiohttp build the path and as
      a lenient server could read it (:func:`_lenient_segments`);
    * a DELETE whose path is not plain: it changes under that normalisation (``%2e``, ``.\\t``,
      ``x/..``), or has a non-ASCII, control, invisible character or ``%u``;
    * anything but GET of ``/chats/archive/all``, and a ``/chats/batch_delete`` whose path is not plain.
    """
    verb = _verb(method)
    if verb in ("GET", "HEAD"):
        return
    loose = _loose_segments(_written_path(path))
    if verb != "DELETE":
        if loose[-3:] == _ARCHIVE_ALL:
            raise InvalidRequest(f"refusing {verb} {path!r}: it would archive all of the account's Qwen chats")
        if loose[-2:] == _BATCH_DELETE and not _segments(path, base_url)[2]:
            raise InvalidRequest(f"refusing {verb} {path!r}: a batch delete must use the plain path /api/v2/chats/batch_delete")
        return
    lenient, sent, plain = _segments(path, base_url)
    for segments in (lenient, sent, loose):
        name = segments[-1].lower() if segments else "chats"
        if not segments or name in _COLLECTIONS:
            raise InvalidRequest(f"refusing DELETE {path!r}: it would delete all of the account's Qwen {name}")
    if lenient != sent or [s for s in _written_path(path).split("/") if s] != lenient:
        raise InvalidRequest(f"refusing DELETE {path!r}: its path changes when normalised (to /{'/'.join(lenient)}), "
                             "so it could delete all of the account's Qwen chats")
    if not plain:
        raise InvalidRequest(f"refusing DELETE {path!r}: it has a non-ASCII, control or invisible character, "
                             "or %u, which a server could read as another path")


def _json_body(body: Any) -> Any:
    """``body`` (a dict, JSON text or bytes) decoded; a duplicate key (read differently by other parsers) is an error."""
    if not isinstance(body, (str, bytes, bytearray)):
        return body

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({k for k, _ in items}) != len(items):
            raise ValueError("duplicate key")
        return dict(items)

    try:
        return json.loads(body, object_pairs_hook=pairs)
    except (ValueError, UnicodeDecodeError):
        return None


def refuse_destructive(method: str, path: str, body: Any = None, base_url: str = QWEN_BASE_URL) -> None:
    """What both transports enforce on every request: :func:`refuse_delete_all`, plus

    * a DELETE of ``/chats/{id}`` only for a UUID-shaped id (:func:`is_chat_uuid`), never of a project;
    * ``/chats/batch_delete`` only with the body ``{"ids": [...]}``, 1 to :data:`BATCH_DELETE_MAX` UUIDs.

    ``body`` is what is sent: a dict, JSON text or bytes.
    """
    refuse_delete_all(method, path, base_url)
    verb = _verb(method)
    if verb in ("GET", "HEAD"):
        return
    segments = [s.lower() for s in _lenient_segments(_written_path(path))]
    if verb == "DELETE":
        if "projects" in segments:
            raise InvalidRequest(f"refusing DELETE {path!r}: qwen-proxy never deletes Qwen projects")
        if len(segments) >= 2 and segments[-2] == "chats" and not is_chat_uuid(_lenient_segments(_written_path(path))[-1]):
            raise InvalidRequest(f"refusing DELETE {path!r}: only a UUID-shaped Qwen chat id may be deleted")
        return
    if segments[-2:] != _BATCH_DELETE:
        return
    data = _json_body(body)
    ids = data.get("ids") if isinstance(data, dict) and list(data) == ["ids"] else None
    if not isinstance(ids, list) or not 1 <= len(ids) <= BATCH_DELETE_MAX or not all(map(is_chat_uuid, ids)):
        raise InvalidRequest(f"refusing {verb} {path!r}: a batch delete needs the body {{\"ids\": [...]}} with 1 to "
                             f"{BATCH_DELETE_MAX} UUID-shaped Qwen chat ids")


ENTITLEMENT_HOST = "sg-entitlement.qwen.com"
MEMBER_HOST = "sg-member.qwen.com"
# Every request a transport's fetch_entitlement may send: Qwen's usage, credits, reset cards and plan (FE 0.3.65).
ENTITLEMENT_CALLS: frozenset[tuple[str, str, str]] = frozenset({
    ("GET", ENTITLEMENT_HOST, "/api/entitlement/agent/usage"),
    ("GET", ENTITLEMENT_HOST, "/api/entitlement/credits/query"),
    ("GET", ENTITLEMENT_HOST, "/api/entitlement/credits/credits/history"),
    ("GET", ENTITLEMENT_HOST, "/api/entitlement/reset_card/remain"),
    ("POST", ENTITLEMENT_HOST, "/api/entitlement/reset_card/use"),
    ("POST", MEMBER_HOST, "/api/member/level/query"),
})
_ENTITLEMENT_QUERY = frozenset({"biz_id", "chat_client", "device", "fr", "pr", "la", "tz", "wv", "pageNum", "pageSize"})


def entitlement_url(method: str, url: str) -> str:
    """``url`` when ``method url`` is one of :data:`ENTITLEMENT_CALLS` exactly as written (https, no port, user or
    fragment, only the FE's query parameters, each once); anything else is an InvalidRequest."""
    from urllib.parse import parse_qsl, urlsplit

    refused = InvalidRequest(f"refusing {method} {url[:120]!r}: not one of Qwen's usage or reset-card endpoints")
    if _UNMODELLED.search(url) or "\\" in url:
        raise refused
    try:
        parts = urlsplit(url)
        port = parts.port
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        raise refused from None
    keys = [k for k, _ in query]
    if (parts.scheme != "https" or port is not None or parts.username is not None or parts.password is not None
            or parts.fragment or parts.netloc != parts.hostname or len(set(keys)) != len(keys)
            or not set(keys) <= _ENTITLEMENT_QUERY or (method, parts.hostname, parts.path) not in ENTITLEMENT_CALLS):
        raise refused
    return url


def new_call_id() -> str:
    """A fresh OpenAI tool-call id, ``call_<24 hex>``, unique across turns."""
    return "call_" + uuid.uuid4().hex[:24]


# ---------------------------------------------------------------------------
# Small value types


@dataclass(frozen=True)
class Login:
    """What is known about a login: ``in``; ``none``, there is no token; ``over``, Qwen refuses the token; ``unknown``, Qwen
    could not be asked or did not say. ``status``: the HTTP status, None without an answer. Never log ``email``."""

    state: Literal["in", "none", "over", "unknown"]
    email: str | None = field(default=None, repr=False)
    status: int | None = None

    @property
    def problem(self) -> str:
        """Why there is no email to compare, without blaming the sign-in for a check that failed."""
        if self.state == "none":
            return "nobody is signed in to chat.qwen.ai"
        if self.state == "over":
            return "Qwen says that the sign-in is no longer valid"
        how = "no answer" if self.status is None else f"HTTP {self.status}"
        return f"Qwen did not say who is signed in ({how}{', no email' if self.state == 'in' else ''})"


def read_login(answer: JsonDict, status: int | None = 200) -> Login:
    """The answer of :data:`AUTHS_URL`. A refused token is an HTTP 200 too, with ``success: false`` and a code."""
    data = answer.get("data") if isinstance(answer.get("data"), dict) else answer
    if status == 401 or str(data.get("code") or "").lower() in ("unauthorized", "invalid token"):
        return Login("over", status=status)
    if status != 200 or answer.get("success") is False or not (data.get("id") or data.get("email")):
        return Login("unknown", status=status)
    email = data.get("email")
    return Login("in", email.strip() or None if isinstance(email, str) else None, status)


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


class CaptchaSolverSnapshot(TypedDict):
    """``/health.captcha.solver``: the slider auto-solver (``QWEN_PROXY_CAPTCHA_SOLVE``)."""

    enabled: bool
    solving: bool
    attempts: int
    solved: int
    failed: int
    handed_to_human: int
    last: str | None


class CaptchaBlockSnapshot(TypedDict):
    """``/health.captcha.blocked``: a hard block in force (``QWEN_PROXY_BLOCK_BACKOFF``)."""

    since: float
    until: float
    remaining: float
    code: str            # "300" (nc.js verdict 300/69634) or "waf_nc_block" (the WAF block page)
    detail: str | None   # nc.js's "(error:XXXXXX)" code


class CaptchaTabCounts(TypedDict):
    """``/health.captcha.tab``: captchas by how the Qwen tab was when it appeared."""

    hidden: int
    visible: int
    unknown: int


class CaptchaSnapshot(TypedDict):
    """``/health.captcha`` (spec §2.8)."""

    pending: bool
    since: float | None
    waited: float
    remaining: float
    count: int
    last_outcome: str | None
    state: NotRequired[str]                              # none, waiting, solving or blocked
    blocked: NotRequired[CaptchaBlockSnapshot | None]
    blocks: NotRequired[int]
    tab: NotRequired[CaptchaTabCounts]
    last_tab: NotRequired[dict[str, Any] | None]        # tab_state.read at the last captcha
    solver: NotRequired[CaptchaSolverSnapshot]  # captcha.py adds it after building the rest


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
    so the chat cache may continue this chat. ``model`` is the base model that answered
    (a backup model after a fallback); it is not compared.
    """

    type: ClassVar[str] = "done"
    conversation_id: str
    parent_id: str | None
    reusable: bool = True
    model: str | None = field(default=None, compare=False)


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
    ``user_action`` is sent with the user message (``edit`` re-sends a turn as a new branch
    under the same parent). ``history`` is the whole conversation of a follow-up, so the
    backend can move it to a new chat. ``fallback=False`` sends the turn to ``model`` only (no
    backup models, no refusal retries: TTS). ``on_model`` is called with the model of each
    attempt as it is sent, ``may_send`` awaited before that (it raises when the turn may not go out any more), and ``on_leave`` with the id of a chat the backend leaves and why: ``rejected``
    (Qwen rejected the turn in it) or ``stalled`` (the reply stalled in it). ``sends`` is the request's ``fallback.SendBudget``, shared by its
    re-runs (the backend makes one when it is None). ``prompt_style`` is ``labeled`` or ``user``
    (``payload.prompt_style``; None = QWEN_PROXY_PROMPT_STYLE when the prompt is built).
    ``hold`` is asked before a backup model takes over from ``model``: True raises the error instead, as another account
    takes the turn with the same model. ``all_files``: the turn came from another account, whose chat has every file of
    the conversation, so one that cannot be attached is an error, not a note in the prompt, and so is a prompt that is too
    long. ``preface`` is system text of the proxy's own at the start of every new chat's prompt, never of a follow-up; it
    is not one of ``messages``, by which chat reuse knows the conversation. ``carry`` (from ``server.moving``) gives what a new
    chat gets instead of ``messages`` when the conversation comes with a summary (``handoff.Handoff``; None: it goes whole). ``smaller`` (from chat
    reuse) gives the turn with a summary for a backup model that is not sent the whole of it, and what to call once it goes, or
    None. ``kind`` names a turn of the proxy's own in the record of sends.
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
    user_action: str = "chat"
    history: list[Message] | None = None
    fallback: bool = True
    prompt_style: str | None = None
    on_model: Callable[[str], None] | None = field(default=None, compare=False, repr=False)
    may_send: Callable[[], Awaitable[None]] | None = field(default=None, compare=False, repr=False)
    on_leave: Callable[[str, str], None] | None = field(default=None, compare=False, repr=False)
    sends: Any = field(default=None, compare=False, repr=False)
    hold: Callable[[QwenError], bool] | None = field(default=None, compare=False, repr=False)
    all_files: bool = False
    preface: str | None = None
    carry: Callable[[], Awaitable[Any]] | None = field(default=None, compare=False, repr=False)
    smaller: Callable[[str], Awaitable[tuple[ChatRequest, Callable[[], None]] | None]] | None = field(default=None, compare=False, repr=False)
    kind: str | None = None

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
        if self.user_action not in USER_ACTIONS:
            raise InvalidRequest(f"user_action must be one of {', '.join(USER_ACTIONS)}")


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
        before_send: Callable[[], Awaitable[None] | None] | None = None,
    ) -> JsonDict:
        """Send a JSON request and return the decoded body.

        ``before_send`` is called (and its result awaited if not None) right before every send, after all waits for
        a login, a captcha or a back-off. When it raises, nothing is sent and the caller gets the exception.

        A 200 JSON answer is returned as is (normally ``{"success": ..., "data": ...}``).
        Any other status returns ``{"success": False, "status": n, "raw": text}``.
        Raises CaptchaRequired, WafBlocked, UpstreamTimeout or TransportError, and
        InvalidRequest for ``DELETE /api/v2/chats/`` and other destructive requests (:func:`refuse_destructive`).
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

    async def logged_in(self, *, relogin: bool = False) -> bool:
        """Whether the transport has its own Qwen login (browser: ``localStorage.token``).

        Only asks, unless ``relogin``: then a logged-out browser tab is logged back in first
        (QWEN_PROXY_AUTO_LOGIN). Only a caller about to send a chat passes it.
        """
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
