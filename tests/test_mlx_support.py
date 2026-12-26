"""MLX lifespan and wire contract. Only an ephemeral loopback fake, never an install or a user server."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from qwen_proxy import mlx_managed, mlx_support
from qwen_proxy.mcp.http import endpoint_url
from qwen_proxy.mlx_support import MLX, MLX_HEADER
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings

SMALL = "mlx-community/Qwen3.5-4B-4bit"
LARGE = "mlx-community/Qwen3.5-9B-4bit"
PROMPT = 'Repair: {"A" "B"}'
ANSWER = '{"A": "B"}'
OFF = {
    "mode": "off", "state": "off", "model": SMALL, "version": None, "attempts": 0, "repaired": 0,
    "rejected": 0, "last_ms": None, "error": None, "auto_update": False, "review": "off", "reviews": 0,
    "flagged": 0, "last_verdict": None,
}


class Worker:
    def __init__(self):
        self.version = "0.4.1"
        self.step = None
        self.started = asyncio.Event()
        self.ready = asyncio.Event()
        self.generating = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.starts = self.closes = 0
        self.prompts = []
        self.fail = False

    async def start(self, *, upgrade_deadline):
        self.starts += 1
        self.started.set()
        if self.fail:
            raise RuntimeError("SECRET setup path")
        try:
            await self.ready.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def complete(self, prompt):
        self.prompts.append(prompt)
        self.generating.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        if self.fail:
            raise RuntimeError("SECRET generation failure " + prompt)
        return ANSWER

    async def close(self):
        self.closes += 1
        if self.fail:
            raise RuntimeError("SECRET cleanup failure")


@pytest.fixture(autouse=True)
async def worker(monkeypatch):
    fake = Worker()
    fake.configs = []

    def make(model, auto_update):
        fake.configs.append((model, auto_update))
        return fake

    monkeypatch.setattr(mlx_managed, "ManagedMLX", make)
    assert MLX.snapshot() == OFF
    yield fake
    await MLX.close()


async def wait_state(state):
    async def wait():
        while MLX.snapshot()["state"] != state:
            await asyncio.sleep(0)

    await asyncio.wait_for(wait(), 2)


def proxy(settings):
    set_settings(settings)
    return create_app(backend_factory=lambda: pytest.fail("shouldn't need the Qwen backend"))


async def health(app, settings):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"http://127.0.0.1:{settings.port}",
                                 trust_env=False) as client:
        direct = (await client.get("/health")).json()
        dashboard = (await client.get("/ui/api/status")).json()["health"]
    for body in (direct, dashboard):
        assert body["mlx"] == MLX.snapshot()
        assert body["mcp_url"] == endpoint_url(settings)
    return direct["mlx"]


@pytest.fixture
async def server():
    requests = []
    replies = []

    async def handle(request):
        requests.append((request.method, request.path_qs, request.headers, await request.json()))
        if replies:
            response = replies.pop(0)
            if isinstance(response, asyncio.Event):
                await response.wait()
            else:
                return response
        return web.json_response({"choices": [{"message": {"role": "assistant", "content": ANSWER},
                                               "finish_reason": "stop"}]})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    async with TestServer(app, host="127.0.0.1", port=0) as local:
        yield local.port, requests, replies


async def test_off_and_self_port_never_call_or_install(server, worker):
    port, requests, _ = server
    for mode in ("off", "external"):
        settings = Settings(browser=False, port=port, mlx_port=port, mlx_mode=mode)
        app = proxy(settings)
        async with app.router.lifespan_context(app):
            status = await health(app, settings)
            assert await MLX.suggest(PROMPT) is None
            if mode == "off":
                assert status == OFF
            else:
                assert status["state"] == "unavailable" and "port" in status["error"]
            assert MLX.snapshot() == status
    assert not worker.configs and not requests


async def test_external_one_text_message_and_no_get_side_effects(server, worker, monkeypatch):
    port, requests, _ = server
    # Even the proxy trap points to this fake, never a real listener.
    monkeypatch.setenv("http_proxy", f"http://user:SECRET@127.0.0.1:{port}")
    monkeypatch.setenv("no_proxy", "unrelated.invalid")
    settings = Settings(browser=False, api_key="SECRET", mlx_mode="external", mlx_port=port,
                        public_url="https://example.invalid", mlx_auto_update=True)
    app = proxy(settings)
    async with app.router.lifespan_context(app):
        assert (await health(app, settings))["state"] == "ready"
        assert await MLX.suggest("SECRET", review=True) is None
        for skip in ("", " " * 3, "x" * 20000, [{"image": "SECRET"}]):
            assert await MLX.suggest(skip) is None
        assert not requests
        for accepted in (True, False):
            assert await MLX.suggest(PROMPT) == ANSWER
            MLX.record(accepted)
        status = await health(app, settings)
        assert status == {**OFF, "mode": "external", "state": "ready", "attempts": 2, "repaired": 1,
                          "rejected": 1, "last_ms": status["last_ms"]}
        assert isinstance(status["last_ms"], int) and status["last_ms"] >= 0
        status["state"] = "off"
        assert MLX.snapshot()["state"] == "ready"
    assert not worker.configs and len(requests) == 2
    for method, path, headers, body in requests:
        assert (method, path, headers["Host"]) == ("POST", "/v1/chat/completions", f"127.0.0.1:{port}")
        assert all(name not in headers for name in ("Authorization", "X-API-Key", "Cookie", "Proxy-Authorization"))
        assert body == {"model": SMALL, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": 256,
                        "temperature": 0, "stream": False, "enable_thinking": False}
        assert headers[MLX_HEADER] == "1"
    # A port mismatch at the ASGI launcher must not forward that request to Qwen.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
        response = await client.post(path, json=body, headers={MLX_HEADER: "1"})
        assert response.status_code == 400 and "MLX" in response.text


@pytest.mark.parametrize("review", ["suspicious", "all"])
async def test_local_review_has_separate_counters_and_only_safe_verdicts(server, review, caplog):
    port, requests, replies = server
    MLX.start(Settings(mlx_mode="external", mlx_model="9b", mlx_port=port, mlx_review=review))
    assert await MLX.suggest("x" * 20000, review=True) is None
    for verdict in ("tool_leak", "incomplete", "simulated_result", "clean"):
        replies.append(web.json_response({"choices": [{"message": {"content": verdict}}]}))
        result = await MLX.suggest("SECRET assistant excerpt", review=True)
        assert result == verdict
        MLX.reviewed(result)
        assert MLX.snapshot()["last_verdict"] == verdict
    MLX.reviewed("SECRET arbitrary output")
    status = MLX.snapshot()
    assert (status["review"], status["reviews"], status["flagged"], status["last_verdict"]) == (review, 4, 3, "clean")
    assert status["attempts"] == status["rejected"] == status["repaired"] == 0
    assert "SECRET" not in json.dumps(status) + caplog.text
    assert len(requests) == 4 and requests[0][-1]["model"] == LARGE


@pytest.mark.parametrize("bad", [
    None, [], {}, {"error": "SECRET"}, {"choices": []}, {"choices": [{"message": {"content": []}}]},
    {"choices": [{"message": {"content": "  "}}]}, {"choices": [{"message": {"content": "x" * 5000}}]},
    {"choices": [{"message": {"content": "SECRET", "tool_calls": [{}]}}]},
    {"choices": [{"message": {"content": "SECRET"}, "finish_reason": "length"}]},
    {"choices": [{"message": {"content": "SECRET"}}], "extra": "x" * 40000},
    "redirect", "bad-json", "http-error",
])
async def test_bad_responses_fail_closed_and_cool_down(server, bad, caplog, monkeypatch):
    port, requests, replies = server
    if bad == "redirect":
        replies.append(web.Response(status=307, headers={"Location": "/redirected"}))
    elif bad == "bad-json":
        replies.append(web.Response(text="SECRET", content_type="application/json"))
    elif bad == "http-error":
        replies.append(web.json_response({"error": "SECRET"}, status=500))
    else:
        replies.append(web.json_response(bad))
    now = 100.0
    monkeypatch.setattr(mlx_support, "monotonic", lambda: now)
    MLX.start(Settings(mlx_mode="external", mlx_port=port, mlx_review="all"))
    assert await MLX.suggest("SECRET", review=True) is None
    assert await MLX.suggest(PROMPT) is None
    status = MLX.snapshot()
    assert status["state"] == "unavailable" and status["error"]
    assert status["reviews"] == len(requests) == 1 and status["attempts"] == status["rejected"] == 0
    assert "SECRET" not in json.dumps(status) + caplog.text
    now += 60
    assert await MLX.suggest(PROMPT) == ANSWER
    assert MLX.snapshot()["error"] is None and len(requests) == 2


async def test_loopback_timeout_does_not_wait_for_reply(server):
    port, requests, replies = server
    gate = asyncio.Event()
    replies.append(gate)
    MLX.start(Settings(mlx_mode="external", mlx_port=port, mlx_timeout=0.2))
    try:
        assert await asyncio.wait_for(MLX.suggest(PROMPT), 2) is None
        assert "timed out" in MLX.snapshot()["error"]
        assert await MLX.suggest(PROMPT) is None and len(requests) == 1
    finally:
        gate.set()


async def test_repeated_lifespan_cancels_warmup_then_generation(worker):
    settings = Settings(browser=False, mlx_mode="managed", mlx_model="9b", mlx_auto_update=True, mlx_review="all")
    app = proxy(settings)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(worker.started.wait(), 2)
        assert (await health(app, settings))["state"] == "starting"
        assert await asyncio.wait_for(MLX.suggest(PROMPT), 1) is None
        assert MLX.snapshot()["attempts"] == 0
    assert worker.cancelled.is_set() and worker.closes == 1 and MLX.snapshot() == OFF
    worker.cancelled.clear()
    worker.ready.set()
    async with app.router.lifespan_context(app):
        await wait_state("ready")
        status = await health(app, settings)
        assert status == {**OFF, "mode": "managed", "state": "ready", "model": LARGE, "version": worker.version,
                          "auto_update": True, "review": "all"}
        pending = asyncio.create_task(MLX.suggest(PROMPT))
        await asyncio.wait_for(worker.generating.wait(), 2)
        assert (await health(app, settings))["state"] == "busy"
        assert await asyncio.wait_for(MLX.suggest("review", review=True), 1) is None
        assert await asyncio.wait_for(MLX.suggest(PROMPT), 1) is None
        assert MLX.snapshot()["attempts"] == 1 and MLX.snapshot()["reviews"] == 0
    assert await asyncio.wait_for(pending, 1) is None
    assert worker.configs == [(LARGE, True)] * 2 and worker.prompts == [PROMPT]
    assert worker.cancelled.is_set() and worker.closes == 2 and MLX.snapshot() == OFF


@pytest.mark.parametrize("failure", ["setup", "generation"])
async def test_worker_errors_are_private_and_shutdown_still_completes(worker, caplog, failure):
    settings = Settings(mlx_mode="managed", mlx_model="4b", browser=False, mlx_review="all")
    app = proxy(settings)
    worker.ready.set()
    worker.release.set()
    worker.fail = failure == "setup"
    async with app.router.lifespan_context(app):
        if not worker.fail:
            await wait_state("ready")
            worker.fail = True
            assert await MLX.suggest("SECRET prompt", review=True) is None
        await wait_state("unavailable")
        assert await MLX.suggest(PROMPT) is None
        status = await health(app, settings)
        assert status["error"] and status["attempts"] == 0
    assert worker.configs == [(SMALL, False)] and worker.closes == 1
    assert "SECRET" not in caplog.text + json.dumps(status)


@pytest.mark.parametrize("cancel", [False, True])
async def test_managed_cancel_or_timeout_rewarms_after_cooldown(worker, monkeypatch, cancel):
    now = 100.0
    monkeypatch.setattr(mlx_support, "monotonic", lambda: now)
    worker.ready.set()
    MLX.start(Settings(mlx_mode="managed", mlx_timeout=1 if cancel else 0.1))
    await wait_state("ready")
    pending = asyncio.create_task(MLX.suggest(PROMPT))
    await asyncio.wait_for(worker.generating.wait(), 2)
    if cancel:
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        assert await asyncio.wait_for(pending, 2) is None
    await asyncio.wait_for(worker.cancelled.wait(), 2)
    assert MLX.snapshot()["state"] == "unavailable"
    assert await MLX.suggest(PROMPT) is None and worker.starts == 1
    now += 60
    assert await MLX.suggest(PROMPT) is None and MLX.snapshot()["state"] == "starting"
    await wait_state("ready")
    worker.release.set()
    assert await MLX.suggest(PROMPT) == ANSWER
    assert worker.starts == 2 and MLX.snapshot()["attempts"] == 2


@pytest.mark.parametrize("host,base,alias", [
    ("localhost", "/v1", "assistant-local"), ("127.0.0.1", "", "assistant-local"),
    ("127.0.0.1", "/v1/chat/completions", ""),
])
async def test_llama_server_standard_openai_body(server, worker, host, base, alias):
    port, requests, _ = server
    url = f"http://{host}:{port}{base}"
    settings = Settings(mlx_mode="external", mlx_url=url, mlx_model_id=alias, mlx_model="9b", browser=False)
    app = proxy(settings)
    async with app.router.lifespan_context(app):
        status = await health(app, settings)
        assert status["model"] == (alias or LARGE) and url not in json.dumps(status)
        assert not requests
        assert await MLX.suggest(PROMPT) == ANSWER
    assert not worker.configs
    [(method, path, headers, body)] = requests
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert body == {"model": alias or LARGE, "messages": [{"role": "user", "content": PROMPT}],
                    "temperature": 0, "max_tokens": 256, "stream": False}


@pytest.mark.parametrize("url,model_id", [
    ("http://127.0.0.1:8090/v1", ""), ("http://localhost:8090", ""), ("http://[::1]:8090", ""),
    ("http://user:SECRET@127.0.0.1:8080", ""), ("http://SECRET.invalid", ""),
    ("", "https://SECRET.invalid/model"), ("", "../../SECRET"), ("", "SECRET\r\n"),
])
async def test_bad_endpoint_never_falls_back_to_a_default_or_discloses_config(url, model_id, server):
    port, requests, _ = server
    MLX.start(Settings(mlx_mode="external", port=8090, mlx_url=url, mlx_model_id=model_id, mlx_port=port))
    status = MLX.snapshot()
    assert status["state"] == "unavailable" and status["error"] and "SECRET" not in json.dumps(status)
    assert await MLX.suggest(PROMPT) is None
    assert not requests


@pytest.mark.parametrize("url,port", [("http://localhost", 80), ("https://[::1]/v1", 443)])
async def test_implicit_port_collision(url, port):
    MLX.start(Settings(mlx_mode="external", port=port, mlx_url=url))
    assert MLX.snapshot()["state"] == "unavailable" and "port" in MLX.snapshot()["error"]


async def test_both_callers_use_same_external_runtime(server, caplog):
    from qwen_proxy.mlx_repair import repair
    from qwen_proxy.mlx_review import review_answer

    port, requests, replies = server
    MLX.start(Settings(mlx_mode="external", mlx_port=port, mlx_review="all"))
    tools = [{"type": "function", "function": {"name": "read", "parameters": {
        "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"],
    }}}]
    for content in ('{"tool_calls":[{"name":"A","arguments":{"B":"C"}}]}', '{"verdict":"clean"}'):
        replies.append(web.json_response({"choices": [{"message": {"content": content}}]}))
    call = await repair('{"tool_calls":[{"name":"read" "arguments":{"key":"SECRET_VALUE"}}]}', tools)
    assert call is not None and call.arguments == {"key": "SECRET_VALUE"}
    assert await review_answer("SECRET_EXCERPT", mode="all", tools=False) is None
    assert len(requests) == 2
    assert "SECRET" not in json.dumps(requests[0][-1])
    assert "SECRET_EXCERPT" in requests[1][-1]["messages"][0]["content"]
    status = MLX.snapshot()
    assert status["attempts"] == status["repaired"] == status["reviews"] == 1
    assert status["last_verdict"] == "clean" and "SECRET" not in json.dumps(status) + caplog.text


@pytest.mark.parametrize("case,level,message", [
    ("ready", "INFO", f"Local assistant ready: {SMALL}"),
    ("failed", "WARNING", "Local assistant unavailable: MLX setup or model warmup failed"),
    ("invalid", "ERROR", "Local assistant unavailable: Invalid local assistant URL"),
])
async def test_just_one_safe_startup_log(worker, case, level, message, caplog):
    caplog.set_level("INFO", logger="qwen_proxy.mlx")
    worker.fail = case == "failed"
    worker.ready.set()
    worker.release.set()
    if case == "invalid":
        MLX.start(Settings(mlx_mode="external", mlx_url="http://SECRET.invalid"))
    else:
        MLX.start(Settings(mlx_mode="managed"))
    await wait_state("ready" if case == "ready" else "unavailable")
    for _ in range(2):
        await MLX.suggest(PROMPT)
    await MLX.close()
    assert [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "qwen_proxy.mlx"] == [(level, message)]
    assert "SECRET" not in caplog.text
