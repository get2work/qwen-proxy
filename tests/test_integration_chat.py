"""End to end: OpenAI requests through the REAL lanes, faked only at the Transport edge.

server.app (F) -> apikey/projects/chat_cache (E) -> QwenClient + payload + sse (C) -> tools (D)
-> FakeQwen, a Transport that answers with scripted Qwen v2 SSE text, cut into small
pieces so the SSE framing is exercised too.
"""

from __future__ import annotations

import base64
import json
import re

import pytest
from fastapi.testclient import TestClient

from fakes import Call, FakeTransport
from qwen_proxy import apikey
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import AuthError
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings

LOOKUP = {"type": "function", "function": {
    "name": "lookup", "description": "Look something up.",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
}}
CALL_ID = re.compile(r"call_[0-9a-f]{24}")


def jwt(exp: int = 4_102_444_800, tag: str = "a") -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": exp, "t": tag}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{claims}.sig{tag}"


def qwen_sse(*answer: str, rid: str = "resp-1", think: str | None = None, usage: tuple[int, int] = (3, 4)) -> str:
    """One Qwen v2 reply: response.created, optional think phase, answer deltas, usage."""
    chunks: list[dict] = [{"response.created": {"response_id": rid, "response_index": 0}}]
    if think:
        chunks.append({"response_id": rid, "choices": [{"index": 0, "delta": {"phase": "think", "content": think}}]})
    chunks += [{"response_id": rid, "choices": [{"index": 0, "delta": {"phase": "answer", "content": a}}]}
               for a in answer]
    chunks.append({"response_id": rid, "usage": {"input_tokens": usage[0], "output_tokens": usage[1],
                                                 "total_tokens": sum(usage)}})
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


class FakeQwen(FakeTransport):
    """chat.qwen.ai behind the Transport contract; completion streams are consumed one per call."""

    def __init__(self, *replies, **kwargs):
        super().__init__(**kwargs)
        self.replies = list(replies)

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        for i in range(0, len(reply), 7):
            yield reply[i:i + 7]

    def prompts(self) -> list[str]:
        return [s["payload"]["messages"][0]["content"] for s in self.called("stream")]


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    CACHE.clear()
    PROJECTS.clear()
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    yield
    CACHE.clear()
    PROJECTS.clear()


@pytest.fixture
def settings() -> Settings:
    value = Settings()
    set_settings(value)
    return value


def serve(qwen: FakeQwen) -> TestClient:
    backend = QwenClient(qwen)
    return TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090")


def frames(text: str) -> list:
    return [b[6:] if b[6:] == "[DONE]" else json.loads(b[6:]) for b in text.split("\n\n") if b.startswith("data: ")]


# ---------------------------------------------------------------------------
# Plain chat


def test_chat_non_stream_through_every_lane(settings):
    qwen = FakeQwen(qwen_sse("Hel", "lo ", "there", think="pondering"))
    with serve(qwen) as http:
        body = http.post("/v1/chat/completions", json={
            "model": "qwen4-max-thinking",
            "messages": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "hi"}],
        }).json()
    message = body["choices"][0]["message"]
    assert message == {"role": "assistant", "content": "Hello there", "reasoning_content": "pondering"}
    assert body["usage"] == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    assert (body["conversation_id"], body["parent_id"]) == ("chat-0001", "resp-1")
    [created] = qwen.called("create_chat")
    assert created == {"model": "qwen4-max", "chat_type": "t2t", "chat_mode": "normal", "token": None,
                       "project_id": None}
    [stream] = qwen.called("stream")
    assert stream["path"] == "/api/v2/chat/completions?chat_id=chat-0001"
    user = stream["payload"]["messages"][0]
    assert user["content"] == "[System]\nBe brief.\n\n[User]\nhi"
    assert user["feature_config"]["thinking_enabled"] is True and stream["payload"]["model"] == "qwen4-max"


def test_chat_stream_through_every_lane(settings):
    qwen = FakeQwen(qwen_sse("Hel", "lo", think="t"))
    with serve(qwen) as http:
        response = http.post("/v1/chat/completions", json={
            "stream": True, "messages": [{"role": "user", "content": "hi"}],
        })
    out = frames(response.text)
    assert response.status_code == 200 and out[-1] == "[DONE]"
    deltas = [c["choices"][0]["delta"] for c in out[:-1] if c.get("choices")]
    assert deltas[0] == {"role": "assistant", "content": ""}
    assert {"reasoning_content": "t"} in deltas
    assert "".join(d.get("content", "") for d in deltas) == "Hello"
    assert out[-2]["choices"][0]["finish_reason"] == "stop" and out[-2]["conversation_id"] == "chat-0001"


