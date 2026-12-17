from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwen_proxy.mcp import server as srv
from qwen_proxy.mcp.agent import HttpStatusError
from qwen_proxy.mcp.config import ServerEntry, save_server
from qwen_proxy.mcp.manager import McpManager
from qwen_proxy.mcp.server import QwenTools, ToolError, base_model, build_model_id, explain

ECHO = str(Path(__file__).with_name("h_echo_server.py"))
ROOT = "http://127.0.0.1:8090"


# --- model ids ---------------------------------------------------------------


@pytest.mark.parametrize("model,thinking,search,expected", [
    ("qwen4-max", False, False, "qwen4-max"),
    ("qwen4-max", True, False, "qwen4-max-thinking"),
    ("qwen4-max", True, True, "qwen4-max-search-thinking"),
    ("qwen4-max-thinking", True, False, "qwen4-max-thinking"),
    ("qwen4-max-thinking", False, True, "qwen4-max-search-thinking"),
    ("qwen4-max-thinking-search", False, False, "qwen4-max-search-thinking"),
    ("qwen4-max@proj", True, False, "qwen4-max-thinking@proj"),
    ("qwen4-max-search@p", True, True, "qwen4-max-search-thinking@p"),
])
def test_build_model_id(model, thinking, search, expected):
    assert build_model_id(model, thinking=thinking, search=search) == expected


@pytest.mark.parametrize("model,base", [
    ("qwen4-max", "qwen4-max"), ("qwen4-max-search-thinking", "qwen4-max"), ("qwen4-max-web-dev", "qwen4-max"),
    ("qwen4-max-deep-research@p", "qwen4-max"), ("qwen3-coder-plus-slides", "qwen3-coder-plus"),
])
def test_base_model(model, base):
    assert base_model(model) == base


# --- error texts -------------------------------------------------------------


@pytest.mark.parametrize("exc,needle", [
    (HttpStatusError(503, "busy"), "captcha"),
    (HttpStatusError(502, "Captcha pending"), "captcha"),
    (HttpStatusError(401, "bad key"), "401"),
    (HttpStatusError(429, "slow down"), "rate limiting"),
    (HttpStatusError(504, "late"), "did not answer in time"),
    (HttpStatusError(400, "bad request"), "HTTP 400: bad request"),
    (asyncio.TimeoutError(), "did not answer within 300 s"),
    (ConnectionRefusedError(), f"not running at {ROOT}; start it with `qwen-proxy` or pass --start-server"),
])
def test_explain(exc, needle):
    assert needle in explain(exc, root=ROOT, timeout=300)


def test_explain_aiohttp_connector_error():
    import aiohttp

    exc = aiohttp.ClientConnectorError(SimpleNamespace(ssl=None, host="h", port=1), OSError(111, "refused"))
    assert "not running" in explain(exc, root=ROOT, timeout=1)


# --- the tools against a fake HTTP layer -------------------------------------


class FakeHttp:
    def __init__(self, models=("qwen4-max", "qwen4-max-thinking", "qwen3-coder", "qwen3-coder-search"), **routes):
        self.models = list(models)
        self.routes = routes
        self.requests = []

    async def __call__(self, method, url, payload, timeout):
        self.requests.append((method, url, payload, timeout))
        path = url.split("8090", 1)[1]
        if path in self.routes:
            route = self.routes[path]
            if isinstance(route, Exception):
                raise route
            return route(payload) if callable(route) else route
        if path == "/v1/models":
            return {"data": [{"id": m} for m in self.models]}
        raise AssertionError(f"unexpected {method} {url}")


def answer(content, reasoning=None):
    return {"choices": [{"message": {"role": "assistant", "content": content, "reasoning_content": reasoning}}]}


def tools_with(http, **kw):
    return QwenTools(url=kw.pop("url", ROOT + "/v1"), http=http, **kw)


async def test_ask_qwen_builds_the_request():
    http = FakeHttp(**{"/v1/chat/completions": lambda p: answer("42", "because")})
    tools = tools_with(http, timeout=77)
    assert await tools.ask_qwen("q?", system="be brief", thinking=True) == "42"
    method, url, payload, timeout = http.requests[-1]
    assert (method, url, timeout) == ("POST", ROOT + "/v1/chat/completions", 77)
    assert payload == {"model": "qwen4-max-thinking", "stream": False, "messages": [
        {"role": "system", "content": "be brief"}, {"role": "user", "content": "q?"}]}
    assert http.requests[0][:2] == ("GET", ROOT + "/v1/models") and http.requests[0][3] == 20
    full = await tools.ask_qwen("q?", include_reasoning=True)
    assert full == "## Qwen reasoning\n\nbecause\n\n## Qwen answer\n\n42"


