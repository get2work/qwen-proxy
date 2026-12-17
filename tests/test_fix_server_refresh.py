"""Review/live fixes: the browser's own login is renewed after a 401, auth failures are named, hints are not doubled."""

from __future__ import annotations

import base64
import json
import logging
import time

import httpx
import pytest

from fakes import FakeTransport
from qwen_proxy.browser import REFRESH_URL, BrowserTransport
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import AuthError, KeyExpired
from qwen_proxy.projects import PROJECTS, ProjectRef, ProjectRegistry, _failure
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import FakeChrome, Resp, fast, quiet_captcha  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen, qwen_sse

BASE = "http://127.0.0.1:8090"
EXPIRED_401 = json.dumps({"success": False, "data": {"code": "Unauthorized", "details": "Token has expired, please log in again."}})


def jwt(exp: float) -> str:
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")  # noqa: E731
    return f"{part({'alg': 'HS256'})}.{part({'exp': int(exp)})}.sig"


def page_refresh(tab, answer: Resp) -> None:
    """The tab answers an in-page refresh fetch (credentials: include) with ``answer``."""

    async def pause(args):
        assert args["credentials"] == "include" and args["refresh"] is True
        tab.live[args["id"]].resp = answer

    tab._pause_refresh = pause


REFRESHED = Resp(text=json.dumps({"success": True, "data": {"access_token": "new-access", "refresh_token": "r"}}))


@pytest.fixture(autouse=True)
def fresh_state():
    CACHE.clear()
    PROJECTS.clear()
    set_settings(Settings())
    yield
    CACHE.clear()
    PROJECTS.clear()


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def browser(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


# -- BrowserTransport.renew_login against a fake page --------------------------------------------


async def test_expired_page_token_is_refreshed_in_the_page_and_stored(chrome, browser):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 30)
    page_refresh(tab, REFRESHED)
    assert await browser.renew_login() is True
    assert tab.token == "new-access"
    [refresh] = [a for a in tab.started if REFRESH_URL in a["url"]]
    assert refresh["method"] == "GET" and refresh["local_token"] is False and "Authorization" not in refresh["headers"]
    assert "Fetch.enable" not in tab.cdp_log  # the page's own refresh_token cookie is used, not injected


async def test_valid_page_token_is_reused_without_a_refresh(chrome, browser):
    tab = chrome.tab()
    tab.token = jwt(time.time() + 900)
    assert await browser.renew_login() is True
    assert not any(REFRESH_URL in a["url"] for a in tab.started)


async def test_guest_page_has_nothing_to_renew(chrome, browser):
    chrome.tab().token = None
    assert await browser.renew_login() is False


async def test_refused_page_refresh_says_to_log_in_again(chrome, browser):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 30)
    page_refresh(tab, Resp(status=401, text=EXPIRED_401))
    with pytest.raises(KeyExpired, match="log in to chat.qwen.ai"):
        await browser.renew_login()


# -- 401 -> renew -> retry through the server, browser mode, no API key ----------------------------


def expiring_routes(chrome, tab) -> None:
    def gated(ok: Resp):
        return lambda _args: ok if tab.token == "new-access" else Resp(status=401, text=EXPIRED_401)

    chrome.routes["/api/v2/chats/new"] = gated(Resp(text=json.dumps({"success": True, "data": {"id": "chat-0001"}})))
    chrome.routes["/api/v2/chat/completions"] = gated(Resp(ct="text/event-stream", chunks=[qwen_sse("renewed")]))
    chrome.routes["/api/v2/models/"] = gated(Resp(text=json.dumps({"success": True, "data": {"data": [{"id": "qwen4-max"}]}})))


async def serve(browser):
    backend = QwenClient(browser)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(backend_factory=lambda: backend)), base_url=BASE)


async def test_chat_after_the_page_token_expired_is_renewed_and_retried(chrome, browser):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 30)
    page_refresh(tab, REFRESHED)
    expiring_routes(chrome, tab)
    async with await serve(browser) as client:
        response = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        models = await client.get("/v1/models")
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "renewed"
    assert [m["id"] for m in models.json()["data"]][:1] == ["qwen4-max"]
    assert sum(REFRESH_URL in a["url"] for a in tab.started) == 1


async def test_models_fallback_after_a_refused_renewal_is_a_warning(chrome, browser, caplog):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 30)
    page_refresh(tab, Resp(status=401, text=EXPIRED_401))
    expiring_routes(chrome, tab)
    async with await serve(browser) as client:
        with caplog.at_level(logging.WARNING, logger="qwen_proxy.server"):
            models = await client.get("/v1/models")
    assert models.status_code == 200 and "qwen3-coder-plus" in models.text  # the built-in list
    warning = next(r for r in caplog.records if "listing models" in r.getMessage())
    assert warning.levelno == logging.WARNING and "log in" in warning.getMessage().lower()


async def test_server_asks_the_transport_once_and_not_without_a_401():
    qwen = FakeQwen(AuthError("401"), qwen_sse("again"), renew=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(backend_factory=lambda: QwenClient(qwen))),
                                 base_url=BASE) as client:
        ok = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        assert ok.status_code == 200 and len(qwen.called("renew_login")) == 1
        qwen.replies.extend([AuthError("401"), AuthError("401 again")])
        failed = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "new"}]})
    assert failed.status_code == 401 and len(qwen.called("renew_login")) == 2


# -- projects: an HTTP 401 is an auth failure ---------------------------------------------------------


def test_project_http_401_is_an_auth_error():
    assert isinstance(_failure({"success": False, "status": 401, "raw": ""}, "list Qwen projects"), AuthError)


async def test_project_listing_401_raises_auth_error():
    t = FakeTransport(json_routes={("GET", "/api/v2/projects/"): {"success": False, "status": 401, "raw": "Unauthorized"}})
    with pytest.raises(AuthError):
        await ProjectRegistry().ensure(ProjectRef("alpha", None, "header", True), t, token=None, account=None)


# -- the "model not available" hint appears once ---------------------------------------------------------


async def test_model_hint_is_given_once():
    error = 'data: {"success":false,"data":{"code":"Not_Found","details":"model qwen9 not found"}}\n\n'
    qwen = FakeQwen(error, logged_in=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(backend_factory=lambda: QwenClient(qwen))),
                                 base_url=BASE) as client:
        response = await client.post("/v1/chat/completions", json={"model": "qwen9", "messages": [{"role": "user", "content": "hi"}]})
    message = response.json()["error"]["message"]
    assert response.status_code == 404 and message.lower().count("log in") == 1, message
