"""Lane C: QwenClient over a fake transport (chat flow, retries, errors, tools, uploads, backend wiring)."""

from __future__ import annotations

import json

import pytest

from fakes import REFUSED, Call, FakeTransport, collect
from qwen_proxy import browser as browser_mod
from qwen_proxy import client as client_mod
from qwen_proxy import tools as tools_mod
from qwen_proxy.client import QwenClient, close_backend, get_backend, make_transport
from qwen_proxy.contracts import (
    AUTHS_URL,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    MediaEvent,
    ReasoningEvent,
    ToolCall,
    ToolCallsEvent,
    UsageEvent,
)
from qwen_proxy.errors import AuthError, EmptyReply, ModelUnavailable, QwenError, RateLimited, UpstreamRejected
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.settings import Settings, set_settings

COMPLETIONS = "/api/v2/chat/completions"
TOOL = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}


def sse(*chunks: dict) -> str:
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def content(text: str, rid: str = "resp-1") -> dict:
    return {"response_id": rid, "choices": [{"index": 0, "delta": {"content": text, "phase": "answer"}}]}


class SequenceTransport(FakeTransport):
    """FakeTransport whose completion streams are consumed one script per call."""

    def __init__(self, *scripts, **kwargs):
        super().__init__(**kwargs)
        self.scripts = list(scripts)
        self.closed_streams = 0

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        script = self.scripts.pop(0)
        if isinstance(script, BaseException):
            raise script
        try:
            for item in script:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.closed_streams += 1


@pytest.fixture
def fake_tools(monkeypatch):
    def split_tool_calls(text, tools, *, allow_missing_args_open=True):
        if text.startswith("CALL "):
            return [ToolCall("lookup", {"q": text[5:].strip()}, id="call_" + "a" * 24)], ""
        return [], text

    monkeypatch.setattr(tools_mod, "inject_tools", lambda m, t: [{"role": "system", "content": "T"}, *m], raising=False)
    monkeypatch.setattr(tools_mod, "preprocess", lambda m: list(m), raising=False)
    monkeypatch.setattr(tools_mod, "render_history",
                        lambda m: "\n".join(f"[{x['role']}] {x['content']}" for x in m), raising=False)
    monkeypatch.setattr(tools_mod, "tool_reminder", lambda t: "REMIND", raising=False)
    monkeypatch.setattr(tools_mod, "split_tool_calls", split_tool_calls, raising=False)


@pytest.fixture
def no_delay(monkeypatch):
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)


def request(**kw) -> ChatRequest:
    kw.setdefault("model", "qwen4-max")
    kw.setdefault("messages", [{"role": "user", "content": "hi"}])
    return ChatRequest(**kw)


async def test_basic_turn(fake_tools):
    usage = {"usage": {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5}}
    transport = SequenceTransport([sse(content("Hel"), content("lo"), usage)])
    events = await collect(QwenClient(transport).create_chat(request(project_id="proj-9", token="tok")))
    assert events == [ContentEvent("Hel"), ContentEvent("lo"), UsageEvent(2, 3, 5), DoneEvent("chat-0001", "resp-1", True)]
    [created] = transport.called("create_chat")
    assert created == {"model": "qwen4-max", "chat_type": "t2t", "chat_mode": "normal", "token": "tok",
                       "project_id": "proj-9"}
    [stream] = transport.called("stream")
    assert stream["path"] == "/api/v2/chat/completions?chat_id=chat-0001" and stream["token"] == "tok"
    assert stream["payload"]["messages"][0]["content"] == "[user] hi"


async def test_chat_mode_follows_login(fake_tools):
    transport = SequenceTransport([sse(content("x"))], [sse(content("y"))], logged_in=False)
    await collect(QwenClient(transport).create_chat(request()))
    transport._logged_in = True
    await collect(QwenClient(transport).create_chat(request()))
    assert [c["chat_mode"] for c in transport.called("create_chat")] == ["guest", "normal"]
    assert [s["payload"]["chat_mode"] for s in transport.called("stream")] == ["guest", "normal"]


async def test_video_for_guest_is_refused(fake_tools):
    transport = SequenceTransport(logged_in=False)
    with pytest.raises(AuthError, match="t2v disabled for guests"):
        await collect(QwenClient(transport).create_chat(request(chat_type="t2v")))
    assert transport.calls == []


async def test_video_with_token_yields_video_media(fake_tools):
    chunk = {"response_id": "r", "choices": [{"delta": {"phase": "image_gen", "status": "typing",
                                                        "content": "https://v/1.mp4"}}]}
    transport = SequenceTransport([sse(chunk)], logged_in=False)
    events = await collect(QwenClient(transport).create_chat(request(chat_type="t2v", token="t")))
    assert events[0] == MediaEvent("https://v/1.mp4", "video")


async def test_followup_posts_into_its_chat(fake_tools):
    transport = SequenceTransport([sse(content("ok", "r2"))])
    req = request(followup=True, conversation_id="chat-0007", parent_id="r1")
    events = await collect(QwenClient(transport).create_chat(req))
    assert events[-1] == DoneEvent("chat-0007", "r2", True)
    assert transport.called("create_chat") == []
    assert transport.called("stream")[0]["payload"]["parent_id"] == "r1"