async def test_url_without_v1_is_accepted():
    http = FakeHttp(**{"/v1/chat/completions": lambda p: answer("ok")})
    assert await tools_with(http, url=ROOT).ask_qwen("x") == "ok"


async def test_catalog_is_cached_for_60_seconds(monkeypatch):
    http = FakeHttp(**{"/v1/chat/completions": lambda p: answer("ok")})
    tools = tools_with(http)
    now = [1000.0]
    monkeypatch.setattr(srv.time, "monotonic", lambda: now[0])
    await tools.ask_qwen("a")
    await tools.ask_qwen("b")
    now[0] += 61
    await tools.ask_qwen("c")
    assert [r[1] for r in http.requests].count(ROOT + "/v1/models") == 2


async def test_unknown_model_lists_base_models():
    tools = tools_with(FakeHttp())
    with pytest.raises(ToolError) as info:
        await tools.ask_qwen("x", model="gpt-9")
    assert "unknown model 'gpt-9'" in str(info.value) and "qwen4-max, qwen3-coder" in str(info.value)


async def test_unreachable_catalog_sends_unchecked():
    http = FakeHttp(**{"/v1/models": HttpStatusError(502, "down"), "/v1/chat/completions": lambda p: answer("ok")})
    assert await tools_with(http).ask_qwen("x", model="anything") == "ok"


async def test_chat_errors_are_explained():
    http = FakeHttp(**{"/v1/chat/completions": HttpStatusError(503, "captcha_required")})
    with pytest.raises(ToolError, match="captcha"):
        await tools_with(http).ask_qwen("x")
    http = FakeHttp(**{"/v1/models": ConnectionRefusedError(), "/v1/chat/completions": ConnectionRefusedError()})
    with pytest.raises(ToolError, match="not running"):
        await tools_with(http).ask_qwen("x")
    with pytest.raises(ToolError, match="empty"):
        await tools_with(FakeHttp(**{"/v1/chat/completions": lambda p: answer("")})).ask_qwen("x")
    with pytest.raises(ToolError, match="prompt"):
        await tools_with(FakeHttp()).ask_qwen("  ")


async def test_list_qwen_models():
    text = await tools_with(FakeHttp()).list_qwen_models()
    assert "- qwen4-max (default)" in text and "- qwen3-coder\n" in text and "-thinking" not in text.split("\n\n")[0]
    assert "thinking=true" in text
    guest = await tools_with(FakeHttp(models=["qwen3-coder"])).list_qwen_models()
    assert "not logged in" in guest and "(default)" not in guest


async def test_dispatch_reports_errors():
    tools = tools_with(FakeHttp(**{"/v1/chat/completions": lambda p: answer("ok")}))
    assert await tools.dispatch("ask_qwen", {"prompt": "x"}) == ("ok", False)
    assert (await tools.dispatch("ask_qwen", {"prompt": "x", "bogus": 1}))[1] is True
    assert (await tools.dispatch("nope", {}))[1] is True
    text, error = await tools.dispatch("ask_qwen", {})
    assert error and "prompt" in text


# --- qwen_agent ----------------------------------------------------------------


class Session:
    def __init__(self, names):
        self.names = names

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name=n, description=n, input_schema={}) for n in self.names])

    async def call_tool(self, name, arguments):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=f"{name} says hi")])


def fake_manager_factory(sessions, failing=()):
    def connect(entry, errlog):
        @asynccontextmanager
        async def ctx():
            if entry.name in failing:
                raise RuntimeError("cannot start")
            yield Session(sessions[entry.name])
        return ctx()

    return lambda entries, log_path=None: McpManager(entries, log_path=log_path, connect=connect)


def agent_llm(payload):
    if any(m["role"] == "tool" for m in payload["messages"]):
        return answer("final answer")
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "a__read", "arguments": "{}"}}]}}]}


@pytest.fixture
def mcp_json(tmp_path):
    path = tmp_path / "cfg" / "mcp.json"
    save_server(path, ServerEntry("a", "stdio", command="a", auto_approve=["read"]))
    save_server(path, ServerEntry("b", "stdio", command="b"))
    save_server(path, ServerEntry("c", "stdio", command="c"))
    return path


