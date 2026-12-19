"""The extra web reminder describes the offered interface, not a task or a call to make."""

import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from qwen_proxy.client import QwenClient
from qwen_proxy.code.backend import gateway_body
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.payload import build_prompt
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import tool_reminder
from test_integration_chat import FakeQwen, fresh_state, qwen_sse  # noqa: F401 (fresh_state is autouse)

ASK = {"role": "user", "content": "Review the two chapters of the garden guide."}
SPAWN = {"type": "function", "function": {"name": "spawn_agent", "parameters": {
    "type": "object", "required": ["agent", "task"],
    "properties": {"agent": {"type": "string", "enum": ["proofreader"]}, "task": {"type": "string"}},
}}}
LINE = "The JSON starts on a new line and ends the reply."
PARALLEL = ('Parallel calls are separate objects in the same tool_calls array, each with its own "arguments". '
            'The application supplies results later; the reply contains no simulated tool responses.')


@pytest.mark.parametrize("style", ["labeled", "user"])
@pytest.mark.parametrize("followup", [False, True])
def test_spawn_is_a_suffix_on_the_standard_prompt(style, followup):
    messages = ([{"role": "tool", "tool_call_id": "c1", "name": "spawn_agent", "content": "Chapter one is clear."}]
                if followup else [{"role": "system", "content": "Use the glossary."}, ASK])
    request = ChatRequest(model="qwen4-max", messages=deepcopy(messages), tools=[deepcopy(SPAWN)],
                          prompt_style=style, followup=followup, conversation_id="book" if followup else None)
    standard = build_prompt(request)
    assert standard.endswith("\n\n" + tool_reminder([SPAWN]))
    for model in (" QWEN4-MAX ", "qwen4-max-preview", "code/qwen3.8-max", "glm-5", "other-qwen3.7-plus",
                  "qwen30-max", "qwen-unrelated", "qwen5-max"):
        request.model = model
        assert build_prompt(request) == standard

    request.model = "qwen3.7-plus"
    before = deepcopy(request)
    text = build_prompt(request)
    assert text.startswith(standard + " " + LINE) and text.count(LINE) == 1
    assert text.count("[Tool format]") == 1
    assert text.endswith(' For spawn_agent, the "arguments" object uses declared fields (including "agent" and "task") '
                         'and any listed enum values. ' + PARALLEL)
    assert "proofreader" not in text[len(standard):]
    assert build_prompt(request) == text and request == before


@pytest.mark.parametrize("tools, fields", [
    ([{"name": "spawn_agent", "parameters": {"properties": {"task": {}}}}], ' (including "task")'),
    ([{"name": "spawn_agent", "parameters": {"properties": {"agent": {}}}}], ' (including "agent")'),
    ([{"name": "spawn_agent", "parameters": {"properties": {"chapter": {}}}}, SPAWN], ""),
    ([{"name": "spawn_agent"}], ""),
    ([{"name": "spawn_agent", "parameters": {"properties": ["agent", "task"]}}], ""),
    ([SPAWN, SPAWN], ' (including "agent" and "task")'),
])
def test_spawn_fields_match_the_first_offered_schema(tools, fields):
    text = build_prompt(ChatRequest(model="qwen3.8-max-preview", messages=[ASK], tools=tools))
    assert text.count(LINE) == text.count(PARALLEL) == 1
    assert text.partition('inside the "arguments" object.')[2] == (
        f' For spawn_agent, the "arguments" object uses declared fields{fields} and any listed enum values. ' + PARALLEL)


def test_mentions_and_similar_names_do_not_offer_spawn():
    tools = [{"name": "review", "description": "Compare spawn_agent entries."}, {"name": "SPAWN_AGENT"},
             {"name": "other_spawn_agent"}, {"name": "spawn_agent", "function": {"name": "read_chapter"}}]
    text = build_prompt(ChatRequest(model="qwen3.8-max", messages=[ASK], tools=tools))
    assert text.endswith('inside the "arguments" object.') and text.count(LINE) == 1


def test_no_named_tools_add_no_clarification():
    request = ChatRequest(model="qwen3.8-max", messages=[ASK], tools=[{"function": {}}])
    text = build_prompt(request)
    request.model = "qwen4-max"
    assert text == build_prompt(request) and LINE not in text


def test_code_keeps_native_messages_and_tools():
    body = {"messages": [ASK], "tools": [SPAWN]}
    before = deepcopy(body)
    sent, _ = gateway_body(body, model="qwen3.8-max", effort="medium")
    assert {key: sent[key] for key in before} == before == body


def test_parallel_document_reviews_and_cached_followup_through_web():
    set_settings(Settings(chat_title="0"))
    args = [{"agent": "proofreader", "task": f"Review chapter {n}."} for n in (1, 2)]
    reply = json.dumps({"tool_calls": [{"name": "spawn_agent", "arguments": a} for a in args]})
    qwen = FakeQwen(qwen_sse(reply), qwen_sse("Both chapters are clear.", rid="resp-2"),
                    qwen_sse("The guide covers gardens.", rid="resp-3"))
    app = create_app(backend_factory=lambda: QwenClient(qwen))
    body = {"model": "qwen3.7-plus-thinking", "tools": [SPAWN], "messages": [ASK]}
    with TestClient(app, base_url="http://127.0.0.1") as http:
        first = http.post("/v1/chat/completions", json=body).json()["choices"][0]["message"]
        calls = first["tool_calls"]
        assert [json.loads(c["function"]["arguments"]) for c in calls] == args
        results = [{"role": "tool", "tool_call_id": c["id"], "content": "Clear."} for c in calls]
        history = [ASK, {"role": "assistant", "content": None, "tool_calls": calls}, *results]
        second = http.post("/v1/chat/completions", json={**body, "messages": history})
        assert second.json()["choices"][0]["finish_reason"] == "stop"
        disabled = http.post("/v1/chat/completions", json={**body, "tool_choice": "none"})
        assert disabled.status_code == 200

    direct, followup, plain = qwen.prompts()
    for text in (direct, followup):
        assert text.count(LINE) == text.count(PARALLEL) == 1
    assert "Parameter schemas" in direct and "Parameter schemas" not in followup
    assert ASK["content"] not in followup and followup.count("[Tool response: spawn_agent") == 2
    assert plain == "[User]\n" + ASK["content"]
