"""Calls returned to chat clients, not local assistance attempts or downstream tool executions."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import pytest

from code_fakes import sse_bytes, stream_of
from qwen_proxy import mlx_support, timing
from qwen_proxy.client import QwenClient
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_code_empty import ROLE, chunk, empty_raw
from test_code_wiring import code, fake  # noqa: F401
from test_integration_chat import LOOKUP, FakeQwen, qwen_sse

CHAT = "/v1/chat/completions"
BODY = {"messages": [{"role": "user", "content": "PRIVATE_QUESTION"}], "tools": [LOOKUP]}
FIRST = {"name": "lookup", "arguments": {"q": "PRIVATE_ARGUMENT"}}
SECOND = {"name": "lookup", "arguments": {"q": "another"}}
BATCH = json.dumps({"tool_calls": [FIRST, FIRST, SECOND]})
CODE_BATCH = [
    ROLE,
    chunk({"tool_calls": [{"index": i, "id": f"call_{i}", "type": "function",
                           "function": {"name": "lookup", "arguments": '{"q":'}} for i in (0, 1)]}),
    chunk({"tool_calls": [{"index": i, "function": {"arguments": f'"part{i}"'}} for i in (0, 1)]}),
    chunk({"tool_calls": [{"index": i, "function": {"arguments": "}"}} for i in (0, 1)]}),
    chunk(finish="tool_calls"),
]


@pytest.fixture(autouse=True)
def isolated_counts(monkeypatch):
    monkeypatch.setattr(eventlog, "REQUESTS", eventlog.RequestLog(size=1))
    monkeypatch.setattr(mlx_support, "_external", AsyncMock(side_effect=AssertionError("unexpected MLX request")))


@asynccontextmanager
async def serve(*replies, **settings):
    set_settings(Settings(port=8101, reuse_chats=False, **settings))
    backend = QwenClient(FakeQwen(*replies))
    app = create_app(backend_factory=lambda: backend)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8101") as http:
            yield http


async def check_total(http, total, *, ui=True):
    health = (await http.get("/health")).json()
    assert type(health["tool_calls"]) is int and health["tool_calls"] == total
    assert health["mlx"]["attempts"] == health["mlx"]["reviews"] == 0
    status = await http.get("/ui/api/status")
    if ui:
        assert status.json()["health"]["tool_calls"] == total
    else:
        assert status.status_code == 404


def returned(reply, stream):
    assert reply.status_code == 200, reply.text
    if not stream:
        return len(reply.json()["choices"][0]["message"]["tool_calls"])
    events = [json.loads(line[5:]) for line in reply.text.splitlines()
              if line.startswith("data:") and line[5:].strip() != "[DONE]"]
    assert not any("error" in event for event in events) and reply.text.endswith("data: [DONE]\n\n")
    return len({call["id"] for event in events for choice in event["choices"]
                for call in choice["delta"].get("tool_calls", []) if "id" in call})


@pytest.mark.parametrize("stream", [False, True])
async def test_one_total_across_web_and_code_retries_and_ring_eviction(fake, code, stream):
    fake.chat = [stream_of(empty_raw()), stream_of(sse_bytes(CODE_BATCH))]
    web = qwen_sse(BATCH[:25], BATCH[25:])
    async with serve(web, qwen_sse("plain answer"), code_mode="explicit", mlx_mode="external") as http:
        await check_total(http, 0)
        body = {**BODY, "stream": stream, "model": "qwen3.8-flash"}
        assert returned(await http.post(CHAT, json=body), stream) == 2  # duplicate removed on the web route
        await check_total(http, 2)
        rows = (await http.get("/ui/api/requests")).text
        assert all(word not in rows for word in ("PRIVATE_QUESTION", "PRIVATE_ARGUMENT", "lookup"))

        reply = await http.post(CHAT, json={**body, "model": "code/qwen4-max"})
        assert reply.headers["X-Qwen-Backend"] == "code" and returned(reply, stream) == 2
        assert len(fake.chat_bodies) == 2 and eventlog.REQUESTS.recent()[0].timing.attempts == 2
        await check_total(http, 4)

        plain = await http.post(CHAT, json={"messages": BODY["messages"], "stream": stream})
        assert plain.status_code == 200 and "plain answer" in plain.text
        (only,) = eventlog.REQUESTS.recent()
        assert only.timing.tool_calls == 0
        await check_total(http, 4)
        eventlog.REQUESTS.clear()
        await check_total(http, 0)


START = {"id": "call_a", "function": {"name": "lookup", "arguments": "{"}}
END = {"function": {"arguments": "}"}}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("events,whole,streamed", [
    pytest.param([chunk({"tool_calls": [START]}), chunk({"tool_calls": [{**END, "index": 0}]})],
                 1, 1, id="id then index"),
    # A message passes through a stream, but only deltas go into CodeAnswer.
    pytest.param([{"choices": [{"index": 0, "message": {"tool_calls": [START]}}]}], 0, 1, id="message"),
    # Without indices CodeAnswer starts a new slot for each id, even a repeated one.
    pytest.param([chunk({"tool_calls": [START]}), chunk({"tool_calls": [{**END, "id": "call_a"}]})],
                 2, 1, id="repeated id"),
    pytest.param([chunk({"tool_calls": [{**START, "index": 0}]}), chunk({"tool_calls": [{**END, "id": "call_a"}]})],
                 2, 1, id="index then repeated id"),
    pytest.param([chunk({"tool_calls": [{**START, "index": 1}, {**START, "id": "call_b"}]})],
                 1, 2, id="sparse index then new id"),
    pytest.param([chunk({"tool_calls": [START]}), chunk({"tool_calls": [{**END, "index": 3, "id": "call_a"}]})],
                 2, 1, id="id then explicit sparse index"),
    pytest.param([chunk({"tool_calls": [START, {**START, "id": "call_b"}]}),
                  chunk({"tool_calls": [{**END, "id": "call_a", "index": 1}, {**END, "id": "call_b", "index": 0}]})],
                 2, 2, id="indices in reverse order"),
    pytest.param([{"choices": [{"index": i, "delta": {"tool_calls": [call]}} for i in (0, 1)]}
                  for call in (START, {**END, "index": 0})], 2, 2, id="two choices"),
])
async def test_code_counts_the_calls_in_the_reply_not_the_gateway_fragments(fake, code, stream, events, whole, streamed):
    expected = streamed if stream else whole
    raw = sse_bytes([ROLE, *events, chunk(finish="tool_calls")])
    fake.chat = [stream_of(raw)]
    async with serve(code_mode="explicit") as http:
        reply = await http.post(CHAT, json={**BODY, "model": "code/qwen4-max", "stream": stream})
        assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
        if stream:
            assert reply.content == raw
        else:
            messages = [choice["message"] for choice in reply.json()["choices"]]
            assert sum(len(message.get("tool_calls", [])) for message in messages) == expected
        await check_total(http, expected)
        assert eventlog.REQUESTS.recent()[0].timing.tool_calls == expected


async def test_a_repaired_call_counts_once_alongside_ordinary_calls(monkeypatch):
    from test_mlx_repair import LOOKUP as REPAIR_TOOL, MASK, UNSURE, answer, sse

    monkeypatch.setattr(mlx_support, "_external", AsyncMock(return_value=MASK))
    async with serve(qwen_sse(BATCH), sse(answer(UNSURE)), mlx_mode="external") as http:
        assert returned(await http.post(CHAT, json=BODY), False) == 2
        await check_total(http, 2)
        repaired = await http.post(CHAT, json={**BODY, "tools": [REPAIR_TOOL]})
        assert returned(repaired, False) == 1
        health = (await http.get("/health")).json()
        assert health["tool_calls"] == 3
        assert health["mlx"]["attempts"] == health["mlx"]["repaired"] == 1
        assert health["mlx"]["reviews"] == 0


async def test_health_counts_with_the_dashboard_and_mlx_off():
    async with serve(qwen_sse(BATCH), ui=False) as http:
        assert returned(await http.post(CHAT, json=BODY), False) == 2
        await check_total(http, 2, ui=False)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("ending", ["gateway error", "missing DONE"])
async def test_code_calls_followed_by_an_error_do_not_count(fake, code, stream, ending):
    partial = CODE_BATCH[:-1]
    if ending == "gateway error":
        raw = sse_bytes([*partial, {"error": {"code": "overloaded", "message": "busy"}}])
    else:
        raw = sse_bytes(partial).removesuffix(b"data: [DONE]\n\n")
    fake.chat = [stream_of(raw)]
    async with serve(code_mode="explicit") as http:
        reply = await http.post(CHAT, json={**BODY, "model": "code/qwen4-max", "stream": stream})
        assert reply.status_code == (200 if stream else 502) and '"error"' in reply.text
        assert eventlog.REQUESTS.recent()[0].timing.tool_calls == 2
        await check_total(http, 0)


@pytest.mark.parametrize("end", ["complete", "cancel", "no final body", "http error"])
async def test_only_after_the_last_body_was_sent(end):
    async def app(scope, receive, send):
        stamps = timing.current()
        stamps.attempt()
        stamps.tool_calls = 3
        await send({"type": "http.response.start", "status": 500 if end == "http error" else 200})
        await send({"type": "http.response.body", "more_body": True})
        if end != "no final body":
            await send({"type": "http.response.body"})

    async def send(message):
        assert eventlog.REQUESTS.tool_calls == 0
        if end == "cancel" and message == {"type": "http.response.body"}:
            raise asyncio.CancelledError

    request = eventlog.RequestRecorder(app)({"type": "http", "path": CHAT}, None, send)
    if end == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await request
    else:
        await request
    assert eventlog.REQUESTS.tool_calls == (3 if end == "complete" else 0)