async def test_qwen_agent_output(mcp_json):
    tools = tools_with(FakeHttp(**{"/v1/chat/completions": agent_llm}), mcp_config=mcp_json,
                       manager_factory=fake_manager_factory({"a": ["read", "write"], "b": ["x"]}, failing={"c"}))
    out = await tools.qwen_agent("do it")
    lines = out.split("\n")
    assert lines[0] == "final answer" and lines[2] == "## Tool calls (1, 2 step(s))"
    assert lines[3].startswith("a__read({}) - auto, ")
    assert "Tools Qwen could run: a__read" in out
    assert "Not allowed without approval (hidden from Qwen): a__write, b__x" in out
    assert "Servers not used: b, c (error: RuntimeError: cannot start)" in out


async def test_qwen_agent_allow_flags(mcp_json):
    http = FakeHttp(**{"/v1/chat/completions": agent_llm})
    factory = fake_manager_factory({"a": ["read", "write"], "b": ["x"], "c": []})
    out = await tools_with(http, mcp_config=mcp_json, manager_factory=factory, allow_tools=["b__x"]).qwen_agent("t")
    assert "Tools Qwen could run: a__read, b__x" in out
    out = await tools_with(http, mcp_config=mcp_json, manager_factory=factory, allow_all_tools=True).qwen_agent("t")
    assert "hidden" not in out


async def test_qwen_agent_errors(mcp_json, tmp_path):
    http = FakeHttp(**{"/v1/chat/completions": agent_llm})
    factory = fake_manager_factory({"a": ["read"], "b": ["x"], "c": []})
    with pytest.raises(ToolError, match="no MCP servers are configured"):
        await tools_with(http, mcp_config=tmp_path / "missing.json").qwen_agent("t")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(ToolError, match="invalid MCP config"):
        await tools_with(http, mcp_config=bad).qwen_agent("t")
    tools = tools_with(http, mcp_config=mcp_json, manager_factory=factory)
    with pytest.raises(ToolError, match="unknown MCP server.*zz.*Configured: a, b, c"):
        await tools.qwen_agent("t", servers=["zz"])
    with pytest.raises(ToolError) as info:
        await tools.qwen_agent("t", servers=["b"])
    assert "no MCP tool can run without approval" in str(info.value) and "b: ready (1 tools)" in str(info.value)
    for steps in (0, 51, "3", True):
        with pytest.raises(ToolError, match="max_steps"):
            await tools.qwen_agent("t", max_steps=steps)
    looping = FakeHttp(**{"/v1/chat/completions": lambda p: agent_llm({"messages": []})})
    with pytest.raises(ToolError, match="after 2 step"):
        await tools_with(looping, mcp_config=mcp_json, manager_factory=factory).qwen_agent("t", max_steps=2)
    down = FakeHttp(**{"/v1/chat/completions": HttpStatusError(429, "x")})
    with pytest.raises(ToolError, match="rate limiting"):
        await tools_with(down, mcp_config=mcp_json, manager_factory=factory).qwen_agent("t")


# --- --start-server ------------------------------------------------------------


class FakeUvicorn:
    instances: list = []

    def __init__(self, config):
        self.config = config
        self.should_exit = False
        self.ran = threading.Event()
        FakeUvicorn.instances.append(self)

    def run(self):
        self.ran.set()
        while not self.should_exit:
            time.sleep(0.01)


def test_local_server_only_for_local_hosts(monkeypatch):
    remote = srv.LocalServer("http://example.com:8090", server_factory=FakeUvicorn)
    assert not remote.is_local and remote.start() is False and remote.thread is None
    running = srv.LocalServer(ROOT, server_factory=FakeUvicorn)
    monkeypatch.setattr(running, "healthy", lambda timeout=1.0: True)
    assert running.start() is False and running.thread is None


def test_local_server_starts_in_a_thread_and_stops(monkeypatch):
    local = srv.LocalServer("http://localhost:8123", server_factory=FakeUvicorn)
    monkeypatch.setattr(local, "healthy", lambda timeout=1.0: False)
    assert local.start() is True
    server = FakeUvicorn.instances[-1]
    assert server.ran.wait(5) and local.thread.daemon
    config = server.config
    assert (config.app, config.host, config.port, config.log_config, config.timeout_graceful_shutdown) == (
        "qwen_proxy.server.app:app", "localhost", 8123, None, 5)
    local.stop()
    assert server.should_exit and not local.thread.is_alive()


