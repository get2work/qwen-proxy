"""End to end through the entry points: ``qwen-proxy serve``, ``qwen-proxy-mcp`` and the HTTP transport.

Faked only at the edges: uvicorn.run (serve), the MCP SDK connection (qwen_agent), the
midtoken collector, and Qwen itself (FakeQwen, or a local aiohttp server for HttpTransport).
"""

from __future__ import annotations

import json
import socket
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi.testclient import TestClient

from qwen_proxy import apikey, cli
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import CaptchaRequired
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.mcp import config as mcp_config
from qwen_proxy.mcp import manager as manager_mod
from qwen_proxy.mcp.agent import HttpStatusError
from qwen_proxy.mcp.server import LocalServer, QwenTools
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.waf.midtoken import MidToken
from test_integration_chat import FakeQwen, qwen_sse

MODELS = {("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}, {"id": "qwen3.5-plus"}]}}}


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    CACHE.clear()
    PROJECTS.clear()
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    yield
    CACHE.clear()
    PROJECTS.clear()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------------------
# qwen-proxy serve


def test_serve_runs_the_real_app_with_the_flags_as_settings(monkeypatch, capsys):
    import uvicorn
    from uvicorn.importer import import_from_string

    runs = []

    def fake_run(target, **kwargs):
        app = import_from_string(target)
        with TestClient(app, base_url=f"http://127.0.0.1:{kwargs['port']}") as http:
            runs.append((target, kwargs, http.get("/health").json(), get_settings()))

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("QWEN_BROWSER", "0")
    assert cli.main(["serve", "--port", "8199", "--project", "alpha", "--no-captcha-sound"]) == 0
    (target, kwargs, health, settings), = runs
    assert target == "qwen_proxy.server.app:app"
    assert (kwargs["host"], kwargs["port"], kwargs["log_level"]) == ("127.0.0.1", 8199, "info")
    assert settings.browser is False and settings.captcha_sound is False and settings.port == 8199
    assert health["project"]["name"] == "alpha"  # the app reads the settings the CLI installed
    out = capsys.readouterr()
    assert "HTTP (no browser) transport" in out.out and "every request must carry an API key" in out.err


def test_bare_flags_mean_serve(monkeypatch):
    import uvicorn

    seen = []
    monkeypatch.setattr(uvicorn, "run", lambda target, **kw: seen.append(kw["port"]))
    assert cli.main(["--port", "8123"]) == 0 and seen == [8123]


# ---------------------------------------------------------------------------
# qwen-proxy-mcp tools against the in-process app


def asgi_http(app):
    """QwenTools' ``http`` hook over ASGI, raising like agent.request_json does."""

    async def http(method, url, payload, timeout):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=timeout) as client:
            response = await client.request(method, url, json=payload)
        body = response.json() if response.content else {}
        if response.status_code >= 300:
            error = body.get("error") or {}
            raise HttpStatusError(response.status_code, error.get("message") or "", error.get("code"))
        return body

    return http


def mcp_tools(qwen, **kwargs) -> QwenTools:
    set_settings(Settings())
    backend = QwenClient(qwen)
    app = create_app(backend_factory=lambda: backend)
    return QwenTools(url="http://127.0.0.1:8090", http=asgi_http(app), **kwargs)


async def test_ask_qwen_through_the_server():
    qwen = FakeQwen(qwen_sse("Paris."), json_routes=MODELS)
    tools = mcp_tools(qwen)
    text, is_error = await tools.dispatch("ask_qwen", {"prompt": "Capital of France?", "system": "Terse.",
                                                       "thinking": True, "search": True})
    assert (text, is_error) == ("Paris.", False)
    [created] = qwen.called("create_chat")
    assert (created["model"], created["chat_type"]) == ("qwen4-max", "search")
    content = qwen.called("stream")[0]["payload"]["messages"][0]["content"]
    assert content == "[System]\nTerse.\n\n[User]\nCapital of France?"


async def test_ask_qwen_errors_reach_the_agent_in_words():
    tools = mcp_tools(FakeQwen(json_routes=MODELS))
    text, is_error = await tools.dispatch("ask_qwen", {"prompt": "hi", "model": "gpt-9"})
    assert is_error and "unknown model 'gpt-9'" in text and "qwen3.5-plus" in text

    tools = mcp_tools(FakeQwen(CaptchaRequired("captcha"), json_routes=MODELS))
    text, is_error = await tools.dispatch("ask_qwen", {"prompt": "hi"})
    assert is_error and "captcha" in text and "human" in text


async def test_list_qwen_models_strips_variants():
    text, is_error = await mcp_tools(FakeQwen(json_routes=MODELS)).dispatch("list_qwen_models", {})
    assert not is_error and "- qwen4-max (default)" in text and "- qwen3.5-plus" in text and "-thinking\n" not in text


class FakeSession:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return {"tools": [{"name": "read", "description": "Read a file.",
                           "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}}]}

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"content": [{"type": "text", "text": f"contents of {arguments['path']}: hello"}]}


async def test_qwen_agent_runs_an_mcp_tool_and_reuses_the_chat(isolated_home, monkeypatch):
    session = FakeSession()

    @asynccontextmanager
    async def connect(entry, errlog):
        yield session

    monkeypatch.setattr(manager_mod, "sdk_connect", connect)
    path = isolated_home / ".qwen-proxy" / "mcp.json"
    mcp_config.save_server(path, mcp_config.ServerEntry("fs", "stdio", command="fs-server", auto_approve=["read"]))
    call = json.dumps({"tool_calls": [{"name": "fs__read", "arguments": {"path": "a.txt"}}]})
    qwen = FakeQwen(qwen_sse(call), qwen_sse("The file says hello.", rid="resp-2"), json_routes=MODELS)
    tools = mcp_tools(qwen, mcp_config=path)

    text, is_error = await tools.dispatch("qwen_agent", {"task": "What is in a.txt?"})

    assert not is_error, text
    assert text.startswith("The file says hello.") and "fs__read(" in text and "auto" in text
    assert session.calls == [("read", {"path": "a.txt"})]
    assert len(qwen.called("create_chat")) == 1
    second = qwen.prompts()[1]
    assert "[Tool response: fs__read (id=call_" in second and "contents of a.txt: hello" in second


# ---------------------------------------------------------------------------
# qwen-proxy-mcp --start-server: the real app in a uvicorn thread


def test_local_server_starts_the_real_app():
    set_settings(Settings())
    port = free_port()
    local = LocalServer(f"http://127.0.0.1:{port}")
    assert local.start() is True
    try:
        deadline = time.monotonic() + 15
        while not local.healthy(0.5):
            assert time.monotonic() < deadline, "qwen-proxy did not come up"
            time.sleep(0.1)
        body = httpx.get(f"http://127.0.0.1:{port}/health").json()
        assert body["service"] == "qwen-proxy"
        assert LocalServer(f"http://127.0.0.1:{port}").start() is False  # one already answers
    finally:
        local.stop()
    assert not local.thread.is_alive()


# ---------------------------------------------------------------------------
# HttpTransport (QWEN_BROWSER=0) with lane A's real WAF artefacts, against a fake HTTP Qwen


async def test_http_transport_signs_requests_with_the_real_waf(monkeypatch):
    async def download(self):
        return "umx.wu('MIDTOKEN-1')"

    monkeypatch.setattr(MidToken, "_download", download)
    seen: list[tuple[str, dict]] = []

    async def home(request):
        return web.Response(text='<script src="/static/qwen-chat-fe/0.3.99/main.js"></script>', content_type="text/html")

    async def new_chat(request):
        seen.append((request.path, dict(request.headers)))
        return web.json_response({"success": True, "data": {"id": "chat-http"}})

    async def completions(request):
        seen.append((request.path, dict(request.headers)))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(qwen_sse("over ", "http").encode())
        return response

    qwen_app = web.Application()
    qwen_app.router.add_get("/", home)
    qwen_app.router.add_post("/api/v2/chats/new", new_chat)
    qwen_app.router.add_post("/api/v2/chat/completions", completions)
    server = TestServer(qwen_app)
    await server.start_server()
    try:
        transport = HttpTransport(Settings(browser=False), base_url=str(server.make_url("")).rstrip("/"))
        backend = QwenClient(transport)
        app = create_app(backend_factory=lambda: backend)
        set_settings(Settings(browser=False))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
            response = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        await backend.close()
    finally:
        await server.close()
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "over http"
    assert [path for path, _ in seen] == ["/api/v2/chats/new", "/api/v2/chat/completions"]
    for _, headers in seen:
        assert headers["bx-umidtoken"] == "MIDTOKEN-1" and headers["bx-v"] and len(headers["bx-ua"]) > 100
        assert "ssxmod_itna=" in headers["Cookie"] and "ssxmod_itna2=" in headers["Cookie"]
        assert headers["version"] == "0.3.99" and "Authorization" not in headers
