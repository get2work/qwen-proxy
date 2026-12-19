"""CLI logging through real uvicorn on loopback. Replace only the wait for Ctrl+C."""

import asyncio
import logging
import socket
import sys
import time
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from qwen_proxy import cli
from qwen_proxy.code.login_flow import LOGIN
from qwen_proxy.mcp.config import ServerEntry, self_reason
from qwen_proxy.server import app as server, eventlog
from qwen_proxy.settings import get_settings


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("QWEN_BROWSER", "0")
    monkeypatch.setenv("QWEN_API_KEY", "offline-only")
    monkeypatch.setenv("QWEN_CODE_MODE", "off")
    monkeypatch.setenv("QWEN_PROXY_UPDATE_CHECK", "0")
    monkeypatch.setenv("QWEN_PROXY_ALLOW_API_RESET", "0")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setattr(eventlog, "LOGS", eventlog.LogBuffer())
    monkeypatch.setattr(eventlog, "REQUESTS", eventlog.RequestLog())


def logging_state():
    return [(logger.level, logger.propagate, list(logger.handlers)) for logger in map(logging.getLogger, (
        "", "qwen_proxy", "uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi",
    ))]


@pytest.mark.parametrize("ui", [True, False])
def test_only_the_banner_reaches_the_terminal(ui, monkeypatch, capsys):
    app = server.create_app()
    monkeypatch.setattr(server, "app", app)

    @app.get("/v1/broken")
    async def broken():
        raise RuntimeError("test request error")

    async def requests(instance):
        port = instance.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            assert (await http.get("/health")).status_code == 200
            assert (await http.post("/v1/usage/reset", json={})).status_code == 403
            assert (await http.get("/v1/broken")).status_code == 500
            if ui:
                lines = (await http.get("/ui/api/logs")).json()["lines"]
                for level, text in [("WARNING", "refused POST"), ("INFO", "request failed: 403"),
                                    ("ERROR", "test request error")]:
                    assert any(row["level"] == level and text in row["message"] for row in lines), lines

    monkeypatch.setattr(uvicorn.Server, "main_loop", requests)
    before = logging_state()
    assert cli.main(["serve", "--port", "0"] + ([] if ui else ["--no-ui"])) == 0
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out == cli._banner(get_settings()) + "\n" and "MCP" in out.out
    assert logging_state() == before


