"""A computer on which qwen-proxy starts Chromes: ``cdp.launch_chrome`` replaced by fakes that listen on the account's real port,
keep a sign-in with their profile folder and say, as Chrome does, which profile they have. For tests of sign-ins and removals."""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from urllib.parse import unquote

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from account_fakes import LoginChrome, LoginTab
from qwen_proxy import cdp

QWEN = "https://chat.qwen.ai/"
_pids = itertools.count(900_001)


class StartedChrome(LoginChrome):
    """A Chrome with a profile folder. The sign-in is a file in it, so it is there again after a restart."""

    def __init__(self, port: int, profile: Path, *, headless: bool = False, name: str = "x") -> None:
        super().__init__(name)
        self.at, self.profile, self.headless = port, Path(profile), headless
        self.says_profile = True
        self.runs = False
        self.email = self._kept()

    def _kept(self) -> str:
        file = self.profile / "signed-in"
        return file.read_text(encoding="utf-8") if file.exists() else ""

    def add_tab(self, url: str) -> LoginTab:
        tab = super().add_tab(url)
        tab.token = f"SECRET-token-{self.email}" if self.email else None
        return tab

    def sign_in(self, email: str) -> None:
        """Somebody signs in in this window."""
        self.email = email
        self.profile.mkdir(parents=True, exist_ok=True)
        (self.profile / "signed-in").write_text(email, encoding="utf-8")
        for tab in self.tabs.values():
            tab.email, tab.token = email, f"SECRET-token-{email}"

    # -- DevTools

    async def version(self, request):
        kind = "HeadlessChrome" if self.headless else "Chrome"
        return web.json_response({"Browser": f"{kind}/140.0", "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.at}/devtools/browser/b"})

    async def new_target(self, request):
        self.new_tabs += 1
        return web.json_response(self.add_tab(unquote(request.query_string) or "about:blank").target())

    async def browser_socket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                break
            asked, result = json.loads(message.data), {}
            if asked["method"] == "SystemInfo.getInfo":
                line = f'"C:\\Chrome\\chrome.exe" --remote-debugging-port={self.at} --user-data-dir="{self.profile}" --no-first-run about:blank'
                result = {"commandLine": line if self.says_profile else ""}
            elif asked["method"] == "Browser.close":
                asyncio.ensure_future(self.quit())
            await ws.send_str(json.dumps({"id": asked["id"], "result": result}))
        return ws

    async def start(self) -> StartedChrome:
        self.profile.mkdir(parents=True, exist_ok=True)
        app = web.Application()
        app.router.add_get("/json/version", self.version)
        app.router.add_get("/json/list", self.list_targets)
        app.router.add_route("*", "/json/new", self.new_target)
        app.router.add_get("/devtools/page/{tid}", self.socket)
        app.router.add_get("/devtools/browser/b", self.browser_socket)
        self.server = TestServer(app, host="127.0.0.1", port=self.at)
        await self.server.start_server()
        self.runs = True
        self.add_tab("about:blank")
        return self

    async def quit(self) -> None:
        if self.runs:
            self.runs = False
            for tab in list(self.tabs.values()):
                await tab.kill()
            await self.server.close()


class Process:
    """What ``subprocess.Popen`` gives for one. It is ended from a worker thread."""

    def __init__(self, chrome: StartedChrome) -> None:
        self.chrome, self.pid, self.ends = chrome, next(_pids), 0
        self._loop = asyncio.get_running_loop()
        self._quitting = None

    def poll(self):
        return None if self.chrome.runs else 0

    def terminate(self) -> None:
        self.ends += 1
        self._quitting = asyncio.run_coroutine_threadsafe(self.chrome.quit(), self._loop)

    kill = terminate

    def wait(self, timeout=None):
        return self._quitting.result(timeout)


class Computer:
    """``chromes``: the ones that run or ran, by port, the latest. ``slow``: an event a start waits for. ``broken``: the error of
    every start."""

    def __init__(self) -> None:
        self.chromes: dict[int, StartedChrome] = {}
        self.launched: list[dict] = []
        self.processes: list[Process] = []
        self.slow: asyncio.Event | None = None
        self.broken: Exception | None = None

    async def launch(self, *, port, profile, headless, executable, own_session=False):
        self.launched.append({"port": port, "profile": Path(profile), "headless": headless})
        if self.broken is not None:
            raise self.broken
        assert not (port in self.chromes and self.chromes[port].runs), "a second start of a Chrome that runs"
        chrome = self.chromes[port] = StartedChrome(port, profile, headless=headless, name=f"p{port}")
        if self.slow is not None:
            await self.slow.wait()
        await chrome.start()
        self.processes.append(Process(chrome))
        return self.processes[-1]

    async def by_hand(self, port: int, profile: Path, **how) -> StartedChrome:
        """One that the server did not start, as ``qwen-proxy accounts login`` leaves it."""
        chrome = self.chromes[port] = await StartedChrome(port, profile, name=f"p{port}", **how).start()
        chrome.add_tab(QWEN)
        return chrome

    async def close(self) -> None:
        for chrome in self.chromes.values():
            await chrome.quit()


def install(monkeypatch) -> Computer:
    computer, probe = Computer(), cdp.probe

    async def quick(port=cdp.DEFAULT_PORT):  # Windows takes 2 s to say that nothing listens
        return await probe(port) if port in computer.chromes and computer.chromes[port].runs else None

    monkeypatch.setattr(cdp, "launch_chrome", computer.launch)
    monkeypatch.setattr(cdp, "probe", quick)
    return computer
