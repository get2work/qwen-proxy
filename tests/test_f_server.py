"""Lane F: the server through the real ASGI app, with FakeBackend and local fakes for lanes B/E."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fakes import FakeBackend, FakeTransport
from qwen_proxy import apikey, captcha, chat_cache, projects
from qwen_proxy.contracts import (
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    MediaDoneEvent,
    MediaEvent,
    ReasoningEvent,
    SpeechResult,
    TokenPair,
    ToolCall,
    ToolCallsEvent,
    UsageEvent,
)
from qwen_proxy.errors import (
    AuthError,
    CaptchaRequired,
    InvalidRequest,
    KeyExpired,
    ModelUnavailable,
    ProjectLimitReached,
    ProjectNotFound,
    ProjectRoutingDisabled,
    QwenError,
    RateLimited,
    UpstreamTimeout,
)
from qwen_proxy.server import app as app_mod
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjF9.sig"
BASE = "http://127.0.0.1:8090"  # a loopback Host with the server's port passes the request guard
DONE = DoneEvent("chat-0009", "resp-9")


# ---------------------------------------------------------------------------
# Fakes for the other lanes (their real modules are written in parallel)


@dataclass(frozen=True)
class Ref:
    """Stand-in for projects.ProjectRef."""

    name: str | None
    id: str | None
    source: str
    creatable: bool = True


class FakeKeys:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.refuse_refresh = False

    async def access_token(self, key: str, transport: Any, *, force_refresh: bool = False) -> TokenPair:
        self.calls.append((key, force_refresh))
        if force_refresh and self.refuse_refresh:
            raise KeyExpired("refresh refused")
        return TokenPair(f"access-{len(self.calls)}", "refresh")


def fake_pick_key(body_token, auth_header, api_key_header, settings):
    header = (auth_header or "").removeprefix("Bearer ").strip() or api_key_header
    return body_token or (header if header and header.startswith("eyJ") else None) or settings.effective_api_key


def fake_project_from_request(*, header, suffix, messages, settings):
    if header:
        return Ref(header, None, "header")
    if suffix is not None:
        if not settings.project_header:
            raise ProjectRoutingDisabled("project routing is off")
        return Ref(suffix, None, "suffix")
    if settings.project_from_prompt:
        for message in messages:
            found = re.search(r"project directory:\s*(\S+)", str(message.get("content", "")))
            if found:
                return Ref(found.group(1), None, "prompt")
    if settings.project:
        return Ref(settings.project, None, "default")
    return None


class FakeProjects:
    def __init__(self) -> None:
        self.calls: list[tuple[Ref, str | None, str | None]] = []
        self.errors: dict[str, list[BaseException]] = {}

    async def ensure(self, ref, transport, *, token, account):
        self.calls.append((ref, token, account))
        queued = self.errors.get(ref.name)
        if queued:
            raise queued.pop(0)
        return f"pid-{ref.name}"

    def health(self):
        return {"name": "p", "id": "pid-p", "warning": None, "last": None}


class FakeCache:
    def __init__(self) -> None:
        self.requests: list[Any] = []

    def chat(self, request, backend):
        self.requests.append(request)
        return backend.create_chat(request)

    def health(self):
        return {"enabled": True, "cached_chats": 3, "reused": 2, "new": 1, "last_reason": "model changed"}


class FakeCaptcha:
    def snapshot(self):
        return {"pending": True, "since": 1.0, "waited": 2.0, "remaining": 178.0, "count": 1, "last_outcome": None}


@dataclass
class FlowBackend(FakeBackend):
    """FakeBackend whose replies may also be async generator functions (delays, errors after output)."""

    speech_requests: list[Any] = field(default_factory=list)
    uploads: list[Any] = field(default_factory=list)
    model_error: BaseException | None = None

    async def create_chat(self, request):
        self.requests.append(request)
        script: Any = self.replies.pop(0) if self.replies else None
        if isinstance(script, BaseException):
            raise script
        if inspect.isasyncgenfunction(script):
            async for event in script(request):
                yield event
            return
        if callable(script):
            script = script(request)
        for event in script if script is not None else [ContentEvent("ok"), DONE]:
            yield event

    async def fetch_models(self, token=None):
        if self.model_error is not None:
            raise self.model_error
        return list(self.models)

    async def upload(self, source, *, token=None):
        self.uploads.append((source, token))
        return await super().upload(source, token=token)

    async def speech(self, request):
        self.speech_requests.append(request)
        return SpeechResult(b"RIFFdata", "wav" if request.wav else "pcm16")


@pytest.fixture
def lanes(monkeypatch):
    ns = SimpleNamespace(keys=FakeKeys(), projects=FakeProjects(), cache=FakeCache())
    for module, name, value in (
        (apikey, "KEYS", ns.keys),
        (apikey, "pick_key", fake_pick_key),
        (apikey, "account_id", lambda key: "acct:" + key),
        (projects, "PROJECTS", ns.projects),
        (projects, "project_from_request", fake_project_from_request),
        (chat_cache, "CACHE", ns.cache),
        (captcha, "CAPTCHA", FakeCaptcha()),
    ):
        monkeypatch.setattr(module, name, value, raising=False)
    return ns


@pytest.fixture
def settings():
    value = Settings()
    set_settings(value)
    return value


@pytest.fixture
def backend():
    return FlowBackend()


@pytest.fixture
def client(backend, lanes, settings):
    with TestClient(create_app(backend_factory=lambda: backend), base_url=BASE, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(app_mod, "PREFLIGHT_SECONDS", 0.05)
    monkeypatch.setattr(app_mod, "HEARTBEAT_SECONDS", 0.05)


def chat(client, **body):
    body.setdefault("model", "qwen4-max")
    body.setdefault("messages", [{"role": "user", "content": "hi"}])
    headers = body.pop("headers", None)
    return client.post("/v1/chat/completions", json=body, headers=headers)


def frames(text: str) -> list[Any]:
    """SSE data payloads in order: dicts, or the string "[DONE]"."""
    out = []
    for block in text.split("\n\n"):
        if block.startswith("data: "):
            data = block[len("data: "):]
            out.append(data if data == "[DONE]" else json.loads(data))
    return out


def error_of(response) -> tuple[int, str, str]:
    error = response.json()["error"]
    return response.status_code, error["type"], error["code"]


# ---------------------------------------------------------------------------
# /health and /v1/models


def test_health_reports_service_captcha_reuse_and_project(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and body["service"] == "qwen-proxy"
    assert body["captcha"]["pending"] is True and body["captcha"]["count"] == 1
    assert body["chat_reuse"] == {"enabled": True, "cached_chats": 3, "reused": 2, "new": 1, "last_reason": "model changed"}
    assert set(body["project"]) == {"name", "id", "warning", "last"}


def test_health_still_answers_when_a_part_is_broken(client, monkeypatch, settings):
    monkeypatch.setattr(chat_cache, "CACHE", object())
    settings.project = "default-proj"
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["chat_reuse"]["cached_chats"] == 0 and body["chat_reuse"]["enabled"] is True
    assert body["captcha"]["pending"] is True


def test_models_lists_every_live_model_with_variants(client, backend):
    backend.models = ["qwen4-max", "qwen3.5-plus"]
    data = client.get("/v1/models").json()
    ids = [m["id"] for m in data["data"]]
    assert data["object"] == "list"
    assert ids[:2] == ["qwen4-max", "qwen4-max-search"]
    assert {"qwen3.5-plus-search-thinking", "qwen3.5-plus-deep-research", "qwen4-max-slides"} <= set(ids)
    assert all(m["owned_by"] == "qwen-proxy" and m["object"] == "model" for m in data["data"])


@pytest.mark.parametrize("error", [CaptchaRequired("captcha"), QwenError("boom"), ConnectionError("down")])
def test_models_fall_back_to_the_builtin_list(client, backend, error):
    backend.model_error = error
    ids = [m["id"] for m in client.get("/v1/models").json()["data"]]
    assert "qwen4-max" in ids and "qwen3-coder-plus-thinking" in ids


def test_models_warn_when_the_live_list_lacks_the_default(client, backend, caplog):
    backend.models = ["qwen3.5-flash"]
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.server"):
        ids = [m["id"] for m in client.get("/v1/models").json()["data"]]
    assert "qwen4-max" not in ids
    assert "not logged in" in caplog.text


# ---------------------------------------------------------------------------
# /v1/chat/completions, non-streaming


def test_chat_returns_content_reasoning_usage_and_conversation(client, backend):
    backend.replies.append([
        ReasoningEvent("thinking"), ContentEvent("Hel"), ContentEvent("lo"),
        UsageEvent(input_tokens=5, output_tokens=7, total_tokens=12), DONE,
    ])
    body = chat(client).json()
    assert body["object"] == "chat.completion" and body["model"] == "qwen4-max"
    choice = body["choices"][0]
    assert choice["message"] == {"role": "assistant", "content": "Hello", "reasoning_content": "thinking"}
    assert choice["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    assert (body["conversation_id"], body["parent_id"]) == ("chat-0009", "resp-9")


def test_chat_passes_request_fields_to_the_backend(client, backend):
    tools = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    files = [{"id": "file-1"}]
    chat(client, model="qwen3.5-plus", thinking_mode="Fast", tools=tools, files=files, aspect_ratio="16:9",
         conversation_id="c-1", parent_id="p-1", reasoning_effort="LOW")
    request = backend.requests[0]
    assert request.model == "qwen3.5-plus" and request.chat_type == "t2t"
    assert request.reasoning_effort == "low" and request.thinking_mode == "Fast"
    assert request.tools == tools and request.files == files and request.aspect_ratio == "16:9"
    assert (request.conversation_id, request.parent_id) == ("c-1", "p-1")
    assert request.emit_tool_calls is True


def test_tool_choice_none_drops_tools(client, backend):
    chat(client, tools=[{"type": "function", "function": {"name": "f"}}], tool_choice="none")
    assert backend.requests[0].tools is None


@pytest.mark.parametrize(
    ("model", "body", "chat_type", "effort"),
    [
        ("qwen4-max-search-thinking", {}, "search", "high"),
        ("qwen4-max-search-thinking", {"reasoning_effort": "low"}, "search", "low"),
        ("qwen4-max-fast", {"reasoning_effort": "minimal"}, "t2t", "minimal"),  # sent as Fast, like low
        ("qwen4-max-search", {"chat_type": "deep_research"}, "deep_research", "medium"),
        ("qwen4-max-search", {"chat_type": "t2t"}, "search", "medium"),
        ("qwen4-max", {"reasoning_effort": "none"}, "t2t", "none"),
    ],
)
def test_model_suffixes_merge_with_body_fields(client, backend, model, body, chat_type, effort):
    assert chat(client, model=model, **body).status_code == 200
    request = backend.requests[0]
    assert (request.model, request.chat_type, request.reasoning_effort) == ("qwen4-max", chat_type, effort)


def test_chat_returns_tool_calls(client, backend):
    call = ToolCall("lookup", {"q": "x"})
    backend.replies.append([ToolCallsEvent((call,)), DONE])
    choice = chat(client).json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    assert choice["message"]["tool_calls"] == [call.to_openai()]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({"messages": []}, "messages"),
        ({"messages": "hi"}, "messages"),
        ({"stream": "yes"}, "stream"),
        ({"chat_type": "nope"}, "chat_type"),
        ({"reasoning_effort": "max"}, "reasoning_effort"),
        ({"token": 5}, "token"),
    ],
)
def test_bad_chat_requests_are_400(client, body, fragment):
    response = chat(client, **body)
    assert error_of(response) == (400, "invalid_request_error", "invalid_request")
    assert fragment in response.json()["error"]["message"]


def test_non_json_body_is_400(client):
    response = client.post("/v1/chat/completions", content=b"{nope", headers={"content-type": "application/json"})
    assert error_of(response) == (400, "invalid_request_error", "invalid_request")


def test_unknown_route_uses_the_openai_error_shape(client):
    response = client.get("/v1/nothing")
    assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------------------
# Error mapping (spec §3.4)

ERROR_TABLE = [
    (InvalidRequest("bad"), 400, "invalid_request_error", "invalid_request"),
    (ProjectNotFound("gone"), 400, "invalid_request_error", "project_not_found"),
    (ProjectLimitReached("full"), 400, "invalid_request_error", "project_limit_reached"),
    (AuthError("401"), 401, "authentication_error", "invalid_api_key"),
    (RateLimited("429"), 429, "rate_limit_error", "rate_limit_exceeded"),
    (ModelUnavailable("Not_Found model"), 404, "invalid_request_error", "model_not_found"),
    (CaptchaRequired("captcha"), 503, "server_error", "captcha_required"),
    (UpstreamTimeout("slow"), 504, "server_error", "upstream_timeout"),
    (TimeoutError(), 504, "server_error", "upstream_timeout"),
    (QwenError("odd"), 502, "server_error", "upstream_error"),
    (ConnectionResetError("reset"), 502, "server_error", "upstream_error"),
    (RuntimeError("bug"), 500, "server_error", "internal_error"),
]


@pytest.mark.parametrize(("error", "status", "kind", "code"), ERROR_TABLE)
@pytest.mark.parametrize("stream", [False, True])
def test_errors_before_output_are_http_errors(client, backend, error, status, kind, code, stream):
    backend.replies.append(error)
    response = chat(client, stream=stream)
    assert error_of(response) == (status, kind, code)
    assert response.headers["content-type"].startswith("application/json")


def test_model_not_found_keeps_the_backend_message(client, backend):
    # The backend (client._model_message) already explains guest vs login; the server adds nothing.
    backend.is_logged_in = False
    message = "model 'qwen9' is not available to guests; log in to chat.qwen.ai or pass a Qwen API key (Not_Found)"
    backend.replies.append(ModelUnavailable(message))
    response = chat(client)
    assert error_of(response) == (404, "invalid_request_error", "model_not_found")
    assert response.json()["error"]["message"] == message


def test_reply_without_done_is_an_upstream_error(client, backend):
    backend.replies.append([ContentEvent("partial")])
    response = chat(client)
    assert error_of(response) == (502, "server_error", "upstream_error")
    assert "ended before" in response.json()["error"]["message"]


def test_error_event_in_a_non_stream_reply_becomes_its_status(client, backend):
    backend.replies.append([ContentEvent("a"), ErrorEvent(RateLimited("slow down"))])
    assert error_of(chat(client)) == (429, "rate_limit_error", "rate_limit_exceeded")


# ---------------------------------------------------------------------------
# Streaming (spec §3.3)


def test_stream_sends_role_chunk_then_events_then_done(client, backend):
    call = ToolCall("f", {"a": 1})
    backend.replies.append([
        ReasoningEvent("r"), ContentEvent("x"), MediaEvent("https://img/1.png"), MediaDoneEvent(),
        UsageEvent(1, 2, 3), ToolCallsEvent((call, ToolCall("g", {}))), DONE,
    ])
    response = chat(client, stream=True)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    out = frames(response.text)
    assert out[-1] == "[DONE]"
    chunks = out[:-1]
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    assert all(c["object"] == "chat.completion.chunk" and c["id"] == chunks[0]["id"] for c in chunks)
    deltas = [c["choices"][0]["delta"] if c["choices"] else None for c in chunks]
    assert deltas[1] == {"reasoning_content": "r"}
    assert deltas[2] == {"content": "x"}
    assert "https://img/1.png" in deltas[3]["content"]
    usage_chunk = chunks[4]
    assert usage_chunk["choices"] == [] and usage_chunk["usage"] == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    assert deltas[5] == {"tool_calls": [call.to_openai(index=0)]}
    assert deltas[6]["tool_calls"][0]["index"] == 1 and deltas[6]["tool_calls"][0]["function"]["name"] == "g"
    assert re.fullmatch(r"call_[0-9a-f]{24}", deltas[5]["tool_calls"][0]["id"])
    final = chunks[-1]
    assert final["choices"][0]["finish_reason"] == "tool_calls" and final["conversation_id"] == "chat-0009"


def test_stream_without_tool_calls_finishes_with_stop(client, backend):
    out = frames(chat(client, stream=True).text)
    assert out[-2]["choices"][0]["finish_reason"] == "stop"
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in out[:-1] if c["choices"]) == "ok"


def test_error_after_preflight_is_an_sse_error_frame(client, backend, fast):
    async def late_failure(request):
        await asyncio.sleep(0.2)
        raise RateLimited("too many")
        yield  # pragma: no cover

    backend.replies.append(late_failure)
    response = chat(client, stream=True)
    assert response.status_code == 200
    out = frames(response.text)
    assert out[-2] == {"error": {"message": "too many", "type": "rate_limit_error", "code": "rate_limit_exceeded"}}
    assert out[-1] == "[DONE]"


def test_error_after_output_is_an_sse_error_frame(client, backend):
    backend.replies.append([ContentEvent("a"), ErrorEvent(UpstreamTimeout("silent"))])
    out = frames(chat(client, stream=True).text)
    assert out[-2]["error"]["code"] == "upstream_timeout" and out[-1] == "[DONE]"


def test_stream_that_ends_without_done_reports_it(client, backend):
    backend.replies.append([ContentEvent("a")])
    out = frames(chat(client, stream=True).text)
    assert "ended before" in out[-2]["error"]["message"]


def test_heartbeat_during_upstream_silence(client, backend, fast):
    async def slow(request):
        yield ContentEvent("a")
        await asyncio.sleep(0.3)
        yield DONE

    backend.replies.append(slow)
    text = chat(client, stream=True).text
    assert ": keep-alive\n\n" in text
    assert text.index(": keep-alive") > text.index('"content": "a"')
    assert frames(text)[-1] == "[DONE]"


def test_slow_first_event_commits_to_sse_with_heartbeats(client, backend, fast):
    async def slow_start(request):
        await asyncio.sleep(0.25)
        yield ContentEvent("late")
        yield DONE

    backend.replies.append(slow_start)
    response = chat(client, stream=True)
    assert response.status_code == 200
    assert response.text.index('"role": "assistant"') < response.text.index(": keep-alive") < response.text.index("late")


async def test_client_disconnect_cancels_upstream(lanes, settings):
    upstream_closed = asyncio.Event()

    async def endless(request):
        try:
            yield ContentEvent("a")
            await asyncio.sleep(30)
            yield DONE
        finally:
            upstream_closed.set()

    backend = FlowBackend(replies=[endless])
    app = create_app(backend_factory=lambda: backend)
    payload = json.dumps({"model": "qwen4-max", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode()
    got_content = asyncio.Event()
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await got_content.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and b'"content": "a"' in message.get("body", b""):
            got_content.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
        "query_string": b"", "root_path": "", "headers": [(b"content-type", b"application/json")],
        "client": ("test", 1), "server": ("test", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), 5)
    await asyncio.wait_for(upstream_closed.wait(), 2)


# ---------------------------------------------------------------------------
# Login and the once-per-request refresh (step-0 decision)


def test_api_key_header_gives_token_and_account(client, backend, lanes):
    chat(client, headers={"Authorization": f"Bearer {JWT}"})
    request = backend.requests[0]
    assert request.token == "access-1" and request.account == "acct:" + JWT
    assert lanes.keys.calls == [(JWT, False)]


def test_no_key_means_the_transport_login(client, backend, lanes):
    chat(client, headers={"Authorization": "Bearer sk-placeholder"})
    request = backend.requests[0]
    assert (request.token, request.account) == (None, None) and lanes.keys.calls == []


def test_body_token_and_settings_key_are_used(client, backend, lanes, settings):
    settings.api_key = "eyJenv"
    chat(client, token="eyJbody")
    chat(client)
    assert [c[0] for c in lanes.keys.calls] == ["eyJbody", "eyJenv"]


@pytest.mark.parametrize("stream", [False, True])
def test_auth_error_before_output_refreshes_once_and_retries(client, backend, lanes, stream):
    backend.replies.extend([AuthError("401"), [ContentEvent("fine"), DONE]])
    response = chat(client, stream=stream, headers={"Authorization": f"Bearer {JWT}"})
    assert response.status_code == 200 and "fine" in response.text
    assert lanes.keys.calls == [(JWT, False), (JWT, True)]
    assert [r.token for r in backend.requests] == ["access-1", "access-2"]


def test_second_auth_error_is_401_after_one_refresh(client, backend, lanes):
    backend.replies.extend([AuthError("401"), AuthError("401 again")])
    response = chat(client, headers={"Authorization": f"Bearer {JWT}"})
    assert error_of(response) == (401, "authentication_error", "invalid_api_key")
    assert len(backend.requests) == 2 and lanes.keys.calls.count((JWT, True)) == 1


def test_auth_error_without_a_key_is_not_retried(client, backend, lanes):
    backend.replies.append(AuthError("401"))
    assert chat(client).status_code == 401
    assert len(backend.requests) == 1 and lanes.keys.calls == []


def test_refused_refresh_is_401(client, backend, lanes):
    lanes.keys.refuse_refresh = True
    backend.replies.append(AuthError("401"))
    response = chat(client, headers={"x-api-key": JWT})
    assert error_of(response) == (401, "authentication_error", "invalid_api_key")
    assert response.json()["error"]["message"] == "refresh refused"


def test_auth_error_after_output_is_not_retried(client, backend, lanes):
    async def then_401(request):
        yield ContentEvent("partial")
        raise AuthError("expired mid-reply")

    backend.replies.append(then_401)
    out = frames(chat(client, stream=True, headers={"Authorization": f"Bearer {JWT}"}).text)
    assert out[-2]["error"]["code"] == "invalid_api_key"
    assert len(backend.requests) == 1 and (JWT, True) not in lanes.keys.calls


# ---------------------------------------------------------------------------
# Projects (spec §6): resolved before any output


def test_header_project_reaches_the_request(client, backend, lanes):
    chat(client, headers={"X-Qwen-Project": "alpha", "Authorization": f"Bearer {JWT}"})
    assert backend.requests[0].project_id == "pid-alpha"
    ref, token, account = lanes.projects.calls[0]
    assert (ref.source, token, account) == ("header", "access-1", "acct:" + JWT)


def test_project_suffix_with_routing_on(client, backend, settings):
    settings.project_header = True
    chat(client, model="qwen4-max-thinking@beta")
    request = backend.requests[0]
    assert (request.model, request.reasoning_effort, request.project_id) == ("qwen4-max", "high", "pid-beta")


def test_project_suffix_without_routing_is_400(client, backend):
    response = chat(client, model="qwen4-max@beta", stream=True)
    assert error_of(response) == (400, "invalid_request_error", "project_routing_disabled")
    assert backend.requests == []


def test_bare_at_is_400(client, backend, settings):
    settings.project_header = True
    assert error_of(chat(client, model="qwen4-max@"))[0] == 400
    assert backend.requests == []


def test_project_error_on_a_stream_is_a_real_400(client, backend, lanes):
    lanes.projects.errors["gone"] = [ProjectNotFound("no project gone")]
    response = chat(client, stream=True, headers={"X-Qwen-Project": "gone"})
    assert error_of(response) == (400, "invalid_request_error", "project_not_found")
    assert backend.requests == []


def test_prompt_project_is_resolved_once_by_the_registry(client, backend, lanes, settings):
    # The fallback to the default project lives in ProjectRegistry.ensure (see test_integration_chat).
    settings.project_from_prompt = True
    settings.project = "main"
    messages = [{"role": "system", "content": "project directory: repo"}, {"role": "user", "content": "hi"}]
    assert chat(client, messages=messages).status_code == 200
    assert [(ref.name, ref.source) for ref, _, _ in lanes.projects.calls] == [("repo", "prompt")]
    assert backend.requests[0].project_id == "pid-repo"


def test_default_project_applies_to_completions_and_images(client, backend, settings):
    settings.project = "main"
    client.post("/v1/completions", json={"prompt": "hi"})
    backend.replies.append([MediaEvent("https://img/1"), DONE])
    client.post("/v1/images/generations", json={"prompt": "a cat"})
    assert [r.project_id for r in backend.requests] == ["pid-main", "pid-main"]


def test_auth_error_while_resolving_the_project_refreshes(client, backend, lanes):
    lanes.projects.errors["alpha"] = [AuthError("unauthorized")]
    response = chat(client, headers={"X-Qwen-Project": "alpha", "Authorization": f"Bearer {JWT}"})
    assert response.status_code == 200
    assert backend.requests[0].project_id == "pid-alpha" and backend.requests[0].token == "access-2"


# ---------------------------------------------------------------------------
# Chat reuse routing (spec §4 "applies to")


@pytest.mark.parametrize(
    ("body", "cached"),
    [
        ({}, True),
        ({"model": "qwen4-max-search"}, True),
        ({"model": "qwen4-max-web-dev"}, False),
        ({"files": [{"id": "f"}]}, False),
        ({"conversation_id": "c-1"}, False),
    ],
)
def test_chat_cache_is_used_only_where_reuse_applies(client, backend, lanes, body, cached):
    assert chat(client, **body).status_code == 200
    assert bool(lanes.cache.requests) is cached
    assert len(backend.requests) == 1


# ---------------------------------------------------------------------------
# /v1/completions and /v1/embeddings


def test_completions_shape_and_reasoning_off(client, backend):
    backend.replies.append([ReasoningEvent("hidden"), ContentEvent("text"), DONE])
    body = client.post("/v1/completions", json={"model": "qwen4-max-thinking", "prompt": ["say"], "max_tokens": 5}).json()
    assert body["object"] == "text_completion"
    assert body["choices"][0] == {"text": "text", "index": 0, "logprobs": None, "finish_reason": "stop"}
    request = backend.requests[0]
    assert request.reasoning_effort == "none" and request.tools is None
    assert request.messages == [{"role": "user", "content": "say"}]


@pytest.mark.parametrize("body", [{"prompt": ["a", "b"]}, {"prompt": "a", "n": 2}, {"prompt": ""}, {}])
def test_completions_reject_several_prompts_or_n(client, body):
    assert client.post("/v1/completions", json=body).status_code == 400


def test_completions_stream(client, backend):
    backend.replies.append([ContentEvent("a"), ContentEvent("b"), DONE])
    out = frames(client.post("/v1/completions", json={"prompt": "x", "stream": True}).text)
    assert out[-1] == "[DONE]"
    assert all(c["object"] == "text_completion" for c in out[:-1])
    assert "".join(c["choices"][0]["text"] for c in out[:-1]) == "ab"
    assert out[-2]["choices"][0]["finish_reason"] == "stop"


def test_embeddings_are_zero_vectors(client):
    body = client.post("/v1/embeddings", json={"input": ["a", "b"], "dimensions": 8}).json()
    assert [d["index"] for d in body["data"]] == [0, 1]
    assert body["data"][0]["embedding"] == [0.0] * 8
    default = client.post("/v1/embeddings", json={"input": "a"}).json()
    assert len(default["data"][0]["embedding"]) == 1536


def test_embeddings_base64_and_limits(client):
    body = client.post("/v1/embeddings", json={"input": "a", "dimensions": 4, "encoding_format": "base64"}).json()
    assert base64.b64decode(body["data"][0]["embedding"]) == bytes(16)
    assert client.post("/v1/embeddings", json={"input": "a", "dimensions": 4097}).status_code == 400
    assert client.post("/v1/embeddings", json={"input": "a", "encoding_format": "hex"}).status_code == 400


# ---------------------------------------------------------------------------
# Images, video, speech


@pytest.mark.parametrize(
    ("size", "ratio"),
    [
        (None, "1:1"), ("1024x1024", "1:1"), ("1024x1792", "9:16"), ("1792x1024", "16:9"),
        ("1280x720", "16:9"), ("1920x1080", "16:9"), ("1024x768", "4:3"), ("768x1024", "3:4"), ("3:4", "3:4"),
    ],
)
def test_image_generation_maps_size_to_aspect_ratio(client, backend, size, ratio):
    backend.replies.append([MediaEvent("https://img/a.png"), MediaEvent("https://img/b.png"), MediaDoneEvent(), DONE])
    body = {"prompt": "a cat", "model": "dall-e-3"}
    if size:
        body["size"] = size
    response = client.post("/v1/images/generations", json=body).json()
    assert response["data"] == [{"url": "https://img/a.png"}, {"url": "https://img/b.png"}]
    request = backend.requests[0]
    assert (request.chat_type, request.aspect_ratio, request.model) == ("t2i", ratio, "qwen4-max")


@pytest.mark.parametrize("body", [{"prompt": "x", "n": 2}, {"prompt": "x", "response_format": "b64_json"}, {}])
def test_image_generation_rejects_unsupported_options(client, body):
    assert client.post("/v1/images/generations", json=body).status_code == 400


def test_image_generation_without_an_image_is_an_upstream_error(client, backend):
    backend.replies.append([ContentEvent("I cannot draw that"), DONE])
    response = client.post("/v1/images/generations", json={"prompt": "x"})
    assert response.status_code == 502 and "I cannot draw that" in response.json()["error"]["message"]


def test_image_edit_multipart_uploads_first(client, backend):
    backend.replies.append([MediaEvent("https://img/edited.png"), DONE])
    response = client.post(
        "/v1/images/edits",
        data={"prompt": "make it blue", "size": "1024x768"},
        files={"image": ("cat.png", b"PNGDATA", "image/png")},
        headers={"Authorization": f"Bearer {JWT}"},
    )
    assert response.json()["data"] == [{"url": "https://img/edited.png"}]
    source, token = backend.uploads[0]
    assert (source.data, source.filename, source.content_type, token) == (b"PNGDATA", "cat.png", "image/png", "access-1")
    request = backend.requests[0]
    assert request.chat_type == "image_edit" and request.aspect_ratio == "4:3"
    assert request.files == [{"id": "file-1", "name": "cat.png", "url": "https://oss.example/cat.png"}]


def test_image_edit_json_accepts_url_data_url_and_uploaded_object(client, backend):
    png = "data:image/png;base64," + base64.b64encode(b"raw").decode()
    for image in ("https://x/cat.png", png, {"id": "already"}):
        backend.replies.append([MediaEvent("https://img/out.png"), DONE])
        assert client.post("/v1/images/edits", json={"prompt": "p", "image": image}).status_code == 200
    assert backend.uploads[0][0].url == "https://x/cat.png"
    assert backend.uploads[1][0].data == b"raw"
    assert len(backend.uploads) == 2 and backend.requests[2].files == [{"id": "already"}]


@pytest.mark.parametrize(
    "body", [{"prompt": "p"}, {"image": "https://x/cat.png"}, {"prompt": "p", "image": "Z:/missing/cat.png"}],
)
def test_image_edit_needs_image_and_prompt(client, backend, body):
    assert client.post("/v1/images/edits", json=body).status_code == 400
    assert backend.requests == []


def test_video_generation(client, backend):
    backend.replies.append([MediaEvent("https://v/1.mp4", kind="video"), MediaDoneEvent("video"), DONE])
    body = client.post("/v1/videos/generations", json={"prompt": "waves", "size": "1280x720"}).json()
    assert body["data"] == [{"url": "https://v/1.mp4"}] and isinstance(body["created"], int)
    request = backend.requests[0]
    assert (request.chat_type, request.aspect_ratio) == ("t2v", "16:9")


def test_video_for_a_guest_is_401(client, backend):
    backend.replies.append(AuthError("t2v disabled for guests"))
    assert error_of(client.post("/v1/videos/generations", json={"prompt": "waves"}))[0] == 401


def test_speech_returns_audio(client, backend):
    response = client.post("/v1/audio/speech", json={"model": "tts-1", "input": "hello", "voice": "Cherry"})
    assert response.status_code == 200 and response.content == b"RIFFdata"
    assert response.headers["content-type"] == "audio/wav" and response.headers["x-sample-rate"] == "24000"
    request = backend.speech_requests[0]
    assert (request.text, request.voice, request.model, request.wav) == ("hello", "Cherry", "qwen4-max", True)


def test_speech_pcm_and_bad_format(client, backend):
    response = client.post("/v1/audio/speech", json={"input": "hi", "response_format": "pcm"})
    assert response.headers["content-type"] == "audio/pcm" and backend.speech_requests[0].wav is False
    assert client.post("/v1/audio/speech", json={"input": "hi", "response_format": "mp3"}).status_code == 400
    assert client.post("/v1/audio/speech", json={"input": "  "}).status_code == 400


def test_voices_return_the_tts_config(client):
    assert client.get("/v1/audio/voices").json() == {"speakers": []}


# ---------------------------------------------------------------------------
# Lifecycle


def test_shutdown_closes_the_backend(backend, lanes, settings):
    with TestClient(create_app(backend_factory=lambda: backend), base_url=BASE) as test_client:
        test_client.get("/v1/models")
        assert backend.closed is False
    assert backend.closed is True


def test_async_backend_factory_is_awaited(backend, lanes, settings):
    async def factory():
        return backend

    with TestClient(create_app(backend_factory=factory), base_url=BASE) as test_client:
        assert chat(test_client).json()["choices"][0]["message"]["content"] == "ok"


def test_default_app_shuts_down_through_close_backend(monkeypatch):
    from qwen_proxy import client as client_mod

    closed = []

    async def close_backend():
        closed.append(True)

    async def get_backend():
        return FakeBackend(fake_transport=FakeTransport(kind="http"))

    monkeypatch.setattr(client_mod, "close_backend", close_backend, raising=False)
    monkeypatch.setattr(client_mod, "get_backend", get_backend)  # startup must not open a real browser
    with TestClient(create_app()):
        pass
    assert closed == [True]
