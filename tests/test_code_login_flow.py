"""The background Qwen Code login (code/login_flow.py) against code_fakes.FakeQwenCode; the tab opener is a recorder."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from code_fakes import FakeQwenCode, FakeTime
from qwen_proxy.code import router, tab
from qwen_proxy.code.login_flow import LOGIN, LoginFlow

URL = "https://chat.qwen.ai/authorize?user_code=ABCD-1234&client=cli&entry=qwen_code&paywallScene=cli"
PENDING = (400, {"error": "authorization_pending"})
KEYS = {"state", "user_code", "authorization_url", "expires_at", "opened", "plan", "error"}


class Gate(FakeTime):
    """A FakeTime whose sleep waits for ``open``: the poll stays pending until the test lets it go on."""

    def __init__(self) -> None:
        super().__init__()
        self.open = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        await self.open.wait()
        await super().sleep(seconds)


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def auth(fake):
    clock = Gate()
    login = fake.auth(clock=clock, sleep=clock.sleep)
    login.time = clock
    yield login
    await login.close()


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    urls: list[str] = []

    async def open_in_chrome(url: str) -> str:
        urls.append(url)
        return "chrome"

    monkeypatch.setattr(tab, "open_in_chrome", open_in_chrome)
    return urls


async def settled(flow: LoginFlow) -> dict:
    for _ in range(500):
        if flow.snapshot()["state"] != "pending":
            return flow.snapshot()
        await asyncio.sleep(0.01)
    pytest.fail("the login never ended")


def device_posts(fake) -> int:
    return sum(r["path"] == "/api/oauth/device/code" for r in fake.requests)


async def test_start_is_pending_then_ok(fake, auth, opened, caplog):
    caplog.set_level(logging.INFO)
    flow = LoginFlow(auth)
    assert flow.snapshot() == dict.fromkeys(KEYS) | {"state": "idle"}
    fake.device_answers = [PENDING]
    pending = await flow.start()
    assert pending == {"state": "pending", "user_code": "ABCD-1234", "authorization_url": URL,
                       "expires_at": auth.time.now + 600, "opened": "chrome", "plan": None, "error": None}
    assert opened == [URL] and auth.load() is None
    auth.time.open.set()
    done = await settled(flow)
    assert done == {"state": "ok", "user_code": None, "authorization_url": None, "expires_at": None,
                    "opened": "chrome", "plan": "pro", "error": None}
    assert auth.status()["logged_in"] and auth.status()["plan"] == "pro"
    assert "logged in to Qwen Code (plan pro)" in caplog.text


async def test_an_expired_code_ends_expired_with_the_retry_hint(fake, auth, opened, caplog):
    fake.device_answers = [PENDING, (400, {"error": "expired_token"})]
    flow = LoginFlow(auth)
    auth.time.open.set()
    await flow.start()
    done = await settled(flow)
    assert done["state"] == "expired" and "expired" in done["error"]
    assert done["user_code"] is None and done["authorization_url"] is None
    assert auth.load() is None
    warning = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warning) == 1 and "qwen-proxy code login" in warning[0]


async def test_cancel_drops_the_pending_login(fake, auth, opened):
    flow = LoginFlow(auth)
    assert (await flow.start())["state"] == "pending"
    task = flow._task
    cancelled = await flow.cancel()
    assert cancelled["state"] == "idle" and cancelled["user_code"] is None and task.done()
    auth.time.open.set()
    await asyncio.sleep(0.05)
    assert auth.load() is None and len([r for r in fake.requests if r["path"] == "/api/oauth/token"]) == 0
    assert (await flow.cancel())["state"] == "idle"


async def test_start_is_idempotent_while_pending(fake, auth, opened):
    flow = LoginFlow(auth)
    first, second = await asyncio.gather(flow.start(), flow.start())
    third = await flow.start(open_tab=False)
    assert first == second == third and first["state"] == "pending"
    assert device_posts(fake) == 1 and opened == [URL]
    await flow.close()
    assert flow._task.done()


async def test_already_logged_in_is_ok_without_a_request(fake, auth, opened):
    fake.log_in(auth)
    requests = len(fake.requests)
    flow = LoginFlow(auth)
    snapshot = await flow.start()
    assert snapshot["state"] == "ok" and snapshot["plan"] == "pro" and snapshot["user_code"] is None
    assert len(fake.requests) == requests and opened == []


async def test_a_plan_without_qwen_code_fails_and_keeps_no_login(fake, auth, opened):
    fake.member_type = "free"
    flow = LoginFlow(auth)
    auth.time.open.set()
    await flow.start()
    done = await settled(flow)
    assert done["state"] == "failed" and "Plus or Pro" in done["error"] and done["plan"] is None
    assert auth.load() is None and not auth.path.exists() and fake.revoked


async def test_open_tab_false_opens_nothing(fake, auth, opened):
    flow = LoginFlow(auth)
    snapshot = await flow.start(open_tab=False)
    assert snapshot["state"] == "pending" and snapshot["opened"] is None and opened == []
    await flow.close()


async def test_a_refused_device_request_fails_at_once(fake, auth, opened):
    fake.firewall = True
    flow = LoginFlow(auth)
    snapshot = await flow.start()
    assert snapshot["state"] == "failed" and "QWEN_CODE_USER_AGENT" in snapshot["error"] and opened == []


async def test_no_browser_anywhere_still_gives_the_link(fake, auth, no_real_tabs):
    """The real opener, with conftest's no_real_tabs: no DevTools port, webbrowser.open says no."""
    flow = LoginFlow(auth)
    snapshot = await flow.start()
    assert snapshot["opened"] == "none" and snapshot["authorization_url"] == URL and no_real_tabs == [URL]
    await flow.close()


async def test_the_module_flow_uses_the_servers_route(fake, opened, monkeypatch):
    route = fake.route()
    monkeypatch.setattr(router, "CODE", route)
    try:
        snapshot = await LOGIN.start()
        assert snapshot["state"] == "pending" and device_posts(fake) == 1
        await LOGIN.close()
    finally:
        await route.close()


async def test_nothing_secret_in_snapshots_or_logs(fake, auth, opened, caplog):
    caplog.set_level(logging.DEBUG)
    fake.device_answers = [PENDING, PENDING]
    flow = LoginFlow(auth)
    seen = [flow.snapshot(), await flow.start()]
    auth.time.open.set()
    seen.append(await settled(flow))
    text = json.dumps(seen) + caplog.text
    assert fake.issued and not any(token in text for token in fake.issued)
    assert "SECRET" not in text and "dev-SECRET-1" not in text
    loud = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.INFO)
    assert "ABCD-1234" not in loud
    assert "ABCD-1234" not in json.dumps(seen[-1])
