"""Dashboard verification status through ASGI and BrowserTransport over FakeChrome. No app startup tasks."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from qwen_proxy import browser, captcha, cdp, client
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import QWEN_BASE_URL
from qwen_proxy.errors import QwenBlocked
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import chrome, fast, quiet_captcha  # noqa: F401 (fixtures)
from test_b_captcha import Clock
from test_hidden_tab import blocking_route, commands

PATH = "/ui/api/captcha/recheck"
REQUEST = "/api/v2/x"


def forbidden(*args, **kwargs):
    pytest.fail("status must not construct a client or start, probe or attach a browser")


@pytest.fixture
async def web(chrome, monkeypatch):
    set_settings(Settings(activity=0, backoff=0, captcha_solve=False))
    clock = Clock()
    state = captcha.CaptchaState(clock)
    monkeypatch.setattr(captcha, "CAPTCHA", state)
    monkeypatch.setattr(browser, "CAPTCHA", state)
    monkeypatch.setattr(cdp, "launch_chrome", forbidden)
    monkeypatch.setattr(client, "get_backend", forbidden)
    transport = fast(browser.BrowserTransport(port=chrome.port))
    monkeypatch.setattr(client, "_backend", QwenClient(transport))
    try:
        yield transport, clock
    finally:
        state.unblock()
        await transport.close()


@pytest.fixture
async def blocked(web, chrome, monkeypatch):
    transport, clock = web
    tab = blocking_route(chrome)
    tab.load = clock.now * 1000 - 500
    with pytest.raises(QwenBlocked):
        await transport.fetch_json(REQUEST)
    assert captcha.CAPTCHA.blocked and len(tab.started) == 1
    monkeypatch.setattr(cdp, "probe", forbidden)
    monkeypatch.setattr(cdp.CDPPage, "attach", forbidden)
    plain = tab.evaluate
    tab.ready = True
    tab.origin = QWEN_BASE_URL

    def evaluate(expression):
        if expression == browser._RECHECK_JS:
            return {"origin": tab.origin, "ready": tab.ready, "page": tab.load, "verification": tab.captcha is not None}
        return plain(expression)

    tab.evaluate = evaluate
    return tab


async def headers(http):
    token = (await http.get("/ui/api/session")).json()["token"]
    return {"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"}


async def check(expected, app=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app or create_app()), base_url="http://localhost") as http:
        response = await http.post(PATH, headers=await headers(http))
        assert response.status_code == 200 and response.json() == {"state": expected}


async def test_manual_reload_then_next_request(web, blocked, chrome):
    transport, clock = web
    seen = commands(blocked)
    other = chrome.add_tab("https://chat.qwen.ai/c/different")
    other.load = clock.now * 1000 + 10
    await check("verification")
    blocked.captcha = None
    await check("cooldown")  # merely dismissing the dialog is not a reload
    assert captcha.CAPTCHA.blocked and other.cdp_log == []
    assert len(seen) == 2
    with pytest.raises(QwenBlocked):
        await transport.fetch_json(REQUEST, token="different-fake-key")
    assert captcha.CAPTCHA.blocked and len(blocked.started) == 1

    seen.clear()
    blocked.load = clock.now * 1000 + 20
    await check("clear")
    assert not captcha.CAPTCHA.blocked and len(blocked.started) == 1
    await check("clear")
    assert seen == [("Runtime.evaluate", {"expression": browser._RECHECK_JS, "returnByValue": True,
                                         "userGesture": False})] * 2
    assert not (blocked.navigations or blocked.cookies or blocked.inputs or chrome.new_tabs or other.cdp_log)
    assert await transport.fetch_json(REQUEST) == {"success": True}
    assert len(blocked.started) == 2


async def test_post_only_and_guarded(blocked):
    blocked.captcha, blocked.load = None, 1_000_010
    seen = commands(blocked)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://localhost") as http:
        page = await headers(http)
        assert (await http.get(PATH, headers=page)).status_code in (404, 405)
        for sent in ({"Sec-Fetch-Site": "same-origin"}, {**page, "X-QP-Token": "wrong"},
                     {**page, "Sec-Fetch-Site": "cross-site"}, {"X-QP-Token": page["X-QP-Token"]}):
            assert (await http.post(PATH, headers=sent)).status_code == 403
        assert (await http.get("/ui/api/status")).json()["health"]["captcha"]["state"] == "blocked"
    assert seen == [] and captcha.CAPTCHA.blocked


async def test_no_existing_backend_or_page(web, chrome, monkeypatch):
    monkeypatch.setattr(cdp, "probe", forbidden)
    monkeypatch.setattr(cdp.CDPPage, "attach", forbidden)
    await check("unavailable")
    monkeypatch.setattr(client, "_backend", None)
    await check("unavailable")
    await check("unavailable", create_app(backend_factory=forbidden))
    assert chrome.new_tabs == 0 and not chrome.tab().cdp_log


async def test_injected_app_only_sees_its_own_cached_backend(blocked, web):
    blocked.captcha, blocked.load = None, 1_000_010
    seen = commands(blocked)
    app = create_app(backend_factory=forbidden)
    await check("unavailable", app)
    assert not seen and captcha.CAPTCHA.blocked
    app.state.backend = QwenClient(web[0])
    await check("clear", app)
    assert len(seen) == 1 and not captcha.CAPTCHA.blocked


@pytest.mark.parametrize("field,value,expected", [
    ("origin", "http://chat.qwen.ai", "unavailable"), ("origin", "https://chat.qwen.ai.example", "unavailable"),
    ("origin", "https://chat.qwen.ai:444", "unavailable"), ("ready", False, "unavailable"),
    ("load", None, "unavailable"), ("load", "different", "unavailable"), ("load", True, "unavailable"),
    ("load", 999_900, "cooldown"),  # newer than the last send but older than the block
    ("captcha", "slider", "verification"), ("captcha", "puzzle", "verification"), ("captcha", "block", "verification"),
])
async def test_no_clear_on_uncertainty_or_verification(blocked, field, value, expected):
    blocked.captcha, blocked.load = None, 1_000_010
    setattr(blocked, field, value)
    await check(expected)
    assert captcha.CAPTCHA.blocked and len(blocked.started) == 1


@pytest.mark.parametrize("change", ["missing", "wrong_generation", "other_session"])
async def test_no_clear_without_a_matching_block_record(web, blocked, change):
    transport, clock = web
    state = captcha.CAPTCHA
    blocked.captcha, blocked.load = None, clock.now * 1000 + 10
    if change == "missing":
        transport._block_load = None
    else:
        state.unblock()
        state.block(300, "300", page=transport._page if change == "wrong_generation" else None)
    await check("unavailable")
    assert state.blocked and len(blocked.started) == 1


@pytest.mark.parametrize("change", ["waiting", "solving", "human", "detached", "closed", "replaced"])
async def test_do_not_inspect_a_busy_missing_or_different_page(web, blocked, change, monkeypatch):
    transport, _ = web
    state = captcha.CAPTCHA
    seen = commands(blocked)
    if change == "waiting":
        state.begin()
    elif change == "solving":
        state._solve = asyncio.get_running_loop().create_future()
    elif change == "human":
        transport._humans = 1
    with monkeypatch.context() as patch:
        if change == "closed":
            patch.setattr(transport._page, "closed", True)
        elif change in ("detached", "replaced"):
            page = None if change == "detached" else cdp.CDPPage("unused")
            if page is not None:
                page.closed = False
                page.send = forbidden
            patch.setattr(transport, "_page", page)
        await check("verification" if change in ("waiting", "solving", "human") else "unavailable")
    assert not seen and state.blocked


@pytest.mark.parametrize("change", ["tab", "backend", "wait", "generation", "exception", "malformed"])
async def test_race_or_failed_read_does_not_clear(web, blocked, change, monkeypatch):
    transport, clock = web
    state = captcha.CAPTCHA
    blocked.captcha, blocked.load = None, clock.now * 1000 + 10
    plain = blocked.evaluate

    with monkeypatch.context() as patch:
        def evaluate(expression):
            result = plain(expression)
            if change == "tab":
                patch.setattr(transport, "_page", None)
            elif change == "backend":
                patch.setattr(client, "_backend", None)
            elif change == "wait":
                state.begin()
            elif change == "generation":
                state.unblock()
                state.block(300, "300", page=transport._page)  # same clock and attachment
            elif change == "exception":
                raise ValueError("private details")
            elif change == "malformed":
                del result["verification"]
            return result

        patch.setattr(blocked, "evaluate", evaluate)
        await check("verification" if change == "wait" else "unavailable")
    assert state.blocked and len(blocked.started) == 1


@pytest.mark.parametrize("replacement", [False, True])
async def test_send_uses_current_deadline_after_devtools_reply(web, blocked, replacement):
    transport, clock = web
    state = captcha.CAPTCHA
    blocked.captcha = None
    plain = blocked.evaluate

    def evaluate(expression):
        if expression == browser.BAXIA_READY_JS:
            blocked.evaluate = plain
            clock.now += 301
            if replacement:
                blocked.load = clock.now * 1000 + 10
                state.block(90, "300", page=transport._page)
                transport._block_generation = state.blocks  # the new waiter recorded the same original load
        return plain(expression)

    blocked.evaluate = evaluate
    if replacement:
        with pytest.raises(QwenBlocked) as error:
            await transport.fetch_json(REQUEST)
        assert error.value.retry_at == clock.now + 90 and state.blocked and len(blocked.started) == 1
    else:
        assert await transport.fetch_json(REQUEST) == {"success": True}
        assert not state.blocked and len(blocked.started) == 2


async def test_normal_send_still_observes_a_reload(web, blocked):
    transport, clock = web
    blocked.captcha, blocked.load = None, clock.now * 1000 + 10
    assert await transport.fetch_json(REQUEST) == {"success": True}
    assert not captcha.CAPTCHA.blocked and len(blocked.started) == 2
