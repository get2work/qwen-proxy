"""A local fake of auth.qwen.ai and api.qwen.ai for the Qwen Code route tests (no network).

Tokens carry the marker ``SECRET`` so a test can look for any of them in logs and output.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from aiohttp import web
from aiohttp.test_utils import TestServer

from qwen_proxy.code.auth import CLIENT_ID, CodeAuth, Credentials
from qwen_proxy.code.backend import CodeBackend
from qwen_proxy.code.router import CodeRoute

Handler = Callable[[web.Request, dict], Awaitable[web.StreamResponse]]


class FakeTime:
    """A wall clock that only moves when told, and a sleep that moves it."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


class FakeQwenCode:
    """auth.qwen.ai (``/api/oauth/*``) and api.qwen.ai (``/compatible-mode/v1/*``) on one local server."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.serial = itertools.count(1)
        self.access: set[str] = set()     # access tokens the gateway accepts
        self.refresh_ok: set[str] = set()  # refresh tokens auth accepts; a used one is dropped (rotation)
        self.issued: list[str] = []        # every token handed out
        self.refreshes = 0
        self.refresh_delay = 0.0
        self.device_answers: list[tuple[int, dict]] = []  # scripted device-grant answers, then success
        self.member_type = "pro"
        self.revoked: list[str] = []
        self.chat: list[Handler] = []      # scripted /chat/completions handlers, then `default_chat`
        self.chat_bodies: list[dict] = []
        self.firewall = False              # auth answers 405 HTML, like Aliyun's WAF to a curl UA
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.server = TestServer(app, host="127.0.0.1", port=0)

    async def start(self) -> None:
        await self.server.start_server()

    async def close(self) -> None:
        await self.server.close()

    def url(self) -> str:
        return str(self.server.make_url("")).rstrip("/")

    def auth(self, **kwargs: Any) -> CodeAuth:
        return CodeAuth(base=self.url(), **kwargs)

    def route(self, **kwargs: Any) -> CodeRoute:
        """A CodeRoute wired to this fake (credentials under the test's HOME); ``kwargs`` go to CodeAuth."""
        auth = self.auth(**kwargs)
        return CodeRoute(auth, CodeBackend(auth, base=self.url() + "/compatible-mode/v1"))

    # -- tokens --------------------------------------------------------------------

    def pair(self, expires_in: int = 900) -> dict[str, Any]:
        n = next(self.serial)
        access, refresh = f"SECRET-access-{n}-x7Qp", f"SECRET-refresh-{n}-k2Wm"
        self.access.add(access)
        self.refresh_ok.add(refresh)
        self.issued += [access, refresh]
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": expires_in,
                "scope": "model:invoke profile:read"}

    def log_in(self, auth: CodeAuth, *, expires_in: int = 900, member_type: str | None = "pro") -> Credentials:
        """Credentials as a finished device flow leaves them."""
        pair = self.pair()
        credentials = Credentials(pair["access_token"], pair["refresh_token"], auth._clock() + expires_in,
                                  pair["scope"], "Bearer", member_type)
        auth.save(credentials)
        return credentials

    # -- requests ------------------------------------------------------------------

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        form = {k: v[0] for k, v in parse_qs(raw.decode(errors="replace")).items()} \
            if request.content_type == "application/x-www-form-urlencoded" else {}
        record = {"method": request.method, "path": request.path, "headers": dict(request.headers), "form": form,
                  "body": raw}
        self.requests.append(record)
        if request.path.startswith("/api/oauth/") and self.firewall:
            return web.Response(status=405, text="<html>405 Not Allowed</html>", content_type="text/html")
        handler = {
            ("POST", "/api/oauth/device/code"): self._device,
            ("POST", "/api/oauth/token"): self._token,
            ("GET", "/api/oauth/userinfo"): self._userinfo,
            ("POST", "/api/oauth/revoke"): self._revoke,
            ("POST", "/compatible-mode/v1/chat/completions"): self._chat,
        }.get((request.method, request.path))
        if handler is None:
            return web.json_response({"error": "not_found"}, status=404)
        return await handler(request, record)

    def bearer(self, record: dict) -> str | None:
        value = record["headers"].get("Authorization", "")
        return value[7:] if value.startswith("Bearer ") else None

    async def _device(self, request: web.Request, record: dict) -> web.StreamResponse:
        assert record["form"] == {"client_id": CLIENT_ID, "scope": "model:invoke profile:read"}
        return web.json_response({
            "device_code": "dev-SECRET-1", "user_code": "ABCD-1234",
            # what auth.qwen.ai sent live; opening it shows no approval page
            "verification_uri": "https://chat.qwen.ai/device",
            "verification_uri_complete": "https://chat.qwen.ai/device?user_code=ABCD-1234",
            "expires_in": 600, "interval": 5,
        })

    async def _token(self, request: web.Request, record: dict) -> web.StreamResponse:
        form = record["form"]
        if form.get("grant_type") == "urn:ietf:params:oauth:grant-type:device_code":
            assert form.get("client_id") == CLIENT_ID and form.get("device_code") == "dev-SECRET-1"
            if self.device_answers:
                status, body = self.device_answers.pop(0)
                return web.json_response(body, status=status)
            return web.json_response(self.pair())
        if form.get("grant_type") == "refresh_token":
            assert form.get("client_id") == CLIENT_ID
            if self.refresh_delay:
                await asyncio.sleep(self.refresh_delay)
            if form.get("refresh_token") not in self.refresh_ok:
                return web.json_response({"error": "invalid_grant", "error_description": "refresh token is invalid"},
                                         status=400)
            self.refresh_ok.discard(form["refresh_token"])
            self.refreshes += 1
            return web.json_response(self.pair())
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    async def _userinfo(self, request: web.Request, record: dict) -> web.StreamResponse:
        if self.bearer(record) not in self.access:
            return web.json_response({"error": "invalid_token", "error_description": "Missing bearer token"}, status=401)
        return web.json_response({"sub": "u-1", "name": "N", "email": "e@example.com", "member_type": self.member_type})

    async def _revoke(self, request: web.Request, record: dict) -> web.StreamResponse:
        self.revoked.append(record["form"].get("token", ""))
        self.refresh_ok.discard(record["form"].get("token", ""))
        return web.Response(status=200)

    async def _chat(self, request: web.Request, record: dict) -> web.StreamResponse:
        if self.bearer(record) not in self.access:
            return web.json_response({"error": {"type": "authentication_error", "code": "PROXY_TOKEN_EXPIRED",
                                                "message": "token expired", "retryable": False}}, status=401)
        body = json.loads(record["body"])
        self.chat_bodies.append(body)
        handler = self.chat.pop(0) if self.chat else default_chat
        return await handler(request, body)


