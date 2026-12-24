"""The dashboard's captcha buttons act on the account they name: create_app over two real BrowserTransports on fake Chromes.
What the page sends is tests/ui/captcha_accounts.test.mjs."""

from __future__ import annotations

import time

import pytest

from account_fakes import ID_A, ID_B, configure, local
from qwen_proxy import accounts, browser, notify
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.contracts import QWEN_BASE_URL
from test_accounts_server import ask, world  # noqa: F401  (fixture)
from test_b_browser import quiet_captcha  # noqa: F401  (autouse fixture)
from test_integration_chat import fresh_state  # noqa: F401  (autouse fixture)

FOCUS, RECHECK = "/ui/api/captcha/focus", "/ui/api/captcha/recheck"


@pytest.fixture
def raised(monkeypatch) -> list[str]:
    """The DevTools address of each page whose Chrome the system was asked to raise."""
    pages: list[str] = []
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: pages.append(page.ws_url))
    return pages


async def click(http, path: str, body=None, **headers):
    page = {"X-QP-Token": (await http.get("/ui/api/session")).json()["token"], "Sec-Fetch-Site": "same-origin"}
    reply = await http.post(path, headers=page | headers, **({} if body is None else {"json": body}))
    assert reply.status_code == 200, reply.text
    return reply.json()


def fronts(chrome) -> int:
    return sum(tab.cdp_log.count("Page.bringToFront") for tab in chrome.tabs.values())


async def test_show_the_browser_raises_the_named_accounts_chrome_only(world, raised):
    await ask(world.http, "work")
    await ask(world.http, "home")
    RUNTIMES.web(world.configs[1]).captcha.begin()
    status = (await world.http.get("/ui/api/status")).json()["health"]
    assert [(row["id"], row["label"], row["captcha"]["pending"]) for row in status["accounts"]["browser"]] == [
        (ID_A, "work", False), (ID_B, "home", True)] and status["captcha"]["pending"] is False
    assert await click(world.http, FOCUS, {"account": ID_B}) == {"ok": True}
    assert (fronts(world.a), fronts(world.b)) == (0, 1)
    assert len(raised) == 1 and f":{world.b.port}/" in raised[0]
    assert await click(world.http, FOCUS, {"account": ID_A}) == {"ok": True}
    assert (fronts(world.a), fronts(world.b)) == (1, 1)


@pytest.mark.parametrize("body", [None, {}, {"account": None}, {"account": "default"}])
async def test_without_a_name_it_is_the_default_account(world, raised, monkeypatch, body):
    await ask(world.http, "work")
    asked = []

    async def focus():
        asked.append("default")
        return True

    monkeypatch.setattr(world.default, "focus", focus, raising=False)
    monkeypatch.setattr(world.default, "kind", "browser")
    assert await click(world.http, FOCUS, body) == {"ok": True}
    assert asked == ["default"] and fronts(world.a) == 0 and raised == []


@pytest.mark.parametrize("name", [ID_A, "work", "browser-unknown", 5, ["x"]])
async def test_an_account_that_is_not_in_use_is_not_started(world, raised, name):
    assert await click(world.http, FOCUS, {"account": name}) == {"ok": False}
    assert await click(world.http, RECHECK, {"account": name}) == {"state": "unavailable"}
    assert not RUNTIMES._web and world.a.tab().cdp_log == [] and raised == []


async def test_an_account_the_proxy_knows_but_did_not_use_stays_unused(world, raised):
    account = RUNTIMES.web(world.configs[0])
    assert await click(world.http, FOCUS, {"account": ID_A}) == {"ok": False}
    assert await click(world.http, RECHECK, {"account": ID_A}) == {"state": "unavailable"}
    assert not account.started and raised == []


async def test_an_account_that_was_removed_meanwhile_is_not_raised_by_its_id(world, raised):
    await ask(world.http, "home")
    configure(world.configs[0])                                           # its Chrome stays open until the proxy stops
    assert ID_B in RUNTIMES._web
    assert await click(world.http, FOCUS, {"account": ID_B}) == {"ok": False}
    assert await click(world.http, RECHECK, {"account": ID_B}) == {"state": "unavailable"}
    assert fronts(world.b) == 0 and raised == []


async def test_while_the_accounts_cannot_be_read_the_button_still_works(world, raised):
    await ask(world.http, "home")
    accounts.accounts_path().write_text("{broken", encoding="utf-8")
    assert await click(world.http, FOCUS, {"account": ID_B}) == {"ok": True}
    assert fronts(world.b) == 1 and len(raised) == 1


async def test_a_caller_that_may_not_see_the_accounts_cannot_raise_one(world, raised):
    await ask(world.http, "work")
    async with local(world.app, client=("192.168.1.9", 5)) as http:
        for name in (ID_A, "browser-unknown"):
            assert await click(http, FOCUS, {"account": name}) == {"ok": False}
            assert await click(http, RECHECK, {"account": name}) == {"state": "unavailable"}
    assert fronts(world.a) == 0 and raised == []


async def test_recheck_looks_at_the_named_accounts_tab_and_ends_its_block_only(world):
    await ask(world.http, "work")
    await ask(world.http, "home")
    a, b = (RUNTIMES.web(config) for config in world.configs)
    looked = []
    for account, chrome in ((a, world.a), (b, world.b)):
        transport, tab = account.client().transport, chrome.tab()
        account.captcha.block(300, "300", page=transport._page)
        transport._block_load, transport._block_generation = tab.load, account.captcha.blocks
        plain = tab.evaluate

        def evaluate(expression, tab=tab, plain=plain, name=account.label):
            if expression != browser._RECHECK_JS:
                return plain(expression)
            looked.append(name)
            return {"origin": QWEN_BASE_URL, "ready": True, "page": tab.load, "verification": False}

        tab.evaluate = evaluate
    assert await click(world.http, RECHECK, {"account": ID_B}) == {"state": "cooldown"}
    world.b.tab().load = time.time() * 1000 + 1000                                              # the person reloaded that tab
    assert await click(world.http, RECHECK, {"account": ID_B}) == {"state": "clear"}
    assert looked == ["home", "home"] and a.captcha.blocked and not b.captcha.blocked
    a.captcha.unblock()
