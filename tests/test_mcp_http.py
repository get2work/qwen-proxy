"""Streamable HTTP through the proxy's own port. Only Qwen and chat history are faked."""

from __future__ import annotations

import asyncio
import socket
import sys
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import httpx
import pytest
import uvicorn

from qwen_proxy import chat_log
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen, qwen_sse

MODELS = {("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}, {"id": "qwen-wire"}]}}}
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "wire", "version": "1"}},
}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def qwen(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(chat_log, "CHATS", MagicMock(spec=chat_log.CHATS))
    CACHE.clear()
    yield FakeQwen(qwen_sse("Pa", "ris."), json_routes=MODELS)
    CACHE.clear()


def proxy(qwen, port, **settings):
    set_settings(Settings(port=port, proxy_url=f"http://127.0.0.1:{port}", browser=False, ui=False,
                          code_mode="off", update_check=False, chat_title="", **settings))
    backend = QwenClient(qwen)
    return create_app(backend_factory=lambda: backend)


@asynccontextmanager
async def serve(qwen):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        app = proxy(qwen, port)
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, lifespan="on", log_config=None,
                                               ws="none", workers=1, timeout_graceful_shutdown=3))
        task = asyncio.create_task(server.serve(sockets=[sock]))

        async def ready():
            while not server.started:
                assert not task.done(), "uvicorn stopped during startup"
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(ready(), 10)
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)
        assert not server.lifespan.should_exit, "uvicorn reported a lifespan failure"


@asynccontextmanager
async def client(url):
    from mcp import ClientSession
    from mcp.client import streamable_http

    connect = getattr(streamable_http, "streamable_http_client", None) or streamable_http.streamablehttp_client
    async with connect(url) as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            hello = await session.initialize()
            assert hello.capabilities.tools is not None
            yield session


async def call(session, name, arguments, *, error=False):
    result = await session.call_tool(name, arguments)
    # The SDK's Python spelling changed in v2; the wire alias didn't.
    assert result.model_dump(by_alias=True)["isError"] is error, result
    return result.content[0].text


async def two_clients(url):
    async with client(url) as first:
        listed = await first.list_tools()
        assert sorted(t.name for t in listed.tools) == ["ask_qwen", "list_qwen_models", "qwen_agent"]
        agent = next(t for t in listed.tools if t.name == "qwen_agent")
        schema = agent.model_dump(by_alias=True)["inputSchema"]
        assert set(schema["properties"]) == {"task", "system", "model", "max_steps", "servers"}
        async with client(url) as second:
            models = await call(second, "list_qwen_models", {})
            assert "- qwen-wire\n" in models and "- qwen4-max (default)" in models
            bad = await call(second, "ask_qwen", {"prompt": "hi", "model": "unknown"}, error=True)
            assert "unknown model" in bad
        answer = await call(first, "ask_qwen", {"prompt": "Capital?", "system": "Brief.", "model": "qwen-wire"})
        assert answer == "Paris."


async def test_mcp_on_the_proxy_port_without_dashboard(qwen):
    pytest.importorskip("mcp")
    async with serve(qwen) as root:
        async with httpx.AsyncClient(base_url=root, trust_env=False) as http:
            assert (await http.get("/ui")).status_code == 404
        await asyncio.wait_for(two_clients(root + "/mcp"), 20)
        assert qwen.prompts() == ["[System]\nBrief.\n\n[User]\nCapital?"]
        assert qwen.called("create_chat")[0]["model"] == "qwen-wire"
        assert not qwen.closed
    assert qwen.closed


@pytest.mark.parametrize("peer,headers,status", [
    ("127.0.0.1", {}, 200),
    ("127.0.0.1", {"Origin": "http://127.0.0.1:8124"}, 403),
    ("127.0.0.1", {"Origin": "https://other.invalid"}, 403),
    ("192.0.2.1", {}, 403),
])
async def test_mcp_handshake_on_exact_local_url(qwen, peer, headers, status):
    pytest.importorskip("mcp")
    app = proxy(qwen, 8123, allowed_origins=("https://other.invalid",))
    transport = httpx.ASGITransport(app=app, client=(peer, 12345))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8123", trust_env=False) as http:
            assert (await http.get("/health", headers=headers)).status_code == 200
            # Unlike the SDK, don't silently follow a 307 to /mcp/.
            response = await http.post("/mcp", json=INITIALIZE, headers=ACCEPT | headers, follow_redirects=False)
            assert response.status_code == status, response.text
            assert "mcp-session-id" not in response.headers
    assert not qwen.calls


async def test_base_api_without_mcp_sdk(qwen, monkeypatch):
    for name in list(sys.modules):
        if name.startswith("mcp."):
            monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "mcp", None)
    app = proxy(qwen, 8123)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8123", trust_env=False) as http:
            unavailable = await http.post("/mcp", json=INITIALIZE, headers=ACCEPT)
            assert unavailable.status_code in (404, 503), unavailable.text
            response = await http.get("/v1/models")
            assert response.status_code == 200, response.text
            assert "qwen-wire" in {m["id"] for m in response.json()["data"]}
    assert qwen.closed