@pytest.mark.parametrize("sdk", ["installed", "broken", "absent"])
def test_port_zero_mcp_and_health(sdk, monkeypatch, capsys):
    if sdk == "absent":
        monkeypatch.setitem(sys.modules, "mcp", None)
    else:
        pytest.importorskip("mcp")
        if sdk == "broken":
            monkeypatch.setitem(sys.modules, "mcp.server.streamable_http_manager", None)
    monkeypatch.setattr(server, "app", server.create_app(backend_factory=lambda: None))
    seen = {}

    async def requests(instance):
        port = instance.servers[0].sockets[0].getsockname()[1]
        root = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=root, trust_env=False) as http:
            reply = await http.post("/mcp", headers={"Accept": "application/json, text/event-stream"},
                                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            health = (await http.get("/health")).json()
        seen.update(port=port, root=root, reply=reply, url=health["mcp_url"],
                    guard=self_reason(ServerEntry("self", "http", url=root + "/mcp")))

    monkeypatch.setattr(uvicorn.Server, "main_loop", requests)
    assert cli.main(["serve", "--port", "0", "--no-ui"]) == 0
    out = capsys.readouterr()
    if sdk == "broken":
        assert out.err.count("MCP endpoint unavailable") == 1
        assert "streamable_http_manager" in out.err
    else:
        assert out.err == ""
    assert get_settings().port == seen["port"] > 0 and seen["guard"]
    assert seen["root"] + "/v1" in out.out and "/ui" not in out.out
    if sdk == "installed":
        assert seen["url"] == seen["root"] + "/mcp" and seen["url"] in out.out
        assert seen["reply"].status_code == 200 and "ask_qwen" in seen["reply"].text
    else:
        assert seen["url"] is None and "/mcp" not in out.out
        assert seen["reply"].status_code in (404, 503)


@pytest.mark.parametrize("func, level", [("_prepare", logging.INFO), ("_prepare", logging.WARNING),
                                         ("start", logging.ERROR), ("_configure_external", logging.WARNING)])
def test_quiet_mlx_startup_only(func, level, capsys):
    logger = logging.getLogger("qwen_proxy.mlx")

    def emit(name, severity, text):
        logger.handle(logger.makeRecord(logger.name, severity, __file__, 0, text, (), None, name))

    with cli._serve_logging(None):
        emit("start", logging.INFO, "setup detail")
        emit("_prepare", logging.DEBUG, "debug detail")
        emit(func, level, "startup status")
        emit("suggest", logging.WARNING, "inference failure")
        emit("_prepare", logging.WARNING, "retry failure")
    assert capsys.readouterr().err.splitlines() == ["startup status"]


def test_access_stdout_omits_the_whole_query(monkeypatch, capsys, caplog):
    monkeypatch.setattr(server, "app", FastAPI())
    # The in-process test client would also log its own URL.
    monkeypatch.setattr(logging.getLogger("httpx"), "disabled", True)
    target = "/unavailable?arbitrary=first%20value&key=probeValue?tail"

    async def requests(instance):
        port = instance.servers[0].sockets[0].getsockname()[1]
        access = logging.getLogger("uvicorn.access")
        access.addHandler(caplog.handler)
        try:
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
                assert (await http.get(target)).status_code == 404
        finally:
            access.removeHandler(caplog.handler)

    monkeypatch.setattr(uvicorn.Server, "main_loop", requests)
    assert cli.main(["serve", "--port", "0", "--log-level", "info"]) == 0
    out = capsys.readouterr()
    assert '"GET /unavailable HTTP/1.1" 404 Not Found' in out.out
    assert "arbitrary" not in out.out + out.err and "probeValue" not in out.out + out.err
    assert [r.args[2] for r in caplog.records if r.name == "uvicorn.access"] == [target]


def test_verbose_console_excludes_mcp_transport_logs(capsys):
    from qwen_proxy.mcp import manager

    logger = logging.getLogger("httpx")
    with cli._serve_logging("debug"):
        token = manager._in_transport.set(True)
        try:
            logger.warning("upstream?key=PRIVATE")
        finally:
            manager._in_transport.reset(token)
        logger.warning("outside MCP")
    err = capsys.readouterr().err
    assert "outside MCP" in err and "PRIVATE" not in err


def test_port_zero_bind_failure(monkeypatch, capsys):
    sockets = []
    bind = socket.socket.bind

    def fail(sock, address):
        if address[:2] != ("127.0.0.2", 0):
            return bind(sock, address)
        sockets.append(sock)
        raise OSError("test bind denied")

    monkeypatch.setattr(socket.socket, "bind", fail)
    assert cli.main(["--host", "127.0.0.2", "--port", "0"]) == 1
    out = capsys.readouterr()
    assert "test bind denied" in out.err and "127.0.0.2" in out.err and not out.out
    assert sockets and all(sock.fileno() == -1 for sock in sockets)


def test_port_zero_closes_reserved_socket_on_interrupt(monkeypatch):
    reserved = []

    def interrupted(instance, sockets=None):
        assert sockets and sockets[0].getsockname()[1] == get_settings().port > 0
        reserved.extend(sockets)
        raise KeyboardInterrupt

    monkeypatch.setenv("QWEN_PORT", "0")
    monkeypatch.setattr(uvicorn.Server, "run", interrupted)
    assert cli.main([]) == 0
    assert reserved and reserved[0].fileno() == -1


@pytest.mark.parametrize("args, debug, verbose", [
    (["--log-level", "info"], False, False),
    ([], True, True),
    (["--log-level", "trace"], False, True),
    (["--log-level", "warning"], True, False),
])
def test_console_diagnostics_are_opt_in(args, debug, verbose, monkeypatch, capsys):
    if debug:
        monkeypatch.setenv("QWEN_DEBUG", "1")

    async def requests(instance):
        port = instance.servers[0].sockets[0].getsockname()[1]
        logging.getLogger("qwen_proxy.server").debug("debug marker")
        async with httpx.AsyncClient(trust_env=False) as http:
            assert (await http.post(f"http://127.0.0.1:{port}/v1/usage/reset", json={})).status_code == 403

    monkeypatch.setattr(uvicorn.Server, "main_loop", requests)
    before = logging_state()
    assert cli.main(["--port", "0", *args]) == 0
    out = capsys.readouterr()
    assert "refused POST" in out.err
    assert ("debug marker" in out.err) is verbose
    assert ("Started server process" in out.err) is ("warning" not in args)
    assert ("POST /v1/usage/reset HTTP" in out.out) is ("warning" not in args)
    assert logging_state() == before


@pytest.mark.parametrize("args", [[], ["--log-level", "critical"]])
def test_bind_failure_is_visible_and_nonzero(args, capsys):
    before = logging_state()
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = str(busy.getsockname()[1])
        with pytest.raises(SystemExit) as failure:
            cli.main(["serve", "--port", port, *args])
    assert failure.value.code
    assert port in capsys.readouterr().err
    assert logging_state() == before


def test_startup_failure_reports_the_cause(monkeypatch, capsys):
    @asynccontextmanager
    async def fail(app):
        raise RuntimeError("test startup error")
        yield

    monkeypatch.setattr(server, "app", FastAPI(lifespan=fail))
    before = logging_state()
    with pytest.raises(SystemExit) as failure:
        cli.main(["--port", "0"])
    assert failure.value.code and "test startup error" in capsys.readouterr().err
    assert logging_state() == before


def test_bad_setting_and_login_prompt_survive(monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PROXY_BACKOFF", "-1")
    monkeypatch.setenv("QWEN_CODE_MODE", "explicit")
    offered = asyncio.Event()

    async def login():
        offered.set()
        return {"state": "pending", "opened": "none", "user_code": "TEST-CODE", "expires_at": time.time() + 60,
                "authorization_url": "https://example.invalid/approve"}

    async def done(instance):
        await asyncio.wait_for(offered.wait(), 2)

    monkeypatch.setattr(LOGIN, "start", login)
    monkeypatch.setattr(uvicorn.Server, "main_loop", done)
    assert cli.main(["--port", "0"]) == 0
    out = capsys.readouterr()
    assert "bad setting QWEN_PROXY_BACKOFF" in out.err
    assert "approve the code TEST-CODE" in out.out and "https://example.invalid/approve" in out.out
