"""Only the Code route's visible assistant text loses Qwen's <keep> wrappers."""

from __future__ import annotations

import asyncio
import json

import pytest

from code_fakes import answer, answer_events, json_of, sse_bytes, stream_of
from test_code_empty import (HEAD, KEEPALIVE, ROLE, Paused, body, body_of, chunk, drive, events_of, fast_beat,  # noqa: F401
                             one_stream, text_of, usage, wait_for)
from test_code_wiring import code, fake, last_row, post, web_backend  # noqa: F401
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import get_settings

DONE = b"data: [DONE]\n\n"
THOUGHT = "<keep>thinking</keep>"
ARGUMENTS = '{"text":"<keep>literal</keep>"}'
CALL = {"index": 0, "id": "call_a", "type": "function", "function": {"name": "write", "arguments": ARGUMENTS}}


@pytest.mark.parametrize("stream", [True, False])
async def test_split_wrappers_are_per_choice_and_only_on_output(fake, code, stream):
    get_settings().code_mode = "prefer"
    first = chunk({"content": "<ke", "reasoning_content": THOUGHT})
    first["choices"].append({"index": 1, "delta": {"content": "<keep>Two</k"}})
    second = chunk({"content": "ep>One</kee", "tool_calls": [CALL]})
    second["choices"].insert(0, {"index": 1, "delta": {"content": "eep>"}, "finish_reason": "stop"})
    raw = sse_bytes([ROLE, first, second, chunk({"content": "p>"}, "tool_calls"), usage(8)])
    fake.chat = [stream_of(raw, pieces=47)]
    request = body(stream=stream)
    request["messages"] = [{"role": "user", "content": "<keep>prompt</keep>"}]
    reply = await post(web_backend(), request)
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    assert reply.headers["X-Qwen-Model"] == HEAD["model"]
    assert "<keep>prompt</keep>" in str(fake.chat_bodies[0]["messages"])
    if stream:
        chunks = one_stream(reply.content, HEAD)
        assert chunks[0] == ROLE and chunks[-1] == usage(8)
        assert chunks[1]["choices"][0]["delta"]["reasoning_content"] == THOUGHT
        assert chunks[2]["choices"][1]["delta"]["tool_calls"] == [CALL]
        for index, text in enumerate(("One", "Two")):
            choices = [c for event in chunks for c in event["choices"] if c["index"] == index]
            assert "".join(c["delta"].get("content") or "" for c in choices) == text
            assert choices[-1]["finish_reason"] == ("stop" if index else "tool_calls")
    else:
        result = reply.json()
        assert result["usage"] == usage(8)["usage"]
        one, two = result["choices"]
        assert one["message"]["content"] == "One" and two["message"]["content"] == "Two"
        assert one["message"]["reasoning_content"] == THOUGHT
        assert one["message"]["tool_calls"][0]["function"] == CALL["function"]
        assert (one["finish_reason"], two["finish_reason"]) == ("tool_calls", "stop")
    assert last_row()["timing"]["answer_chars"] == 6


async def test_unaffected_sse_is_byte_exact_even_with_tags_elsewhere(fake, code):
    get_settings().code_mode = "prefer"
    raw = b": comment\r\n\r\n" + sse_bytes([
        ROLE, chunk({"content": "literal <keeper> ☃", "reasoning_content": THOUGHT}, extra="<keep>extra</keep>"),
        chunk({"tool_calls": [CALL]}, "tool_calls"), usage(9)]).replace(b"\n", b"\r\n")
    fake.chat = [stream_of(raw)]
    reply = await post(web_backend(), body(stream=True))
    assert reply.content == raw


@pytest.mark.parametrize("parts", [["<", "div>hello</div>"], ["Here:\n<", "k", "ee", "per>"], ["<kee"]])
async def test_false_prefix_preserves_original_frames(fake, code, parts):
    get_settings().code_mode = "prefer"
    raw = sse_bytes([ROLE, *(chunk({"content": part}) for part in parts), chunk(finish="stop"), usage(7)])
    raw = raw.replace(b"\n", b"\r\n")
    fake.chat = [stream_of(raw, pieces=47)]
    reply = await post(web_backend(), body(stream=True))
    assert reply.content == raw
    assert last_row()["timing"]["answer_chars"] == len("".join(parts))


