"""Prompt-cache markers on the Qwen Code route (code/backend.py cache_markers, CodeBackend._send, QWEN_CODE_CACHE) and
the running token totals in code.snapshot() (prompt_tokens, cached_tokens).

The markers are put where Qwen Code puts them (provider/dashscope.ts addDashScopeCacheControl of 2026-12-17): the
last block of the system message, plus, for a streamed turn, the last block of the last message with content. The
outgoing JSON is read from tests/code_fakes.py's FakeQwenCode, through the real create_app (test_code_wiring)."""

from __future__ import annotations

import copy
import json
import logging

import pytest

from code_fakes import answer_events, json_of, sse_bytes, stream_of
from test_code_wiring import USER, code, fake, last_row, post, web_backend  # noqa: F401
from qwen_proxy.code import backend
from qwen_proxy.code.backend import CodeBadRequest, gateway_body
from qwen_proxy.settings import get_settings

MARK = {"type": "ephemeral"}
SYSTEM = {"role": "system", "content": "You are an agent."}
TOOLS = [{"type": "function", "function": {"name": "read", "description": "read a file",
                                           "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]
CALL = {"role": "assistant", "content": None,
        "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{\"path\": \"a\"}"}}]}
REFUSED = {"error": {"code": "invalid_parameter",
                     "message": "<400> InternalError.Algo.InvalidParameter: messages[0].content[0].cache_control is "
                                "not supported"}}


def marked(text: str, **part) -> list[dict]:
    return [{"type": "text", "text": text, **part, "cache_control": MARK}]


@pytest.fixture(autouse=True)
def caching(monkeypatch):
    monkeypatch.setattr(backend, "CACHE", True, raising=False)
    get_settings().code_mode = "prefer"


async def sent_messages(fake, messages: list[dict], *, stream: bool = True, **extra) -> dict:
    fake.chat = [stream_of(sse_bytes(answer_events()))]
    reply = await post(web_backend(), {"model": "qwen4-max", "messages": messages, "stream": stream, **extra})
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code", reply.text
    return fake.chat_bodies[-1]


# -- where the markers go ---------------------------------------------------------------


