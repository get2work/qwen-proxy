"""The Qwen Code route wired into the real server (app._code_turn, /health.code, shutdown, RequestSummary.backend):
create_app over a FakeBackend for the web route and tests/code_fakes.py's FakeQwenCode for api.qwen.ai."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from code_fakes import TOOL_EVENTS, FakeQwenCode, json_of, sse_bytes, stream_of
from fakes import FakeBackend, FakeTransport
from qwen_proxy import captcha
from qwen_proxy.code import router
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import SPECS_BY_KEY, get_settings
from qwen_proxy.usage import USAGE

USER = [{"role": "user", "content": "hi"}]
QUOTA = {"error": {"code": "insufficient_quota", "message": "You've used up your weekly credits.",
                   "quota": {"member_type": "pro", "reset_at": 1_800_003_600}}}
INSTRUCTION = "Answer in French."
PROJECT = {"id": "p1", "name": "rt_sp", "custom_instruction": INSTRUCTION}


class WebTransport(FakeTransport):
    """The web route's transport. Like BrowserTransport it refuses every request during a hard block
    (browser._check_block); ``stall`` holds each request the way a logged-out tab being logged back in does."""

    def __init__(self) -> None:
        super().__init__(json_routes={
            ("GET", "/api/v2/projects/"): {"success": True, "data": [PROJECT]},
            ("GET", "/api/v2/projects/p1"): {"success": True, "data": PROJECT},
            ("GET", "/api/v2/projects/p1/files"): {"success": True, "data": []},
        })
        self.stall = False
        self.release = asyncio.Event()

    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        if self.stall:
            await self.release.wait()
        error = captcha.block_error()
        if error is not None:
            raise error
        return await super().fetch_json(path, payload, method=method, token=token)


def web_backend() -> FakeBackend:
    return FakeBackend(fake_transport=WebTransport())


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def code(fake, monkeypatch):
    """router.CODE on the fake, logged in, the weekly Agent limit 80 % read just now; the mode stays the default."""
    route = fake.route()
    fake.log_in(route.auth)
    monkeypatch.setattr(router, "CODE", route)
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState())
    USAGE.parts["agent"] = {"remaining_percent": 80.0, "resets_at": None, "member_type": "pro", "low": None,
                            "low_credits": None}
    USAGE.read_at, USAGE.updated_at = time.monotonic(), time.time()
    USAGE.parts_at["agent"] = USAGE.read_at
    eventlog.REQUESTS.clear()
    PROJECTS.clear()
    yield route
    await route.close()
    PROJECTS.clear()


async def post(web: FakeBackend, body: dict, **kwargs) -> httpx.Response:
    app = create_app(backend_factory=lambda: web)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
        return await client.post("/v1/chat/completions", json=body, **kwargs)


def last_row() -> dict:
    return eventlog.REQUESTS.recent()[0].as_dict()


def web_answer(reply: httpx.Response) -> str:
    assert reply.status_code == 200, reply.text
    assert "X-Qwen-Backend" not in reply.headers
    return reply.json()["choices"][0]["message"]["content"]


# -- 1. off --------------------------------------------------------------------------


async def test_off_by_default_never_touches_qwen_code_and_the_web_turn_is_unchanged(fake, code, monkeypatch):
    assert SPECS_BY_KEY["QWEN_CODE_MODE"].default == "off" and get_settings().code_mode == "off"
    loads = []
    real_load = code.auth.load
    monkeypatch.setattr(code.auth, "load", lambda *a, **k: loads.append(1) or real_load(*a, **k))
    body = {"model": "qwen4-max", "messages": USER, "tools": [{"type": "function", "function": {"name": "f"}}]}

    hooked = web_backend()
    with_hook = await post(hooked, body)
    row = last_row()

    async def no_hook(*args):
        return None

    monkeypatch.setattr(app_module, "_code_turn", no_hook)
    plain = web_backend()
    without = await post(plain, body)

    assert web_answer(with_hook) == web_answer(without) == "ok"
    strip = lambda reply: {k: v for k, v in reply.json().items() if k not in ("id", "created")}  # noqa: E731
    assert strip(with_hook) == strip(without)
    fields = lambda r: (r.model, r.messages, r.chat_type, r.reasoning_effort, r.tools, r.token, r.project_id)  # noqa: E731
    assert [fields(r) for r in hooked.requests] == [fields(r) for r in plain.requests] and len(hooked.requests) == 1
    assert fake.requests == [] and loads == [] and code.state.requests == 0
    assert (row["backend"], row["backend_reason"]) == ("web", "QWEN_CODE_MODE=off")


# -- 2. prefer -----------------------------------------------------------------------


async def test_prefer_sends_a_text_turn_to_qwen_code_and_the_web_route_sees_nothing(fake, code):
    get_settings().code_mode = "prefer"
    web = web_backend()
    raw = sse_bytes(TOOL_EVENTS)
    fake.chat = [stream_of(raw)]
    streamed = await post(web, {"model": "qwen4-max", "messages": USER, "stream": True})
    assert streamed.status_code == 200 and streamed.content == raw
    assert streamed.headers["X-Qwen-Backend"] == "code"
    row = last_row()
    assert (row["backend"], row["model_used"]) == ("code", "qwen4-max")
    assert "80% left > 20% reserve" in row["backend_reason"]
    assert row["timing"]["thinking_mode"] == "code budget 131072"

    whole = await post(web, {"model": "qwen4-max", "messages": USER})
    assert whole.json()["choices"][0]["message"]["content"] == "OK" and last_row()["backend"] == "code"
    assert web.requests == [] and web.fake_transport.calls == []
    assert len(fake.chat_bodies) == 2


# -- 3. a failure before the first byte ------------------------------------------------


@pytest.mark.parametrize("failure", ["402", "connection dropped"])
async def test_prefer_serves_a_turn_that_failed_before_any_byte_on_the_web_route(fake, code, failure):
    get_settings().code_mode = "prefer"
    fake.chat = [json_of(QUOTA, 402) if failure == "402" else stream_of(b"", cut=0)]
    web = web_backend()
    reply = await post(web, {"model": "qwen4-max", "messages": USER})
    assert web_answer(reply) == "ok" and len(web.requests) == 1 and len(fake.chat_bodies) == 1
    row = last_row()
    assert row["backend"] == "web" and "Qwen Code failed before output" in row["backend_reason"]
    assert code.state.fallbacks == 1 and code.state.last_error


# -- 4. code/<model> -------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["explicit", "prefer", "fallback"])
async def test_a_code_model_id_returns_its_errors_with_no_fallback(fake, code, mode):
    get_settings().code_mode = mode
    fake.chat = [json_of(QUOTA, 402)]
    web = web_backend()
    reply = await post(web, {"model": "code/qwen4-max", "messages": USER})
    assert reply.status_code == 429 and "weekly" in reply.json()["error"]["message"]
    assert "Retry-After" in reply.headers
    assert web.requests == [] and web.fake_transport.calls == [] and code.state.fallbacks == 0
    assert last_row()["backend"] == "code"


async def test_a_code_model_id_is_refused_while_the_route_is_off(fake, code):
    web = web_backend()
    reply = await post(web, {"model": "code/qwen4-max", "messages": USER})
    assert reply.status_code == 400 and "QWEN_CODE_MODE=off" in reply.json()["error"]["message"]
    assert web.requests == [] and fake.requests == []


# -- 5. what stays on the web route --------------------------------------------------


@pytest.mark.parametrize(("body", "why"), [
    ({"model": "qwen4-max-search", "messages": USER}, "chat type search"),
    ({"model": "qwen4-max", "messages": [{"role": "user", "content": [
        {"type": "text", "text": "what is it?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}, "images"),
])
async def test_a_chat_type_suffix_or_an_image_stays_on_the_web_route_in_prefer(fake, code, body, why):
    get_settings().code_mode = "prefer"
    web = web_backend()
    reply = await post(web, body)
    assert reply.status_code == 200 and "X-Qwen-Backend" not in reply.headers and len(web.requests) == 1
    assert fake.chat_bodies == []
    row = last_row()
    assert row["backend"] == "web" and why in row["backend_reason"]


# -- 6. fallback ---------------------------------------------------------------------


async def test_fallback_uses_qwen_code_only_while_the_web_route_has_a_captcha_or_a_block(fake, code):
    get_settings().code_mode = "fallback"
    web = web_backend()
    assert web_answer(await post(web, {"model": "qwen4-max", "messages": USER})) == "ok"
    assert "web route is up" in last_row()["backend_reason"] and fake.chat_bodies == []

    captcha.CAPTCHA.begin()
    pending = await post(web, {"model": "qwen4-max", "messages": USER})
    assert pending.headers["X-Qwen-Backend"] == "code" and "web route down" in last_row()["backend_reason"]
    captcha.CAPTCHA.end("solved")

    captcha.CAPTCHA.block(300, "300")
    blocked = await post(web, {"model": "qwen4-max", "messages": USER})
    assert blocked.headers["X-Qwen-Backend"] == "code"
    captcha.CAPTCHA.unblock()

    assert web_answer(await post(web, {"model": "qwen4-max", "messages": USER})) == "ok"
    assert len(web.requests) == 2 and len(fake.chat_bodies) == 2


# -- the code route never waits on the web route's login or project lookup -------------


async def test_a_project_turn_reaches_qwen_code_during_a_hard_block(fake, code):
    """The web route's project lookup would answer 503 qwen_blocked here; it is not asked at all."""
    settings = get_settings()
    settings.code_mode, settings.project = "fallback", "rt_sp"
    web = web_backend()
    captcha.CAPTCHA.block(300, "300")
    reply = await post(web, {"model": "qwen4-max", "messages": USER})
    assert reply.status_code == 200, reply.text
    assert reply.headers["X-Qwen-Backend"] == "code"
    assert web.requests == [] and web.fake_transport.calls == []
    assert fake.chat_bodies[0]["messages"] == USER
    assert "without the project's instruction: the web route has a captcha or a block" in last_row()["backend_reason"]