def test_guest_login_and_empty_reply_become_http_errors(settings):
    qwen = FakeQwen("data: [DONE]\n\n", logged_in=False)
    with serve(qwen) as http:
        response = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 502 and "empty reply" in response.json()["error"]["message"]
    assert qwen.called("create_chat")[0]["chat_mode"] == "guest"


# ---------------------------------------------------------------------------
# Tools and chat reuse


def test_tool_call_then_tool_result_reuses_the_chat(settings):
    call_text = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "weather in Paris"}}]})
    qwen = FakeQwen(
        qwen_sse(call_text[:20], call_text[20:], rid="resp-1"),
        qwen_sse("Sunny, 24 C.", rid="resp-2"),
    )
    user = {"role": "user", "content": "What is the weather in Paris?"}
    with serve(qwen) as http:
        first = http.post("/v1/chat/completions", json={"stream": True, "tools": [LOOKUP], "messages": [user]})
        out = frames(first.text)
        deltas = [c["choices"][0]["delta"] for c in out[:-1] if c.get("choices")]
        calls = [d["tool_calls"][0] for d in deltas if "tool_calls" in d]
        assert len(calls) == 1 and out[-2]["choices"][0]["finish_reason"] == "tool_calls"
        call = calls[0]
        assert call["index"] == 0 and CALL_ID.fullmatch(call["id"])
        assert json.loads(call["function"]["arguments"]) == {"q": "weather in Paris"}
        assert not any(d.get("content") for d in deltas)  # the call text is not echoed as content

        history = [
            user,
            {"role": "assistant", "content": None, "tool_calls": [{k: call[k] for k in ("id", "type", "function")}]},
            {"role": "tool", "tool_call_id": call["id"], "content": "sunny, 24 C"},
        ]
        second = http.post("/v1/chat/completions", json={"tools": [LOOKUP], "messages": history}).json()
        health = http.get("/health").json()

    assert second["choices"][0]["message"]["content"] == "Sunny, 24 C."
    assert second["choices"][0]["finish_reason"] == "stop"
    assert len(qwen.called("create_chat")) == 1  # the second turn continued chat-0001
    first_prompt, second_prompt = qwen.prompts()
    assert "Available tools: lookup" in first_prompt and "[Tool format]" in first_prompt
    assert "What is the weather" not in second_prompt  # history was not resent
    assert f"[Tool response: lookup (id={call['id']})]\nsunny, 24 C" in second_prompt
    assert "[Tool format]" in second_prompt
    followup = qwen.called("stream")[1]["payload"]
    assert (followup["chat_id"], followup["parent_id"]) == ("chat-0001", "resp-1")
    assert health["chat_reuse"]["reused"] == 1 and health["chat_reuse"]["new"] == 1


def test_changed_tools_start_a_new_chat(settings):
    qwen = FakeQwen(qwen_sse("one"), qwen_sse("two", rid="resp-2"))
    user = {"role": "user", "content": "hi"}
    with serve(qwen) as http:
        http.post("/v1/chat/completions", json={"tools": [LOOKUP], "messages": [user]})
        other = {"type": "function", "function": {"name": "other", "parameters": {"type": "object"}}}
        history = [user, {"role": "assistant", "content": "one"}, {"role": "user", "content": "again"}]
        http.post("/v1/chat/completions", json={"tools": [other], "messages": history})
        assert http.get("/health").json()["chat_reuse"]["last_reason"] == "tools changed"
    assert len(qwen.called("create_chat")) == 2
    assert "\nhi\n\n[Assistant]\none\n\n[User]\nagain" in qwen.prompts()[1]  # the whole history, resent


# ---------------------------------------------------------------------------
# Projects


def project_routes(existing: list[dict]) -> dict:
    created: list[dict] = []

    def create(payload, token):
        created.append(payload)
        return {"success": True, "data": {"id": "p-new"}}

    return {
        ("GET", "/api/v2/projects/"): {"success": True, "data": existing},
        ("GET", "/api/v2/configs/"): {"success": True, "data": {}},
        ("POST", "/api/v2/projects/"): create,
        ("GET", "/api/v2/projects/p-main/files"): {"success": True, "data": []},
    }


def test_model_suffix_creates_an_allowed_project(settings):
    settings.project_header = True
    settings.projects_allowed = ("alpha",)
    qwen = FakeQwen(qwen_sse("ok"), json_routes=project_routes([]))
    with serve(qwen) as http:
        assert http.post("/v1/chat/completions", json={
            "model": "qwen4-max-search@alpha", "messages": [{"role": "user", "content": "hi"}],
        }).status_code == 200
        assert http.get("/health").json()["project"]["last"] == {"name": "alpha", "id": "p-new", "source": "suffix"}
    [created] = qwen.called("create_chat")
    assert (created["model"], created["chat_type"], created["project_id"]) == ("qwen4-max", "search", "p-new")
    posted = [c for c in qwen.called("fetch_json") if c["method"] == "POST"]
    assert posted[0]["payload"]["name"] == "alpha"


