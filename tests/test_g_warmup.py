import asyncio
import socket
from pathlib import Path

import pytest
from aiohttp import web

from qwen_proxy import cli, warmup
from qwen_proxy.errors import TransportError
from qwen_proxy.settings import Settings


class FakeCdp:
    def __init__(self, *, up_after: int | None = 0, launch_error: Exception | None = None):
        self.up_after = up_after
        self.launch_error = launch_error
        self.probes = 0
        self.launched: list[dict] = []
        self.tabs: list[int] = []

    async def probe(self, port=9222):
        self.probes += 1
        if self.up_after is None:
            return None
        return {"Browser": "Chrome"} if self.probes > self.up_after else None

    async def launch_chrome(self, *, port, profile, headless, executable, own_session):
        if self.launch_error:
            raise self.launch_error
        self.launched.append({"port": port, "profile": profile, "headless": headless, "executable": executable} | ({"own_session": True} if own_session else {}))
        return object()

    async def open_tab(self, port):
        self.tabs.append(port)


@pytest.fixture
def cdp(monkeypatch):
    def install(fake: FakeCdp) -> FakeCdp:
        from qwen_proxy import cdp as module

        monkeypatch.setattr(module, "DEFAULT_PORT", 9222, raising=False)
        monkeypatch.setattr(module, "probe", fake.probe, raising=False)
        monkeypatch.setattr(module, "launch_chrome", fake.launch_chrome, raising=False)
        monkeypatch.setattr(warmup, "_open_qwen_tab", fake.open_tab)
        monkeypatch.setattr(warmup, "_LAUNCH_WAIT", 0.5)
        return fake

    return install


async def test_already_running_chrome_is_reused(cdp, capsys):
    fake = cdp(FakeCdp(up_after=0))
    assert await warmup.warmup(Settings()) == 0
    assert fake.launched == [] and fake.tabs == [9222]
    assert "already running" in capsys.readouterr().out


async def test_launches_with_profile_and_chrome_setting(cdp, tmp_path, capsys):
    fake = cdp(FakeCdp(up_after=2))
    settings = Settings(browser_profile=tmp_path / "profile", chrome=tmp_path / "chrome.exe", browser_headless=True)
    assert await warmup.warmup(settings) == 0
    assert fake.launched == [{"port": 9222, "profile": tmp_path / "profile", "headless": False,
                              "executable": str(tmp_path / "chrome.exe")}]
    assert fake.tabs == [9222]
    captured = capsys.readouterr()
    assert "chat.qwen.ai" in captured.out and "HEADLESS" in captured.err


async def test_launch_failure(cdp, capsys):
    cdp(FakeCdp(up_after=None, launch_error=TransportError("no Chrome found")))
    assert await warmup.warmup(Settings()) == 1
    assert "QWEN_PROXY_BROWSER_PATH" in capsys.readouterr().err


async def test_devtools_never_comes_up(cdp, capsys):
    fake = cdp(FakeCdp(up_after=None))
    assert await warmup.warmup(Settings()) == 1
    assert fake.launched and "did not open DevTools" in capsys.readouterr().err


async def test_tab_open_failure_is_only_a_warning(cdp, monkeypatch, capsys):
    cdp(FakeCdp(up_after=0))

    async def refuse(port):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(warmup, "_open_qwen_tab", refuse)
    assert await warmup.warmup(Settings()) == 0
    assert "open it in that window" in capsys.readouterr().err


def test_cli_warmup_uses_settings(cdp, monkeypatch, isolated_home):
    fake = cdp(FakeCdp(up_after=1))
    monkeypatch.setenv("QWEN_BROWSER_PROFILE", str(isolated_home / "p"))
    assert cli.main(["warmup"]) == 0
    assert fake.launched[0]["profile"] == Path(isolated_home / "p")


# --- the DevTools HTTP endpoint ------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def run_devtools(targets: list[dict]):
    opened: list[str] = []

    async def list_targets(request):
        return web.json_response(targets)

    async def new_target(request):
        opened.append(request.query_string)
        return web.json_response({"type": "page", "url": request.query_string})

    app = web.Application()
    app.router.add_get("/json/list", list_targets)
    app.router.add_put("/json/new", new_target)
    runner = web.AppRunner(app)
    await runner.setup()
    port = free_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, port, opened


@pytest.mark.parametrize(
    ("targets", "expect_open"),
    [
        ([], True),
        ([{"type": "page", "url": "about:blank"}, {"type": "service_worker", "url": "https://chat.qwen.ai/sw.js"}], True),
        ([{"type": "page", "url": "https://chat.qwen.ai/c/123"}], False),
    ],
)
async def test_open_qwen_tab(targets, expect_open):
    runner, port, opened = await run_devtools(targets)
    try:
        await warmup._open_qwen_tab(port)
    finally:
        await runner.cleanup()
    assert opened == (["https://chat.qwen.ai/"] if expect_open else [])