async def test_429_before_output_is_sent_again_into_the_same_chat(fake_tools, no_delay):
    transport = SequenceTransport(RateLimited("429"), RateLimited("429"), [sse(content("ok"))])
    events = await collect(QwenClient(transport).create_chat(request()))
    assert events[-1] == DoneEvent("chat-0001", "resp-1", True)
    assert len(transport.called("create_chat")) == 1 and len(transport.called("stream")) == 3


async def test_429_gives_up_after_three_sends(fake_tools, no_delay):
    transport = SequenceTransport(RateLimited("a"), RateLimited("b"), RateLimited("c"), [sse(content("never"))])
    with pytest.raises(RateLimited):
        await collect(QwenClient(transport).create_chat(request()))
    assert len(transport.called("stream")) == 3


async def test_429_on_a_followup_stays_in_its_chat(fake_tools, no_delay):
    transport = SequenceTransport(RateLimited("a"), [sse(content("ok"))])
    req = request(followup=True, conversation_id="chat-0007")
    events = await collect(QwenClient(transport).create_chat(req))
    assert events[-1].conversation_id == "chat-0007" and transport.called("create_chat") == []


async def test_429_after_output_becomes_error_event(fake_tools, no_delay):
    set_settings(Settings(refusal_detect="tools"))  # no refusal hold: "partial" reaches the caller at once
    transport = SequenceTransport(["data: " + json.dumps(content("partial")) + "\n\n", RateLimited("late")])
    events = await collect(QwenClient(transport).create_chat(request()))
    assert events[0] == ContentEvent("partial")
    assert isinstance(events[-1], ErrorEvent) and isinstance(events[-1].error, RateLimited)
    assert len(transport.called("stream")) == 1


async def test_401_is_raised_for_the_caller(fake_tools):
    transport = SequenceTransport(AuthError("401"))
    with pytest.raises(AuthError):
        await collect(QwenClient(transport).create_chat(request(token="old")))
    assert len(transport.called("stream")) == 1


async def test_in_band_rejection_before_output_is_raised(fake_tools):
    transport = SequenceTransport([sse({"success": False, "data": {"code": "Bad_Request", "details": "x"}})])
    with pytest.raises(UpstreamRejected):
        await collect(QwenClient(transport).create_chat(request()))


async def test_model_unavailable_explains_guest(fake_tools):
    body = json.dumps({"success": False, "data": {"code": "Not_Found", "details": "Model not found"}})
    transport = SequenceTransport([body], logged_in=False)
    with pytest.raises(ModelUnavailable, match="not available to guests"):
        await collect(QwenClient(transport).create_chat(request()))


async def test_empty_reply_is_an_error(fake_tools):
    transport = SequenceTransport(["data: [DONE]\n\n"])
    with pytest.raises(EmptyReply, match="captcha"):
        await collect(QwenClient(transport).create_chat(request()))


async def test_tools_hold_content_and_emit_calls_before_done(fake_tools):
    reasoning = {"choices": [{"delta": {"phase": "think", "content": "hmm"}}], "response_id": "resp-1"}
    transport = SequenceTransport([sse(reasoning, content("CALL "), content("weather"))])
    events = await collect(QwenClient(transport).create_chat(request(tools=[TOOL])))
    assert events[0] == ReasoningEvent("hmm")
    assert isinstance(events[-2], ToolCallsEvent) and events[-2].calls[0].arguments == {"q": "weather"}
    assert isinstance(events[-1], DoneEvent)
    assert not any(isinstance(e, ContentEvent) for e in events)
    assert transport.called("stream")[0]["payload"]["messages"][0]["content"].endswith("REMIND")


async def test_tools_without_calls_give_one_content_event(fake_tools):
    transport = SequenceTransport([sse(content("plain "), content("answer"))])
    events = await collect(QwenClient(transport).create_chat(request(tools=[TOOL])))
    assert events == [ContentEvent("plain answer"), DoneEvent("chat-0001", "resp-1", True)]


async def test_emit_tool_calls_false_streams_content(fake_tools):
    transport = SequenceTransport([sse(content("CALL "), content("x"))])
    events = await collect(QwenClient(transport).create_chat(request(tools=[TOOL], emit_tool_calls=False)))
    assert events[:2] == [ContentEvent("CALL "), ContentEvent("x")]


async def test_ab_reply_reports_reusable_false(fake_tools):
    alt = {"response.created": {"response_id": "alt", "response_index": 1}}
    transport = SequenceTransport([sse(alt, content("A", "alt"))])
    events = await collect(QwenClient(transport).create_chat(request()))
    assert events[-1] == DoneEvent("chat-0001", "alt", False)


async def test_closing_early_closes_the_upstream_stream(fake_tools):
    transport = SequenceTransport([sse(content("a"), content("b"))])
    gen = QwenClient(transport).create_chat(request())
    assert await gen.__anext__() == ContentEvent("a")
    await gen.aclose()
    assert transport.closed_streams == 1


