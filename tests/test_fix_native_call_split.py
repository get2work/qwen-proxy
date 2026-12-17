"""Review fix: back-to-back native calls of one tool stay separate; broken arguments drop the call."""

from __future__ import annotations

import json
import logging

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ToolCallsEvent
from qwen_proxy.sse import ChunkDecoder
from qwen_proxy.tools import native_tool_call

TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {
    "type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}}}]


def chunk(arguments: str, **call) -> dict:
    return {"choices": [{"delta": {"role": "assistant", "content": "", "phase": "answer",
                                   "function_call": {"name": "f", "arguments": arguments, **call}}}], "response_id": "r"}


def feed(*chunks: dict) -> list[list[str]]:
    decoder = ChunkDecoder()
    for c in chunks:
        decoder.feed(c)
    return decoder.function_calls


def test_two_cumulative_calls_of_one_tool_stay_two_calls():
    assert feed(*(chunk(a) for a in ['{"x": 1', '{"x": 1}', '{"x": 2', '{"x": 2}'])) == [["f", '{"x": 1}'], ["f", '{"x": 2}']]


def test_two_whole_calls_back_to_back():
    assert feed(chunk('{"x": 1}'), chunk('{"x": 2}')) == [["f", '{"x": 1}'], ["f", '{"x": 2}']]


def test_a_new_id_or_index_starts_a_new_call():
    assert feed(chunk('{"x"', id="a"), chunk('{"x"', id="b")) == [["f", '{"x"'], ["f", '{"x"']]
    assert feed(chunk('{"x": 1', index=0), chunk('{"x": 1}', index=0), chunk('{"x": 3}', index=1)) == [
        ["f", '{"x": 1}'], ["f", '{"x": 3}']]


def test_incremental_pieces_still_join():
    assert feed(chunk('{"x"'), chunk(": 1}")) == [["f", '{"x": 1}']]


def test_broken_or_cut_arguments_drop_the_call(caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        assert native_tool_call("f", '{"x": 1}{"x": 2{"x": 2}', TOOLS) is None
        assert native_tool_call("f", '{"x": 1', TOOLS) is None
        assert native_tool_call("f", '{"arguments": "{\\"x\\": 1"}', TOOLS) is None
        assert native_tool_call("f", "[1]", TOOLS) is None
    assert sum("dropped Qwen's native call of f" in r.getMessage() for r in caplog.records) == 4


def test_empty_and_whole_arguments_still_make_calls():
    assert native_tool_call("f", "", TOOLS).arguments == {}
    assert native_tool_call("f", '{"x": "3"}', TOOLS).arguments == {"x": 3}
    assert native_tool_call("f", '{"arguments": "{\\"x\\": 4}"}', TOOLS).arguments == {"x": 4}


async def test_two_native_calls_reach_the_client_as_two_tool_calls():
    sse = "".join(f"data: {json.dumps(c)}\n\n" for c in (chunk('{"x": 1}'), chunk('{"x": 2}')))
    t = FakeTransport(streams={"/api/v2/chat/completions": [sse]})
    request = ChatRequest(model="m", messages=[{"role": "user", "content": "go"}], tools=TOOLS)
    events = await collect(QwenClient(t).create_chat(request))
    [calls] = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [c.arguments for c in calls.calls] == [{"x": 1}, {"x": 2}]
