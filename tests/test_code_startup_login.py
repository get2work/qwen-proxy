"""The Qwen Code login offered at server start (app._offer_code_login), through the real create_app lifespan, with
code_fakes.FakeQwenCode as auth.qwen.ai / api.qwen.ai and a recorder for the approval page's tab."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
import pytest

from code_fakes import FakeQwenCode
from fakes import FakeBackend
from qwen_proxy import captcha
from qwen_proxy.code import router, tab
from qwen_proxy.code.login_flow import LOGIN
from qwen_proxy.server import app as app_module
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import get_settings
from qwen_proxy.usage import USAGE
from test_code_login_flow import Gate

USER = [{"role": "user", "content": "hi"}]
URL = "https://chat.qwen.ai/authorize?user_code=ABCD-1234&client=cli&entry=qwen_code&paywallScene=cli"


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def code(fake, monkeypatch):
    """router.CODE on the fake, NOT logged in; its device poll waits for ``code.auth.time.open``."""
    clock = Gate()
    clock.now = time.time()  # the startup line counts the code's minutes on the wall clock
    route = fake.route(clock=clock, sleep=clock.sleep)
    route.auth.time = clock
    monkeypatch.setattr(router, "CODE", route)
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState())
    yield route
    await route.close()


class Opener:
    """tab.open_in_chrome: records URLs; holds until ``release`` when ``hold`` is set."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.hold = False
        self.release = asyncio.Event()

    async def __call__(self, url: str) -> str:
        self.urls.append(url)
        if self.hold:
            await self.release.wait()
        return "chrome"


@pytest.fixture
def opener(monkeypatch) -> Opener:
    value = Opener()
    monkeypatch.setattr(tab, "open_in_chrome", value)
    return value


def device_posts(fake) -> int:
    return sum(r["path"] == "/api/oauth/device/code" for r in fake.requests)


async def until(check, what: str) -> None:
    for _ in range(3000):  # saving a login waits for the disk, which can be busy
        if check():
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"never: {what}")


def started(app):
    """The real startup and shutdown (TestClient would run them on another thread's loop than the fake's)."""
    return app.router.lifespan_context(app)


async def test_mode_off_offers_nothing(fake, code, opener, no_real_tabs, capsys):
    assert get_settings().code_mode == "off"
    async with started(create_app(backend_factory=lambda: FakeBackend())):
        await asyncio.sleep(0.1)
        assert LOGIN.snapshot()["state"] == "idle"
    assert fake.requests == [] and opener.urls == [] and no_real_tabs == []
    assert "Qwen Code" not in capsys.readouterr().out


async def test_prefer_without_a_login_starts_one_flow_without_blocking_startup(fake, code, opener, capsys, caplog):
    caplog.set_level(logging.INFO)
    get_settings().code_mode = "prefer"
    opener.hold = True
    app = create_app(backend_factory=lambda: FakeBackend())
    context = started(app)
    await asyncio.wait_for(context.__aenter__(), 1.0)  # the tab is still opening: startup went on anyway
    try:
        await until(lambda: opener.urls, "the tab opened")
        assert LOGIN.snapshot()["state"] == "pending" and device_posts(fake) == 1
        opener.release.set()
        out: list[str] = []
        await until(lambda: out.append(capsys.readouterr().out) or "ABCD-1234" in "".join(out), "the code printed")
        text = "".join(out)
        assert "Qwen Code login: approve the code ABCD-1234 (valid 10 min)" in text and URL not in text
        server_lines = [r.getMessage() for r in caplog.records if r.name == "qwen_proxy.server"]
        assert any("Qwen Code is not logged in (QWEN_CODE_MODE=prefer)" in m and "new window" in m
                   for m in server_lines)
        assert opener.urls == [URL]

        code.auth.time.open.set()  # the person approves
        await until(lambda: LOGIN.snapshot()["state"] == "ok", "logged in")
        assert code.auth.status()["plan"] == "pro" and "logged in to Qwen Code (plan pro)" in caplog.text
        await asyncio.sleep(0.05)
        assert device_posts(fake) == 1  # once per start, never again
    finally:
        await context.__aexit__(None, None, None)
    loud = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
    assert "ABCD-1234" not in loud and "SECRET" not in caplog.text