CASES = {
    "system string": (
        [SYSTEM, *USER],
        [{"role": "system", "content": marked("You are an agent.")}, {"role": "user", "content": marked("hi")}]),
    "system array: its last block": (
        [{"role": "system", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}, *USER],
        [{"role": "system", "content": [{"type": "text", "text": "a"}, *marked("b")]},
         {"role": "user", "content": marked("hi")}]),
    "last tool message": (
        [SYSTEM, *USER, CALL, {"role": "tool", "tool_call_id": "call_1", "content": "42 lines"}],
        [{"role": "system", "content": marked("You are an agent.")}, *USER, CALL,
         {"role": "tool", "tool_call_id": "call_1", "content": marked("42 lines")}]),
    "empty tool result: back to the last message with content": (
        [SYSTEM, *USER, CALL, {"role": "tool", "tool_call_id": "call_1", "content": ""}],
        [{"role": "system", "content": marked("You are an agent.")}, {"role": "user", "content": marked("hi")}, CALL,
         {"role": "tool", "tool_call_id": "call_1", "content": ""}]),
    "reasoning-only assistant last": (
        [SYSTEM, *USER, {"role": "assistant", "content": "", "reasoning_content": "hm"}],
        [{"role": "system", "content": marked("You are an agent.")}, {"role": "user", "content": marked("hi")},
         {"role": "assistant", "content": "", "reasoning_content": "hm"}]),
    "an empty array is no content either": (
        [SYSTEM, {"role": "user", "content": "first"}, {"role": "user", "content": []}],
        [{"role": "system", "content": marked("You are an agent.")}, {"role": "user", "content": marked("first")},
         {"role": "user", "content": []}]),
    "no system message": (
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}],
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": marked("c")}]),
    "a client's marker on the system message is left as it is": (
        [{"role": "system", "content": [{"type": "text", "text": "S", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]},
         *USER],
        [{"role": "system", "content": [{"type": "text", "text": "S", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]},
         {"role": "user", "content": marked("hi")}]),
    "a client's marker on the last message is left as it is": (
        [SYSTEM, {"role": "user", "content": [{"type": "text", "text": "q", "cache_control": {"type": "ephemeral"}},
                                              {"type": "text", "text": "tail"}]}],
        [{"role": "system", "content": marked("You are an agent.")},
         {"role": "user", "content": [{"type": "text", "text": "q", "cache_control": {"type": "ephemeral"}},
                                      {"type": "text", "text": "tail"}]}]),
    "the only message is the system message: one marker": (
        [SYSTEM],
        [{"role": "system", "content": marked("You are an agent.")}]),
}


@pytest.mark.parametrize("case", CASES)
async def test_a_streamed_turn_marks_the_system_message_and_the_last_message_with_content(fake, code, case):
    messages, expected = CASES[case]
    sent = await sent_messages(fake, copy.deepcopy(messages))
    assert sent == {"model": "qwen4-max", "messages": expected, "stream": True, "enable_thinking": True,
                    "thinking_budget": 131072}


async def test_a_non_streamed_turn_marks_only_the_system_message(fake, code):
    """Qwen Code marks the conversation only for a streamed request (``request.stream ? 'all' : 'system_only'``)."""
    sent = await sent_messages(fake, [SYSTEM, *USER, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}],
                               stream=False)
    assert sent["messages"] == [{"role": "system", "content": marked("You are an agent.")}, *USER,
                                {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}


async def test_tools_are_never_marked(fake, code):
    sent = await sent_messages(fake, [SYSTEM, *USER], tools=copy.deepcopy(TOOLS), tool_choice="auto")
    assert sent["tools"] == TOOLS and "cache_control" not in json.dumps(sent["tools"]) and sent["tool_choice"] == "auto"
    assert sent["messages"][0]["content"] == marked("You are an agent.")


async def test_the_callers_body_is_left_unchanged(fake, code):
    """The router sends one payload twice after an empty reply: the backend must mark a copy."""
    payload, _ = gateway_body({"model": "qwen4-max", "messages": [SYSTEM, *USER, CALL,
                                                                  {"role": "tool", "content": "x"}],
                               "tools": TOOLS}, model="qwen4-max", effort=None)
    before = copy.deepcopy(payload)
    for _ in range(2):
        fake.chat = [stream_of(sse_bytes(answer_events()))]
        relay = await code.backend.stream(payload)
        relay.close()
    assert payload == before
    assert fake.chat_bodies[0] == fake.chat_bodies[1] and fake.chat_bodies[0]["messages"][3]["content"] == marked("x")


# -- the switch -----------------------------------------------------------------------


async def test_qwen_code_cache_off_sends_the_messages_as_they_came(fake, code, monkeypatch):
    messages = [SYSTEM, *USER, CALL, {"role": "tool", "tool_call_id": "call_1", "content": "42"}]
    monkeypatch.setattr(get_settings(), "code_cache", "on", raising=False)
    assert "cache_control" in json.dumps(await sent_messages(fake, copy.deepcopy(messages)))
    monkeypatch.setattr(get_settings(), "code_cache", "off")
    sent = await sent_messages(fake, copy.deepcopy(messages))
    assert sent["messages"] == messages and "cache_control" not in json.dumps(sent)


async def test_the_module_switch_off_sends_the_messages_as_they_came(fake, code, monkeypatch):
    assert "cache_control" in json.dumps(await sent_messages(fake, [SYSTEM, *USER]))
    monkeypatch.setattr(backend, "CACHE", False)
    sent = await sent_messages(fake, [SYSTEM, *USER])
    assert sent["messages"] == [SYSTEM, *USER]


# -- the gateway refuses the markers ------------------------------------------------------


def refusal_warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "cache" in r.getMessage()]


async def test_a_400_about_the_markers_resends_once_without_them_and_stays_off(fake, code, caplog):
    caplog.set_level(logging.INFO)
    events = answer_events("Fine")
    fake.chat = [json_of(REFUSED, 400), stream_of(sse_bytes(events)), stream_of(sse_bytes(events))]
    messages = [SYSTEM, *USER]
    reply = await post(web_backend(), {"model": "qwen4-max", "messages": messages, "stream": True})
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    assert b"Fine" in reply.content and last_row()["backend"] == "code"
    first, second = fake.chat_bodies
    assert first["messages"][0]["content"] == marked("You are an agent.")
    assert second == {**first, "messages": messages}
    assert backend.CACHE is False and len(refusal_warnings(caplog)) == 1

    await post(web_backend(), {"model": "qwen4-max", "messages": messages, "stream": True})
    assert len(fake.chat_bodies) == 3 and fake.chat_bodies[2]["messages"] == messages
    assert len(refusal_warnings(caplog)) == 1 and code.state.fallbacks == 0


