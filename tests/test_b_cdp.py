"""cdp.py: id-matched concurrent commands, dead-socket handling, events, target discovery and Chrome launch."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from qwen_proxy import cdp
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.cdp import CDPPage
from qwen_proxy.errors import ConnectionLost, TransportError, UpstreamTimeout
from qwen_proxy.settings import Settings


class Devtools:
    """A scripted DevTools server. ``mode`` controls how the page socket answers."""

    def __init__(self) -> None:
        self.mode = "reverse"
        self.targets: list[dict] = []
        self.put_new = 0
        self.server: TestServer | None = None
        self.sockets: list[web.WebSocketResponse] = []

    @property
    def port(self) -> int:
        return self.server.port

    def ws_url(self, tid: str = "p1") -> str:
        return f"ws://127.0.0.1:{self.port}/devtools/page/{tid}"

    async def socket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        batch: list[dict] = []
        async for msg in ws:
            data = json.loads(msg.data)
            method = data["method"]
            if self.mode == "binary":
                await ws.send_bytes(b"\x00")
                continue
            if self.mode == "close":
                await ws.close()
                break
            if self.mode == "silent":
                continue
            if method == "Emit":
                await ws.send_str(json.dumps({"method": "Test.event", "params": data["params"]}))
                await ws.send_str(json.dumps({"id": data["id"], "result": {}}))
            elif method == "Fail":
                await ws.send_str(json.dumps({"id": data["id"], "error": {"code": -32000, "message": "nope"}}))
            elif method == "Runtime.evaluate":
                expr = data["params"]["expression"]
                assert data["params"]["returnByValue"] and data["params"]["userGesture"]
                if expr == "throw":
                    result = {"result": {}, "exceptionDetails": {"text": "Uncaught", "exception": {"description": "Error: x"}}}
                else:
                    result = {"result": {"type": "string", "value": expr.upper()}}
                await ws.send_str(json.dumps({"id": data["id"], "result": result}))
            else:
                # Hold replies and answer a batch of 3 in reverse order.
                batch.append(data)
                if len(batch) == 3:
                    for item in reversed(batch):
                        await ws.send_str(json.dumps({"id": item["id"], "result": {"echo": item["params"]["n"]}}))
                    batch.clear()
        return ws

    async def json_list(self, request):
        return web.json_response(self.targets)

    async def json_new(self, request):
        if request.method != "PUT":
            return web.Response(status=405)
        self.put_new += 1
        return web.json_response({"id": "new", "type": "page", "url": "about:blank", "webSocketDebuggerUrl": self.ws_url("new")})

    async def version(self, request):
        return web.json_response({"Browser": "Fake"})

    async def __aenter__(self):
        app = web.Application()
        app.router.add_get("/devtools/page/{tid}", self.socket)
        app.router.add_get("/json/list", self.json_list)
        app.router.add_get("/json/version", self.version)
        app.router.add_route("*", "/json/new", self.json_new)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        return self

    async def __aexit__(self, *exc):
        for ws in self.sockets:
            await ws.close()
        await self.server.close()


@pytest.fixture
async def devtools():
    async with Devtools() as d:
        yield d


async def test_concurrent_sends_each_get_their_own_reply(devtools):
    page = await CDPPage.connect(devtools.ws_url())
    try:
        results = await asyncio.gather(*(page.send("Echo", {"n": n}) for n in range(3)))
        assert [r["echo"] for r in results] == [0, 1, 2]
    finally:
        await page.close()


async def test_error_reply_raises_transport_error(devtools):
    page = await CDPPage.connect(devtools.ws_url())
    try:
        with pytest.raises(TransportError, match="nope"):
            await page.send("Fail")
        assert not page.closed
    finally:
        await page.close()


async def test_evaluate_returns_value_and_raises_on_js_error(devtools):
    page = await CDPPage.connect(devtools.ws_url())
    try:
        assert await page.evaluate("abc") == "ABC"
        with pytest.raises(TransportError, match="Error: x"):
            await page.evaluate("throw")
    finally:
        await page.close()


@pytest.mark.parametrize("mode", ["close", "binary"])
async def test_dead_socket_fails_pending_and_marks_closed(devtools, mode):
    devtools.mode = mode
    page = await CDPPage.connect(devtools.ws_url())
    with pytest.raises(ConnectionLost):
        await page.send("Echo", {"n": 1})
    assert page.closed
    with pytest.raises(ConnectionLost):
        await page.send("Echo", {"n": 2})
    await page.close()


async def test_send_timeout_is_upstream_timeout(devtools):
    devtools.mode = "silent"
    page = await CDPPage.connect(devtools.ws_url())
    try:
        with pytest.raises(UpstreamTimeout):
            await page.send("Echo", {"n": 1}, timeout=0.05)
    finally:
        await page.close()


async def test_events_reach_sync_and_async_handlers_until_unsubscribed(devtools):
    page = await CDPPage.connect(devtools.ws_url())
    seen: list = []
    got = asyncio.Event()

    async def async_handler(params):
        seen.append(("async", params["v"]))
        got.set()

    unsub = page.on_event("Test.event", lambda p: seen.append(("sync", p["v"])))
    page.on_event("Test.event", async_handler)
    try:
        await page.send("Emit", {"v": 1})
        await asyncio.wait_for(got.wait(), 1)
        unsub()
        got.clear()
        await page.send("Emit", {"v": 2})
        await asyncio.wait_for(got.wait(), 1)
        assert seen == [("sync", 1), ("async", 1), ("async", 2)]
    finally:
        await page.close()


async def test_connect_to_nothing_is_connection_lost():
    with pytest.raises(ConnectionLost):
        await CDPPage.connect("ws://127.0.0.1:9/devtools/page/x")


async def test_probe(devtools):
    assert await cdp.probe(devtools.port) == {"Browser": "Fake"}
    assert await cdp.probe(9) is None


async def test_attach_prefers_a_qwen_page(devtools):
    devtools.targets = [
        {"id": "a", "type": "page", "url": "https://example.com/", "webSocketDebuggerUrl": devtools.ws_url("a")},
        {"id": "w", "type": "service_worker", "url": "https://chat.qwen.ai/sw.js", "webSocketDebuggerUrl": devtools.ws_url("w")},
        {"id": "q", "type": "page", "url": "https://chat.qwen.ai/c/1", "webSocketDebuggerUrl": devtools.ws_url("q")},
    ]
    page = await CDPPage.attach(devtools.port)
    try:
        assert page.target_id == "q" and not page.created and page.ws_url.endswith("/q")
        assert devtools.put_new == 0
    finally:
        await page.close()


async def test_attach_opens_a_new_tab_with_put_when_none_matches(devtools):
    page = await CDPPage.attach(devtools.port)
    try:
        assert page.created and page.url == "about:blank" and devtools.put_new == 1
    finally:
        await page.close()


async def test_attach_without_chrome_is_transport_error():
    with pytest.raises(TransportError):
        await CDPPage.attach(9)


def test_chrome_candidates_are_existing_paths(tmp_path, monkeypatch):
    chrome = tmp_path / "chrome"
    chrome.touch()
    monkeypatch.setattr(cdp, "_which", lambda name: str(tmp_path / name))
    assert cdp.chrome_candidates(platform="linux") == [chrome]


class FakeProc:
    def __init__(self, args, **kw):
        self.args, self.options = args, kw
        self.terminated = False
        FakeProc.last = self

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


async def test_launch_uses_profile_flags_and_waits_for_devtools(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    answers = iter([None, {"Browser": "x"}])

    async def probe(port):
        return next(answers)

    monkeypatch.setattr(cdp, "probe", probe)
    profile = tmp_path / "prof"
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    proc = await cdp.launch_chrome(port=9333, profile=profile, headless=True, executable=exe)
    assert proc is FakeProc.last and profile.is_dir()
    args = proc.args
    assert args[0] == str(exe) and args[-1] == "about:blank"
    for flag in ("--remote-debugging-port=9333", f"--user-data-dir={profile}", "--no-first-run",
                 "--no-default-browser-check", "--disable-blink-features=AutomationControlled",
                 "--disable-background-networking", "--headless=new"):
        assert flag in args
    assert proc.options["start_new_session"] is False
    answers = iter([{"Browser": "x"}])
    proc = await cdp.launch_chrome(port=9333, profile=profile, headless=False, executable=exe, own_session=True)
    assert proc.options["start_new_session"] is True


async def test_failed_launch_terminates_the_process(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    monkeypatch.setattr(cdp, "_LAUNCH_WAIT", 0.3)

    async def probe(port):
        return None

    monkeypatch.setattr(cdp, "probe", probe)
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    with pytest.raises(TransportError, match="did not open DevTools"):
        await cdp.launch_chrome(port=9333, profile=tmp_path / "p", headless=False, executable=exe)
    assert FakeProc.last.terminated
    assert "--headless=new" not in FakeProc.last.args


class Stubborn:
    """A browser that takes ``needs`` seconds to save its profile and close."""

    def __init__(self, needs: float) -> None:
        self.needs, self.asked = needs, []

    def terminate(self):
        self.asked.append("terminate")

    def kill(self):
        self.asked.append("kill")
        self.needs = 0.0

    def wait(self, timeout):
        self.asked.append(timeout)
        if self.needs > timeout:
            raise subprocess.TimeoutExpired("chrome", timeout)


def test_a_browser_is_asked_first_and_ended_for_good_when_it_stays(caplog):
    quick, stuck = Stubborn(4.9), Stubborn(60)
    cdp._terminate(quick)
    assert quick.asked == ["terminate", cdp._SAVE_WAIT] and not caplog.records
    cdp._terminate(stuck)
    assert stuck.asked == ["terminate", cdp._SAVE_WAIT, "kill", cdp._KILL_WAIT] and "ending it" in caplog.text


async def test_closing_ends_the_browser_it_started_within_the_shutdown():
    from qwen_proxy.server.app import SHUTDOWN_SECONDS

    assert cdp._SAVE_WAIT + cdp._KILL_WAIT <= SHUTDOWN_SECONDS - 1         # closing the page comes before it
    transport, mine = BrowserTransport(Settings(), port=9333), Stubborn(60)
    transport._proc = mine
    await transport.close()
    assert "kill" in mine.asked and transport._proc is None
    await transport.close()
    assert mine.asked.count("terminate") == 1


@pytest.mark.parametrize("where", ["probe", "pause"])
async def test_a_cancelled_launch_ends_the_browser_nobody_knows_of(monkeypatch, tmp_path, where):
    """Through BrowserTransport.start, as a request whose client leaves."""
    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    monkeypatch.setattr(FakeProc, "last", None, raising=False)
    waiting = asyncio.Event()

    async def probe(port):
        if FakeProc.last is not None:
            waiting.set()
            if where == "probe":
                await asyncio.sleep(30)
        return None

    monkeypatch.setattr(cdp, "probe", probe)
    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    transport = BrowserTransport(Settings(browser_path=str(exe), browser_profile=tmp_path / "p"), port=9333)
    starting = asyncio.ensure_future(transport.start())
    await asyncio.wait_for(waiting.wait(), 5)
    await asyncio.sleep(0.01)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert FakeProc.last.terminated and transport._proc is None
    await transport.close()


async def test_launch_without_any_browser_names_the_setting(monkeypatch, tmp_path):
    monkeypatch.setattr(cdp, "chrome_candidates", lambda: [])
    with pytest.raises(TransportError, match="QWEN_PROXY_BROWSER_PATH"):
        await cdp.launch_chrome(port=9333, profile=tmp_path / "p", headless=False, executable=None)