async def test_a_project_turn_does_not_wait_for_a_logged_out_tab(fake, code, monkeypatch):
    settings = get_settings()
    settings.code_mode, settings.project = "prefer", "rt_sp"
    monkeypatch.setattr(router, "PROJECT_SECONDS", 0.2)
    web = web_backend()
    web.fake_transport.stall = True
    try:
        reply = await asyncio.wait_for(post(web, {"model": "qwen4-max", "messages": USER}), 5)
    except asyncio.TimeoutError:
        web.fake_transport.release.set()
        pytest.fail("the Qwen Code turn waited for the web route's project lookup")
    assert reply.headers["X-Qwen-Backend"] == "code"
    assert fake.chat_bodies[0]["messages"] == USER and web.requests == []
    assert "no answer from the web route within 0.2 s" in last_row()["backend_reason"]

    web.fake_transport.stall = False
    web.fake_transport.release.set()  # the lookup goes on in the background and fills the caches
    for _ in range(50):
        if PROJECTS.id_of("rt_sp"):
            break
        await asyncio.sleep(0.01)
    assert PROJECTS.id_of("rt_sp") == "p1"


async def test_with_the_web_route_up_the_projects_instruction_is_carried(fake, code):
    settings = get_settings()
    settings.code_mode, settings.project = "prefer", "rt_sp"
    web = web_backend()
    reply = await post(web, {"model": "qwen4-max", "messages": USER})
    assert reply.headers["X-Qwen-Backend"] == "code" and web.requests == []
    marked = [{"type": "text", "text": INSTRUCTION, "cache_control": {"type": "ephemeral"}}]  # test_code_cache.py
    assert fake.chat_bodies[0]["messages"] == [{"role": "system", "content": marked}, *USER]
    row = last_row()
    assert row["project"] == "rt_sp" and "without" not in row["backend_reason"]


