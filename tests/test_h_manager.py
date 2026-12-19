from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwen_proxy.mcp.config import ServerEntry
from qwen_proxy.mcp.manager import McpManager, format_result, tool_name
from qwen_proxy.settings import Settings, set_settings

ECHO = str(Path(__file__).with_name("h_echo_server.py"))


# --- fakes -----------------------------------------------------------------


class FakeSession:
    def __init__(self, tools, results=None, delay=0.0):
        self._tools = tools
        self.results = results or {}
        self.delay = delay
        self.calls = []

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name=n, description=f"does {n}", input_schema={"type": "object"})
                                      for n in self._tools])

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        result = self.results.get(name)
        if isinstance(result, Exception):
            raise result
        return result or SimpleNamespace(content=[SimpleNamespace(type="text", text=f"{name}:{arguments}")])


class FakeConnect:
    """connect(entry, errlog) for McpManager: scripted per server name."""

    def __init__(self, sessions=None, fail=None, hang=()):
        self.sessions = sessions or {}
        self.fail = fail or {}
        self.hang = set(hang)
        self.entered, self.exited = [], []

    def __call__(self, entry, errlog):
        @asynccontextmanager
        async def ctx():
            self.entered.append(entry.name)
            try:
                if entry.name in self.hang:
                    await asyncio.Event().wait()
                if entry.name in self.fail:
                    raise self.fail[entry.name]
                yield self.sessions[entry.name]
            finally:
                self.exited.append(entry.name)
        return ctx()


def stdio(name, **kw):
    return ServerEntry(name, "stdio", command=kw.pop("command", "srv"), **kw)


# --- naming / results ------------------------------------------------------


def test_tool_names_are_namespaced_sanitized_and_capped():
    assert tool_name("fs", "read_file") == "fs__read_file"
    assert tool_name("my.server", "do it/now") == "my_server__do_it_now"
    assert len(tool_name("s" * 40, "t" * 40)) == 64


def test_format_result_shapes():
    ns = SimpleNamespace
    assert format_result(ns(content=[ns(type="text", text="a"), ns(type="text", text="b")])) == "a\nb"
    res = ns(content=[ns(type="resource", resource=ns(uri="file:///x", text="body")),
                      ns(type="resource", resource=ns(uri="file:///bin", blob="AA==")),
                      ns(type="image", data="..", mime_type="image/png"),
                      {"type": "audio", "mimeType": "audio/wav"}])
    assert format_result(res) == "body\n[resource file:///bin]\n[image content image/png]\n[audio content audio/wav]"
    assert format_result(ns(content=[], structured_content={"n": 1})) == '{"n": 1}'
    assert format_result({"content": [], "structuredContent": {"v1": True}}) == '{"v1": true}'
    assert format_result(ns(content=[ns(type="text", text="bad")], is_error=True)) == "Error: bad"


# --- manager with a fake connect -------------------------------------------


async def test_tools_filtering_auto_approve_and_report():
    sessions = {"a": FakeSession(["read", "write", "del"]), "b": FakeSession(["x"])}
    entries = [
        stdio("a", allowed_tools=["read", "a__write"], auto_approve=["read"]),
        stdio("b"),
        stdio("off", disabled=True),
        stdio("me", command="qwen-proxy-mcp"),
    ]
    connect = FakeConnect(sessions)
    manager = McpManager(entries, connect=connect)
    await manager.start()
    names = {t.name: t for t in manager.tools()}
    assert set(names) == {"a__read", "a__write", "b__x"}
    assert names["a__read"].auto_approve and not names["a__write"].auto_approve
    assert names["a__read"].to_openai()["function"] == {
        "name": "a__read", "description": "does read", "parameters": {"type": "object"}}
    assert {t.name for t in manager.tools(include_blocked=True)} == {"a__read", "a__write", "a__del", "b__x"}
    report = manager.report()
    assert report["a"] == "ready (2 tools)" and report["b"] == "ready (1 tools)"
    assert report["off"] == "disabled" and report["me"].startswith("skipped") and "recursion" in report["me"]
    assert connect.entered == ["a", "b"]
    assert await manager.call("a__read", {"p": 1}) == "read:{'p': 1}"
    with pytest.raises(LookupError):
        await manager.call("a__del", {})
    with pytest.raises(LookupError):
        await manager.call("nope", {})
    await manager.close()
    assert sorted(connect.exited) == ["a", "b"] and manager.tools() == []


