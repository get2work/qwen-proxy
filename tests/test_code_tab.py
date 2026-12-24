"""Opening the Qwen Code approval page (code/tab.py, `qwen-proxy code login`): a fake DevTools endpoint on a free
port (never 9222), webbrowser.open replaced."""

from __future__ import annotations

import argparse
import json
import logging
import socket
import webbrowser
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from code_fakes import FakeQwenCode, FakeTime
from qwen_proxy import cdp, cli
from qwen_proxy.code import tab
from qwen_proxy.code.tab import devtools_port as real_devtools_port  # before conftest's no_real_tabs replaces it
from qwen_proxy.settings import get_settings

URL = "https://chat.qwen.ai/authorize?user_code=ABCD-1234&client=cli&entry=qwen_code&paywallScene=cli"
QWEN_TAB = {"id": "QWEN", "type": "page", "url": "https://chat.qwen.ai/c/abc", "title": "Qwen",
            "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/QWEN"}


class FakeDevTools:
    """Chrome's DevTools HTTP + browser websocket: records every HTTP path and every websocket message."""

    def __init__(self, *, headless: bool = False) -> None:
        self.headless = headless
        self.paths: list[str] = []
        self.messages: list[dict] = []
        self.sockets: list[str] = []
        self.targets = [dict(QWEN_TAB)]
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.server = TestServer(app, host="127.0.0.1", port=0)

    async def start(self) -> None:
        await self.server.start_server()
        assert self.port != cdp.DEFAULT_PORT

    @property
    def port(self) -> int:
        return self.server.port

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        self.paths.append(request.path_qs)
        if request.path == "/json/version":
            agent = "HeadlessChrome/150.0" if self.headless else "Chrome/150.0"
            return web.json_response({"Browser": agent, "User-Agent": f"Mozilla/5.0 {agent}",
                                      "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/browser/B"})
        if request.path == "/json/list":
            return web.json_response(self.targets)
        if request.path.startswith("/devtools/"):
            self.sockets.append(request.path)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for msg in ws:
                message = json.loads(msg.data)
                self.messages.append(message)
                if message.get("method") == "Target.createTarget":
                    self.targets.append({"id": "NEW", "type": "page", "url": message["params"]["url"]})
                    await ws.send_str(json.dumps({"id": message["id"], "result": {"targetId": "NEW"}}))
                else:
                    await ws.send_str(json.dumps({"id": message["id"], "error": {"message": "unexpected"}}))
            return ws
        return web.json_response({"error": "unexpected"}, status=404)


@pytest.fixture
async def chrome():
    server = FakeDevTools()
    await server.start()
    yield server
    await server.server.close()


@pytest.fixture
def browser(monkeypatch) -> list[str]:
    """webbrowser.open succeeds and records the URL."""
    asked: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: asked.append(url) or True)
    return asked


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_a_new_window_opens_over_devtools_and_the_qwen_tab_is_untouched(chrome, browser, caplog):
    caplog.set_level(logging.DEBUG)
    assert await tab.open_in_chrome(URL, port=chrome.port) == "chrome"
    assert chrome.messages == [{"id": 1, "method": "Target.createTarget", "params": {"url": URL, "newWindow": True}}]
    assert chrome.sockets == ["/devtools/browser/B"]  # the browser socket only: no session on the Qwen tab
    assert chrome.paths == ["/json/version", "/devtools/browser/B"]  # no /json/new, /json/activate, /json/close
    assert chrome.targets[0] == QWEN_TAB and [t["id"] for t in chrome.targets] == ["QWEN", "NEW"]
    assert browser == []
    assert "ABCD-1234" not in caplog.text


async def test_the_port_is_the_proxys_devtools_port(chrome, browser, monkeypatch):
    monkeypatch.setattr(cdp, "DEFAULT_PORT", chrome.port)
    monkeypatch.setattr(tab, "devtools_port", real_devtools_port)
    assert real_devtools_port() == chrome.port
    assert await tab.open_in_chrome(URL) == "chrome" and len(chrome.messages) == 1

    get_settings().browser = False  # QWEN_BROWSER=0: the proxy has no Chrome to open it in
    assert real_devtools_port() is None
    assert await tab.open_in_chrome(URL) == "browser" and browser == [URL] and len(chrome.messages) == 1


async def test_nothing_on_the_port_falls_back_to_the_default_browser(browser):
    assert await tab.open_in_chrome(URL, port=closed_port()) == "browser"
    assert browser == [URL]


async def test_a_headless_chrome_is_not_used(browser):
    chrome = FakeDevTools(headless=True)
    await chrome.start()
    try:
        assert await tab.open_in_chrome(URL, port=chrome.port) == "browser"
        assert chrome.messages == [] and browser == [URL]
    finally:
        await chrome.server.close()


