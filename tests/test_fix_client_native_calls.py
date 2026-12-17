"""Live-test fix A2: Qwen's own structured ``function_call`` for a client tool.

The fixture is a real capture: for a zero-parameter tool Qwen streamed ``function_call``
deltas, tried to run the tool itself (``role: function`` "Tool read_log does not exists."),
retried, then apologised in prose.
"""

from __future__ import annotations

from pathlib import Path

from fakes import Call, FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent, ToolCallsEvent
from qwen_proxy.sse import ChunkDecoder, iter_sse_json
from qwen_proxy.tools import native_tool_call

LIVE = Path(__file__).parent / "fixtures" / "live"
COMPLETIONS = "/api/v2/chat/completions"
READ_LOG = [{"type": "function", "function": {"name": "read_log", "description": "Read the server log.",
                                              "parameters": {"type": "object", "properties": {}}}}]


def events_of(name: str) -> list[str]:
    text = (LIVE / name).read_text(encoding="utf-8")
    return [block + "\n\n" for block in text.split("\n\n") if block.strip()]


class CountingTransport(FakeTransport):
    def __init__(self, pieces: list[str]):
        super().__init__()
        self.pieces = pieces
        self.sent = 0

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        for piece in self.pieces:
            self.sent += 1
            yield piece


def request(**kw) -> ChatRequest:
    messages = [{"role": "user", "content": "Call read_log, then tell me the secret word at the end of the log."}]
    return ChatRequest(model="qwen3.7-max", messages=messages, tools=READ_LOG, **kw)


async def test_native_function_call_becomes_a_tool_call_and_stops_the_stream():
    pieces = events_of("native_function_call_zero_params.sse")
    transport = CountingTransport(pieces)
    events = await collect(QwenClient(transport).create_chat(request()))
    [calls] = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [(c.name, c.arguments) for c in calls.calls] == [("read_log", {})]
    text = "".join(e.text for e in events if isinstance(e, ContentEvent))
    assert "does not exist" not in text and "It appears" not in text
    # The chat now holds Qwen's failed run of the tool: the next turn must not continue it.
    assert events[-1] == DoneEvent("chat-0001", "ff6737be-bba7-490c-8137-0aaba0e10b00", False)
    assert transport.sent < len(pieces)  # stopped at Qwen's first own attempt, not after its apology


async def _decode(name: str) -> ChunkDecoder:
    decoder = ChunkDecoder()

    async def chunks():
        for piece in events_of(name):
            yield piece

    async for chunk in iter_sse_json(chunks()):
        decoder.feed(chunk)
    return decoder


async def test_decoder_drops_function_role_text_and_records_the_calls():
    decoder = await _decode("native_function_call_zero_params.sse")
    assert decoder.function_results == ["read_log", "read_log"]
    assert decoder.function_calls == [["read_log", '{"arguments": "{}"}'], ["read_log", '{"arguments": "{}"}']]


async def test_function_role_text_never_reaches_content_without_tools():
    transport = FakeTransport(streams={COMPLETIONS: events_of("native_function_call_zero_params.sse")})
    req = ChatRequest(model="qwen3.7-max", messages=[{"role": "user", "content": "hi"}])
    events = await collect(QwenClient(transport).create_chat(req))
    text = "".join(e.text for e in events if isinstance(e, ContentEvent))
    assert "does not exists" not in text and text.startswith("It appears that")


def test_native_call_unwraps_qwens_extra_arguments_layer_and_types_values():
    assert native_tool_call("read_log", '{"arguments": "{}"}', READ_LOG).arguments == {}
    tools = [{"type": "function", "function": {"name": "tail", "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "lines": {"type": "integer"}}}}}]
    call = native_tool_call("tail", '{"arguments": {"path": "a.log", "lines": "20"}}', tools)
    assert call.arguments == {"path": "a.log", "lines": 20}
    keep = [{"type": "function", "function": {"name": "run", "parameters": {"type": "object", "properties": {
        "arguments": {"type": "string"}}}}}]
    assert native_tool_call("run", '{"arguments": "-v"}', keep).arguments == {"arguments": "-v"}
    assert native_tool_call("web_search", '{"query": "x"}', READ_LOG) is None