@pytest.mark.parametrize("message", [
    "thinking_budget must be less than max_tokens",
    "Input data may contain inappropriate content.",
    "The image content type image/tiff is not supported",
    "Failed to download multimodal content: unsupported format",
    "image_url content must be a string or an array of parts",
])
async def test_another_400_is_not_resent_and_keeps_the_markers(fake, code, message):
    fake.chat = [json_of({"error": {"code": "invalid_parameter", "message": message}}, 400)]
    with pytest.raises(CodeBadRequest):
        await code.backend.stream({"model": "qwen4-max", "messages": [SYSTEM, *USER]})
    assert len(fake.chat_bodies) == 1 and backend.CACHE is True
    assert fake.chat_bodies[0]["messages"][0]["content"] == marked("You are an agent.")


@pytest.mark.parametrize("message", [
    REFUSED["error"]["message"],
    "Invalid type for 'messages[1].content': expected one of string or array, got integer",
])
async def test_a_resend_that_fails_too_keeps_the_markers_and_raises_its_error(fake, code, message, caplog):
    """The 400 could be about the markers, but the unmarked body is refused as well: they were not the cause."""
    caplog.set_level(logging.INFO)
    second = {"error": {"code": "invalid_parameter", "message": "Range of max_tokens should be [1, 65536]"}}
    fake.chat = [json_of({"error": {"code": "invalid_parameter", "message": message}}, 400), json_of(second, 400)]
    with pytest.raises(CodeBadRequest, match="max_tokens"):
        await code.backend.stream({"model": "qwen4-max", "messages": [SYSTEM, *USER]})
    assert len(fake.chat_bodies) == 2 and fake.chat_bodies[1]["messages"] == [SYSTEM, *USER]
    assert backend.CACHE is True and refusal_warnings(caplog) == []
    assert (await sent_messages(fake, [SYSTEM, *USER]))["messages"][0]["content"] == marked("You are an agent.")


async def test_a_resend_that_cannot_reach_the_gateway_keeps_the_markers(fake, code):
    fake.chat = [json_of(REFUSED, 400), json_of({"error": {"code": "server_error", "message": "busy"}}, 503)]
    with pytest.raises(backend.CodeUnavailable):
        await code.backend.stream({"model": "qwen4-max", "messages": [SYSTEM, *USER]})
    assert len(fake.chat_bodies) == 2 and backend.CACHE is True


async def test_a_refused_body_without_our_markers_is_not_resent_and_the_markers_stay_on(fake, code):
    """Nothing to mark (the client marked its own system message): the 400 is the client's, raised as it came."""
    own = [{"role": "system", "content": [{"type": "text", "text": "S", "cache_control": MARK}]}]
    fake.chat = [json_of(REFUSED, 400)]
    with pytest.raises(CodeBadRequest):
        await code.backend.stream({"model": "qwen4-max", "messages": own})
    assert len(fake.chat_bodies) == 1 and fake.chat_bodies[0]["messages"] == own and backend.CACHE is True
    assert (await sent_messages(fake, [SYSTEM, *USER]))["messages"][0]["content"] == marked("You are an agent.")


# -- what the cache saved ---------------------------------------------------------------


async def test_the_snapshot_adds_up_prompt_and_cached_tokens(fake, code):
    head = {"id": "c3", "object": "chat.completion.chunk", "created": 1_800_000_000, "model": "qwen4-max"}

    def turn(prompt: int, cached: int | None) -> bytes:
        usage = {"prompt_tokens": prompt, "completion_tokens": 3, "total_tokens": prompt + 3}
        if cached is not None:
            usage["prompt_tokens_details"] = {"cached_tokens": cached}
        return sse_bytes([*answer_events()[:-1], {**head, "choices": [], "usage": usage}])

    assert (code.snapshot()["prompt_tokens"], code.snapshot()["cached_tokens"]) == (0, 0)
    fake.chat = [stream_of(turn(400_000, None)), stream_of(turn(400_100, 399_900))]
    for stream in (True, False):
        await post(web_backend(), {"model": "qwen4-max", "messages": [SYSTEM, *USER], "stream": stream})
    assert last_row()["tokens"] == {"prompt": 400_100, "completion": 3, "cached": 399_900}
    snapshot = code.snapshot()
    assert (snapshot["prompt_tokens"], snapshot["cached_tokens"]) == (800_100, 399_900)
    code.clear()
    assert (code.snapshot()["prompt_tokens"], code.snapshot()["cached_tokens"]) == (0, 0)
