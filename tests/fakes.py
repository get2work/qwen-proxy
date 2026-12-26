"""Shared fakes implementing the contracts. Lanes put their own extra fakes in their own test files."""

from __future__ import annotations

import contextvars
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from qwen_proxy.contracts import (
    ChatMode,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    HttpMethod,
    JsonDict,
    RawResponse,
    SpeechRequest,
    SpeechResult,
    StreamEvent,
    TokenPair,
    Transport,
    TransportKind,
    UploadedFile,
    UploadSource,
    refuse_delete_all,
)
from qwen_proxy.errors import KeyExpired, WrongLogin
from qwen_proxy import accounts
from qwen_proxy.chat_log import CREATOR

FAKE_OWNER = accounts._fingerprint(accounts.DEFAULT, "someone@example.com")


@dataclass
class Call:
    method: str
    args: dict[str, Any]


REFUSED = {"success": False, "request_id": "r-1", "data": {"code": "Unauthorized", "details": "401 Unauthorized"}}


def auths(url: str, email: str | None) -> tuple[int, JsonDict]:
    """How Qwen's three addresses said on 2026-12-24 whose login a good token is (``email`` None: a bad token). Only auth.qwen.ai
    names it."""
    if url.endswith("/api/v1/auths/"):
        return 401, {"detail": "401 Unauthorized"}
    if email is None or not url.startswith("https://auth.qwen.ai/"):
        return 200, REFUSED
    return 200, {"success": True, "request_id": "r-1", "data": {"id": f"u-{email}", "email": email, "role": "user"}}


class FakeTransport:
    """A scripted Transport. Every call is recorded in ``calls``.

    * ``json_routes``: ``(method, path)`` -> dict, or a callable ``(payload, token) -> dict``.
      Unknown routes answer ``{"success": False, "status": 404, "raw": "no route"}``, except :func:`auths`.
    * ``streams``: path -> list of text chunks (or an exception to raise before the first chunk).
    * ``refresh``: refresh token -> TokenPair; anything else raises KeyExpired.
    * ``renew``: what ``renew_login`` answers.
    """

    def __init__(
        self,
        *,
        kind: TransportKind = "browser",
        json_routes: Mapping[tuple[str, str], Any] | None = None,
        streams: Mapping[str, Iterable[str] | BaseException] | None = None,
        logged_in: bool = True,
        refresh: Mapping[str, TokenPair] | None = None,
        renew: bool = False,
    ):
        self.kind: TransportKind = kind
        self.json_routes = dict(json_routes or {})
        self.streams = dict(streams or {})
        self._logged_in = logged_in
        self.deleting = contextvars.ContextVar("deleting", default=None)
        self.refresh = dict(refresh or {})
        self.renew = renew
        self.calls: list[Call] = []
        self.started = False
        self.closed = False
        self._chat_ids = (f"chat-{n:04d}" for n in itertools.count(1))

    async def start(self) -> None:
        self.started = True

    async def fetch_json(
        self, path: str, payload: JsonDict | None = None, *, method: HttpMethod = "POST", token: str | None = None,
        before_send: Callable[[], Awaitable[None] | None] | None = None,
    ) -> JsonDict:
        refuse_delete_all(method, path)  # as the real transports do
        if self.deleting.get() and self.deleting.get() != FAKE_OWNER:
            raise WrongLogin("another login")
        if before_send is not None:
            guard = before_send()
            if guard is not None:
                await guard
        self.calls.append(Call("fetch_json", {"path": path, "payload": payload, "method": method, "token": token}))
        route = self.json_routes.get((method, path))
        if route is None and path.endswith("/auths/"):
            status, answer = auths(path, "someone@example.com" if token else None)
            return answer if status == 200 else {"success": False, "status": status, "raw": str(answer)}
        if route is None:
            return {"success": False, "status": 404, "raw": "no route"}
        return route(payload, token) if callable(route) else route

    async def create_chat(
        self, *, model: str, chat_type: str, chat_mode: ChatMode, token: str | None, project_id: str | None
    ) -> str:
        self.calls.append(Call("create_chat", {
            "model": model, "chat_type": chat_type, "chat_mode": chat_mode, "token": token, "project_id": project_id,
        }))
        CREATOR.set(FAKE_OWNER if not token and self._logged_in else None)
        return next(self._chat_ids)

    async def stream(self, path: str, payload: JsonDict, *, token: str | None = None) -> AsyncIterator[str]:
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        script = self.streams.get(path.split("?", 1)[0], self.streams.get(path, ()))
        if isinstance(script, BaseException):
            raise script
        for chunk in script:
            yield chunk

    async def send_raw(
        self, method: HttpMethod, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None,
        max_bytes: int | None = None, follow_redirects: bool = True,
    ) -> RawResponse:
        self.calls.append(Call("send_raw", {"method": method, "url": url, "headers": dict(headers or {}), "body": body,
                                            "max_bytes": max_bytes, "follow_redirects": follow_redirects}))
        return RawResponse(200, {}, b"")

    async def logged_in(self, *, relogin: bool = False) -> bool:
        return self._logged_in

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        self.calls.append(Call("refresh_tokens", {"refresh_token": refresh_token}))
        try:
            return self.refresh[refresh_token]
        except KeyError:
            raise KeyExpired("refresh token refused") from None

    async def renew_login(self) -> bool:
        self.calls.append(Call("renew_login", {}))
        return self.renew

    async def close(self) -> None:
        self.closed = True

    def called(self, method: str) -> list[dict[str, Any]]:
        return [c.args for c in self.calls if c.method == method]


@dataclass
class FakeBackend:
    """A scripted ChatBackend for server/cache tests.

    ``replies`` is consumed one per ``create_chat``: a list of events, or a callable
    ``(request) -> list[events]``, or an exception raised before any event. With no
    replies left it answers ``"ok"`` and a DoneEvent.
    """

    replies: list[Any] = field(default_factory=list)
    models: list[str] = field(default_factory=lambda: ["qwen4-max"])
    is_logged_in: bool = True
    requests: list[ChatRequest] = field(default_factory=list)
    fake_transport: FakeTransport = field(default_factory=FakeTransport)
    closed: bool = False

    async def create_chat(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(request)
        script: Any = self.replies.pop(0) if self.replies else None
        if isinstance(script, BaseException):
            raise script
        if callable(script):
            script = script(request)
        if script is None:
            script = [ContentEvent("ok"), DoneEvent(request.conversation_id or "chat-0001", "resp-1")]
        for event in script:
            yield event

    async def fetch_models(self, token: str | None = None) -> list[str]:
        return list(self.models)

    async def logged_in(self, token: str | None = None) -> bool:
        return self.is_logged_in

    async def upload(self, source: UploadSource, *, token: str | None = None) -> UploadedFile:
        name = source.filename or (source.path.name if source.path else "upload")
        return {"id": "file-1", "name": name, "url": source.url or f"https://oss.example/{name}"}

    async def speech(self, request: SpeechRequest) -> SpeechResult:
        return SpeechResult(b"\x00\x00" * 10, "pcm16")

    async def tts_config(self, token: str | None = None) -> JsonDict:
        return {"speakers": []}

    @property
    def transport(self) -> Transport:
        return self.fake_transport

    async def close(self) -> None:
        self.closed = True


async def collect(events: AsyncIterator[StreamEvent]) -> list[StreamEvent]:
    return [e async for e in events]


def script(*items: StreamEvent) -> Callable[[ChatRequest], list[StreamEvent]]:
    return lambda _request: list(items)