async def test_the_terminal_gets_the_code_and_the_link_when_no_browser_opened(fake, code, monkeypatch, capsys,
                                                                             caplog):
    get_settings().code_mode = "explicit"

    async def nothing(url: str) -> str:
        return "none"

    monkeypatch.setattr(tab, "open_in_chrome", nothing)
    async with started(create_app(backend_factory=lambda: FakeBackend())):
        await until(lambda: LOGIN.snapshot()["state"] == "pending", "pending")
        await asyncio.sleep(0.05)
        out = capsys.readouterr().out
    assert "approve the code ABCD-1234 (valid 10 min)" in out and f"  at {URL}\n" in out
    assert any("open the link printed below" in r.getMessage() for r in caplog.records)
    assert LOGIN._task.done()  # shutdown dropped the pending login


async def test_an_expired_offer_is_not_retried(fake, code, opener, caplog):
    get_settings().code_mode = "prefer"
    fake.device_answers = [(400, {"error": "expired_token"})]
    code.auth.time.open.set()
    async with started(create_app(backend_factory=lambda: FakeBackend())):
        await until(lambda: LOGIN.snapshot()["state"] == "expired", "expired")
        await asyncio.sleep(0.1)
        assert device_posts(fake) == 1
    assert any("qwen-proxy code login" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


async def test_already_logged_in_offers_nothing(fake, code, opener):
    get_settings().code_mode = "prefer"
    fake.log_in(code.auth)
    requests = len(fake.requests)
    async with started(create_app(backend_factory=lambda: FakeBackend())):
        await asyncio.sleep(0.1)
        assert LOGIN.snapshot()["state"] == "idle"
    assert len(fake.requests) == requests and opener.urls == []


async def test_the_offer_waits_for_the_browser_step(fake, code, opener, monkeypatch):
    """With the real browser start (no backend_factory) the page opens only once that Chrome is up."""
    get_settings().code_mode = "prefer"
    browser_up = asyncio.Event()

    async def start_browser() -> None:
        await browser_up.wait()

    async def watch_account() -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(app_module, "_start_browser", start_browser)
    monkeypatch.setattr(app_module, "_watch_account", watch_account)
    async with started(create_app()):
        await asyncio.sleep(0.2)
        assert device_posts(fake) == 0 and opener.urls == []
        browser_up.set()
        await until(lambda: opener.urls, "the tab opened after the browser step")
        assert device_posts(fake) == 1


async def test_a_later_login_is_routed_without_a_restart(fake, code, opener):
    """A login made while the server runs (`qwen-proxy code login` in another process, or the dashboard) is seen by
    the next turn's routing."""
    settings = get_settings()
    settings.code_mode = "prefer"
    USAGE.parts["agent"] = {"remaining_percent": 80.0, "resets_at": None, "member_type": "pro", "low": None,
                            "low_credits": None}
    USAGE.read_at, USAGE.updated_at = USAGE._clock(), time.time()
    USAGE.parts_at["agent"] = USAGE.read_at
    web = FakeBackend()
    app = create_app(backend_factory=lambda: web)
    async with started(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
            before = await client.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": USER})
            assert before.status_code == 200 and "X-Qwen-Backend" not in before.headers
            assert router.CODE.decide({"model": "qwen4-max"}).reason == "not logged in to Qwen Code"

            fake.log_in(fake.auth())  # another CodeAuth on the same file: the CLI's
            after = await client.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": USER})
            assert after.status_code == 200 and after.headers["X-Qwen-Backend"] == "code"
            assert (await client.get("/health")).json()["code"]["logged_in"] is True
    assert len(web.requests) == 1 and len(fake.chat_bodies) == 1