async def test_dump_sse_writes_a_file(fake_tools, tmp_path):
    transport = SequenceTransport([sse(content("x"))])
    settings = Settings(dump_sse=tmp_path / "dump")
    await collect(QwenClient(transport, settings=settings).create_chat(request()))
    assert len(list((tmp_path / "dump").glob("sse-*.txt"))) == 1


async def test_large_tool_result_is_uploaded_as_file(fake_tools):
    sts = {"file_url": "https://oss.example/b/tool.txt?sig=1", "file_id": "f-1", "bucketname": "b",
           "file_path": "tool.txt", "access_key_id": "id", "access_key_secret": "s", "security_token": "st"}
    transport = SequenceTransport(
        [sse(content("done"))],
        json_routes={("POST", "/api/v2/files/getstsToken"): {"success": True, "data": sts}},
    )
    big = "x" * 30_001
    messages = [{"role": "user", "content": "go"}, {"role": "tool", "tool_call_id": "c1", "content": big}]
    await collect(QwenClient(transport).create_chat(request(messages=messages)))
    [put] = transport.called("send_raw")
    assert put["method"] == "PUT" and put["body"] == big.encode()
    payload = transport.called("stream")[0]["payload"]["messages"][0]
    assert payload["files"][0]["id"] == "f-1" and payload["files"][0]["file_type"] == "text/plain"
    assert len(payload["content"]) < 3000 and "tool-result-c1.txt" in payload["content"]


async def test_small_tool_result_is_not_uploaded(fake_tools):
    transport = SequenceTransport([sse(content("done"))])
    messages = [{"role": "tool", "tool_call_id": "c1", "content": "x" * 30_000}]
    await collect(QwenClient(transport).create_chat(request(messages=messages)))
    assert transport.called("send_raw") == []


# -- other endpoints -------------------------------------------------------


@pytest.mark.parametrize("answer", [
    {"success": True, "data": {"data": [{"id": "a"}, {"id": "b"}]}},
    {"success": True, "data": [{"id": "a"}, {"id": "b"}]},
])
async def test_fetch_models_shapes(answer):
    transport = FakeTransport(json_routes={("GET", "/api/v2/models/"): answer})
    assert await QwenClient(transport).fetch_models("tok") == ["a", "b"]
    assert transport.called("fetch_json")[0]["token"] == "tok"


async def test_fetch_models_failure_raises():
    transport = FakeTransport(json_routes={("GET", "/api/v2/models/"): {"success": False, "status": 401, "raw": ""}})
    with pytest.raises(AuthError):
        await QwenClient(transport).fetch_models()


async def test_logged_in_with_token_checks_auths():
    ok = FakeTransport()                                      # answers as Qwen's addresses do: fakes.auths
    assert await QwenClient(ok).logged_in("tok") is True
    assert ok.called("fetch_json") == [{"path": "https://auth.qwen.ai/api/v2/auths/", "payload": None, "method": "GET", "token": "tok"}]


@pytest.mark.parametrize(("answer", "known"), [
    ({"id": "u1", "email": "a@b"}, True),
    ({"success": True, "data": {"id": "u1"}}, True),
    (REFUSED, False),
    ({"success": False, "status": 401, "raw": '{"detail":"401 Unauthorized"}'}, False),
    ({"success": False, "status": 502, "raw": "bad gateway"}, "HTTP 502"),
    ({"success": False, "status": 200, "raw": "no JSON"}, "HTTP 200"),
    ({"success": True, "data": {}}, "HTTP 200"),
])
async def test_an_api_key_is_called_logged_out_only_when_qwen_says_so(answer, known):
    client = QwenClient(FakeTransport(json_routes={("GET", AUTHS_URL): answer}))
    if isinstance(known, bool):
        assert await client.logged_in("tok") is known
        return
    with pytest.raises(QwenError, match=known) as caught:
        await client.logged_in("tok")
    assert not isinstance(caught.value, AuthError)


async def test_logged_in_without_token_asks_transport():
    assert await QwenClient(FakeTransport(logged_in=False)).logged_in() is False
    assert await QwenClient(FakeTransport(logged_in=True)).logged_in() is True


async def test_close_closes_transport():
    transport = FakeTransport()
    await QwenClient(transport).close()
    assert transport.closed


# -- process-wide backend ---------------------------------------------------


def test_make_transport_http_when_browser_off():
    assert isinstance(make_transport(Settings(browser=False)), HttpTransport)


def test_make_transport_browser_by_default(monkeypatch):
    class FakeBrowser:
        def __init__(self, settings):
            self.settings = settings

    monkeypatch.setattr(browser_mod, "BrowserTransport", FakeBrowser, raising=False)
    settings = Settings()
    transport = make_transport(settings)
    assert isinstance(transport, FakeBrowser) and transport.settings is settings


async def test_get_backend_is_shared_and_close_resets():
    set_settings(Settings(browser=False))
    first = await get_backend()
    assert first is await get_backend() and isinstance(first.transport, HttpTransport)
    await close_backend()
    assert client_mod._backend is None
    await close_backend()
    assert await get_backend() is not first
    await close_backend()
