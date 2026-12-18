"""Empty replies on the Qwen Code route (code/router.py CodeRoute.run, code/backend.py CodeStream.hold) and its
per-request counters (timing tool_calls/finish_reason/reasoning_chars/answer_chars, code.snapshot() empty_replies).

A reply is empty when it has no content and no tool call (reasoning only counts as empty). It is asked again once
(not after finish_reason length); a second empty one goes to the web route in prefer/fallback and to the client as
it came for a ``code/`` id. A stream sends its reasoning live, with keep-alives, and holds only the events that
would end it (finish_reason, usage, [DONE]) until its first content or tool call; the retry and the web route go on
in the same response. Driven through the real create_app over tests/code_fakes.py's FakeQwenCode (test_code_wiring's
fixtures) and FakeBackend for the web route."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from aiohttp import web as aioweb

from code_fakes import TOOL_EVENTS, answer_events, json_of, sse_bytes, stream_of
from test_code_wiring import USER, code, fake, last_row, post, web_answer, web_backend  # noqa: F401
from qwen_proxy.server import app as app_module
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import get_settings

HEAD = {"id": "e1", "object": "chat.completion.chunk", "created": 1_800_000_000, "model": "qwen4-max"}
THOUGHT = "PERIWINKLE musing about the task"  # must never reach a log line or the request record


def chunk(delta: dict | None = None, finish: str | None = None, **extra) -> dict:
    return {**HEAD, "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}], **extra}


def usage(completion: int) -> dict:
    return {**HEAD, "choices": [], "usage": {"prompt_tokens": 300, "completion_tokens": completion,
                                             "total_tokens": 300 + completion}}


ROLE = chunk({"role": "assistant", "content": ""})
EMPTY_KINDS = {
    "reasoning only": [ROLE, chunk({"reasoning_content": THOUGHT}), chunk(finish="stop"), usage(90)],
    "nothing at all": [ROLE, chunk(finish="stop"), usage(0)],
    "length, no content": [ROLE, chunk({"reasoning_content": THOUGHT}), chunk({"content": None}, finish="length"),
                           usage(300)],
}


def empty_raw(kind: str = "reasoning only") -> bytes:
    return sse_bytes(EMPTY_KINDS[kind])


def body(*, stream: bool, model: str = "qwen4-max") -> dict:
    return {"model": model, "messages": USER, "stream": stream}


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "empty reply" in r.getMessage()]


# -- counters on a normal turn -------------------------------------------------------


async def test_a_streamed_tool_call_turn_records_its_counts_and_is_relayed_unchanged(fake, code):
    get_settings().code_mode = "prefer"
    raw = sse_bytes(TOOL_EVENTS)
    fake.chat = [stream_of(raw)]
    reply = await post(web_backend(), body(stream=True))
    assert reply.status_code == 200 and reply.content == raw and reply.headers["X-Qwen-Backend"] == "code"
    timing = last_row()["timing"]
    assert (timing["reasoning_chars"], timing["answer_chars"], timing["tool_calls"], timing["finish_reason"],
            timing["attempts"]) == (len("Need the time."), 0, 1, "tool_calls", 1)
    assert len(fake.chat_bodies) == 1 and code.state.empty_replies == 0 and code.snapshot()["empty_replies"] == 0


async def test_a_non_streamed_turn_records_its_counts(fake, code):
    get_settings().code_mode = "prefer"
    calls = [chunk({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "f", "arguments": "{}"}}]}),
             chunk({"tool_calls": [{"index": 0, "function": {"arguments": ""}}]}),
             chunk({"tool_calls": [{"index": 1, "id": "b", "function": {"name": "g", "arguments": "{}"}}]})]
    fake.chat = [stream_of(sse_bytes([ROLE, chunk({"reasoning_content": "abc"}), chunk({"content": "Hi!"}), *calls,
                                      chunk(finish="tool_calls"), usage(9)]))]
    reply = await post(web_backend(), body(stream=False))
    message = reply.json()["choices"][0]["message"]
    assert message["content"] == "Hi!" and [c["id"] for c in message["tool_calls"]] == ["a", "b"]
    row = last_row()
    timing = row["timing"]
    assert (timing["reasoning_chars"], timing["answer_chars"], timing["tool_calls"], timing["finish_reason"]) \
        == (3, 3, 2, "tool_calls")
    assert timing["thinking_ms"] >= 0 and row["tokens"] == {"prompt": 300, "completion": 9}


# -- a streamed turn: reasoning is held, then all of it goes out ------------------------


class Paused:
    """A gateway stream that writes ``before``, waits until the test lets it go, then writes ``after``."""

    def __init__(self, before: bytes, after: bytes) -> None:
        self.before, self.after = before, after
        self.waiting, self.go = asyncio.Event(), asyncio.Event()

    async def __call__(self, request: aioweb.Request, body: dict) -> aioweb.StreamResponse:
        response = aioweb.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(self.before)
        self.waiting.set()
        await self.go.wait()
        await response.write(self.after)
        await response.write_eof()
        return response


async def drive(app, payload: dict, sent: list[dict], leave: asyncio.Event | None = None) -> None:
    """One ASGI request; ``sent`` fills as the app sends (httpx's ASGITransport would only return at the end). The
    client disconnects when ``leave`` is set."""
    incoming = [{"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}]
    done = leave or asyncio.Event()

    async def receive() -> dict:
        if incoming:
            return incoming.pop(0)
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b"",
             "headers": [(b"host", b"127.0.0.1:8090"), (b"content-type", b"application/json")],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8090), "root_path": ""}
    try:
        await app(scope, receive, send)
    finally:
        done.set()


def body_of(sent: list[dict]) -> bytes:
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


async def test_a_tool_call_stream_is_not_held_past_its_first_tool_call(fake, code):
    """The gateway stops right after the first tool-call delta: the role, the reasoning and that delta must already
    be at the client, unchanged, while the rest of the stream has not even been written."""
    get_settings().code_mode = "prefer"
    raw = sse_bytes(TOOL_EVENTS)
    cut = raw.index(b"\n\n", raw.index(b'"tool_calls"')) + 2
    gateway = Paused(raw[:cut], raw[cut:])
    fake.chat = [gateway]
    sent: list[dict] = []
    call = asyncio.ensure_future(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    await asyncio.wait_for(gateway.waiting.wait(), 5)
    for _ in range(200):
        if body_of(sent):
            break
        await asyncio.sleep(0.01)
    assert body_of(sent) == raw[:cut], "the first tool call is held back"
    gateway.go.set()
    await asyncio.wait_for(call, 5)
    assert body_of(sent) == raw and len(fake.chat_bodies) == 1


KEEPALIVE = b": keep-alive\n\n"


@pytest.fixture
def fast_beat(monkeypatch):
    monkeypatch.setattr(app_module, "HEARTBEAT_SECONDS", 0.05)


async def wait_for(condition, seconds: float = 5) -> None:
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


async def test_a_long_think_sends_headers_reasoning_and_keep_alives_at_once(fake, code, fast_beat):
    """While the model thinks the client has the response headers, the reasoning as it came and a keep-alive
    comment every interval of silence (the web route's HEARTBEAT_SECONDS), so no first-byte or idle limit drops it."""
    get_settings().code_mode = "prefer"
    raw = sse_bytes([ROLE, chunk({"reasoning_content": THOUGHT}), chunk({"content": "Done."}), chunk(finish="stop")])
    cut = raw.index(b'"content":"Done."')
    cut = raw.rindex(b"\n\n", 0, cut) + 2  # everything before the content event: role + reasoning
    gateway = Paused(raw[:cut], raw[cut:])
    fake.chat = [gateway]
    sent: list[dict] = []
    call = asyncio.ensure_future(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    await asyncio.wait_for(gateway.waiting.wait(), 5)
    await wait_for(lambda: body_of(sent).count(KEEPALIVE) >= 3)
    [start] = [m for m in sent if m["type"] == "http.response.start"]
    assert start["status"] == 200 and (b"x-qwen-backend", b"code") in start["headers"]
    assert body_of(sent).startswith(raw[:cut]) and THOUGHT.encode() in body_of(sent)  # live, byte for byte
    gateway.go.set()
    await asyncio.wait_for(call, 5)
    assert body_of(sent).replace(KEEPALIVE, b"") == raw


async def test_a_client_that_leaves_during_the_think_stops_the_gateway_stream(fake, code):
    from test_code_router import call_then_leave, held_open

    get_settings().code_mode = "prefer"
    started, closed, leave = asyncio.Event(), asyncio.Event(), asyncio.Event()
    fake.chat = [held_open(sse_bytes([ROLE, chunk({"reasoning_content": THOUGHT})]).removesuffix(b"data: [DONE]\n\n"),
                           started, closed)]
    call = asyncio.ensure_future(call_then_leave(create_app(backend_factory=web_backend), body(stream=True), leave))
    await asyncio.wait_for(started.wait(), 5)
    leave.set()
    sent = await asyncio.wait_for(call, 3)  # not the 5 s the gateway would go on for
    await asyncio.wait_for(closed.wait(), 3)  # the gateway stream was dropped
    assert THOUGHT.encode() in body_of(sent) and b"[DONE]" not in body_of(sent)
    assert len(fake.chat_bodies) == 1 and code.state.fallbacks == 0 and code.state.empty_replies == 0


def events_of(content: bytes) -> list:
    """The data events of a client's stream: dicts, and "[DONE]"."""
    out = []
    for line in content.split(b"\n"):
        if line.startswith(b"data:"):
            data = line[5:].strip()
            out.append("[DONE]" if data == b"[DONE]" else json.loads(data))
    return out


def one_stream(content: bytes, head: dict) -> list[dict]:
    """Checks the client got one well-formed stream: one role, one [DONE] at the end, every chunk with ``head``'s
    id and model. Returns the chunks."""
    events = events_of(content)
    assert events.count("[DONE]") == 1 and events[-1] == "[DONE]", events
    chunks = events[:-1]
    roles = [c for c in chunks for choice in c.get("choices") or [] if "role" in (choice.get("delta") or {})]
    assert len(roles) == 1 and chunks[0] is roles[0], chunks
    assert all((c["id"], c["model"]) == (head["id"], head["model"]) for c in chunks), chunks
    return chunks


def text_of(chunks: list[dict], key: str = "content") -> str:
    return "".join(choice["delta"].get(key) or "" for c in chunks for choice in c.get("choices") or [])


def continued(events: list[dict], head: dict = HEAD) -> list[dict]:
    """A later attempt's events as the client gets them: the first attempt's id and model, no second role."""
    out = []
    for event in json.loads(json.dumps(events)):
        event.update(id=head["id"], model=head["model"])
        for choice in event.get("choices") or []:
            choice["delta"].pop("role", None)
        out.append(event)
    return out


def live_part(kind: str) -> list[dict]:
    """What of an empty reply went out at once: everything before its finish_reason."""
    events = EMPTY_KINDS[kind]
    return events[:next(i for i, e in enumerate(events) if e["choices"] and e["choices"][0]["finish_reason"])]


# -- empty, then a good retry ------------------------------------------------------------

RETRIED = [kind for kind in EMPTY_KINDS if kind != "length, no content"]


@pytest.mark.parametrize("kind", RETRIED)
async def test_an_empty_streamed_reply_is_asked_again_in_the_same_stream(fake, code, kind, caplog):
    """The empty reply's thinking went out live; its end did not. The retry continues that stream."""
    get_settings().code_mode = "prefer"
    caplog.set_level(logging.INFO)
    raw = sse_bytes(TOOL_EVENTS)
    fake.chat = [stream_of(empty_raw(kind)), stream_of(raw)]
    web = web_backend()
    reply = await post(web, body(stream=True))
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    assert one_stream(reply.content, HEAD) == live_part(kind) + continued(TOOL_EVENTS)
    assert reply.content.startswith(sse_bytes(live_part(kind)).removesuffix(b"data: [DONE]\n\n"))  # byte for byte
    assert len(fake.chat_bodies) == 2 and fake.chat_bodies[0] == fake.chat_bodies[1] and web.requests == []
    row = last_row()
    timing = row["timing"]
    assert (timing["attempts"], timing["tool_calls"], timing["finish_reason"]) == (2, 1, "tool_calls")
    assert timing["reasoning_chars"] == len("Need the time.")  # the answering attempt's, not a sum
    assert row["tokens"] == {"prompt": 12, "completion": 7}
    assert row["backend"] == "code" and "asked again after an empty reply" in row["backend_reason"]
    assert (code.state.empty_replies, code.state.fallbacks, code.state.requests) == (1, 0, 1)
    said = warnings(caplog)
    finish = EMPTY_KINDS[kind][-2]["choices"][0]["finish_reason"]
    completion = EMPTY_KINDS[kind][-1]["usage"]["completion_tokens"]
    assert len(said) == 1 and f"finish_reason {finish}, {completion} completion tokens" in said[0]
    assert THOUGHT not in "\n".join(r.getMessage() for r in caplog.records) + json.dumps(row)


async def test_an_empty_non_streamed_reply_is_asked_again(fake, code, caplog):
    get_settings().code_mode = "prefer"
    caplog.set_level(logging.INFO)
    fake.chat = [stream_of(empty_raw()), stream_of(sse_bytes(answer_events("Hello")))]
    reply = await post(web_backend(), body(stream=False))
    assert reply.json()["choices"][0]["message"]["content"] == "Hello"
    timing = last_row()["timing"]
    assert (timing["attempts"], timing["answer_chars"], timing["finish_reason"]) == (2, 5, "stop")
    assert code.state.empty_replies == 1 and len(warnings(caplog)) == 1 and len(fake.chat_bodies) == 2
    assert THOUGHT not in caplog.text + json.dumps(last_row())


# -- empty twice -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["prefer", "fallback"])
@pytest.mark.parametrize("stream", [False, True])
async def test_empty_twice_goes_to_the_web_route(fake, code, mode, stream, caplog, monkeypatch):
    get_settings().code_mode = mode
    if mode == "fallback":  # the web route counts as down, so fallback picks Qwen Code; the web fake still answers
        monkeypatch.setattr("qwen_proxy.code.router.web_down", lambda: True)
    caplog.set_level(logging.INFO)
    fake.chat = [stream_of(empty_raw()), stream_of(empty_raw("nothing at all"))]
    web = web_backend()
    reply = await post(web, body(stream=stream))
    assert reply.status_code == 200
    if stream:  # the stream began with Qwen Code's thinking; the web route's answer goes on in it
        assert reply.headers["X-Qwen-Backend"] == "code"
        chunks = one_stream(reply.content, HEAD)
        assert chunks[:2] == live_part("reasoning only") and text_of(chunks) == "ok"
    else:
        assert web_answer(reply) == "ok"
    assert len(fake.chat_bodies) == 2 and len(web.requests) == 1
    row = last_row()
    assert row["backend"] == "web" and row["backend_reason"] == "Qwen Code failed before output: empty reply"
    assert row["timing"]["attempts"] >= 2 and row["tokens"] != {"prompt": 300, "completion": 0}
    assert (code.state.empty_replies, code.state.fallbacks) == (2, 1)
    assert code.snapshot()["empty_replies"] == 2 and len(warnings(caplog)) == 2


@pytest.mark.parametrize("stream", [False, True])
async def test_empty_twice_on_a_code_model_id_returns_what_came(fake, code, stream):
    get_settings().code_mode = "explicit"
    second = empty_raw("length, no content")
    fake.chat = [stream_of(empty_raw()), stream_of(second)]
    web = web_backend()
    reply = await post(web, body(stream=stream, model="code/qwen4-max"))
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    if stream:
        chunks = one_stream(reply.content, HEAD)
        assert chunks == live_part("reasoning only") + continued(EMPTY_KINDS["length, no content"])
    else:
        choice = reply.json()["choices"][0]
        assert choice["finish_reason"] == "length" and not choice["message"]["content"]
        assert "tool_calls" not in choice["message"]
    assert len(fake.chat_bodies) == 2 and web.requests == [] and web.fake_transport.calls == []
    row = last_row()
    assert row["backend"] == "code" and row["timing"]["attempts"] == 2
    assert row["timing"]["finish_reason"] == "length" and row["tokens"] == {"prompt": 300, "completion": 300}
    assert (code.state.empty_replies, code.state.fallbacks) == (2, 0)


# -- finish_reason length: asking again would end the same way ------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_an_empty_reply_cut_by_length_goes_to_the_web_route_without_a_retry(fake, code, stream, caplog):
    get_settings().code_mode = "prefer"
    caplog.set_level(logging.INFO)
    fake.chat = [stream_of(empty_raw("length, no content")), stream_of(sse_bytes(answer_events("never")))]
    web = web_backend()
    reply = await post(web, body(stream=stream))
    if stream:
        chunks = one_stream(reply.content, HEAD)
        assert chunks[:2] == live_part("length, no content") and text_of(chunks) == "ok"
    else:
        assert web_answer(reply) == "ok"
    assert len(fake.chat_bodies) == 1 and len(web.requests) == 1
    row = last_row()
    assert (row["backend"], row["backend_reason"]) == ("web", "Qwen Code failed before output: empty reply, "
                                                               "finish_reason length")
    [warning] = warnings(caplog)
    assert "finish_reason length" in warning and "without asking again" in warning
    assert (code.state.empty_replies, code.state.fallbacks) == (1, 1)


@pytest.mark.parametrize("stream", [False, True])
async def test_a_code_model_id_gets_an_empty_length_reply_as_it_came(fake, code, stream):
    get_settings().code_mode = "explicit"
    first = empty_raw("length, no content")
    fake.chat = [stream_of(first), stream_of(sse_bytes(answer_events("never")))]
    web = web_backend()
    reply = await post(web, body(stream=stream, model="code/qwen4-max"))
    if stream:
        assert reply.content == first  # byte for byte, its end held and then let go
    else:
        assert reply.json()["choices"][0]["finish_reason"] == "length"
    assert len(fake.chat_bodies) == 1 and web.requests == [] and code.state.empty_replies == 1
    assert last_row()["backend"] == "code"


# -- the retry, live ------------------------------------------------------------------------


async def test_keep_alives_go_out_while_the_retry_waits_for_its_first_event(fake, code, fast_beat):
    get_settings().code_mode = "prefer"
    retry = Paused(b"", sse_bytes(answer_events("Fine")))
    fake.chat = [stream_of(empty_raw()), retry]
    sent: list[dict] = []
    call = asyncio.ensure_future(drive(create_app(backend_factory=web_backend), body(stream=True), sent))
    await asyncio.wait_for(retry.waiting.wait(), 5)
    before = body_of(sent).count(KEEPALIVE)
    await wait_for(lambda: body_of(sent).count(KEEPALIVE) >= before + 2)
    retry.go.set()
    await asyncio.wait_for(call, 5)
    chunks = one_stream(body_of(sent).replace(KEEPALIVE, b""), HEAD)
    assert text_of(chunks) == "Fine" and len(fake.chat_bodies) == 2


async def test_keep_alives_go_out_while_the_web_leg_waits_for_its_login_and_project(fake, code, fast_beat,
                                                                                    monkeypatch):
    """After the stream began, the web leg's login and project lookup can wait on the tab (a relogin, a captcha):
    keep-alives fill that silence too, and a client that leaves then stops the web turn."""
    from qwen_proxy.code import router

    monkeypatch.setattr(router, "PROJECT_SECONDS", 0.1)
    settings = get_settings()
    settings.code_mode, settings.project = "prefer", "rt_sp"
    web = web_backend()
    web.fake_transport.stall = True
    fake.chat = [stream_of(empty_raw("length, no content"))]
    sent: list[dict] = []
    leave = asyncio.Event()
    call = asyncio.ensure_future(drive(create_app(backend_factory=lambda: web), body(stream=True), sent, leave))
    await wait_for(lambda: code.state.fallbacks == 1)  # on the web leg, its project lookup stalled
    before = body_of(sent).count(KEEPALIVE)
    await wait_for(lambda: body_of(sent).count(KEEPALIVE) >= before + 3, 2)
    assert THOUGHT.encode() in body_of(sent) and b"[DONE]" not in body_of(sent)
    leave.set()
    await asyncio.wait_for(call, 3)
    await asyncio.sleep(0.05)
    turns = [t for t in asyncio.all_tasks() if t.get_coro().__qualname__.endswith(".web_turn")]
    assert turns == [], "the web turn goes on after its client left"
    web.fake_transport.release.set()
    await asyncio.sleep(0.1)
    assert web.requests == []


async def test_a_retry_that_fails_goes_on_on_the_web_route_in_the_same_stream(fake, code):
    get_settings().code_mode = "prefer"
    limited = {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}
    fake.chat = [stream_of(empty_raw()), json_of(limited, 429)]
    web = web_backend()
    reply = await post(web, body(stream=True))
    chunks = one_stream(reply.content, HEAD)
    assert chunks[:2] == live_part("reasoning only") and text_of(chunks) == "ok" and len(web.requests) == 1
    row = last_row()
    assert row["backend"] == "web" and "the retry after an empty reply failed: rate_limit" in row["backend_reason"]
    assert code.state.cooldown_until is not None and code.state.fallbacks == 1


async def test_an_error_event_of_the_retry_reaches_the_client_untouched(fake, code):
    """The retry's chunks get the first attempt's id and model; its error event is no chunk and stays as it came."""
    get_settings().code_mode = "prefer"
    error = {"error": {"code": "server_error", "message": "boom"}}
    retry = sse_bytes([{**ROLE, "id": "e2"}, {**chunk({"reasoning_content": "t2"}), "id": "e2"}])
    fake.chat = [stream_of(empty_raw()), stream_of(retry.removesuffix(b"data: [DONE]\n\n") + sse_bytes([error]))]
    reply = await post(web_backend(), body(stream=True))
    events = events_of(reply.content)
    assert events[-2:] == [error, "[DONE]"] and events.count("[DONE]") == 1
    assert all((e["id"], e["model"]) == (HEAD["id"], HEAD["model"]) for e in events[:-2])


async def test_a_retry_that_fails_on_a_code_model_id_ends_the_stream_with_its_error(fake, code):
    get_settings().code_mode = "explicit"
    fake.chat = [stream_of(empty_raw()), json_of({"error": {"code": "server_error", "message": "busy"}}, 503)]
    web = web_backend()
    reply = await post(web, body(stream=True, model="code/qwen4-max"))
    events = events_of(reply.content)
    assert events[:2] == live_part("reasoning only") and "error" in events[-2] and events[-1] == "[DONE]"
    assert web.requests == [] and code.state.fallbacks == 0


@pytest.mark.parametrize("failure", ["402", "503", "connection dropped"])
async def test_a_streamed_turn_that_fails_before_the_first_event_is_a_plain_web_turn(fake, code, failure):
    """Nothing is sent before the gateway's first event, so its failures still go to the web route as before."""
    from test_code_wiring import QUOTA

    get_settings().code_mode = "prefer"
    fake.chat = [json_of(QUOTA, 402) if failure == "402" else stream_of(b"", cut=0) if failure != "503"
                 else json_of({"error": {"code": "server_error", "message": "busy"}}, 503)]
    web = web_backend()
    reply = await post(web, body(stream=True))
    assert reply.status_code == 200 and "X-Qwen-Backend" not in reply.headers
    assert text_of(events_of(reply.content)[:-1]) == "ok" and len(web.requests) == 1
    assert last_row()["backend"] == "web" and code.state.fallbacks == 1 and code.state.empty_replies == 0


async def test_a_code_model_id_gets_its_good_retry(fake, code):
    get_settings().code_mode = "explicit"
    fake.chat = [stream_of(empty_raw()), stream_of(sse_bytes(answer_events("Fine")))]
    reply = await post(web_backend(), body(stream=False, model="code/qwen4-max"))
    assert reply.json()["choices"][0]["message"]["content"] == "Fine" and len(fake.chat_bodies) == 2
    assert code.state.empty_replies == 1 and code.state.fallbacks == 0


def test_a_new_attempt_starts_its_counts_again():
    from qwen_proxy.timing import Timing

    clock = Timing()
    clock.attempt()
    clock.tool_calls, clock.finish_reason, clock.answer_chars = 2, "stop", 5
    clock.attempt()
    assert (clock.tool_calls, clock.finish_reason, clock.answer_chars, clock.attempts) == (0, None, 0, 2)


@pytest.mark.parametrize("stream", [False, True])
async def test_prompt_cache_hits_are_recorded_and_left_out_when_missing(fake, code, stream):
    get_settings().code_mode = "prefer"
    cached = {**usage(4), "usage": {**usage(4)["usage"], "prompt_tokens_details": {"cached_tokens": 256}}}
    answer = [ROLE, chunk({"content": "Yes."}), chunk(finish="stop")]
    fake.chat = [stream_of(sse_bytes([*answer, cached])), stream_of(sse_bytes([*answer, usage(4)]))]
    await post(web_backend(), body(stream=stream))
    assert last_row()["tokens"] == {"prompt": 300, "completion": 4, "cached": 256}
    await post(web_backend(), body(stream=stream))
    assert last_row()["tokens"] == {"prompt": 300, "completion": 4}