# -- gateway answers -----------------------------------------------------------------

TOOL_EVENTS = [
    {"id": "c1", "object": "chat.completion.chunk", "model": "qwen4-max",
     "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
    {"id": "c1", "object": "chat.completion.chunk", "model": "qwen4-max",
     "choices": [{"index": 0, "delta": {"reasoning_content": "Need the time."}, "finish_reason": None}]},
    {"id": "c1", "object": "chat.completion.chunk", "model": "qwen4-max",
     "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                                        "function": {"name": "get_time", "arguments": ""}}]},
                  "finish_reason": None}]},
    {"id": "c1", "object": "chat.completion.chunk", "model": "qwen4-max",
     "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{\"tz\": \"UTC\"}"}}]},
                  "finish_reason": None}]},
    {"id": "c1", "object": "chat.completion.chunk", "model": "qwen4-max",
     "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
     "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}},
]


def sse_bytes(events: list[dict]) -> bytes:
    """The gateway's stream: one ``data:`` event each (odd spacing kept, to prove bytes are not re-encoded)."""
    return b"".join(b"data:" + json.dumps(e, separators=(",", ":")).encode() + b"\n\n" for e in events) \
        + b"data: [DONE]\n\n"


def stream_of(raw: bytes, *, pieces: int = 7, then: Callable[[], None] | None = None, cut: int | None = None
              ) -> Handler:
    """A handler streaming ``raw`` in ``pieces`` uneven slices; ``cut``: drop the connection after that byte."""

    async def handler(request: web.Request, body: dict) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "x-request-id": "rq-1"})
        await response.prepare(request)
        data = raw if cut is None else raw[:cut]
        size = max(1, len(data) // pieces)
        for start in range(0, len(data), size):
            await response.write(data[start:start + size])
            await asyncio.sleep(0)
        if cut is not None:
            request.transport.close()  # type: ignore[union-attr]
            return response
        await response.write_eof()
        return response

    return handler


def json_of(value: Any, status: int = 200, headers: dict[str, str] | None = None) -> Handler:
    async def handler(request: web.Request, body: dict) -> web.StreamResponse:
        return web.json_response(value, status=status, headers=headers)

    return handler


def answer(text: str = "OK") -> dict:
    """The gateway's non-streamed answer; also what the route assembles from :func:`answer_events`."""
    return {"id": "c2", "object": "chat.completion", "created": 1_800_000_000, "model": "qwen3.8-flash",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text, "reasoning_content": "hm"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}}


def answer_events(text: str = "OK") -> list[dict]:
    """:func:`answer` as the gateway streams it with ``stream_options.include_usage``."""
    head = {"id": "c2", "object": "chat.completion.chunk", "created": 1_800_000_000, "model": "qwen3.8-flash"}
    return [
        {**head, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
        {**head, "choices": [{"index": 0, "delta": {"reasoning_content": "hm"}, "finish_reason": None}]},
        {**head, "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]},
        {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**head, "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}},
    ]


async def default_chat(request: web.Request, body: dict) -> web.StreamResponse:
    """A stream with a tool call when the body has tools, else :func:`answer` (streamed or not)."""
    if body.get("stream"):
        return await stream_of(sse_bytes(TOOL_EVENTS if body.get("tools") else answer_events()))(request, body)
    return web.json_response(answer())
