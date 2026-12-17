import json
from pathlib import Path

import pytest

from fakes import FakeBackend, FakeTransport, collect
from qwen_proxy import contracts as c
from qwen_proxy.errors import InvalidRequest, KeyExpired, RateLimited


def test_fakes_satisfy_protocols(fake_transport, fake_backend):
    assert isinstance(fake_transport, c.Transport)
    assert isinstance(fake_backend, c.ChatBackend)
    assert isinstance(fake_backend.transport, c.Transport)


def test_protocol_members_match_fakes():
    # runtime_checkable only checks names; also check the fakes have no stray signature drift.
    import inspect

    for proto, impl in ((c.Transport, FakeTransport), (c.ChatBackend, FakeBackend)):
        for name, member in vars(proto).items():
            if name.startswith("_") or not callable(member):
                continue
            want = list(inspect.signature(member).parameters)
            got = list(inspect.signature(getattr(impl, name)).parameters)
            assert got == want, f"{impl.__name__}.{name}: {got} != {want}"


def test_object_missing_a_method_is_not_a_transport():
    class Half:
        kind = "http"

        async def fetch_json(self, path, payload=None, *, method="POST", token=None):
            return {}

    assert not isinstance(Half(), c.Transport)


async def test_fake_transport_round_trip():
    t = FakeTransport(
        json_routes={("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}]}}},
        streams={"/api/v2/chat/completions": ['data: {"a":1}\n\n', "data: [DONE]\n\n"]},
        refresh={"r1": c.TokenPair("a2", "r1")},
    )
    assert (await t.fetch_json("/api/v2/models/", method="GET"))["success"] is True
    assert (await t.fetch_json("/nope"))["status"] == 404
    chat = await t.create_chat(model="qwen4-max", chat_type="t2t", chat_mode="normal", token="tok", project_id=None)
    chunks = [x async for x in t.stream(c.completion_path(chat), {"x": 1}, token="tok")]
    assert chunks[-1] == "data: [DONE]\n\n"
    assert await t.refresh_tokens("r1") == c.TokenPair("a2", "r1")
    with pytest.raises(KeyExpired):
        await t.refresh_tokens("bad")
    assert t.called("stream")[0]["path"] == "/api/v2/chat/completions?chat_id=chat-0001"


async def test_fake_transport_stream_error_before_first_chunk():
    t = FakeTransport(streams={"/api/v2/chat/completions": RateLimited("429", status=429)})
    with pytest.raises(RateLimited):
        await collect(t.stream(c.completion_path("chat-0001"), {}))


async def test_fake_backend_default_and_scripted(fake_backend):
    fake_backend.replies = [[c.ReasoningEvent("hmm"), c.ContentEvent("hi"), c.DoneEvent("chat-0009", "r9", reusable=False)]]
    events = await collect(fake_backend.create_chat(c.ChatRequest(model="qwen4-max", messages=[])))
    assert c.collect_text(events) == ("hi", "hmm")
    assert c.is_terminal(events[-1]) and events[-1].reusable is False
    events = await collect(fake_backend.create_chat(c.ChatRequest(model="qwen4-max", messages=[])))
    assert isinstance(events[-1], c.DoneEvent)


def test_event_type_tags_are_unique():
    tags = [cls.type for cls in c.EVENT_TYPES]
    assert len(tags) == len(set(tags))
    assert c.ContentEvent("x").type == "content"


def test_tool_call_openai_shape():
    call = c.ToolCall("read", {"path": "a.txt"})
    assert call.id.startswith("call_") and len(call.id) == 5 + 24
    item = call.to_openai(index=0)
    assert item["index"] == 0 and item["type"] == "function"
    assert json.loads(item["function"]["arguments"]) == {"path": "a.txt"}
    assert "index" not in call.to_openai()
    assert c.ToolCall("a", {}).id != c.ToolCall("a", {}).id


def test_chat_request_defaults_and_normalisation():
    req = c.ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "hi"}], reasoning_effort="HIGH")
    assert req.reasoning_effort == "high" and req.chat_type == "t2t" and req.emit_tool_calls
    assert req.files == [] and c.ChatRequest(model="m", messages=[]).files is not req.files


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": ""},
        {"chat_type": "chat"},
        {"reasoning_effort": "max"},
        {"thinking_mode": "auto"},
        {"aspect_ratio": "2:1"},
        {"followup": True},
    ],
)
def test_chat_request_rejects(kwargs):
    base = {"model": "qwen4-max", "messages": []}
    with pytest.raises(InvalidRequest):
        c.ChatRequest(**{**base, **kwargs})


def test_upload_source_needs_exactly_one_input():
    c.UploadSource(path=Path("a.png"))
    c.UploadSource(data=b"x", filename="a.txt")
    with pytest.raises(InvalidRequest):
        c.UploadSource()
    with pytest.raises(InvalidRequest):
        c.UploadSource(path=Path("a"), url="https://x")
    with pytest.raises(InvalidRequest):
        c.UploadSource(data=b"x")


def test_speech_request_needs_text():
    with pytest.raises(InvalidRequest):
        c.SpeechRequest(text="  ")
    assert c.SpeechRequest(text="hi").model == c.DEFAULT_MODEL


def test_paths():
    assert c.completion_path("abc-1234") == "/api/v2/chat/completions?chat_id=abc-1234"
    assert c.tts_path("abc-1234") == "/api/v2/tts/completions?chat_id=abc-1234"
