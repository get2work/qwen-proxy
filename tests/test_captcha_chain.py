"""The person is led to the account whose request needs them, and to no other: the alert's link, the status, the page behind the
link, its button, and the Chrome that comes to the front. Three accounts, each with a fake Chrome behind the real transport, on a
Mac whose tools are fakes; the page is the real one, in Node (tests/ui/open_page.mjs)."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

from account_fakes import ID_A, ID_B, LoginChrome, browser_account, configure, fast_browsers, local
from qwen_proxy import browser, captcha, cdp, chrome_process, notify, phone_alert, relogin
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import Group
from qwen_proxy.breaker import BREAKER
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_accounts_server import ask, refused
from test_accounts_state import until
from test_b_browser import CHALLENGE, Resp, quiet_captcha  # noqa: F401  (autouse fixture)
from test_captcha_accounts import FOCUS, click, fronts
from test_integration_chat import fresh_state  # noqa: F401  (autouse fixture)
from test_phone_alert import TOPIC, Publisher

COMPLETIONS = "/api/v2/chat/completions"
LIMIT = Resp(status=429, text=json.dumps({"success": False, "data": {"code": "quota_exhausted", "details": "You have reached the limit."}}))
WORK = {"X-Qwen-Project": "acme"}
PAGE = Path(__file__).parent / "ui" / "open_page.mjs"


def use(**changes) -> None:
    set_settings(Settings(**{"chat_title": "", "update_check": False, "project_header": True, "ntfy_url": TOPIC,
                             "wireguard": "10.77.0.5/24"} | changes))


@pytest.fixture
async def three(monkeypatch, quiet_captcha):  # noqa: F811
    """The default account ("main"), "work" (a) and "home" (b). ``raised``: whose process macOS was asked to bring forward."""
    fast_browsers(monkeypatch)
    use()
    notify.set_focus(True)
    raised, processes, publisher = [], {}, Publisher()

    def run(args, **options):
        if args[0] == chrome_process._LSOF:
            answer = next(str(pid) for pid, port in processes.items() if f"-iTCP@127.0.0.1:{port}" in args)
        else:
            raised.append({101: "main", 102: "a", 103: "b"}[int(args[-1])])
            answer = "front"
        return SimpleNamespace(returncode=0, stdout=answer, stderr="")

    async def no_launch(**kwargs):
        pytest.fail(f"launched a browser: {kwargs}")

    monkeypatch.setattr(cdp, "launch_chrome", no_launch)
    monkeypatch.setattr(chrome_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(chrome_process, "subprocess", SimpleNamespace(
        run=run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(notify, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setattr(phone_alert, "aiohttp", SimpleNamespace(
        ClientSession=publisher.session, ClientTimeout=aiohttp.ClientTimeout, DummyCookieJar=aiohttp.DummyCookieJar))
    async with LoginChrome("main") as main, LoginChrome("a") as a, LoginChrome("b") as b:
        for pid, chrome in zip((101, 102, 103), (main, a, b)):
            chrome.add_tab("https://chat.qwen.ai/")
            chrome.routes[f"/api/v2/projects/project-{chrome.name}"] = Resp(text=json.dumps(
                {"success": True, "data": {"id": f"project-{chrome.name}", "name": "acme", "custom_instruction": ""}}))
            chrome.routes["/api/v2/projects/"] = Resp(text=json.dumps(
                {"success": True, "data": [{"id": f"project-{chrome.name}", "name": "acme"}]}))
            processes[pid] = chrome.port
        configure(browser_account(ID_A, "work", a.port), browser_account(ID_B, "home", b.port),
                  groups=(Group("office", (ID_A, ID_B), projects=("acme",)),))
        backend = QwenClient(BrowserTransport(port=main.port))
        async with local(create_app(backend_factory=lambda: backend)) as http:
            yield SimpleNamespace(main=main, a=a, b=b, http=http, raised=raised, posts=publisher.posts)
        await phone_alert.close()
        await backend.close()
        await RUNTIMES.close()


def captcha_at(chrome) -> None:
    """The next message there meets a captcha, which stays until the person solves it."""
    answers = chrome.routes[COMPLETIONS]

    def challenge(args):
        chrome.routes[COMPLETIONS] = answers
        chrome.tab().captcha = "puzzle"
        return Resp(ct="text/html", chunks=[CHALLENGE])

    chrome.routes[COMPLETIONS] = challenge


def login_at(chrome, monkeypatch) -> None:
    """Nobody is signed in there, and Qwen wants a code for the login: only the person has it."""
    tab, plain = chrome.tab(), chrome.tab().evaluate
    tab.token = None

    def evaluate(expression):
        if "/*relogin*/" not in expression:
            return plain(expression)
        args = json.loads(expression.split("/*relogin*/", 1)[1][:-1])
        if args["op"] == "point":
            return {"x": 5, "y": 5, "hit": True}
        return {"host": "chat.qwen.ai", "token": bool(tab.token), "google": True, "code": not tab.token}

    monkeypatch.setattr(tab, "evaluate", evaluate)
    monkeypatch.setattr(relogin, "_POLL", 0.01)


async def waiting(three) -> tuple[dict, list[str | None]]:
    """The status as the page gets it, and the accounts that need the person in it (None: the default one)."""
    health = (await three.http.get("/ui/api/status")).json()["health"]
    rows = {None: health} | {row["id"]: row for row in health["accounts"]["browser"]}
    return health, [account for account, row in rows.items()
                    if row.get("captcha", {}).get("pending") or row.get("login", {}).get("waiting")]


def open_page(hash_: str, health: dict) -> dict:
    done = subprocess.run([shutil.which("node"), str(PAGE)], input=json.dumps({"hash": hash_, "health": health}),
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


async def nobody_waits(three) -> None:
    """A captcha that is kept for the person is looked at every 2 s once nobody waits for it."""
    async with asyncio.timeout(20):
        while (await waiting(three))[1]:
            await asyncio.sleep(0.02)


CASES = {"named": ("b", ID_B, "home"), "moved": ("b", ID_B, "home"), "login": ("b", ID_B, "home"),
         "default": ("main", None, "default")}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("mode", [None, "never", "wait", "now"])
@pytest.mark.parametrize("how", CASES)
async def test_everything_leads_to_the_account_whose_request_needs_the_person(three, monkeypatch, how, mode):
    """``mode``: QWEN_PROXY_ROTATE_CAPTCHA (None: rotation is off, except for the turn that moved). In every one the person is
    all that these requests have: nobody else can take them."""
    name, account, label = CASES[how]
    moves = {"rotate": mode is not None, "rotate_captcha": mode or "never"}
    use(**moves)
    chrome, headers = getattr(three, name), {"moved": WORK, "default": {}}.get(how, {"X-Qwen-Account": "home"})
    if how == "login":
        use(auto_login="google", **moves)
        login_at(chrome, monkeypatch)
    else:
        captcha_at(chrome)
    if how == "moved":                                                    # from "work", which is at its limit
        use(rotate=True, rotate_captcha=mode or "never")
        three.a.routes["/api/v2/chats/new"] = LIMIT
    turn = asyncio.ensure_future(ask(three.http, headers=headers))
    await until(lambda: three.raised and three.posts)

    # the Chrome: this account's tab and process, and nobody else's
    assert three.raised == [name]
    assert {n: fronts(getattr(three, n)) for n in ("main", "a", "b")} == {"main": 0, "a": 0, "b": 0} | {name: 1}

    # the alert: the account's page, and nothing else about it
    [(topic, alert)] = three.posts
    link = alert["headers"]["Click"]
    assert topic == TOPIC and link == "http://10.77.0.5:8090/ui#verify" + (f"/{account}" if account else "")
    assert alert["headers"]["Title"] == ("Login needed" if how == "login" else "CAPTCHA needed")
    assert not any(secret in str(alert) for secret in ("home", "work", "acme", "office", "@", "main"))

    # the status
    health, open_ = await waiting(three)
    assert open_ == [account]

    # the page behind the link, and its button
    page = await asyncio.to_thread(open_page, "#" + link.split("#")[1], health)
    assert "Waiting for you" + f"Account {label}. " in page["text"]
    assert page["sent"] == [[FOCUS, {"account": account} if account else {}]]
    [[path, body]] = page["sent"]
    assert await click(three.http, path, body) == {"ok": True}
    assert three.raised == [name] * 2 and fronts(chrome) == 2

    chrome.tab().captcha = None
    if how == "login":
        chrome.tab().token = "signed-in"
    reply = await turn
    assert reply.status_code == 200 and "same answer" in reply.text, reply.text
    assert three.raised == [name] * 2 and len(three.posts) == 1
    await nobody_waits(three)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("mode", ["wait", "now"])
async def test_a_captcha_that_sent_the_turn_on_still_leads_to_its_own_account(three, monkeypatch, mode):
    use(rotate=True, rotate_captcha=mode)
    if mode == "wait":
        monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", 0.5)    # for the 3 minutes
    captcha_at(three.a)
    reply = await ask(three.http, headers=WORK)                                       # "home" answers
    assert reply.status_code == 200 and reply.headers["X-Qwen-Account"] == ID_B, reply.text
    await until(lambda: three.raised and three.posts)
    health, open_ = await waiting(three)
    assert open_ == [ID_A] and three.raised == ["a"] and fronts(three.b) == fronts(three.main) == 0
    [(_, alert)] = three.posts
    assert alert["headers"]["Click"].endswith(f"#verify/{ID_A}")
    page = await asyncio.to_thread(open_page, f"#verify/{ID_A}", health)
    assert "Waiting for youAccount work. " in page["text"] and page["sent"] == [[FOCUS, {"account": ID_A}]]
    assert await click(three.http, *page["sent"][0]) == {"ok": True} and three.raised == ["a", "a"]
    assert (await ask(three.http, headers=WORK)).headers["X-Qwen-Account"] == ID_B    # and nobody is alerted again
    assert len(three.posts) == 1 and three.raised == ["a", "a"]
    three.a.tab().captcha = None
    await nobody_waits(three)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("mode", ["wait", "now"])
async def test_a_turn_that_meets_a_captcha_on_both_accounts_names_both_and_leads_to_each(three, monkeypatch, mode):
    use(rotate=True, rotate_captcha=mode)
    if mode == "wait":
        monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", 0.5)
    captcha_at(three.a)
    captcha_at(three.b)
    message = refused(await ask(three.http, headers=WORK), 503, "captcha_required")
    assert "in the Chrome of account work" in message and "no turn goes to another account" in message
    assert re.search(r"no account of group office can take it now \(work .*, home .*captcha\)", message), message
    await until(lambda: len(three.posts) == 2)
    assert [alert["headers"]["Click"].split("#")[1] for _, alert in three.posts] == [f"verify/{ID_A}", f"verify/{ID_B}"]
    health, open_ = await waiting(three)
    assert open_ == [ID_A, ID_B] and three.raised[0] == "a" and "main" not in three.raised
    page = await asyncio.to_thread(open_page, f"#verify/{ID_B}", health)
    assert "Waiting for youAccount home. " in page["text"]
    before = fronts(three.b)
    assert await click(three.http, *page["sent"][0]) == {"ok": True} and three.raised[-1] == "b" and fronts(three.b) > before
    three.a.tab().captcha = three.b.tab().captcha = None
    await nobody_waits(three)
    assert BREAKER.open and "main" not in three.raised


async def test_never_waits_at_the_first_account_and_names_it(three, monkeypatch):
    use(rotate=True, rotate_captcha="never")
    monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", 0.3)
    captcha_at(three.a)
    message = refused(await ask(three.http, headers=WORK), 503, "captcha_required")
    assert "a puzzle captcha is waiting in the Chrome of account work and was not solved within" in message
    assert three.raised == ["a"] and [alert["headers"]["Click"].split("#")[1] for _, alert in three.posts] == [f"verify/{ID_A}"]


async def test_two_accounts_at_once_come_one_after_the_other_and_a_click_goes_first(three):
    captcha_at(three.a)
    captcha_at(three.b)
    first = asyncio.ensure_future(ask(three.http, "work"))
    await until(lambda: three.raised == ["a"])
    second = asyncio.ensure_future(ask(three.http, "home"))
    await until(lambda: len(three.posts) == 2)
    assert [alert["headers"]["Click"].split("#")[1] for _, alert in three.posts] == [f"verify/{ID_A}", f"verify/{ID_B}"]
    assert (await waiting(three))[1] == [ID_A, ID_B]
    assert three.raised == ["a"] and fronts(three.b) == 0
    assert await click(three.http, FOCUS, {"account": ID_B}) == {"ok": True}
    assert three.raised == ["a", "b"] and fronts(three.b) == 1
    three.b.tab().captcha = None
    assert (await second).status_code == 200
    await until(lambda: three.raised == ["a", "b", "a"])
    three.a.tab().captcha = None
    assert (await first).status_code == 200
    assert three.raised == ["a", "b", "a"] and (await waiting(three))[1] == []


@pytest.mark.parametrize("name", ["home", None])
async def test_an_error_names_an_added_account_and_only_that(three, monkeypatch, name):
    monkeypatch.setattr(browser, "wait_for_human", partial(captcha.wait_for_human, timeout=0.2))
    captcha_at(three.b if name else three.main)
    message = refused(await ask(three.http, name), 503, "captcha_required")
    where = "the Chrome of account home" if name else "Chrome"
    assert f"a puzzle captcha is waiting in {where} and was not solved within" in message


async def test_a_caller_that_may_not_use_the_accounts_is_never_told_one(three, monkeypatch):
    monkeypatch.setattr(browser, "wait_for_human", partial(captcha.wait_for_human, timeout=0.2))
    use(rotate=True)
    captcha_at(three.a)
    async with local(three.http._transport.app, client=("192.168.1.9", 5)) as http:
        message = refused(await ask(http, headers=WORK), 403, "account_forbidden")
    assert "work" not in message and three.raised == [] and three.posts == []