@pytest.mark.parametrize("result", ["false", "raises"])
async def test_no_browser_at_all_is_none(monkeypatch, result):
    def refuse(url, *args, **kwargs):
        if result == "raises":
            raise webbrowser.Error("no runnable browser")
        return False

    monkeypatch.setattr(webbrowser, "open", refuse)
    assert await tab.open_in_chrome(URL, port=closed_port()) == "none"


@pytest.mark.parametrize(("platform", "port", "several", "opens"), [
    ("darwin", 0, True, "none"),                # an account that is linked to no browser account
    ("darwin", None, True, "none"),             # its own Chrome does not run: another account's may
    ("darwin", None, False, "browser"), ("win32", 0, True, "browser"), ("linux", 0, True, "browser"),
])
async def test_a_mac_with_several_accounts_never_hands_the_link_to_just_any_chrome(browser, monkeypatch, caplog, platform,
                                                                                  port, several, opens):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(tab, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(tab.accounts, "configured", lambda: several)
    assert await tab.open_in_chrome(URL, port=closed_port() if port is None else port) == opens
    assert browser == ([URL] if opens == "browser" else []) and "ABCD-1234" not in caplog.text


async def test_a_mac_still_opens_the_accounts_own_chrome(chrome, browser, monkeypatch):
    monkeypatch.setattr(tab, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(tab.accounts, "configured", lambda: True)
    assert await tab.open_in_chrome(URL, port=chrome.port) == "chrome" and browser == []


@pytest.mark.parametrize("url", [
    "https://evil.example/authorize?user_code=ABCD-1234",
    "https://chat.qwen.ai.evil.example/authorize",
    "http://chat.qwen.ai/authorize",
    "https://user@chat.qwen.ai/authorize",
    "https://chat.qwen.ai:8443/authorize",
    "https://chat.qwen.ai",
    "javascript:alert(1)",
    "https://chat.qwen.ai/authorize\nx",
    "file:///C:/Windows/win.ini",
])
async def test_only_chat_qwen_ai_pages_are_opened(chrome, browser, url):
    with pytest.raises(ValueError):
        await tab.open_in_chrome(url, port=chrome.port)
    assert chrome.paths == [] and browser == []


# -- qwen-proxy code login ---------------------------------------------------------------


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def auth(fake):
    clock = FakeTime()
    login = fake.auth(clock=clock, sleep=clock.sleep)
    yield login
    await login.close()


async def test_code_login_opens_the_page_in_chrome_and_still_prints_the_link(fake, auth, chrome, browser, monkeypatch,
                                                                              capsys, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(tab, "devtools_port", lambda: chrome.port)
    assert await cli._code_run(argparse.Namespace(action="login", no_browser=False), auth) == 0
    out = capsys.readouterr().out
    assert out.startswith("Opened the approval page in a new Chrome window.\n")
    assert f"Open {URL}\n" in out and "ABCD-1234" in out and "plan pro" in out
    assert [m["params"]["url"] for m in chrome.messages] == [URL] and browser == []
    assert "ABCD-1234" not in caplog.text


@pytest.mark.parametrize(("opens", "said"), [
    (True, "Opened the approval page in your browser.\n"),
    (False, "Could not open a browser; open this link yourself:\n"),
])
async def test_code_login_says_where_it_opened(fake, auth, monkeypatch, capsys, opens, said):
    monkeypatch.setattr(tab, "devtools_port", closed_port)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opens)
    assert await cli._code_run(argparse.Namespace(action="login", no_browser=False), auth) == 0
    out = capsys.readouterr().out
    assert out.startswith(said) and f"Open {URL}\n" in out and "ABCD-1234" in out


async def test_an_accounts_login_on_a_mac_prints_the_link_and_where_to_open_it(fake, auth, browser, monkeypatch, capsys):
    monkeypatch.setattr(tab, "sys", SimpleNamespace(platform="darwin"))
    assert await cli._code_run(argparse.Namespace(action="login", no_browser=False), auth, port=0) == 0
    out = capsys.readouterr().out
    assert out.startswith("Open this link yourself where you are signed in as this account, or in a private window:\n")
    assert f"Open {URL}\n" in out and browser == []


async def test_code_login_no_browser_only_prints(fake, auth, chrome, browser, monkeypatch, capsys):
    monkeypatch.setattr(tab, "devtools_port", lambda: chrome.port)
    args = cli._build_parser().parse_args(["code", "login", "--no-browser"])
    assert args.no_browser is True
    assert await cli._code_run(args, auth) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"Open {URL}\n") and "ABCD-1234" in out and "Opened" not in out
    assert chrome.paths == [] and browser == []
    assert cli._build_parser().parse_args(["code", "login"]).no_browser is False
