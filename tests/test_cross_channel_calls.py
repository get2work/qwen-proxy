"""Qwen can send the same call both in the answer text and as a function_call delta."""

from __future__ import annotations

import json

import pytest

from fakes import collect
from qwen_proxy import timing, tools
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import DoneEvent, ToolCall, ToolCallsEvent
from test_c_client import SequenceTransport, content, request, sse
from test_integration_chat import LOOKUP

SPAWN = {"type": "function", "function": {
    "name": "spawn_agent", "description": "Ask an agent to review a poem.",
    "parameters": {"type": "object", "required": ["agent", "task"], "properties": {
        "agent": {"type": "string"}, "task": {"type": "string"},
        "owns_files": {"type": "array", "items": {"type": "string"}},
        "detach": {"type": "boolean"}, "budget": {"type": "number"},
    }},
}}
PREVIEW = {"type": "function", "function": {**SPAWN["function"], "name": "preview_agent"}}
REVIEW = {"agent": "editor", "task": "Review the poem's rhythm.", "owns_files": ["poem.txt", "notes.txt"],
          "detach": False, "budget": 5}


def envelope(*args):
    calls = [{"name": "spawn_agent", "arguments": a} for a in args]
    calls.append({"name": "lookup", "arguments": {"q": "meter"}})
    return content(json.dumps({"tool_calls": calls}))


def native(args, name="spawn_agent"):
    call = {"name": name, "arguments": json.dumps(dict(reversed(args.items())))}
    return {"response_id": "resp-1", "choices": [{"delta": {"function_call": call}}]}


async def turn(client):
    measured = timing.Timing()
    token = timing.CURRENT.set(measured)
    try:
        req = request(model="qwen3.8-max", conversation_id="chat-0001", tools=[SPAWN, PREVIEW, LOOKUP])
        events = await collect(client.create_chat(req))
    finally:
        timing.CURRENT.reset(token)
    calls, done = events
    assert isinstance(calls, ToolCallsEvent) and isinstance(done, DoneEvent)
    return calls.calls, measured.tool_calls, done.reusable


async def test_native_call_keeps_its_id_and_text_only_lookup_follows(monkeypatch):
    parsed = []

    def record(name, arguments):
        call = ToolCall(name, arguments)
        parsed.append(call)
        return call

    monkeypatch.setattr(tools, "ToolCall", record)
    transport = SequenceTransport([sse(envelope(REVIEW), native(REVIEW))])
    calls, count, reusable = await turn(QwenClient(transport))
    assert (len(calls), count, reusable) == (2, 2, False)
    assert [(c.name, c.arguments) for c in calls] == [("spawn_agent", REVIEW), ("lookup", {"q": "meter"})]
    [original] = [c for c in parsed if list(c.arguments) == list(reversed(REVIEW))]
    [lookup] = [c for c in parsed if c.name == "lookup"]
    assert calls == (original, lookup)


@pytest.mark.parametrize("change", [
    {"task": "Review the poem's imagery."}, {"agent": "poet"}, {"owns_files": ["notes.txt", "poem.txt"]},
    {"detach": True}, {"budget": 6}, {"budget": 5.0},  # equal in Python, distinct JSON
])
async def test_distinct_arguments_survive_alongside_an_exact_repeat(change):
    other = {**REVIEW, **change}
    transport = SequenceTransport([sse(native(REVIEW), envelope(other, REVIEW))])
    calls, count, reusable = await turn(QwenClient(transport))
    assert (count, reusable) == (3, False)
    assert [(c.name, c.arguments) for c in calls] == [
        ("spawn_agent", REVIEW), ("spawn_agent", other), ("lookup", {"q": "meter"}),
    ]


async def test_same_arguments_under_another_name_are_not_a_repeat():
    other = {**REVIEW, "agent": "poet"}
    transport = SequenceTransport([sse(envelope(REVIEW, other), native(REVIEW, "preview_agent"), native(other))])
    calls, count, reusable = await turn(QwenClient(transport))
    assert (count, reusable) == (4, False)
    assert [(c.name, c.arguments) for c in calls] == [
        ("preview_agent", REVIEW), ("spawn_agent", other), ("spawn_agent", REVIEW), ("lookup", {"q": "meter"}),
    ]


async def test_a_native_call_does_not_suppress_the_next_turn():
    client = QwenClient(SequenceTransport([sse(native(REVIEW))], [sse(envelope(REVIEW))]))
    first, count, reusable = await turn(client)
    assert (len(first), count, reusable) == (1, 1, False)
    second, count, reusable = await turn(client)
    assert (len(second), count, reusable) == (2, 2, True)
    assert first[0].arguments == second[0].arguments == REVIEW
    assert first[0].id != second[0].id