@pytest.mark.parametrize("path", ["/mcp", "/./mcp", "/old/../mcp"])
async def test_recursion_guard_checks_the_expanded_url_before_connect(monkeypatch, caplog, path):
    set_settings(Settings(host="::1", port=18432))
    monkeypatch.setenv("LOCAL_MCP", f"http://localhost:18432{path}/?key=private")
    connect = FakeConnect({"other": FakeSession(["echo"]), "files": FakeSession(["read"])})
    manager = McpManager([
        ServerEntry("me", "http", url="${LOCAL_MCP}", auto_approve=["qwen_agent"]),
        ServerEntry("alias", "sse", url=f"http://127.0.0.1:18432{path}"),
        ServerEntry("other", "http", url=f"http://localhost:18433{path}"),
        stdio("files", args=["--url", "http://localhost:18432/mcp"]),
    ], connect=connect)
    await manager.start()
    try:
        assert sorted(connect.entered) == ["files", "other"]
        for name in ("me", "alias"):
            state = manager.report()[name]
            assert state.startswith("skipped") and "recursion guard" in state
            assert "private" not in state and "private" not in caplog.text
        assert {t.name for t in manager.tools()} == {"other__echo", "files__read"}
    finally:
        await manager.close()


async def test_one_failing_server_only_marks_itself():
    connect = FakeConnect({"ok": FakeSession(["t"])}, fail={"bad": RuntimeError("handshake failed")})
    manager = McpManager([stdio("bad"), stdio("ok")], connect=connect)
    await manager.start()
    assert manager.report() == {"bad": "error: RuntimeError", "ok": "ready (1 tools)"}
    assert [t.name for t in manager.tools()] == ["ok__t"]
    await manager.close()


async def test_exception_groups_are_unwrapped():
    group = BaseExceptionGroup("g", [ValueError("inner")]) if sys.version_info >= (3, 11) else ValueError("inner")
    connect = FakeConnect(fail={"g": group})
    manager = McpManager([stdio("g")], connect=connect)
    await manager.start()
    assert manager.report()["g"] == "error: ValueError"
    await manager.close()


async def test_setup_errors_never_include_config_or_nested_messages(caplog):
    url = "http://user:TESTPASS@localhost:18433/TESTPATH?key=TESTVALUE"
    entries = [stdio("local", command="TESTCOMMAND", args=["TESTARG"]),
               ServerEntry("web", "http", url=url, headers={"Authorization": "Bearer TESTAUTH"})]
    failure = RuntimeError(f"{url} Authorization: Bearer TESTAUTH")
    failure.__cause__ = ValueError("TESTCAUSE")
    if sys.version_info >= (3, 11):
        failure = ExceptionGroup("TESTGROUP", [failure, ValueError("TESTOTHER")])
    connect = FakeConnect(fail={"local": OSError("TESTCOMMAND TESTARG"), "web": failure})
    manager = McpManager(entries, connect=connect)
    await manager.start()
    try:
        assert manager.report() == {"local": "error: OSError", "web": "error: RuntimeError"}
        assert "mcp server web: error: RuntimeError" in caplog.text
        assert "TEST" not in caplog.text
    finally:
        await manager.close()


async def test_connect_timeout_marks_error_and_closes_context():
    connect = FakeConnect({"ok": FakeSession(["t"])}, hang={"slow"})
    manager = McpManager([stdio("slow"), stdio("ok")], connect=connect, connect_timeout=0.2)
    await manager.start()
    assert manager.report()["slow"].startswith("error: no answer within 0.2")
    assert "slow" in connect.exited and manager.report()["ok"].startswith("ready")
    await manager.close()


async def test_cancel_during_connect_closes_every_session():
    connect = FakeConnect({"ok": FakeSession(["t"])}, hang={"slow"})
    manager = McpManager([stdio("ok"), stdio("slow")], connect=connect)
    task = asyncio.ensure_future(manager.start())
    for _ in range(50):
        await asyncio.sleep(0.01)
        if manager.report()["ok"].startswith("ready"):
            break
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(connect.exited) == ["ok", "slow"]
    assert time.monotonic() - started < 2  # a still-connecting server is cancelled, not waited for


async def test_call_timeout_and_server_down():
    session = FakeSession(["slow"], delay=5)
    manager = McpManager([stdio("s", timeout=0.1)], connect=FakeConnect({"s": session}))
    await manager.start()
    with pytest.raises(TimeoutError, match="0.1 s"):
        await manager.call("s__slow", {})
    await manager.close()
    assert manager.report() == {"s": "closed"}
    with pytest.raises(ConnectionError, match="closed"):
        await manager.call("s__slow", {})


async def test_close_cancels_after_timeout():
    @asynccontextmanager
    async def stubborn(entry, errlog):
        try:
            yield FakeSession(["t"])
        finally:
            await asyncio.sleep(10)

    manager = McpManager([stdio("s")], connect=stubborn, close_timeout=0.1)
    await manager.start()
    started = time.monotonic()
    await manager.close()
    assert time.monotonic() - started < 2