async def test_tool_calls_wait_for_a_started_server(monkeypatch):
    local = srv.LocalServer(ROOT, server_factory=FakeUvicorn)
    monkeypatch.setattr(local, "healthy", lambda timeout=1.0: False)
    local.start()
    seen = {"health": 0}

    def health(payload):
        seen["health"] += 1
        if seen["health"] < 3:
            raise ConnectionRefusedError()
        return {"status": "ok"}

    monkeypatch.setattr(srv.asyncio, "sleep", _no_sleep)
    http = FakeHttp(**{"/health": health, "/v1/chat/completions": lambda p: answer("ok")})
    tools = tools_with(http, local_server=local)
    assert await tools.ask_qwen("x") == "ok" and seen["health"] == 3
    await tools.ask_qwen("y")
    assert seen["health"] == 3
    local.stop()


async def _no_sleep(_seconds):
    return None


# --- stdio -------------------------------------------------------------------


def test_claim_stdio_keeps_the_protocol_clean(tmp_path):
    script = tmp_path / "claim.py"
    script.write_text(
        "import os, subprocess, sys\n"
        "from qwen_proxy.mcp.server import _claim_stdio\n"
        "proto_in, proto_out = _claim_stdio()\n"
        "print('stray print')\n"
        "subprocess.run([sys.executable, '-c', 'import sys; print(\"child\"); print(repr(sys.stdin.read()))'])\n"
        "proto_out.write(b'PROTO:' + proto_in.readline())\n"
        "proto_out.flush()\n",
        encoding="utf-8",
    )
    done = subprocess.run([sys.executable, str(script)], input=b"line\n", capture_output=True, timeout=60)
    assert done.stdout.replace(b"\r", b"") == b"PROTO:line\n", done
    err = done.stderr.decode()
    assert "stray print" in err and "child" in err and "''" in err


@pytest.fixture
async def fake_proxy():
    """A fake qwen-proxy over real HTTP."""
    from aiohttp import web

    async def models(request):
        return web.json_response({"object": "list", "data": [{"id": "qwen4-max"}, {"id": "qwen4-max-thinking"}]})

    async def health(request):
        return web.json_response({"status": "ok"})

    async def chat(request):
        payload = await request.json()
        tool_results = [m["content"] for m in payload["messages"] if m["role"] == "tool"]
        if tool_results:
            return web.json_response(answer("agent saw: " + tool_results[0]))
        if payload.get("tools"):
            call = {"id": "c1", "type": "function",
                    "function": {"name": "echo__echo", "arguments": json.dumps({"text": "hi"})}}
            return web.json_response({"choices": [{"message": {"role": "assistant", "content": None,
                                                               "tool_calls": [call]}}]})
        return web.json_response(answer(f"{payload['model']}: {payload['messages'][-1]['content']}"))

    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_get("/health", health)
    app.router.add_post("/v1/chat/completions", chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    await runner.cleanup()


async def test_stdio_round_trip(fake_proxy, isolated_home, tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    mcp_json = tmp_path / "agent" / "mcp.json"
    save_server(mcp_json, ServerEntry("echo", "stdio", command=sys.executable, args=[ECHO]))
    save_server(mcp_json, ServerEntry("loop", "stdio", command="qwen-proxy-mcp"))
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "qwen_proxy.mcp.server", "--url", fake_proxy + "/v1", "--mcp-config", str(mcp_json),
              "--allow-tool", "echo__echo", "--log-level", "DEBUG"],
        env={"HOME": str(isolated_home), "USERPROFILE": str(isolated_home),
             "QWEN_PROXY_CONFIG": str(isolated_home / "missing.env")},
    )
    with open(tmp_path / "stderr.log", "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await asyncio.wait_for(session.initialize(), 30)
                listed = await session.list_tools()
                assert [t.name for t in listed.tools] == ["ask_qwen", "list_qwen_models", "qwen_agent"]
                result = await session.call_tool("ask_qwen", {"prompt": "hello", "thinking": True})
                assert not result.is_error and result.content[0].text == "qwen4-max-thinking: hello"
                models = await session.call_tool("list_qwen_models", {})
                assert "- qwen4-max (default)" in models.content[0].text
                bad = await session.call_tool("ask_qwen", {"prompt": "x", "model": "nope"})
                assert bad.is_error and "unknown model" in bad.content[0].text
                agent = await asyncio.wait_for(session.call_tool("qwen_agent", {"task": "say hi"}), 60)
                text = agent.content[0].text
                assert not agent.is_error, text
                assert text.startswith("agent saw: echo: hi") and "echo__echo" in text
                assert "loop (skipped: runs qwen-proxy-mcp itself" in text