@pytest.mark.parametrize("broken", [True, False])
@pytest.mark.parametrize("text, expected", [("Here is an example:\n<", "Here is an example:\n<"),
                                            ("<keep>Partial</kee", "Partial</kee")])
async def test_pending_literal_precedes_transport_error_or_early_eof(fake, code, broken, text, expected):
    get_settings().code_mode = "prefer"
    raw = sse_bytes([ROLE, chunk({"content": text})]).removesuffix(DONE)
    fake.chat = [stream_of(raw, cut=len(raw) if broken else None)]
    reply = await post(web_backend(), body(stream=True))
    events = events_of(reply.content)
    assert events[-1] == "[DONE]" and "error" in events[-2]
    assert text_of(events[:-2]) == expected
    assert last_row()["timing"]["answer_chars"] == len(expected)


async def test_literal_prefix_and_gateway_error_in_one_read(fake, code):
    get_settings().code_mode = "prefer"
    error = {"error": {"code": "server_error", "message": "broken"}}
    raw = sse_bytes([chunk({"content": "<"}), error])
    fake.chat = [stream_of(raw, pieces=1)]
    reply = await post(web_backend(), body(stream=True))
    assert reply.content == raw


@pytest.mark.parametrize("stream", [True, False])
async def test_multiline_data_is_one_event_and_preserves_sse_fields(fake, code, stream):
    get_settings().code_mode = "prefer"
    delta = {"content": "<keep>OK</keep>", "reasoning_content": THOUGHT, "tool_calls": [CALL]}
    fields = b"id: part\r\nevent: message\r\n"
    middle = sse_bytes([chunk(delta)]).removesuffix(DONE).replace(b',"choices":', b',\n: note\ndata: "choices":')
    first = sse_bytes([ROLE]).removesuffix(DONE)
    last = sse_bytes([chunk(finish="tool_calls"), usage(9)])
    fake.chat = [stream_of(first + fields + middle.replace(b"\n", b"\r\n") + last, pieces=47)]
    reply = await post(web_backend(), body(stream=stream))
    if stream:
        assert reply.content.startswith(first + fields) and reply.content.endswith(last)
        event = reply.content[len(first + fields):-len(last)]
        assert b": note\r\n" in event and event.endswith(b"\r\n\r\n")
        data = b"\n".join(line[5:] for line in event.splitlines() if line.startswith(b"data:"))
        assert json.loads(data) == chunk({**delta, "content": "OK"})
    else:
        message = reply.json()["choices"][0]["message"]
        assert message["content"] == "OK" and message["reasoning_content"] == THOUGHT
        assert message["tool_calls"][0]["function"] == CALL["function"]
    assert last_row()["timing"]["answer_chars"] == 2


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("finish", [True, False])
async def test_partial_prefix_is_not_lost_at_finish_or_done(fake, code, stream, finish):
    get_settings().code_mode = "prefer"
    events = [ROLE, chunk({"content": "<keep>Answer</keep>\n<kee"})]
    if finish:
        events.extend([chunk({"content": None}, "length"), usage(7)])
    raw = sse_bytes(events).replace(b"\n", b"\r\n")
    fake.chat = [stream_of(raw)]
    reply = await post(web_backend(), body(stream=stream))
    if stream:
        assert reply.content.endswith(b"data: [DONE]\r\n\r\n") and b"\n" not in reply.content.replace(b"\r\n", b"")
        chunks = one_stream(reply.content, HEAD)
        assert text_of(chunks) == "Answer\n<kee"
        if finish:
            assert chunks[-2]["choices"][0]["finish_reason"] == "length" and chunks[-1] == usage(7)
    else:
        assert reply.json()["choices"][0]["message"]["content"] == "Answer\n<kee"
    assert len(fake.chat_bodies) == 1