async def test_vars_are_expanded_before_connect(monkeypatch):
    seen = {}

    @asynccontextmanager
    async def capture(entry, errlog):
        seen["entry"] = entry
        yield FakeSession([])

    monkeypatch.setenv("H_TEST_VAR", "value")
    manager = McpManager([stdio("s", args=["${H_TEST_VAR}"])], connect=capture)
    await manager.start()
    assert seen["entry"].args == ["value"]
    await manager.close()


async def test_duplicate_tool_names_get_a_suffix():
    long = "t" * 70
    session = FakeSession([long + "a", long + "b"])
    manager = McpManager([stdio("s")], connect=FakeConnect({"s": session}))
    await manager.start()
    names = [t.name for t in manager.tools()]
    assert len(set(names)) == 2 and all(len(n) <= 64 for n in names)
    assert (await manager.call(names[1], {})).startswith(long + "b")
    await manager.close()


# --- the real SDK ----------------------------------------------------------

pytest.importorskip("mcp")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_stdio_round_trip_with_echo_server(tmp_path):
    log = tmp_path / "logs" / "mcp-servers.log"
    entry = ServerEntry("echo", "stdio", command=sys.executable, args=[ECHO, "--junk"], env={"H_ECHO": "set"},
                        auto_approve=["echo"], timeout=1)
    manager = McpManager([entry], log_path=log)
    await manager.start()
    try:
        assert manager.report()["echo"] == "ready (5 tools)", manager.report()
        tools = {t.tool: t for t in manager.tools()}
        assert tools["echo"].auto_approve and tools["echo"].schema["properties"]["text"]
        assert await manager.call("echo__echo", {"text": "hi"}) == "echo: hi"
        assert len(await manager.call("echo__big", {"n": 25000})) == 25000
        assert (await manager.call("echo__fail", {})).startswith("Error: ")
        assert await manager.call("echo__env", {"name": "H_ECHO"}) == "set"
        assert await manager.call("echo__env", {"name": "PATH"}) != "<unset>"
        with pytest.raises(TimeoutError):
            await manager.call("echo__slow", {"seconds": 5})
    finally:
        await manager.close()
    assert "echo server starting" in log.read_text(encoding="utf-8")


async def test_missing_command_is_reported():
    manager = McpManager([ServerEntry("gone", "stdio", command="no-such-mcp-command-xyz")])
    await manager.start()
    assert manager.report() == {"gone": "error: command not found"}
    await manager.close()


async def test_cancel_during_real_connect_kills_the_child(tmp_path):
    pid_file = tmp_path / "pid"
    entry = ServerEntry("hang", "stdio", command=sys.executable, args=[ECHO, "--hang", "--pid-file", str(pid_file)])
    manager = McpManager([entry])
    task = asyncio.ensure_future(manager.start())
    for _ in range(200):
        await asyncio.sleep(0.05)
        if pid_file.exists() and pid_file.read_text():
            break
    pid = int(pid_file.read_text())
    assert pid_alive(pid)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if not pid_alive(pid):
            break
        await asyncio.sleep(0.05)
    assert not pid_alive(pid)


@pytest.fixture
def http_echo():
    procs = []

    def start(flag: str) -> int:
        port = free_port()
        proc = subprocess.Popen([sys.executable, ECHO, flag, str(port)], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        procs.append(proc)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    return port
            time.sleep(0.1)
        raise RuntimeError("echo server did not start")

    yield start
    for proc in procs:
        proc.kill()
        proc.wait(10)


@pytest.mark.parametrize("transport,flag,path", [("http", "--http", "/mcp"), ("sse", "--sse", "/sse")])
async def test_http_transports_round_trip(http_echo, transport, flag, path):
    port = http_echo(flag)
    entry = ServerEntry("web", transport, url=f"http://127.0.0.1:{port}{path}", headers={"X-Test": "1"},
                        allowed_tools=["echo"])
    manager = McpManager([entry])
    await manager.start()
    try:
        assert manager.report()["web"] == "ready (1 tools)", manager.report()
        assert await manager.call("web__echo", {"text": transport}) == f"echo: {transport}"
    finally:
        await manager.close()


async def test_probe_tools_lists_blocked_tools_too():
    from qwen_proxy.mcp.config import probe_tools, tool_lines

    entry = ServerEntry("echo", "stdio", command=sys.executable, args=[ECHO], allowed_tools=["echo"],
                        auto_approve=["echo"], disabled=True)
    tools, state = await probe_tools(entry)
    assert state == "ready (1 tools)"
    lines = tool_lines(tools)
    assert any(line.startswith("A echo") for line in lines) and any(line.startswith("- big") for line in lines)
