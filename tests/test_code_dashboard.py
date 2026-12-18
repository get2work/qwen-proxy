"""The dashboard's Qwen Code routes (GET /ui/api/code, POST /ui/api/code/login, /login/cancel, /logout) through the
real create_app: login_flow.LOGIN is a fake with its interface, router.CODE a real route on code_fakes.FakeQwenCode."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from code_fakes import FakeQwenCode
from qwen_proxy.client import QwenClient
from qwen_proxy.code import login_flow, router
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen

BASE = "http://127.0.0.1:8090"
CODE_KEYS = {"mode", "logged_in", "plan", "reserve", "remaining_pct", "remaining_read_at", "remaining_pct_age_s",
             "exhausted_until", "cooldown_until", "requests", "fallbacks", "empty_replies", "last_error",
             "prompt_tokens", "cached_tokens", "history_chars", "duplicate_chars", "deduped_chars"}


class FakeLogin:
    """login_flow.LOGIN's interface; records what the routes asked of it."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.state = "idle"

    def snapshot(self) -> dict[str, Any]:
        pending = self.state == "pending"
        return {"state": self.state, "user_code": "ABCD-1234" if pending else None,
                "authorization_url": "https://chat.qwen.ai/device?user_code=ABCD-1234" if pending else None,
                "expires_at": 1_800_000_600 if pending else None, "opened": "chrome" if pending else None,
                "plan": None, "error": None}

    async def start(self, open_tab: bool = True) -> dict[str, Any]:
        self.calls.append(f"start open_tab={open_tab}")
        self.state = "pending"
        return self.snapshot()

    async def cancel(self) -> dict[str, Any]:
        self.calls.append("cancel")
        self.state = "idle"
        return self.snapshot()

    async def close(self) -> None:
        self.calls.append("close")

    def clear(self) -> None:
        self.calls.append("clear")
        self.state = "idle"


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def code(fake, monkeypatch):
    route = fake.route()
    monkeypatch.setattr(router, "CODE", route)
    yield route
    await route.close()


@pytest.fixture
def login(monkeypatch) -> FakeLogin:
    flow = FakeLogin()
    monkeypatch.setattr(login_flow, "LOGIN", flow)
    return flow


@pytest.fixture
def web() -> FakeQwen:
    set_settings(Settings(code_mode="prefer"))
    return FakeQwen()


@pytest.fixture
async def http(web):
    backend = QwenClient(web)
    app = create_app(backend_factory=lambda: backend)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        yield client


async def page_headers(http: httpx.AsyncClient) -> dict[str, str]:
    token = (await http.get("/ui/api/session")).json()["token"]
    return {"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"}


def no_secret(*responses: httpx.Response) -> None:
    for response in responses:
        assert "SECRET" not in response.text and "token" not in response.json(), response.text


async def test_get_shows_the_route_and_the_login_flow_without_contacting_anyone(http, fake, code, login, web):
    fake.log_in(code.auth, member_type="pro")
    login.state = "pending"
    reply = await http.get("/ui/api/code")
    body = reply.json()
    assert reply.status_code == 200 and set(body) == CODE_KEYS | {"login"}
    assert (body["mode"], body["logged_in"], body["plan"], body["reserve"]) == ("prefer", True, "pro", 20)
    assert body["login"] == login.snapshot() and body["login"]["user_code"] == "ABCD-1234"
    assert fake.requests == [] and login.calls == [] and [c for c in web.calls if c.method != "start"] == []
    no_secret(reply)


async def test_login_starts_the_flow_and_cancel_stops_it(http, code, login, fake):
    headers = await page_headers(http)
    started = await http.post("/ui/api/code/login", headers=headers)
    again = await http.get("/ui/api/code")
    cancelled = await http.post("/ui/api/code/login/cancel", headers=headers)
    assert started.status_code == 200 and started.json()["state"] == "pending"
    assert started.json()["authorization_url"].startswith("https://chat.qwen.ai/device")
    assert again.json()["login"]["state"] == "pending"
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "idle"
    assert login.calls == ["start open_tab=True", "cancel"] and fake.requests == []
    no_secret(started, again, cancelled)


async def test_logout_revokes_forgets_and_answers_the_new_snapshot(http, code, login, fake):
    credentials = fake.log_in(code.auth)
    login.state = "ok"
    reply = await http.post("/ui/api/code/logout", headers=await page_headers(http))
    body = reply.json()
    assert reply.status_code == 200 and body["logged_in"] is False and body["logged_out"] is True
    assert body["error"] is None and body["login"]["state"] == "idle"
    assert fake.revoked == [credentials.refresh_token] and not code.auth.path.exists()
    assert login.calls == ["cancel", "clear"]
    no_secret(reply)


async def test_a_failed_revoke_still_logs_out_here_and_says_so(http, code, login, fake):
    fake.log_in(code.auth)
    fake.firewall = True
    reply = await http.post("/ui/api/code/logout", headers=await page_headers(http))
    body = reply.json()
    assert reply.status_code == 200 and body["logged_in"] is False and body["logged_out"] is True
    assert "revoking at auth.qwen.ai failed" in body["error"] and not code.auth.path.exists()
    no_secret(reply)


async def test_logout_without_a_login_sends_nothing(http, code, login, fake):
    reply = await http.post("/ui/api/code/logout", headers=await page_headers(http))
    assert reply.json()["logged_out"] is False and reply.json()["error"] is None and fake.requests == []


@pytest.mark.parametrize("path", ["/ui/api/code/login", "/ui/api/code/login/cancel", "/ui/api/code/logout"])
async def test_the_writes_need_the_page_token_and_the_page_itself(http, code, login, fake, path):
    fake.log_in(code.auth)
    token = (await page_headers(http))["X-QP-Token"]
    bare = await http.post(path)
    wrong = await http.post(path, headers={"X-QP-Token": "nope", "Sec-Fetch-Site": "same-origin"})
    other_site = await http.post(path, headers={"X-QP-Token": token, "Sec-Fetch-Site": "cross-site"})
    get = await http.get(path)
    assert [bare.status_code, wrong.status_code, other_site.status_code] == [403, 403, 403]
    assert bare.json()["error"]["code"] == "bad_ui_token" and other_site.json()["error"]["code"] == "forbidden"
    assert get.status_code in (404, 405)
    assert login.calls == [] and fake.requests == [] and code.auth.status()["logged_in"] is True


async def test_the_status_get_is_refused_to_other_sites(http, login):
    reply = await http.get("/ui/api/code", headers={"Sec-Fetch-Site": "cross-site"})
    assert reply.status_code == 403 and login.calls == []