@pytest.mark.parametrize("stream", [True, False])
async def test_wrapper_only_attempt_is_empty_and_retry_is_filtered(fake, code, stream):
    get_settings().code_mode = "prefer"
    first = [ROLE, chunk({"content": "<ke"}), chunk({"content": "ep></keep>"}), chunk(finish="stop"), usage(1)]
    retry = b"id: retry\r\n" + sse_bytes(answer_events("<keep>Retry</keep>")).replace(b"\n", b"\r\n")
    fake.chat = [stream_of(sse_bytes(first)), stream_of(retry)]
    reply = await post(web_backend(), body(stream=stream))
    assert len(fake.chat_bodies) == 2 and code.state.empty_replies == 1
    if stream:
        chunks = one_stream(reply.content, HEAD)
        assert text_of(chunks) == "Retry" and sum(bool(c.get("usage")) for c in chunks) == 1
        assert b"id: retry\r\n" in reply.content
        assert reply.content.count(b"\r\n\r\n") == retry.count(b"\r\n\r\n")
        assert sum(bool(c.get("finish_reason")) for e in chunks for c in e["choices"]) == 1
    else:
        assert reply.json()["choices"][0]["message"]["content"] == "Retry"
    assert last_row()["timing"]["answer_chars"] == 5


async def test_first_ambiguous_event_does_not_block_beats(fake, code, fast_beat):
    get_settings().code_mode = "prefer"
    first = sse_bytes([chunk({"content": "<"})]).removesuffix(DONE)
    last = sse_bytes([chunk({"content": "div>hi</div>"}, "stop")])
    gateway = Paused(first, last)
    fake.chat = [gateway]
    sent = []
    task = asyncio.create_task(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    try:
        await wait_for(lambda: KEEPALIVE in body_of(sent), seconds=2)
    finally:
        gateway.go.set()
        await asyncio.wait_for(task, 5)
    assert body_of(sent).replace(KEEPALIVE, b"") == first + last


async def test_visible_text_and_beats_are_live_during_a_split_tag(fake, code, fast_beat):
    get_settings().code_mode = "prefer"
    gateway = Paused(sse_bytes([ROLE, chunk({"content": "<keep>Live</ke"})]).removesuffix(DONE),
                     sse_bytes([chunk({"content": "ep>"}), chunk(finish="stop")]))
    fake.chat = [gateway]
    sent = []
    task = asyncio.create_task(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    try:
        await wait_for(lambda: KEEPALIVE in body_of(sent))
        assert text_of(events_of(body_of(sent))) == "Live"
    finally:
        gateway.go.set()
        await asyncio.wait_for(task, 5)
    assert text_of(one_stream(body_of(sent), HEAD)) == "Live"


@pytest.mark.parametrize("end", [usage(5), {"error": {"code": "server_error", "message": "<keep>error</keep>"}}])
async def test_pending_text_precedes_a_terminal_event_without_finish_reason(fake, code, end):
    get_settings().code_mode = "prefer"
    first = sse_bytes([ROLE, chunk({"content": "<keep>Partial</kee"})]).removesuffix(DONE)
    last = b"id: last\n" + sse_bytes([end])
    gateway = Paused(first, last)
    fake.chat = [gateway]
    sent = []
    task = asyncio.create_task(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    try:
        await wait_for(lambda: b"Partial" in body_of(sent))
    finally:
        gateway.go.set()
        await asyncio.wait_for(task, 5)
    assert body_of(sent).endswith(last)
    assert text_of(events_of(body_of(sent))[:-2]) == "Partial</kee"


async def test_direct_json_completion_keeps_headers_and_non_answer_fields(fake, code):
    value = answer("<keep>OK</keep>")
    message = value["choices"][0]["message"]
    message.update(tool_calls=[CALL], reasoning_content=THOUGHT)
    fake.chat = [json_of(value, headers={"x-request-id": "rq-1"})]
    result, headers = await code.backend.complete(body(stream=False))
    assert headers["x-request-id"] == "rq-1"
    message["content"] = "OK"
    assert result == value
