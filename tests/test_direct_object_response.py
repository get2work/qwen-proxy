"""Direct argument objects in qwen3.8-max replies, through /v1/chat/completions."""

import json

import pytest
from fastapi.testclient import TestClient

from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen, frames, fresh_state, qwen_sse  # noqa: F401 (fresh_state is autouse)
from test_model_limit import member, soon_ms

LOOKUP = {"type": "function", "function": {
    "name": "lookup", "parameters": {
        "type": "object", "required": ["query"],
        "properties": {"query": {"type": "string"}, "locale": {"type": "string"}},
    },
}}
PAGE = {"type": "function", "function": {
    "name": "page", "parameters": {
        "type": "object", "required": ["path"],
        "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
    },
}}
DIRECT_OBJECTS = ('{"tool_calls":[{"name":"lookup":{"query":"one"}},{"name":"lookup":{"query":"two"}},'
                  '{"name":"page":{"path":"a","offset":0,"limit":5}}]}')


def completion(reply, stream):
    qwen = FakeQwen(qwen_sse("Checking.\n\n", reply))
    app = create_app(backend_factory=lambda: QwenClient(qwen))
    with TestClient(app, base_url="http://127.0.0.1") as http:
        response = http.post("/v1/chat/completions", json={
            "model": "qwen3.8-max", "stream": stream, "tools": [LOOKUP, PAGE],
            "messages": [{"role": "user", "content": "Check both entries."}],
        })
    [sent] = qwen.called("stream")
    assert sent["payload"]["model"] == "qwen3.8-max"
    return unpack(response, stream)


def unpack(response, stream):
    assert response.status_code == 200, response.text
    if not stream:
        [choice] = response.json()["choices"]
        message = choice["message"]
        return message["content"], message.get("tool_calls", []), choice["finish_reason"]

    out = frames(response.text)
    assert out[-1] == "[DONE]"
    deltas = [c["choices"][0]["delta"] for c in out[:-1] if c.get("choices")]
    content = "".join(d.get("content", "") for d in deltas)
    calls = [call for d in deltas for call in d.get("tool_calls", [])]
    assert [call["index"] for call in calls] == list(range(len(calls)))
    return content, calls, out[-2]["choices"][0]["finish_reason"]


def assert_ordered_calls(content, calls, finish):
    assert content.strip() == "Checking."
    assert finish == "tool_calls"
    assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == [
        ("lookup", {"query": "one"}),
        ("lookup", {"query": "two"}),
        ("page", {"path": "a", "offset": 0, "limit": 5}),
    ]


@pytest.mark.parametrize("stream", [False, True])
def test_direct_objects_become_ordered_calls(stream):
    assert_ordered_calls(*completion(DIRECT_OBJECTS, stream))


@pytest.mark.parametrize("stream", [False, True])
def test_fallback_gets_its_reminder_and_parses_direct_objects_even_on_a_remembered_limit(stream):
    set_settings(Settings(fallback_models="qwen3.8-max"))
    qwen = FakeQwen(member(soon_ms()), qwen_sse("Checking.\n\n", DIRECT_OBJECTS),
                    qwen_sse("Checking.\n\n", DIRECT_OBJECTS, rid="resp-2"))
    app = create_app(backend_factory=lambda: QwenClient(qwen))
    with TestClient(app, base_url="http://127.0.0.1") as http:
        answers = [http.post("/v1/chat/completions", json={
            "model": "qwen4-max", "stream": stream, "tools": [LOOKUP, PAGE],
            "messages": [{"role": "user", "content": text}],
        }) for text in ("Check both entries.", "Check both entries again.")]

    assert [s["payload"]["model"] for s in qwen.called("stream")] == ["qwen4-max", "qwen3.8-max", "qwen3.8-max"]
    reminder = "The JSON starts on a new line and ends the reply."
    assert [prompt.count(reminder) for prompt in qwen.prompts()] == [0, 1, 1]
    results = [unpack(answer, stream) for answer in answers]
    for result in results:
        assert_ordered_calls(*result)


@pytest.mark.parametrize("stream", [False, True])
def test_ambiguous_scalar_keeps_even_the_direct_object_as_text(stream):
    reply = '{"tool_calls":[{"name":"lookup":"one"},{"name":"page":{"path":"a","offset":0,"limit":5}}]}'
    content, calls, finish = completion(reply, stream)
    assert not calls
    assert finish == "stop"
    assert content == "Checking.\n\n" + reply
