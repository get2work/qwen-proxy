"""Which turns go to Qwen Code (code/router.py), served through a FastAPI app wired like the app.py hook, against
a local fake api.qwen.ai."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import types

import httpx
import pytest
from aiohttp import web
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from code_fakes import TOOL_EVENTS, FakeQwenCode, FakeTime, answer, answer_events, json_of, sse_bytes, stream_of
from fakes import FakeTransport
from qwen_proxy import captcha
from qwen_proxy.code import router, snapshot
from qwen_proxy.code.auth import CodeAuth
from qwen_proxy.code.backend import CodeBackend, CodeQuotaExhausted
from qwen_proxy.code.router import CodeRoute, UseWeb, inject_instruction, should_use_code
from qwen_proxy.errors import InvalidRequest
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server import eventlog
from qwen_proxy.server.errors import install_handlers
from qwen_proxy.settings import get_settings
from qwen_proxy.usage import USAGE

USER = [{"role": "user", "content": "hi"}]
QUOTA = {"error": {"code": "insufficient_quota", "message": "You've used up your weekly credits.",
                   "quota": {"member_type": "pro", "reset_at": 1_800_003_600}}}


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def code(fake, monkeypatch):
    """router.CODE on the fake, logged in, mode prefer, weekly limit 100 % read just now, on a fake wall clock."""
    wall = FakeTime()
    auth = CodeAuth(base=fake.url(), clock=wall, sleep=wall.sleep)
    route = CodeRoute(auth, CodeBackend(auth, base=fake.url() + "/compatible-mode/v1"), wall=wall)
    route.wall = wall
    fake.log_in(auth)
    monkeypatch.setattr(router, "CODE", route)
    settings = get_settings()
    settings.code_mode = "prefer"
    set_left(100.0)
    eventlog.REQUESTS.clear()
    PROJECTS.clear()
    yield route
    await route.close()
    PROJECTS.clear()


def set_left(percent: float | None) -> None:
    USAGE.parts["agent"] = {"remaining_percent": percent, "resets_at": None, "member_type": "pro", "low": None,
                            "low_credits": None}
    USAGE.read_at = USAGE.parts_at["agent"] = time.monotonic()
    USAGE.updated_at = time.time()


def app_with_hook(transport=None, project_id=None) -> FastAPI:
    """The app.py hook: after the project is resolved, Qwen Code first; None means the web route goes on."""
    app = FastAPI()
    install_handlers(app)
    app.add_middleware(eventlog.RequestRecorder)

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        served = await router.CODE.serve(body, project_id=project_id, transport=transport, token=None,
                                         request=request)
        if served is not None:
            return served
        return JSONResponse({"web": True}, headers={"X-Qwen-Backend": "web"})

    return app


async def post(app: FastAPI, body: dict) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        return await client.post("/v1/chat/completions", json=body)


# -- deciding ------------------------------------------------------------------------


@pytest.mark.parametrize(("body", "backend", "why"), [
    ({"model": "qwen4-max"}, "code", "100% left > 20% reserve"),
    ({"model": "qwen4-max-thinking"}, "code", "reserve"),
    ({"model": "qwen4-max-fast@rt_sp"}, "code", "reserve"),   # a project is carried (its instruction)
    ({"model": "QWEN3.8-flash"}, "code", "reserve"),
    ({"model": "qwen4-max-search"}, "web", "chat type search"),
    ({"model": "qwen4-max-deep-research"}, "web", "deep_research"),
    ({"model": "qwen4-max-web-dev"}, "web", "web_dev"),
    ({"model": "qwen4-max-artifacts"}, "web", "artifacts"),
    ({"model": "qwen4-max-slides"}, "web", "slides"),
    ({"model": "qwen4-max-image"}, "web", "t2i"),
    ({"model": "qwen4-max-video"}, "web", "t2v"),
    ({"model": "qwen4-max", "chat_type": "search"}, "web", "chat type search"),
    ({"model": "qwen4-max", "files": [{"id": "f"}]}, "web", "uploaded files"),
    ({"model": "qwen4-max", "conversation_id": "c1"}, "web", "conversation_id"),
    ({"model": "qwen4-max", "messages": [{"role": "user", "content": [
        {"type": "text", "text": "what is it?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}, "web", "images"),
    ({"model": "qwen3.7-plus"}, "web", "not in QWEN_CODE_MODELS"),
])
async def test_what_goes_to_qwen_code(code, body, backend, why):
    route = code.decide({"messages": USER, **body})
    assert route.backend == backend and why in route.reason


@pytest.mark.parametrize(("left", "reserve", "backend"), [
    (21.0, 20, "code"), (20.0, 20, "web"), (5.0, 20, "web"), (51.0, 50, "code"), (50.0, 50, "web"), (None, 20, "web"),
])
async def test_the_reserve_is_kept(code, left, reserve, backend):
    set_left(left)
    get_settings().code_reserve = reserve
    use, why = should_use_code({"model": "qwen4-max", "messages": USER})
    assert use is (backend == "code"), why


async def test_modes(code, monkeypatch):
    body = {"model": "qwen4-max", "messages": USER}
    for mode in ("off", "explicit"):
        get_settings().code_mode = mode
        assert code.decide(body).backend == "web"
    get_settings().code_mode = "fallback"
    assert code.decide(body).reason == "the web route is up (QWEN_CODE_MODE=fallback)"
    monkeypatch.setattr(captcha, "CAPTCHA", types.SimpleNamespace(pending=True))
    monkeypatch.setattr(captcha, "block_error", lambda: None)
    assert code.decide(body).backend == "code"
    monkeypatch.setattr(captcha, "CAPTCHA", types.SimpleNamespace(pending=False))
    monkeypatch.setattr(captcha, "block_error", lambda: object())
    assert code.decide(body).backend == "code"


async def test_not_logged_in_goes_to_the_web(code):
    code.auth.clear()
    assert code.decide({"model": "qwen4-max", "messages": USER}).reason == "not logged in to Qwen Code"


async def test_the_code_prefix_always_goes_to_qwen_code(code):
    get_settings().code_mode = "explicit"
    set_left(1.0)
    code.state.exhausted_until = code.wall() + 999
    route = code.decide({"model": "code/qwen4-max-thinking@rt_sp", "messages": USER})
    assert (route.backend, route.model, route.explicit) == ("code", "qwen4-max", True)
    with pytest.raises(InvalidRequest, match="chat type search"):
        code.decide({"model": "code/qwen4-max-search", "messages": USER})
    get_settings().code_mode = "off"
    with pytest.raises(InvalidRequest, match="QWEN_CODE_MODE=off"):
        code.decide({"model": "code/qwen4-max", "messages": USER})


async def test_code_prefix_errors_reach_the_client(fake, code):
    get_settings().code_mode = "explicit"
    fake.chat = [json_of(QUOTA, 402)]
    response = await post(app_with_hook(), {"model": "code/qwen4-max", "messages": USER})
    assert response.status_code == 429 and response.json()["error"]["code"] == "insufficient_quota"
    assert response.headers["Retry-After"] and code.state.fallbacks == 0


# -- 402 and 429 -------------------------------------------------------------------------


async def test_a_402_sends_turns_to_the_web_until_reset_at(fake, code):
    fake.chat = [json_of(QUOTA, 402)]
    body = {"model": "qwen4-max", "messages": USER}
    first = await post(app_with_hook(), body)
    assert first.json() == {"web": True}  # nothing had reached the client: the turn went to the web route
    assert code.state.exhausted_until == 1_800_003_600 and code.state.fallbacks == 1
    asked = len(fake.chat_bodies)
    second = await post(app_with_hook(), body)
    assert second.json() == {"web": True} and len(fake.chat_bodies) == asked  # not even tried
    assert "used up until" in code.decide(body).reason
    code.wall.now = 1_800_003_600
    assert code.decide(body).backend == "code"
    third = await post(app_with_hook(), {**body, "stream": False})
    assert third.headers["X-Qwen-Backend"] == "code"


async def test_a_429_cools_down(fake, code):
    fake.chat = [json_of({"error": {"code": "rate_limit_exceeded", "message": "slow"}}, 429, {"Retry-After": "30"})]
    body = {"model": "qwen4-max", "messages": USER}
    assert (await post(app_with_hook(), body)).json() == {"web": True}
    assert "rate-limited" in code.decide(body).reason
    code.wall.now += 31
    assert code.decide(body).backend == "code"


# -- serving -----------------------------------------------------------------------------


async def test_streamed_turns_pass_through_byte_for_byte(fake, code):
    raw = sse_bytes(TOOL_EVENTS)
    fake.chat = [stream_of(raw, pieces=13)]
    tools = [{"type": "function", "function": {"name": "get_time", "parameters": {"type": "object"}}}]
    response = await post(app_with_hook(), {"model": "qwen4-max-thinking", "messages": USER, "stream": True,
                                            "tools": tools, "tool_choice": "required"})
    assert response.status_code == 200 and response.content == raw
    assert response.headers["X-Qwen-Backend"] == "code" and response.headers["X-Qwen-Model"] == "qwen4-max"
    sent = fake.chat_bodies[0]
    assert sent["model"] == "qwen4-max" and sent["tools"] == tools and sent["tool_choice"] == "required"
    assert (sent["enable_thinking"], sent["thinking_budget"]) == (True, 131072)
    summary = eventlog.REQUESTS.recent()[0]
    assert summary.backend == "code" and "reserve" in summary.backend_reason
    assert summary.timing.attempts == 1 and summary.timing.thinking == "code budget 131072"
    assert summary.timing.answered is not None and summary.tokens == {"prompt": 12, "completion": 7}


async def test_an_error_after_the_first_byte_ends_the_stream_with_an_error_event(fake, code):
    raw = sse_bytes(TOOL_EVENTS)
    first = raw.index(b"\n\n") + 2
    fake.chat = [stream_of(raw, pieces=1, cut=first + 25)]
    response = await post(app_with_hook(), {"model": "qwen4-max", "messages": USER, "stream": True})
    assert response.status_code == 200 and response.content.startswith(raw[:first])
    frames = response.content[first:].decode().split("\n\n")
    assert json.loads(frames[0][len("data: "):])["error"]["code"] == "upstream_error"
    assert frames[1] == "data: [DONE]" and code.state.fallbacks == 0  # no second answer from the web route


async def test_a_failure_before_any_byte_goes_back_to_the_web(fake, code):
    fake.chat = [json_of({"error": {"code": "overloaded", "message": "busy"}}, 503)]
    response = await post(app_with_hook(), {"model": "qwen4-max", "messages": USER, "stream": True})
    assert response.json() == {"web": True}
    summary = eventlog.REQUESTS.recent()[0]
    assert summary.backend == "web" and "before output" in summary.backend_reason
    assert code.state.fallbacks == 1 and "busy" in code.state.last_error


async def test_run_raises_the_typed_fall_back_signal(fake, code):
    fake.chat = [json_of({"error": {"code": "overloaded", "message": "busy"}}, 500)]
    route = code.decide({"model": "qwen4-max", "messages": USER})
    with pytest.raises(UseWeb) as caught:
        await code.run({"model": "qwen4-max", "messages": USER}, route)
    assert caught.value.http_status == 502 and caught.value.cause.status == 500


async def test_reasoning_off_is_honoured_without_a_stream(fake, code):
    get_settings().reasoning = False
    response = await post(app_with_hook(), {"model": "qwen3.8-flash-fast", "messages": USER, "max_tokens": 16})
    expected = answer()
    del expected["choices"][0]["message"]["reasoning_content"]
    assert response.json() == expected
    assert fake.chat_bodies[0]["enable_thinking"] is False and "thinking_budget" not in fake.chat_bodies[0]


# -- projects ----------------------------------------------------------------------------


def project_transport(instruction: str, files: int) -> FakeTransport:
    return FakeTransport(json_routes={
        ("GET", "/api/v2/projects/p1"): {"success": True, "data": {"id": "p1", "name": "rt_sp",
                                                                    "custom_instruction": instruction}},
        ("GET", "/api/v2/projects/p1/files"): {"success": True, "data": [{"id": f"f{i}"} for i in range(files)]},
    })


async def test_a_projects_instruction_is_put_in_front_of_the_system_message(fake, code, caplog):
    caplog.set_level(logging.INFO)
    transport = project_transport("Always answer in French.", 2)
    app = app_with_hook(transport, project_id="p1")
    messages = [{"role": "system", "content": "You are an agent."}, *USER]
    for _ in range(2):
        response = await post(app, {"model": "qwen4-max@rt_sp", "messages": messages})
        assert response.headers["X-Qwen-Backend"] == "code"
    for sent in fake.chat_bodies:
        assert sent["messages"][0] == {"role": "system", "content": [  # with the cache marker: test_code_cache.py
            {"type": "text", "text": "Always answer in French.\n\nYou are an agent.", "cache_control": {"type": "ephemeral"}}]}
        assert sent["messages"][1:] == USER
    assert len(transport.called("fetch_json")) == 2  # project + files, read once (cached)
    noted = [r for r in caplog.records if "files are not carried" in r.getMessage()]
    assert len(noted) == 1 and noted[0].levelno == logging.INFO and "(2)" in noted[0].getMessage()


def test_without_a_system_message_the_instruction_becomes_one():
    assert inject_instruction(USER, "Be brief.") == [{"role": "system", "content": "Be brief."}, *USER]
    parts = [{"role": "developer", "content": [{"type": "text", "text": "x"}]}]
    assert inject_instruction(parts, "Be brief.")[0]["content"][0] == {"type": "text", "text": "Be brief."}


async def test_an_unreadable_project_goes_to_the_web(fake, code):
    response = await post(app_with_hook(FakeTransport(), project_id="p1"), {"model": "qwen4-max@x", "messages": USER})
    assert response.json() == {"web": True} and not fake.chat_bodies


# -- the weekly %, the snapshot, secrets -----------------------------------------------------------


async def test_a_stale_weekly_percent_is_read_again_once_in_the_background(code, monkeypatch):
    reads = []

    async def read(transport, token=None, *, refresh=False):
        reads.append(refresh)

    monkeypatch.setattr(USAGE, "read", read)
    USAGE.read_at = time.monotonic() - router.USAGE_MAX_AGE - 1
    body = {"model": "qwen4-max", "messages": USER}
    assert code.decide(body, transport=FakeTransport()).backend == "code"  # the last value decides meanwhile
    code.decide(body, transport=FakeTransport())
    await code._usage_task
    assert reads == [True]
    USAGE.read_at = time.monotonic()
    code.decide(body, transport=FakeTransport())
    assert reads == [True]


async def test_snapshot_says_what_the_dashboard_needs(fake, code):
    get_settings().code_reserve = 30
    fake.chat = [json_of(QUOTA, 402)]
    await post(app_with_hook(), {"model": "qwen4-max", "messages": USER})
    shot = snapshot()
    assert {k: shot[k] for k in ("mode", "logged_in", "plan", "reserve", "remaining_pct", "requests", "fallbacks")} == {
        "mode": "prefer", "logged_in": True, "plan": "pro", "reserve": 30, "remaining_pct": 100.0, "requests": 1,
        "fallbacks": 1}
    assert shot["exhausted_until"] and "weekly credits" in shot["last_error"]
    assert router.CODE.model_ids() == ["code/qwen4-max", "code/qwen3.8-max", "code/qwen3.8-flash"]


async def test_no_token_reaches_a_log_line_or_an_answer(fake, code, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    eventlog.LOGS.clear()
    eventlog.install()
    try:
        clock = FakeTime()
        auth = fake.auth(clock=clock, sleep=clock.sleep)
        fake.device_answers = [(400, {"error": "slow_down"})]
        await auth.login(lambda device: None)
        await auth.refresh()
        await auth.close()
        fake.access.clear()  # 401 -> refresh -> retry
        bodies = []
        for script in ([], [json_of(QUOTA, 402)], [stream_of(sse_bytes(TOOL_EVENTS), cut=40)]):
            code.state.clear()
            fake.chat = list(script)
            for stream in (False, True):
                bodies.append((await post(app_with_hook(), {"model": "qwen4-max", "messages": USER,
                                                            "stream": stream})).text)
        bodies.append(json.dumps(snapshot()) + json.dumps(code.auth.status()) + repr(code.auth.load()))
        fake.refresh_ok = set()
        code.wall.now += 10_000
        with pytest.raises(Exception):
            await code.auth.access_token()
    finally:
        eventlog.uninstall()
    seen = caplog.text + "".join(bodies) + capsys.readouterr().out + "".join(
        line.message for line in eventlog.LOGS.since(0)[0])
    assert fake.refreshes >= 2 and len(fake.issued) >= 6
    leaked = [token for token in fake.issued if token in seen]
    assert not leaked, f"{len(leaked)} token(s) found in logs or answers"
    assert "dev-SECRET-1" not in seen


# -- a weekly % too old to trust ----------------------------------------------------------------


def age_reading(seconds: float) -> None:
    USAGE.parts_at["agent"] = time.monotonic() - seconds


class LoggedOutTab:
    """The web route logged out: every usage read fails, so the last weekly % stays as it was."""

    kind = "browser"

    async def fetch_entitlement(self, *args, **kwargs):
        raise AssertionError("not reached while logged out")

    async def logged_in(self, *, relogin=False):
        return False


async def test_a_weekly_percent_whose_reads_keep_failing_goes_stale(code):
    """3 days old, 60 % left, every read since failed: prefer must not keep spending past the reserve."""
    set_left(60.0)
    age_reading(3 * 86400)
    USAGE.read_at = time.monotonic() - 3 * 86400
    body = {"model": "qwen4-max", "messages": USER}
    first = code.decide(body, transport=LoggedOutTab())
    await code._usage_task
    second = code.decide(body, transport=LoggedOutTab())
    assert USAGE.reads == 1 and USAGE.available is False and router.remaining_pct() == 60.0
    assert (first.backend, second.backend) == ("web", "web") and second.reason.startswith("usage unknown")
    assert snapshot()["remaining_pct_age_s"] >= 3 * 86400


@pytest.mark.parametrize(("age", "backend"), [(router.PCT_MAX_AGE - 5, "code"), (router.PCT_MAX_AGE + 5, "web")])
async def test_prefer_trusts_the_weekly_percent_for_30_minutes(code, age, backend):
    set_left(90.0)
    age_reading(age)
    assert code.decide({"model": "qwen4-max", "messages": USER}).backend == backend


async def test_fallback_without_a_fresh_percent_uses_qwen_code_and_warns_once_per_stale_period(code, monkeypatch,
                                                                                                 caplog):
    caplog.set_level(logging.WARNING)
    get_settings().code_mode = "fallback"
    monkeypatch.setattr(captcha, "block_error", lambda: object())  # the web route is down anyway
    body = {"model": "qwen4-max", "messages": USER}

    def warnings() -> int:
        return sum("without a fresh weekly %" in r.getMessage() for r in caplog.records)

    set_left(5.0)  # below the reserve, but too old to know
    age_reading(router.PCT_MAX_AGE + 1)
    for _ in range(3):
        route = code.decide(body)
        assert route.backend == "code" and "reserve is not enforced" in route.reason
    assert warnings() == 1
    set_left(5.0)  # a fresh reading: the reserve holds again
    assert code.decide(body).backend == "web" and warnings() == 1
    age_reading(router.PCT_MAX_AGE + 1)
    assert code.decide(body).backend == "code" and warnings() == 2  # a new stale period


async def test_a_code_model_id_ignores_the_weekly_percent(code):
    USAGE.clear()
    assert code.decide({"model": "code/qwen4-max", "messages": USER}).backend == "code"


async def test_the_snapshot_says_how_old_the_weekly_percent_is(code):
    assert snapshot()["remaining_pct_age_s"] == 0
    age_reading(125)
    assert snapshot()["remaining_pct_age_s"] == 125
    USAGE.clear()
    assert snapshot()["remaining_pct_age_s"] is None


async def test_a_good_usage_read_stamps_the_agent_part(monkeypatch):
    async def part(transport, token, name, params):
        if name == "agent":
            return {"remaining_percent": 42.0}
        raise RuntimeError("nope")

    async def params(transport):
        return {}

    async def available(transport, token):
        return None

    monkeypatch.setattr(USAGE, "_part", part)
    monkeypatch.setattr(USAGE, "_params", params)
    monkeypatch.setattr(USAGE, "_unavailable", available)
    USAGE.clear()
    await USAGE._read(FakeTransport(), "token")
    assert USAGE.part_age("agent") is not None and USAGE.part_age("agent") < 5 and USAGE.part_age("credits") is None


# -- 402 without a usable reset_at -------------------------------------------------------------


@pytest.mark.parametrize("reset_at", [None, "past"])
async def test_a_402_without_a_future_reset_at_still_marks_the_route(code, reset_at):
    now = code.wall()
    code.state.note_failure(CodeQuotaExhausted("402", reset_at=now - 10 if reset_at == "past" else None))
    assert code.state.exhausted() and code.state.exhausted_until == now + router.UNKNOWN_RESET
    assert code.decide({"model": "qwen4-max", "messages": USER}).backend == "web"


async def test_a_402_with_an_unparsable_reset_at_through_the_gateway(fake, code):
    fake.chat = [json_of({"error": {"code": "insufficient_quota", "message": "used up",
                                    "quota": {"reset_at": "next week"}}}, 402)]
    assert (await post(app_with_hook(), {"model": "qwen4-max", "messages": USER})).json() == {"web": True}
    assert code.state.exhausted_until == code.wall() + router.UNKNOWN_RESET


# -- a non-streamed turn is streamed from the gateway ------------------------------------------

FRAGMENTED = [
    {"id": "c3", "created": 1_800_000_001, "model": "qwen4-max", "object": "chat.completion.chunk",
     "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "Two "}, "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"reasoning_content": "lookups."}, "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"content": "Checking."}, "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call_a", "type": "function", "function": {"name": "get_time", "arguments": ""}}]},
        "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "function": {"arguments": "{\"tz\": "}}]}, "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 1, "id": "call_b", "type": "function", "function": {"name": "get_weather", "arguments": "{\"ci"}}]},
        "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "function": {"arguments": "\"UTC\"}"}}, {"index": 1, "function": {"arguments": "ty\": \"Oslo\"}"}}]},
        "finish_reason": None}]},
    {"id": "c3", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    {"id": "c3", "choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}},
]


async def test_a_non_streamed_turn_is_assembled_from_the_gateways_stream(fake, code):
    fake.chat = [stream_of(sse_bytes(FRAGMENTED), pieces=17)]
    response = await post(app_with_hook(), {"model": "qwen4-max", "messages": USER, "stream": False, "tools": [
        {"type": "function", "function": {"name": "get_time"}}]})
    assert response.status_code == 200 and response.headers["X-Qwen-Backend"] == "code"
    assert response.json() == {
        "id": "c3", "object": "chat.completion", "created": 1_800_000_001, "model": "qwen4-max",
        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": "Checking.", "reasoning_content": "Two lookups.", "tool_calls": [
                {"id": "call_a", "type": "function", "function": {"name": "get_time", "arguments": "{\"tz\": \"UTC\"}"}},
                {"id": "call_b", "type": "function",
                 "function": {"name": "get_weather", "arguments": "{\"city\": \"Oslo\"}"}}]}}],
        "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}}
    sent = fake.chat_bodies[0]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    summary = eventlog.REQUESTS.recent()[0]
    assert summary.tokens == {"prompt": 30, "completion": 20} and summary.timing.answered is not None


async def test_a_non_streamed_answer_is_the_gateways_answer(fake, code):
    fake.chat = [stream_of(sse_bytes(answer_events("Hello")))]
    response = await post(app_with_hook(), {"model": "qwen3.8-flash", "messages": USER})
    assert response.json() == answer("Hello")


async def test_a_non_streamed_turn_that_breaks_after_the_first_event_is_not_run_on_the_web(fake, code):
    raw = sse_bytes(TOOL_EVENTS)
    first = raw.index(b"\n\n") + 2
    fake.chat = [stream_of(raw, pieces=1, cut=first + 25)]
    response = await post(app_with_hook(), {"model": "qwen4-max", "messages": USER})
    assert response.status_code == 502 and response.json() != {"web": True}
    assert code.state.fallbacks == 0 and "broke" in code.state.last_error and len(fake.chat_bodies) == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_a_later_error_event_marks_the_route(fake, code, stream):
    """A 402 that arrives as an event after the first one: the client sees the error, the route is marked used up."""
    late = {"error": {"code": "insufficient_quota", "message": "used up mid-turn", "quota": {"reset_at": 1_800_009_000}}}
    raw = sse_bytes(TOOL_EVENTS[:2]).removesuffix(b"data: [DONE]\n\n") + b"data:" + json.dumps(late).encode() + b"\n\n"
    fake.chat = [stream_of(raw, pieces=40)]  # small slices: the first event alone is read before anything is out
    response = await post(app_with_hook(), {"model": "qwen4-max", "messages": USER, "stream": stream})
    if stream:
        assert response.status_code == 200 and response.content == raw + b"data: [DONE]\n\n"  # relayed as it came
    else:
        assert response.status_code == 429 and response.json()["error"]["code"] == "insufficient_quota"
    assert code.state.exhausted_until == 1_800_009_000 and code.state.fallbacks == 0
    assert "used up until" in code.decide({"model": "qwen4-max", "messages": USER}).reason


def held_open(first: bytes, started: asyncio.Event, closed: asyncio.Event):
    """A gateway still thinking: the first event, then keep-alive comments until the proxy hangs up."""

    async def handler(request: web.Request, body: dict) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(first)
        started.set()
        try:
            for _ in range(500):
                await asyncio.sleep(0.01)
                await response.write(b": thinking\n\n")
        except (ConnectionError, asyncio.CancelledError):
            closed.set()
            raise
        return response

    return handler


async def call_then_leave(app: FastAPI, body: dict, leave: asyncio.Event) -> list[dict]:
    """One ASGI request whose client disconnects when ``leave`` is set."""
    sent: list[dict] = []
    incoming = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]

    async def receive() -> dict:
        if incoming:
            return incoming.pop(0)
        await leave.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions", "query_string": b"",
             "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 80), "root_path": ""}
    await app(scope, receive, send)
    return sent


async def test_a_non_streamed_turn_stops_when_its_client_disconnects(fake, code):
    started, closed, leave = asyncio.Event(), asyncio.Event(), asyncio.Event()
    fake.chat = [held_open(sse_bytes(TOOL_EVENTS[:1]).removesuffix(b"data: [DONE]\n\n"), started, closed)]
    call = asyncio.ensure_future(call_then_leave(app_with_hook(), {"model": "qwen4-max", "messages": USER}, leave))
    await asyncio.wait_for(started.wait(), 5)
    leave.set()
    sent = await asyncio.wait_for(call, 3)  # not the 5 s the gateway would go on for
    await asyncio.wait_for(closed.wait(), 3)  # the gateway stream was dropped
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert b'"web"' not in body and code.state.fallbacks == 0 and code.state.last_error is None
    assert fake.chat_bodies[0]["stream"] is True