@pytest.mark.parametrize(("routing", "model", "code"), [
    (False, "qwen4-max@alpha", "project_routing_disabled"),
    (True, "qwen4-max@", "project_error"),
    (True, "qwen4-max@beta", "project_not_found"),
])
def test_project_refusals_are_400_before_any_chat(settings, routing, model, code):
    settings.project_header = routing
    qwen = FakeQwen(json_routes=project_routes([]))
    with serve(qwen) as http:
        response = http.post("/v1/chat/completions", json={
            "model": model, "stream": True, "messages": [{"role": "user", "content": "hi"}],
        })
    assert response.status_code == 400 and response.json()["error"]["code"] == code
    assert qwen.called("create_chat") == []


def test_prompt_project_falls_back_to_the_default(settings):
    settings.project_from_prompt = True
    settings.project = "main"
    qwen = FakeQwen(qwen_sse("ok"), json_routes=project_routes([{"name": "main", "id": "p-main"}]))
    messages = [{"role": "system", "content": "project directory: D:\\work\\repo"},
                {"role": "user", "content": "hi"}]
    with serve(qwen) as http:
        assert http.post("/v1/chat/completions", json={"messages": messages}).status_code == 200
    assert qwen.called("create_chat")[0]["project_id"] == "p-main"
    # One list for the prompt name (not allowed, so not created), one for the default.
    assert [c["path"] for c in qwen.called("fetch_json")].count("/api/v2/projects/") == 2


# ---------------------------------------------------------------------------
# API keys: account, token and the once-per-request refresh


def test_api_key_401_refreshes_once_and_retries(settings):
    old, new = jwt(tag="old"), jwt(tag="new")
    qwen = FakeQwen(AuthError("Qwen refused the token (HTTP 401)", status=401), qwen_sse("fresh"),
                    refresh={"refresh-1": TokenPair(new)}, logged_in=False)
    with serve(qwen) as http:
        body = http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {old}|refresh-1"},
                         json={"messages": [{"role": "user", "content": "hi"}]}).json()
    assert body["choices"][0]["message"]["content"] == "fresh"
    assert [s["token"] for s in qwen.called("stream")] == [old, new]
    assert qwen.called("refresh_tokens") == [{"refresh_token": "refresh-1"}]
    assert {c["chat_mode"] for c in qwen.called("create_chat")} == {"normal"}


def test_openai_placeholder_key_uses_the_browser_login(settings):
    qwen = FakeQwen(qwen_sse("ok"))
    with serve(qwen) as http:
        http.post("/v1/chat/completions", headers={"Authorization": "Bearer sk-anything"},
                  json={"messages": [{"role": "user", "content": "hi"}]})
    assert qwen.called("create_chat")[0]["token"] is None


# ---------------------------------------------------------------------------
# Models and media


def test_models_live_and_fallback(settings):
    live = {("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}, {"id": "qwen3.5-plus"}]}}}
    with serve(FakeQwen(json_routes=live)) as http:
        ids = [m["id"] for m in http.get("/v1/models").json()["data"]]
    assert ids[0] == "qwen4-max" and "qwen3.5-plus-search-thinking" in ids and "qwen3-coder-plus" not in ids
    with serve(FakeQwen()) as http:  # no route: 404 from Qwen -> the built-in list
        ids = [m["id"] for m in http.get("/v1/models").json()["data"]]
    assert "qwen3-coder-plus" in ids


def test_image_generation_through_every_lane(settings):
    image = {"response_id": "r", "choices": [{"index": 0, "delta": {
        "phase": "image_gen", "status": "typing", "content": "https://cdn.qwen/img.png"}}]}
    done = {"response_id": "r", "choices": [{"index": 0, "delta": {"phase": "image_gen", "status": "finished"}}]}
    reply = "".join(f"data: {json.dumps(c)}\n\n" for c in (image, done))
    qwen = FakeQwen(reply)
    with serve(qwen) as http:
        body = http.post("/v1/images/generations", json={"prompt": "a cat", "model": "dall-e-3", "size": "1792x1024"}).json()
    assert body["data"] == [{"url": "https://cdn.qwen/img.png"}]
    payload = qwen.called("stream")[0]["payload"]
    assert payload["size"] == "16:9" and payload["messages"][0]["chat_type"] == "t2i"
