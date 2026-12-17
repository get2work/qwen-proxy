"""The Qwen Code gateway client (code/backend.py) against a local fake api.qwen.ai: body, stream, errors."""

from __future__ import annotations

import json

import pytest
from aiohttp import web

from code_fakes import TOOL_EVENTS, FakeQwenCode, answer, json_of, sse_bytes, stream_of
from qwen_proxy.code.auth import CodeAuthError
from qwen_proxy.code.backend import (
    CodeAnswer,
    CodeBackend,
    CodeBadRequest,
    CodeQuotaExhausted,
    CodeRateLimited,
    CodeUnavailable,
    gateway_body,
)
from qwen_proxy.errors import InvalidRequest

TOOLS = [{"type": "function", "function": {"name": "get_time", "description": "now",
                                           "parameters": {"type": "object", "properties": {"tz": {"type": "string"}}}}}]
BODY = {"model": "qwen4-max", "messages": [{"role": "user", "content": "time?"}], "tools": TOOLS,
        "tool_choice": "auto", "temperature": 0.3}


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def route(fake):
    code = fake.route()
    fake.log_in(code.auth)
    yield code
    await code.close()


@pytest.mark.parametrize(("model", "effort", "extra", "thinking", "budget"), [
    ("qwen4-max", None, {}, True, 131072),             # Qwen Code's default tier is medium
    ("qwen4-max", "medium", {}, True, 131072),
    ("qwen4-max", "high", {}, True, 131072),           # -thinking
    ("qwen4-max", "xhigh", {}, True, 262144),
    ("qwen3.8-flash", "medium", {}, True, 16384),
    ("qwen3.8-max", "high", {}, True, 32768),
    ("qwen4-max", "low", {}, False, None),             # -fast is thinking off, as on chat.qwen.ai
    ("qwen4-max", "minimal", {}, False, None),
    ("qwen4-max", "none", {}, False, None),            # -nothink
    ("qwen4-max", "high", {"max_tokens": 64000}, True, 64000 - 8192),
    ("qwen4-max", "medium", {"max_tokens": 16}, True, 8),
    ("qwen4-max", "medium", {"max_completion_tokens": 3}, True, 2),
    ("qwen4-max", "medium", {"max_tokens": 1}, False, None),
])
def test_thinking_mapping_keeps_the_budget_under_max_tokens(model, effort, extra, thinking, budget):
    body = {**BODY, **extra, "model": "x", "reasoning_effort": "high", "reasoning": {"effort": "high"},
            "chat_type": "t2t", "thinking_mode": "Auto", "conversation_id": "c", "token": "t"}
    out, label = gateway_body(body, model=model, effort=effort)
    assert out["model"] == model and out["enable_thinking"] is thinking
    assert out.get("thinking_budget") == budget
    cap = extra.get("max_tokens") or extra.get("max_completion_tokens")
    if budget is not None and cap is not None:
        assert budget < cap
    for key in ("reasoning_effort", "reasoning", "chat_type", "thinking_mode", "conversation_id", "token"):
        assert key not in out
    assert out["tools"] == TOOLS and out["tool_choice"] == "auto" and out["temperature"] == 0.3
    assert label == (f"budget {budget}" if thinking else "off")


def test_qwen4_without_thinking_caps_max_tokens():
    out, _ = gateway_body({**BODY, "max_tokens": 262144}, model="qwen4-max", effort="none")
    assert out["max_tokens"] == 131072 and out["enable_thinking"] is False


def test_a_clients_own_switch_goes_up_untouched():
    out, label = gateway_body({**BODY, "enable_thinking": True, "thinking_budget": 999, "max_tokens": 10},
                              model="qwen4-max", effort="none")
    assert (out["enable_thinking"], out["thinking_budget"], label) == (True, 999, "client")


def test_an_unknown_effort_is_a_400():
    with pytest.raises(InvalidRequest):
        gateway_body(BODY, model="qwen4-max", effort="huge")


async def test_the_stream_comes_back_byte_for_byte_with_native_tool_calls(fake, route):
    raw = sse_bytes(TOOL_EVENTS)
    fake.chat = [stream_of(raw, pieces=11)]
    body, _ = gateway_body(BODY, model="qwen4-max", effort=None)
    relay = await route.backend.stream(body)
    try:
        assert raw.startswith(relay.first) and relay.first  # the first whole event is read before anything is out
        got = b"".join([chunk async for chunk in relay])
    finally:
        relay.close()
    assert got == raw
    calls = [json.loads(line[5:]) for line in got.split(b"\n") if line.startswith(b"data:{")]
    assert calls[2]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"] == "get_time"
    sent = fake.chat_bodies[0]
    assert sent["stream"] is True and sent["tools"] == TOOLS and sent["model"] == "qwen4-max"
    assert sent["enable_thinking"] is True and "reasoning_effort" not in sent
    headers = fake.requests[-1]["headers"]
    assert headers["Authorization"].startswith("Bearer SECRET-access-") and "QwenCode-compatible" in headers["User-Agent"]


async def test_reasoning_off_drops_only_reasoning_content(fake, route):
    fake.chat = [stream_of(sse_bytes(TOOL_EVENTS))]
    relay = await route.backend.stream(dict(BODY), strip_reasoning=True)
    got = b"".join([chunk async for chunk in relay])
    relay.close()
    assert b"reasoning_content" not in got and b"get_time" in got and got.endswith(b"data: [DONE]\n\n")