# -- 7. /health and shutdown -----------------------------------------------------------


async def test_health_has_the_code_part_and_never_a_token(fake, code):
    get_settings().code_mode = "prefer"
    web = web_backend()
    await post(web, {"model": "qwen4-max", "messages": USER})
    app = create_app(backend_factory=lambda: web)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
        health = (await client.get("/health")).json()
    part = health["code"]
    assert (part["mode"], part["logged_in"], part["plan"], part["reserve"], part["remaining_pct"], part["requests"]) \
        == ("prefer", True, "pro", 20, 80.0, 1)
    text = json.dumps(health)
    assert "SECRET" not in text and not any(token in text for token in fake.issued)


async def test_the_health_fallback_has_the_same_keys_as_the_snapshot(fake, code, monkeypatch):
    keys = set(code.snapshot())

    def broken():
        raise RuntimeError("no snapshot")

    monkeypatch.setattr(code, "snapshot", broken)
    app = create_app(backend_factory=web_backend)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
        part = (await client.get("/health")).json()["code"]
    assert set(part) == keys and part["mode"] == "off"


def test_shutdown_closes_the_qwen_code_route(monkeypatch):
    closed = []

    class Route:
        def clear(self):
            pass

        def snapshot(self):
            return {}

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(router, "CODE", Route())
    with TestClient(create_app(backend_factory=lambda: FakeBackend()), base_url="http://127.0.0.1:8090") as client:
        assert client.get("/health").status_code == 200 and closed == []
    assert closed == [True]