async def test_a_401_refreshes_once_and_sends_again(fake, route):
    old = route.auth.load().access_token
    fake.access.discard(old)
    value, _ = await route.backend.complete(dict(BODY))
    assert value["choices"][0]["message"]["content"] == "OK"
    chats = [r for r in fake.requests if r["path"].endswith("/chat/completions")]
    assert len(chats) == 2 and fake.refreshes == 1
    assert chats[0]["headers"]["Authorization"] == f"Bearer {old}" != chats[1]["headers"]["Authorization"]


async def test_a_second_401_is_an_auth_error(fake, route):
    refused = {"error": {"code": "PROXY_TOKEN_INVALID", "message": "bad token"}}
    fake.chat = [json_of(refused, 401), json_of(refused, 401)]
    with pytest.raises(CodeAuthError, match="code login"):
        await route.backend.complete(dict(BODY))
    assert fake.refreshes == 1


@pytest.mark.parametrize(("status", "value", "headers", "error", "check"), [
    (402, {"error": {"code": "insufficient_quota", "message": "weekly credits used up",
                     "quota": {"member_type": "pro", "reset_at": 1_900_000_000}}}, None, CodeQuotaExhausted,
     lambda e: e.reset_at == 1_900_000_000 and e.recovers_at == 1_900_000_000),
    (429, {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}, {"Retry-After": "7"}, CodeRateLimited,
     lambda e: e.retry_after == 7),
    (400, {"error": {"code": "invalid_parameter", "message": "thinking_budget must be less than max_tokens"}}, None,
     CodeBadRequest, lambda e: "thinking_budget must be less" in e.message),
    (503, {"error": {"code": "overloaded", "message": "busy"}}, None, CodeUnavailable, lambda e: e.status == 503),
])
async def test_gateway_errors_are_typed(fake, route, status, value, headers, error, check):
    fake.chat = [json_of(value, status, headers)]
    with pytest.raises(error) as caught:
        await route.backend.stream(dict(BODY))
    assert check(caught.value)


async def test_a_firewall_page_is_unavailable_not_a_bad_request(fake, route):
    async def html(request, body):
        return web.Response(status=405, text="<html>blocked</html>", content_type="text/html")

    fake.chat = [html]
    with pytest.raises(CodeUnavailable, match="firewall"):
        await route.backend.complete(dict(BODY))


async def test_an_unreachable_gateway_is_unavailable(route):
    gone = CodeBackend(route.auth, base="http://127.0.0.1:9/compatible-mode/v1")
    try:
        with pytest.raises(CodeUnavailable, match="could not be reached"):
            await gone.complete(dict(BODY))
    finally:
        await gone.close()


async def test_an_error_event_first_is_raised_before_any_byte(fake, route):
    raw = b'data: {"error":{"code":"insufficient_quota","message":"used up","quota":{"reset_at":1900000000}}}\n\n'
    fake.chat = [stream_of(raw)]
    with pytest.raises(CodeQuotaExhausted):
        await route.backend.stream(dict(BODY))


async def test_a_stream_that_breaks_after_the_first_event_raises_while_relaying(fake, route):
    raw = sse_bytes(TOOL_EVENTS)
    first = raw.index(b"\n\n") + 2
    fake.chat = [stream_of(raw, pieces=1, cut=first + 30)]
    relay = await route.backend.stream(dict(BODY))
    got = []
    with pytest.raises(CodeUnavailable):
        async for chunk in relay:
            got.append(chunk)
    relay.close()
    assert b"".join(got) == raw[:first]  # whole events only: the half event is never sent


async def test_non_streamed_answers_pass_through(fake, route):
    value, headers = await route.backend.complete(dict(BODY))
    assert value == answer() and fake.chat_bodies[0]["stream"] is False


def test_an_answer_is_put_back_together_from_its_events():
    built = CodeAnswer()
    for event in [
        {"id": "c9", "created": 7, "model": "qwen4-max", "choices": [{"index": 0, "delta": {"role": "assistant"}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{\"pa"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "th\": \"a\"}"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [  # no index: a new call with an id, then more of it
            {"id": "call_2", "type": "function", "function": {"name": "ls", "arguments": "{"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"function": {"arguments": "}"}}]}}]},
        {"error": {"code": "x"}},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}},
    ]:
        built.add(event)
    assert built.result() == {
        "id": "c9", "object": "chat.completion", "created": 7, "model": "qwen4-max",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
                                                                            "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{\"path\": \"a\"}"}},
            {"id": "call_2", "type": "function", "function": {"name": "ls", "arguments": "{}"}}]}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}


async def test_a_later_error_event_is_relayed_and_kept(fake, route):
    raw = (sse_bytes(TOOL_EVENTS[:1]).removesuffix(b"data: [DONE]\n\n")
           + b'data: {"error":{"code":"rate_limit_exceeded","message":"slow"}}\n\n')
    fake.chat = [stream_of(raw, pieces=40)]
    relay = await route.backend.stream(dict(BODY))
    try:
        assert relay.error is None
        got = b"".join([chunk async for chunk in relay])  # no "ended before [DONE]": the error event says why
    finally:
        relay.close()
    assert got == raw and isinstance(relay.error, CodeRateLimited)
