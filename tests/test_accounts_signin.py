"""Adding, signing in and removing accounts by button (signin.py, server/removing.py and their routes in server/accounts_api.py):
create_app over the real client, transport and Qwen Code login; signin_fakes' Chromes on the accounts' real ports, code_fakes'
auth.qwen.ai. Not covered here: a real Chrome (its window, what SystemInfo.getInfo says), Qwen's real answers, a Mac."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
from functools import partial
from types import SimpleNamespace

import pytest
from aiohttp import web

import signin_fakes
from account_fakes import CODE_A, HANGS, ID_A, ID_B, browser_account, code_account, configure, fast_browsers, local
from code_fakes import FakeQwenCode
from qwen_proxy import account_changes, accounts, cdp, cli, notify, relogin, signin, warmup
from qwen_proxy.account import ACCOUNT
from qwen_proxy.account_runtime import DEFAULT_WEB, RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.code import auth as code_auth
from qwen_proxy.code import router, tab
from qwen_proxy.errors import ConfigError
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog, shared
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.signin import SIGNINS
from test_accounts_api import change
from test_accounts_server import ask, refused
from test_b_browser import quiet_captcha  # noqa: F401  (autouse fixture)
from test_integration_chat import fresh_state  # noqa: F401  (autouse fixture)
from test_wireguard_guard import PEER, PORT, ROOT, TUNNEL

ME, SPARE = "me@example.com", "spare@example.com"
BROWSER = {"kind": "browser", "label": "spare"}
KEEP = {"delete_profile": False, "forget_chats": False}


def free_ports(count: int) -> list[int]:
    held = [socket.socket() for _ in range(count)]
    try:
        for sock in held:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in held]
    finally:
        for sock in held:
            sock.close()


@pytest.fixture
async def pc(monkeypatch, tmp_path):
    """The default account, signed in as ME in a Chrome that runs. ``pc.ports``: free ones for configured accounts."""
    fast_browsers(monkeypatch)
    monkeypatch.setattr(warmup, "_LOOK_EVERY", 0.01)
    monkeypatch.setattr(warmup, "_ASK_EVERY", 0.01)
    ports = free_ports(4)
    monkeypatch.setattr(account_changes, "_FIRST_PORT", ports[0])
    set_settings(Settings(chat_title="", update_check=False, code_mode="explicit"))
    computer = signin_fakes.install(monkeypatch)
    raised = []

    async def bring_forward(page, *, asked=False):
        raised.append((page.account.id if page.account else DEFAULT, asked, page.url))

    monkeypatch.setattr(notify, "bring_forward", bring_forward)
    home = await computer.by_hand(ports[3], tmp_path / "default-profile")
    home.sign_in(ME)
    default = QwenClient(BrowserTransport(port=home.at))
    app = app_module.create_app(backend_factory=lambda: default)
    app.state.backend = default                                        # as the start leaves it
    async with local(app) as http:
        yield SimpleNamespace(app=app, http=http, computer=computer, default=default, home=home, ports=ports, raised=raised)
    for task in SIGNINS.tasks():
        task.cancel()
    await asyncio.gather(*SIGNINS.tasks(), return_exceptions=True)
    await RUNTIMES.close()
    await default.close()
    await computer.close()


async def until(condition, seconds: float = 30):
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, "it did not happen"
        await asyncio.sleep(0.01)
    return found


async def row(pc, account_id: str, kind: str = "browser") -> dict:
    return next(r for r in (await pc.http.get("/ui/api/accounts")).json()[kind] if r["id"] == account_id)


async def over(pc, account_id: str, kind: str = "browser") -> dict:
    """The sign-in once it ended, as the page reads it."""
    await until(lambda: not SIGNINS.waits(account_id))
    return (await row(pc, account_id, kind))["signin"]


async def waiting(account_id: str) -> None:
    await until(lambda: SIGNINS.get(account_id).state == "waiting")


async def add(pc, **more) -> str:
    reply = await change(pc.http, "POST", "", BROWSER | more)
    assert reply.status_code == 200, reply.text
    return reply.json()["added"]


def chrome(pc, account_id: str) -> signin_fakes.StartedChrome:
    return pc.computer.chromes[accounts.load().find(account_id).port]


async def added(pc, email: str = SPARE, **more) -> str:
    """An account whose sign-in was confirmed."""
    account_id = await add(pc, **more)
    await waiting(account_id)
    chrome(pc, account_id).sign_in(email)
    assert (await over(pc, account_id))["state"] == "confirmed"
    return account_id


# -- adding and signing in -------------------------------------------------------------------------------------


async def test_a_new_account_opens_its_chrome_and_is_used_once_qwen_named_the_login(pc, caplog):
    caplog.set_level(logging.DEBUG)
    account_id = await add(pc)
    [account] = accounts.load().browser
    assert (account.id, account.label, account.port, account.custom_path) == (account_id, "spare", pc.ports[0], False)
    await waiting(account_id)
    shown = (await row(pc, account_id))["signin"]
    assert shown | {"since": 0, "until": 0} == {"state": "waiting", "reason": None, "message": None, "since": 0, "until": 0, "url": None,
                                                "code": None}
    assert shown["since"] < shown["until"]
    assert pc.computer.launched == [{"port": account.port, "profile": account.path, "headless": False}]
    window = chrome(pc, account_id)
    assert [t.url for t in window.tabs.values()] == ["about:blank", signin_fakes.QWEN]
    await until(lambda: pc.raised == [(account_id, True, signin_fakes.QWEN)])

    window.sign_in(SPARE)
    shown = await over(pc, account_id)
    assert (shown["state"], shown["reason"], shown["message"], shown["until"]) == ("confirmed", None, None, None)
    assert accounts.known_login(account_id) and accounts.known_login(DEFAULT)
    now = await row(pc, account_id)
    assert (now["signed_in"], now["running"], now["chats"], now["deletable"]) == (True, True, 0, True)
    assert (await ask(pc.http, "spare")).status_code == 200 and len(window.sent) == 1 and pc.home.sent == []
    assert (await row(pc, account_id))["chats"] == 1
    body = (await pc.http.get("/ui/api/accounts")).text
    own = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("qwen_proxy"))
    for secret in (SPARE, ME, "SECRET", str(accounts.accounts_path().parent), json.dumps(str(accounts.accounts_path().parent))[1:-1]):
        assert secret not in body and secret not in own.replace(json.dumps(secret), "")


async def test_the_answer_waits_for_no_chrome_and_other_requests_go_on(pc):
    pc.computer.slow = asyncio.Event()
    began = time.monotonic()
    reply = await change(pc.http, "POST", "", BROWSER)
    account_id = reply.json()["added"]
    assert reply.json()["browser"][1]["signin"]["state"] == "opening" and time.monotonic() - began < 5
    await until(lambda: pc.computer.launched)
    assert (await row(pc, account_id))["signin"] | {"since": 0} == {
        "state": "opening", "reason": None, "message": None, "since": 0, "until": None, "url": None, "code": None}
    assert (await ask(pc.http)).status_code == 200                       # the default account answers meanwhile
    pc.computer.slow.set()
    await waiting(account_id)


@pytest.mark.parametrize("whose", ["default", "home"])
async def test_the_login_of_another_account_is_refused_and_not_kept(pc, whose):
    """The default account's too, which nobody had asked about: it is the wrong one that people take most."""
    if whose == "home":
        await added(pc, "home@example.com", label="home")
    else:
        assert accounts.known_login(DEFAULT) is None
    account_id = await add(pc)
    await waiting(account_id)
    chrome(pc, account_id).sign_in(ME if whose == "default" else "HOME@example.com")
    shown = await over(pc, account_id)
    assert (shown["state"], shown["reason"]) == ("failed", "same_login")
    assert f"same Qwen login as {'the default account' if whose == 'default' else 'home'}." in shown["message"]
    assert "`" not in shown["message"] and "@" not in shown["message"]
    assert accounts.known_login(account_id) is None and accounts.load().find("spare")
    message = refused(await ask(pc.http, "spare"), 409, "account_wrong_login")
    assert "same Qwen login" in message and chrome(pc, account_id).sent == []
    # The right one, in the same window.
    chrome(pc, account_id).sign_in(SPARE)
    assert (await change(pc.http, "POST", f"/{account_id}/login", {})).status_code == 200
    assert (await over(pc, account_id))["state"] == "confirmed" and len(pc.computer.launched) == (1 if whose == "default" else 2)


@pytest.mark.parametrize("linked", [False, True])
async def test_another_login_than_before_or_than_the_linked_one_is_refused(pc, linked):
    known = configure(browser_account(ID_A, "work", pc.ports[0]), *([code_account(CODE_A, "work code", ID_A)] if linked else []))
    accounts.check_login(known.code[0] if linked else known.browser[0], "first@example.com")
    before = accounts.known_login(ID_A)
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    await waiting(ID_A)
    chrome(pc, ID_A).sign_in(SPARE)
    shown = await over(pc, ID_A)
    assert shown["reason"] == "wrong_login" and ("work code" in shown["message"]) is linked and "@" not in shown["message"]
    assert accounts.known_login(ID_A) == before


@pytest.mark.parametrize(("how", "reason", "words"), [
    ("nobody", "timeout", "Nobody signed in within"), ("hangs", "no_answer", "Your sign-in may be fine"),
    ("closed", "closed", "window was closed"), ("cancelled", "cancelled", "You can sign in again".lower())])
async def test_a_sign_in_that_is_not_confirmed_keeps_the_account_and_sends_nothing(pc, monkeypatch, how, reason, words):
    monkeypatch.setattr(warmup, "LOGIN_WAIT", 0.6 if how in ("nobody", "hangs") else 600)
    monkeypatch.setattr(relogin, "_ASK_TIMEOUT", 0.1)
    account_id = await add(pc)
    await waiting(account_id)
    window = chrome(pc, account_id)
    if how == "hangs":
        for tab_ in window.tabs.values():
            tab_.token, tab_.says = "t", HANGS
    elif how == "closed":
        await window.quit()
    elif how == "cancelled":
        reply = await change(pc.http, "POST", f"/{account_id}/login/cancel", {})
        assert next(r for r in reply.json()["browser"] if r["id"] == account_id)["signin"]["reason"] == "cancelled"
    shown = await over(pc, account_id)
    assert (shown["state"], shown["reason"], shown["until"]) == ("failed", reason, None) and words in shown["message"].lower() or words in shown["message"]
    assert SIGNINS.tasks() == [] and accounts.load().find("spare") and accounts.known_login(account_id) is None
    assert (await row(pc, account_id))["signed_in"] is not True
    if how != "closed":
        assert window.runs                                                     # the window stays
        assert (await ask(pc.http, "spare")).status_code in (401, 503) and window.sent == window.created == []


@pytest.mark.parametrize(("error", "words"), [
    (cdp.BrowserMissing("QWEN_PROXY_BROWSER_PATH=/Users/jane/x: no such executable"), "Install Chrome"),
    (cdp.BrowserExited("another process may be using the dedicated profile /Users/jane/p"), "quit it"),
    (cdp.TransportError("cannot start C:\\Users\\jane\\chrome.exe"), "Try again")])
async def test_a_chrome_that_does_not_start_is_said_without_a_path(pc, error, words, caplog):
    pc.computer.broken = error
    account_id = await add(pc)
    shown = await over(pc, account_id)
    assert (shown["state"], shown["reason"]) == ("failed", "no_chrome") and words in shown["message"] and "jane" not in shown["message"]
    assert "jane" not in caplog.text
    pc.computer.broken = None
    await change(pc.http, "POST", f"/{account_id}/login", {})
    await waiting(account_id)


async def test_a_port_that_another_program_took_is_said_before_a_chrome_is_started(pc):
    configure(browser_account(ID_A, "work", pc.ports[0]))
    other = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", pc.ports[0])
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    shown = await over(pc, ID_A)
    assert shown["reason"] == "refused" and f"port {pc.ports[0]}" in shown["message"] and pc.computer.launched == []
    other.close()
    account_id = await add(pc)                                                 # a new account gets another one
    assert accounts.load().find(account_id).port != pc.ports[0]


async def test_a_second_click_brings_the_same_window_forward_and_waits_once(pc):
    account_id = await add(pc)
    await waiting(account_id)
    task, window = SIGNINS.get(account_id).task, chrome(pc, account_id)
    await until(lambda: len(pc.raised) == 1)
    window.tabs["T2"].url = "https://accounts.google.com/signin?continue=https%3A%2F%2Fchat.qwen.ai"
    del window.tabs["T1"]
    for count in (2, 3):
        assert (await change(pc.http, "POST", f"/{account_id}/login", {})).status_code == 200
        await until(lambda: len(pc.raised) == count)
    assert SIGNINS.get(account_id).task is task and not task.done()
    assert len(pc.computer.launched) == 1 and list(window.tabs) == ["T2"]       # no tab next to the one at Google
    assert "google" in pc.raised[-1][2]


async def test_two_pages_that_add_the_same_name_at_once_make_one_account(pc):
    replies = await asyncio.gather(*[change(pc.http, "POST", "", BROWSER) for _ in range(2)])
    good, bad = sorted(replies, key=lambda r: r.status_code)
    assert (good.status_code, bad.status_code) == (200, 400)
    assert bad.json()["error"]["fields"] == {"label": "browser account 'spare' already has this name"}
    assert [a.label for a in accounts.load()] == ["spare"]
    await waiting(good.json()["added"])
    assert len(pc.computer.launched) == 1


async def test_a_request_during_the_sign_in_is_refused_and_opens_no_tab(pc):
    account_id = await add(pc)
    await waiting(account_id)
    window = chrome(pc, account_id)
    window.tabs["T2"].url = "https://accounts.google.com/signin"
    assert "being signed in" in refused(await ask(pc.http, "spare"), 401, "account_not_signed_in")
    assert len(window.tabs) == 2 and window.sent == window.created == []
    window.tabs["T2"].url = signin_fakes.QWEN
    window.sign_in(SPARE)
    assert (await over(pc, account_id))["state"] == "confirmed"
    assert (await ask(pc.http, "spare")).status_code == 200


async def test_an_account_that_works_goes_on_while_its_sign_in_is_checked_again(pc, monkeypatch):
    account_id = await added(pc)
    window = chrome(pc, account_id)
    monkeypatch.setattr(relogin, "_ASK_TIMEOUT", 5)
    held = window.tabs["T2"]
    held.says = HANGS
    await change(pc.http, "POST", f"/{account_id}/login", {})
    await waiting(account_id)
    held.says = None
    assert (await ask(pc.http, "spare")).status_code == 200


async def test_a_turn_that_needs_the_same_chrome_at_the_same_time_starts_no_second_one(pc):
    """``shared.STARTS`` begins it, then somebody clicks; Computer.launch fails the test on a second start."""
    configure(browser_account(ID_A, "work", pc.ports[0]))
    pc.computer.slow = asyncio.Event()
    transport = RUNTIMES.web(accounts.load().browser[0]).client().transport
    starting = asyncio.ensure_future(transport.start())
    await until(lambda: pc.computer.launched)
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    await asyncio.sleep(1.5)                                                   # it looked at the port, and waits
    assert len(pc.computer.launched) == 1 and SIGNINS.get(ID_A).state == "opening"
    pc.computer.slow.set()
    await starting
    await waiting(ID_A)
    assert len(pc.computer.launched) == 1


async def test_turns_may_go_to_an_account_again_as_soon_as_somebody_signed_in(pc):
    account_id = await add(pc)
    await waiting(account_id)
    member = SimpleNamespace(id=account_id, label="spare")
    shared.STARTS.fail(member, cdp.TransportError("nobody is signed in"))
    assert shared.STARTS.failed(account_id)
    chrome(pc, account_id).sign_in(SPARE)
    await over(pc, account_id)
    assert not shared.STARTS.failed(account_id)


async def test_a_chrome_that_a_command_opened_is_used_and_left_open_at_the_end(pc):
    known = configure(browser_account(ID_A, "work", pc.ports[0]))
    window = await pc.computer.by_hand(pc.ports[0], known.browser[0].path)
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    await waiting(ID_A)
    window.sign_in(SPARE)
    assert (await over(pc, ID_A))["state"] == "confirmed" and pc.computer.launched == [] and window.new_tabs == 0
    await RUNTIMES.close()
    assert window.runs


async def test_without_a_window_the_chrome_is_started_again_with_one(pc):
    set_settings(Settings(chat_title="", update_check=False, browser_headless=True))
    known = configure(browser_account(ID_A, "work", pc.ports[0]))
    assert (await ask(pc.http, "work")).status_code == 401
    assert [one["headless"] for one in pc.computer.launched] == [True]
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    await waiting(ID_A)
    assert [one["headless"] for one in pc.computer.launched] == [True, False] and pc.computer.processes[0].ends == 1
    await change(pc.http, "POST", f"/{ID_A}/login/cancel", {})
    # One that is not the proxy's is not ended.
    await RUNTIMES.close()
    window = await pc.computer.by_hand(pc.ports[0], known.browser[0].path, headless=True)
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    shown = await over(pc, ID_A)
    assert shown["reason"] == "refused" and "without a window" in shown["message"] and window.runs and len(pc.computer.launched) == 2


async def test_an_account_removed_or_renamed_on_the_command_line_meanwhile(pc):
    account_id = await add(pc)
    await waiting(account_id)
    assert await asyncio.to_thread(cli.main, ["accounts", "rename", "spare", "desk"]) == 0
    set_settings(Settings(chat_title="", update_check=False))
    chrome(pc, account_id).sign_in(ME)
    assert (await over(pc, account_id))["reason"] == "same_login"
    await change(pc.http, "POST", f"/{account_id}/login", {})
    window = chrome(pc, account_id)
    await change(pc.http, "POST", f"/{account_id}/login/cancel", {})
    window.sign_in("")
    await change(pc.http, "POST", f"/{account_id}/login", {})
    await waiting(account_id)
    assert await asyncio.to_thread(cli.main, ["accounts", "remove", "desk"]) == 0
    set_settings(Settings(chat_title="", update_check=False))
    window.sign_in(SPARE)
    await until(lambda: not SIGNINS.waits(account_id))
    assert SIGNINS.get(account_id).message == "The account was removed meanwhile."
    assert not (accounts.account_dir(account_id) / "login.json").exists()


async def test_how_a_sign_in_ended_is_shown_for_ten_minutes(pc, monkeypatch):
    account_id = await added(pc)
    assert (await row(pc, account_id))["signin"]
    SIGNINS.get(account_id)._ended -= signin.KEEP_SECONDS + 1
    assert (await row(pc, account_id))["signin"] is None


# -- the default account --------------------------------------------------------------------------------------------


async def test_the_default_account_signs_in_too(pc):
    pc.home.sign_in("")
    reply = await change(pc.http, "POST", "/default/login", {})
    assert reply.status_code == 200 and reply.json()["code"][0]["signin"] is None and "added" not in reply.json()
    await waiting(DEFAULT)
    pc.home.sign_in(ME)
    shown = await over(pc, DEFAULT)
    assert (shown["state"], shown["message"]) == ("confirmed", None) and ACCOUNT.logged_in is True
    assert accounts.known_login(DEFAULT) is None and not accounts.accounts_path().exists()  # nobody to compare it with
    assert pc.computer.launched == [] and DEFAULT_WEB.signing_in is False


async def test_the_default_account_is_told_that_it_is_the_same_login_as_another(pc):
    await added(pc)
    pc.home.sign_in(SPARE)
    await change(pc.http, "POST", "/default/login", {})
    shown = await over(pc, DEFAULT)
    assert shown["state"] == "confirmed" and "same Qwen login as spare" in shown["message"]


async def test_a_default_account_without_a_chrome_has_no_sign_in(pc):
    pc.default._transport = SimpleNamespace(kind="http", close=pc.default.transport.close)
    message = refused(await change(pc.http, "POST", "/default/login", {}), 409, "account_conflict")
    assert "API key" in message and SIGNINS.get(DEFAULT) is None


async def test_nothing_signs_in_by_itself_or_moves_the_mouse_while_a_person_does(pc, monkeypatch):
    set_settings(Settings(chat_title="", update_check=False, auto_login="google"))
    tried = []

    async def attempt(*args):
        tried.append(args)
        return relogin.Outcome("failed", "google", "x")

    monkeypatch.setattr(relogin, "_attempt", attempt)
    transport = pc.default.transport
    await transport.start()
    pc.home.sign_in("")
    await change(pc.http, "POST", "/default/login", {})
    await waiting(DEFAULT)
    assert transport._captcha_up() is True
    assert (await relogin.relogin(transport._page)).ok is False and tried == []
    await change(pc.http, "POST", "/default/login/cancel", {})
    assert transport._captcha_up() is False
    await relogin.relogin(transport._page)
    assert len(tried) == 1


# -- the end of the server ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["opening", "waiting"])
async def test_the_shutdown_ends_the_waiting_and_the_chrome_the_server_started(monkeypatch, pc, state):
    pc.computer.slow = asyncio.Event() if state == "opening" else None
    async with pc.app.router.lifespan_context(pc.app):
        account_id = await add(pc)
        await until(lambda: pc.computer.launched)
        if state == "waiting":
            await waiting(account_id)
    assert SIGNINS.tasks() == [] and SIGNINS.get(account_id).reason == "cancelled"
    assert not chrome(pc, account_id).runs and pc.home.runs and accounts.load().find("spare")


# -- removing ----------------------------------------------------------------------------------------------------------


def chat(number: int, account: str | None, project: str | None = None) -> None:
    CHATS.add(ChatRecord(f"{number:08d}-0000-4000-8000-000000000000", account, None, project, "SECRET TITLE", "qwen4-max", 1.0, 1.0))


def owners() -> list[str | None]:
    return sorted((record.account for record in CHATS.records()), key=str)


async def test_removing_ends_its_chrome_and_deletes_what_was_asked_for(pc):
    account_id = await added(pc, take_over=True)
    account = accounts.load().find(account_id)
    for number, owner in enumerate((account_id, account_id, None)):
        chat(number, owner)
    window = chrome(pc, account_id)
    reply = await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True, "forget_chats": True})
    body = reply.json()
    assert reply.status_code == 200 and [r["id"] for r in body["browser"]] == [DEFAULT]
    assert (body["groups"], body["configured"]) == ([], False) and "Group main is gone too" in body["notice"]
    assert not window.runs and not account.path.exists() and accounts.known_login(account_id) is None and owners() == [None]
    assert "Chrome profile was deleted" in body["notice"] and "2 recorded chats were dropped" in body["notice"]
    assert str(account.path) not in reply.text and SIGNINS.get(account_id) is None and account_id not in RUNTIMES._web
    refused(await ask(pc.http, account_id), 400, "unknown_account")
    assert pc.home.runs


async def test_removing_reports_an_unreadable_chat_list_after_the_account_is_gone(pc, monkeypatch):
    account_id = await added(pc)
    chat(1, account_id)
    CHATS.flush()

    def locked(path):
        raise PermissionError("PRIVATE")

    with monkeypatch.context() as bad:
        bad.setattr(CHATS, "_read", locked)
        reply = await change(pc.http, "DELETE", f"/{account_id}", {"forget_chats": True})
    assert reply.status_code == 200 and not accounts.load() and "PRIVATE" not in reply.text
    assert "could not be read" in reply.json()["notice"] and owners() == [account_id]


async def test_removing_leaves_the_profile_and_the_chats_unless_asked(pc):
    account_id = await added(pc)
    account = accounts.load().find(account_id)
    chat(1, account_id)
    reply = await change(pc.http, "DELETE", f"/{account_id}")                   # without a body
    assert reply.status_code == 200 and (account.path / "signed-in").exists() and owners() == [account_id]
    assert "stays on this computer, still signed in" in reply.json()["notice"] and "1 recorded chat stays" in reply.json()["notice"]
    assert not pc.computer.chromes[account.port].runs


async def test_removing_unlinks_its_qwen_code_account_and_says_what_its_group_loses(pc):
    configure(browser_account(ID_A, "work", pc.ports[0]), code_account(CODE_A, "work code", ID_A),
              groups=(Group("office", (ID_A,), (CODE_A,), ("app",)),))
    runtime = RUNTIMES.choose(CODE_A).code
    assert runtime._linked is RUNTIMES._web[ID_A]
    body = (await change(pc.http, "DELETE", f"/{ID_A}", KEEP)).json()
    assert "work code is no longer linked" in body["notice"] and "no browser account" in body["notice"]
    assert body["code"][1]["linked_browser"] is None and runtime._linked is None


@pytest.mark.parametrize("path", ["", "SECRET"])
async def test_a_chrome_that_a_command_opened_is_ended_too_unless_it_has_another_profile(pc, tmp_path, path):
    known = configure(browser_account(ID_A, "work", pc.ports[0]))
    profile = known.browser[0].path
    window = await pc.computer.by_hand(pc.ports[0], tmp_path / "everyday" if path else profile)
    profile.mkdir(parents=True, exist_ok=True)
    reply = await change(pc.http, "DELETE", f"/{ID_A}", {"delete_profile": True})
    if not path:
        assert reply.status_code == 200 and not window.runs and not profile.exists()
        return
    assert "nothing was removed" in refused(reply, 409, "account_conflict")
    assert window.runs and profile.exists() and accounts.load().find("work") and RUNTIMES._web[ID_A].leaving is False
    reply = await change(pc.http, "DELETE", f"/{ID_A}", KEEP)
    assert "Its Chrome is still open" in reply.json()["notice"] and window.runs and not accounts.load()


@pytest.mark.parametrize(("line", "own"), [
    (r'"C:\Program Files\Google\chrome.exe" --remote-debugging-port=9223 --user-data-dir="C:\Jane Doe\profile" --no-first-run', True),  # seen
    (r"chrome.exe --user-data-dir=C:\Jane Doe\profile --no-first-run", True), (r"chrome.exe --user-data-dir=c:\jane doe\PROFILE", True),
    (r'chrome.exe "--user-data-dir=C:\Jane Doe\profile" about:blank', True),
    (r'chrome.exe --user-data-dir="C:\Jane Doe\profile2" --x', False), (r"chrome.exe --user-data-dir=C:\Jane Doe\profile 2 --x", False),
    (r'chrome.exe --user-data-dir="C:\Jane Doe\profile\inner" --x', False), (r"chrome.exe --x=C:\Jane Doe\profile", False), ("", False)])
def test_which_profile_a_chrome_has(line, own):
    """The first one is what Chrome 159 on Windows answered to SystemInfo.getInfo; an unquoted one is what a Mac's is taken to be."""
    assert cdp._has_profile(line, r"C:\Jane Doe\profile") is own


async def test_an_account_that_answers_is_not_removed(pc):
    account_id = await added(pc)
    window, go_on = chrome(pc, account_id), asyncio.Event()
    answer = window.routes["/api/v2/chat/completions"]

    def slow(args):
        reply = answer(args)
        reply.chunks = [None] * 100_000 + reply.chunks
        window.answers = reply
        return reply

    window.routes["/api/v2/chat/completions"] = slow
    asking = asyncio.ensure_future(ask(pc.http, "spare"))
    await until(lambda: window.sent)
    message = refused(await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True}), 409, "account_conflict")
    assert "spare is answering a request" in message and window.runs and accounts.load().find("spare")
    window.answers.chunks[:] = window.answers.chunks[-1:]
    for live in (live for tab_ in window.tabs.values() for live in tab_.live.values()):
        live.pos = 0
    assert (await asking).status_code == 200 and not go_on.is_set()              # it was not disturbed
    assert (await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True})).status_code == 200


async def test_an_account_with_a_request_at_its_captcha_is_not_removed(pc):
    account_id = await added(pc)
    web_ = RUNTIMES._web[account_id]
    web_.captcha.begin()
    web_.turns.active = 1
    message = refused(await change(pc.http, "DELETE", f"/{account_id}", KEEP), 409, "account_conflict")
    assert "waits for you at a captcha of spare" in message
    web_.turns.active = 0                                                       # nobody waits there any more
    assert (await change(pc.http, "DELETE", f"/{account_id}", KEEP)).status_code == 200


async def test_what_comes_while_an_account_is_removed_starts_nothing(pc, monkeypatch):
    account_id = await added(pc)
    real, inside, go_on = account_changes.removed, asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(*args, **kwargs):
        loop.call_soon_threadsafe(inside.set)
        asyncio.run_coroutine_threadsafe(go_on.wait(), loop).result(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(account_changes, "removed", held)
    removing = asyncio.ensure_future(change(pc.http, "DELETE", f"/{account_id}", KEEP))
    await inside.wait()
    refused(await ask(pc.http, "spare"), 400, "unknown_account")
    assert "already" in refused(await change(pc.http, "DELETE", f"/{account_id}", KEEP), 409, "account_conflict")
    assert "being removed" in refused(await change(pc.http, "POST", f"/{account_id}/login", {}), 409, "account_conflict")
    go_on.set()
    assert (await removing).status_code == 200 and len(pc.computer.launched) == 1 and not pc.computer.chromes[pc.ports[0]].runs


async def test_when_the_file_cannot_be_changed_the_account_goes_on(pc, monkeypatch):
    account_id = await added(pc)
    monkeypatch.setattr(accounts, "_LOCK_WAIT", 0.2)
    with accounts.changing():
        refused(await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True}), 409, "account_conflict")
    assert accounts.load().find("spare").path.exists()
    assert (await ask(pc.http, "spare")).status_code == 200                     # its Chrome is started again, still signed in
    assert len(pc.computer.launched) == 2


async def test_removing_while_somebody_signs_in_ends_the_waiting(pc):
    account_id = await add(pc)
    await waiting(account_id)
    task = SIGNINS.get(account_id).task
    assert (await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True})).status_code == 200
    assert task.done() and SIGNINS.get(account_id) is None and not pc.computer.chromes[pc.ports[0]].runs


async def test_a_folder_of_ones_own_is_never_deleted(pc, tmp_path):
    own = tmp_path / "mine"
    own.mkdir()
    configure(accounts.BrowserAccount(ID_A, "work", str(own), pc.ports[0], custom_path=True))
    assert (await row(pc, ID_A))["deletable"] is False
    reply = await change(pc.http, "DELETE", f"/{ID_A}", {"delete_profile": True})
    assert "nothing was removed" in refused(reply, 409, "account_conflict") and str(tmp_path) not in reply.text
    assert own.exists() and accounts.load().find("work")
    assert (await change(pc.http, "DELETE", f"/{ID_A}", KEEP)).status_code == 200 and own.exists()


def _with_made_for(monkeypatch, made_for, real, account):
    monkeypatch.setattr(accounts, "made_for", made_for)
    return real(account)


@pytest.mark.parametrize(("what", "words"), [
    ("chats", "could not be written yet"), ("note", "whose login it was could not be deleted"), ("profile", "some files of its Chrome profile"),
    ("link", "some files of its Chrome profile")])
async def test_what_cannot_be_deleted_after_the_account_is_gone_is_said(pc, monkeypatch, what, words):
    """accounts.json is saved by then: "nothing was changed" would be a lie."""
    account_id = await added(pc)
    account = accounts.load().find(account_id)
    chat(1, account_id)
    CHATS.flush()
    with monkeypatch.context() as broken:
        if what == "chats":
            def locked(target, records):
                raise PermissionError(13, "in use", str(target))

            broken.setattr(CHATS, "_write", locked)
        elif what == "note":
            note = accounts.account_dir(account_id) / "login.json"
            note.unlink()
            note.mkdir()
        elif what == "link":
            def unresolved(account):
                raise ConfigError(f"{account.path}: cannot be resolved (OSError)")

            broken.setattr(account_changes, "delete_profile", partial(_with_made_for, broken, unresolved, account_changes.delete_profile))
        else:
            broken.setattr(account_changes, "_DELETE_WAITS", ())
            broken.setattr(account_changes.shutil, "rmtree", lambda *args, **kwargs: None)
        reply = await change(pc.http, "DELETE", f"/{account_id}", {"delete_profile": True, "forget_chats": True})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert words.lower() in body["notice"].lower() and str(accounts.accounts_path().parent) not in reply.text
    assert [r["id"] for r in body["browser"]] == [DEFAULT] and not accounts.load() and account_id not in RUNTIMES._web
    left = what in ("profile", "link")
    assert account.path.exists() is left and ("sign-in on this computer" in body["notice"]) is not left
    CHATS.flush()                                                              # as the next chat or the shutdown does
    assert account_id not in CHATS.path.read_text(encoding="utf-8")


async def test_a_folder_the_person_chose_survives_a_hand_edit_while_its_chrome_runs(pc, tmp_path):
    own = tmp_path / "mine"
    configure(accounts.BrowserAccount(ID_A, "work", str(own), pc.ports[0], custom_path=True))
    await change(pc.http, "POST", f"/{ID_A}/login", {})
    await waiting(ID_A)
    chrome(pc, ID_A).sign_in(SPARE)
    await over(pc, ID_A)
    configure(browser_account(ID_A, "work", pc.ports[0]))
    reply = await change(pc.http, "DELETE", f"/{ID_A}", {"delete_profile": True})
    assert reply.status_code in (200, 409) and (own / "signed-in").exists(), reply.text
    if reply.status_code == 200:
        assert "profile it used before" in reply.json()["notice"] and "with it the sign-in" not in reply.json()["notice"]


async def test_a_path_that_changes_during_the_removal_stops_it(pc, monkeypatch):
    configure(browser_account(ID_A, "work", pc.ports[0]))
    real, mine = account_changes.change, accounts.BrowserAccount(ID_A, "work", f"accounts/{ID_A}/other", pc.ports[0])
    mine.path.mkdir(parents=True)

    def edited_first(edit):
        configure(mine)
        return real(edit)

    monkeypatch.setattr(account_changes, "change", edited_first)
    reply = await change(pc.http, "DELETE", f"/{ID_A}", KEEP)
    assert "changed at the same time" in refused(reply, 409, "account_conflict") and accounts.load().find("work") == mine


async def test_a_new_account_whose_folder_cannot_be_made_is_not_added(pc):
    folder = accounts.account_dir(ID_A).parent
    assert (await change(pc.http, "POST", "", BROWSER | {"label": "jane@example.com"})).status_code == 400
    assert not folder.exists() or list(folder.iterdir()) == []
    if folder.exists():
        folder.rmdir()
    folder.write_text("in the way", encoding="utf-8")
    reply = await change(pc.http, "POST", "", BROWSER)
    assert reply.status_code == 502 and "nothing was changed" in reply.json()["error"]["message"] and not accounts.load()


def test_with_the_last_added_account_the_groups_go_too_unless_one_still_matters():
    one, two = browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302)
    code = code_account(CODE_A, "code", ID_A)
    both = Group("main", (DEFAULT, ID_A), (DEFAULT,), other_projects=True)

    def left(*groups: Group, browser=(one,), codes=()) -> tuple[Group, ...]:
        return account_changes.removed(accounts.Accounts(browser, codes, groups), one).groups

    assert left(both) == left(both, Group("office", (ID_A, DEFAULT), (DEFAULT,), ("app",))) == ()
    assert left(both, browser=(one, two)) == left(both, codes=(code,)) == (Group("main", (DEFAULT,), (DEFAULT,), other_projects=True),)
    # Without the group these projects' content would go to the default account; and a client can name a group without a project.
    for kept in (Group("office", (ID_A,), (DEFAULT,), ("app",)), Group("office", (DEFAULT, ID_A), (), ("app",)),
                 Group("office", (DEFAULT, ID_A), (DEFAULT,))):
        assert left(both, kept) == (both.without(ID_A), kept.without(ID_A))


# -- Qwen Code ------------------------------------------------------------------------------------------------------------


@pytest.fixture
async def code(pc, monkeypatch):
    """auth.qwen.ai: ``approve(email)`` is what the person does; ``answers`` other than that; ``opened``: the approval pages."""
    fake = FakeQwenCode()
    await fake.start()
    who, it = {}, SimpleNamespace(fake=fake, email=None, answers=[], opened=[], silent=False)

    async def token(request, record):
        if "device_code" not in record["form"].get("grant_type", ""):
            return await FakeQwenCode._token(fake, request, record)
        if it.answers:
            status, body = it.answers.pop(0)
            return web.json_response(body, status=status)
        if it.email is None:
            return web.json_response({"error": "authorization_pending"}, status=400)
        pair = fake.pair()
        who[pair["access_token"]], it.email = it.email, None
        return web.json_response(pair)

    async def userinfo(request, record):
        email = None if it.silent else who.get(fake.bearer(record))
        return web.json_response({"sub": "u", "member_type": fake.member_type, "email": email})

    async def open_in_chrome(url, *, port=None):
        it.opened.append(port)
        return "chrome" if port else "none"

    fake._token, fake._userinfo = token, userinfo
    monkeypatch.setattr(tab, "open_in_chrome", open_in_chrome)
    monkeypatch.setattr(code_auth, "CodeAuth", partial(code_auth.CodeAuth, base=fake.url(), sleep=lambda seconds: asyncio.sleep(0.01)))
    monkeypatch.setattr(router, "CODE", fake.route())
    it.approve = lambda email: setattr(it, "email", email)
    yield it
    for task in SIGNINS.tasks():
        task.cancel()
    await asyncio.gather(*SIGNINS.tasks(), return_exceptions=True)
    await RUNTIMES.close()
    await router.CODE.close()
    await fake.close()


async def add_code(pc, **more) -> str:
    return await add(pc, **{"kind": "code", "label": "spare-code"} | more)


async def test_a_code_account_is_approved_in_the_chrome_of_its_browser_account(pc, code):
    browser_id = await added(pc)
    account_id = await add_code(pc, browser=browser_id)
    await waiting(account_id)
    shown = (await row(pc, account_id, "code"))["signin"]
    assert shown["code"] == "ABCD-1234" and shown["url"].startswith("https://chat.qwen.ai/authorize?user_code=ABCD-1234")
    assert shown["until"] and "Chrome window of spare" in shown["message"] and code.opened == [pc.ports[0]]
    assert "SECRET" not in json.dumps(shown)
    code.approve(SPARE)
    shown = await over(pc, account_id, "code")
    assert (shown["state"], shown["url"], shown["code"]) == ("confirmed", None, None)
    now = await row(pc, account_id, "code")
    assert (now["logged_in"], now["verified"], now["linked_browser"]) == (True, True, browser_id)
    # Asked again, Qwen confirms the login it has: no new approval.
    await change(pc.http, "POST", f"/{account_id}/login", {})
    assert (await over(pc, account_id, "code"))["state"] == "confirmed" and len(code.opened) == 1


async def test_the_linked_chrome_is_opened_for_the_approval(pc, code):
    configure(browser_account(ID_A, "work", pc.ports[0]))
    account_id = await add_code(pc, browser=ID_A)
    await waiting(account_id)
    assert [one["port"] for one in pc.computer.launched] == [pc.ports[0]]


async def test_a_code_account_without_a_link_shows_the_address(pc, code):
    account_id = await add_code(pc, browser=None)
    await waiting(account_id)
    assert "Open the link where you are signed in" in (await row(pc, account_id, "code"))["signin"]["message"]
    assert code.opened == [0] and pc.computer.launched == []


@pytest.mark.parametrize(("whose", "reason", "words"), [("spare", "same_login", "same Qwen login as first"),
                                                        ("stranger", "wrong_login", "than that of spare")])
async def test_a_code_login_of_somebody_else_is_dropped_again(pc, code, whose, reason, words):
    browser_id = await added(pc)
    first = await add_code(pc, label="first")
    await waiting(first)
    code.approve(SPARE)
    assert (await over(pc, first, "code"))["state"] == "confirmed"
    account_id = await add_code(pc, **({"browser": browser_id} if whose == "stranger" else {}))
    await waiting(account_id)
    code.approve(SPARE if whose == "spare" else "stranger@example.com")
    shown = await over(pc, account_id, "code")
    assert (shown["state"], shown["reason"]) == ("failed", reason) and words in shown["message"] and "@" not in shown["message"]
    account = accounts.load().find(account_id)
    assert not account.path.exists() and len(code.fake.revoked) == 1 and accounts.known_login(account_id) is None
    assert accounts.load().find(first).path.exists()


@pytest.mark.parametrize(("answer", "plan", "reason", "words"), [
    ({"error": "access_denied"}, "pro", "refused", "declined"), ({"error": "expired_token"}, "pro", "timeout", "in time"),
    ({"error": "invalid_request"}, "pro", "no_answer", "did not answer as expected"), (None, "free", "refused", "Plus or Pro")])
async def test_a_code_login_that_comes_to_nothing_says_why(pc, code, answer, plan, reason, words):
    code.fake.member_type = plan
    code.answers = [(400, answer)] if answer else []
    code.approve(SPARE)
    account_id = await add_code(pc)
    shown = await over(pc, account_id, "code")
    assert (shown["state"], shown["reason"]) == ("failed", reason) and words in shown["message"] and "`" not in shown["message"]
    assert not accounts.load().find(account_id).path.exists()


async def test_a_code_login_nobody_could_check_is_kept_and_not_called_confirmed(pc, code):
    code.silent = True
    [account] = configure(code_account(CODE_A, "work code")).code
    accounts.check_login(account, SPARE)                                       # an older login was checked: not this one
    account_id = CODE_A
    await change(pc.http, "POST", f"/{account_id}/login", {})
    await waiting(account_id)
    code.approve(SPARE)
    shown = await over(pc, account_id, "code")
    assert (shown["state"], shown["reason"]) == ("failed", "no_answer") and "checked again" in shown["message"]
    now = await row(pc, account_id, "code")
    assert (now["logged_in"], now["verified"]) == (True, False) and accounts.verified(CODE_A) is False
    await change(pc.http, "POST", f"/{account_id}/login", {})
    assert (await over(pc, account_id, "code"))["reason"] == "no_answer" and len(code.opened) == 1
    code.silent = False
    await change(pc.http, "POST", f"/{account_id}/login", {})
    assert (await over(pc, account_id, "code"))["state"] == "confirmed" and len(code.opened) == 1


async def test_who_signs_in_again_because_the_login_is_the_wrong_one_can_approve_at_once(pc, code):
    [account] = configure(code_account(CODE_A, "work code")).code
    await change(pc.http, "POST", f"/{CODE_A}/login", {})
    await waiting(CODE_A)
    code.approve(SPARE)
    await over(pc, CODE_A, "code")
    (accounts.account_dir(CODE_A) / "login.json").unlink()
    accounts.check_login(account, "first@example.com")                         # what is kept there is somebody else's
    RUNTIMES._code[CODE_A]._checked = None
    await change(pc.http, "POST", f"/{CODE_A}/login", {})
    await waiting(CODE_A)
    assert len(code.fake.revoked) == 1 and len(code.opened) == 2
    code.approve("first@example.com")
    assert (await over(pc, CODE_A, "code"))["state"] == "confirmed"


async def test_cancelling_a_code_login_stops_asking_for_it(pc, code):
    account_id = await add_code(pc)
    await waiting(account_id)
    reply = await change(pc.http, "POST", f"/{account_id}/login/cancel", {})
    signed = next(r for r in reply.json()["code"] if r["id"] == account_id)["signin"]
    assert (signed["reason"], signed["url"], signed["code"]) == ("cancelled", None, None)
    asked = len(code.fake.requests)
    await asyncio.sleep(0.1)
    assert len(code.fake.requests) == asked and RUNTIMES._code[account_id].flow.snapshot()["state"] == "idle"


async def test_a_code_login_never_goes_into_a_file_that_is_not_qwen_proxys(pc, code):
    [account] = configure(accounts.CodeAccount(CODE_A, "work code", "notes.json")).code     # a hand edit
    account.path.write_text('{"mine": 1}', encoding="utf-8")
    await change(pc.http, "POST", f"/{CODE_A}/login", {})
    shown = await over(pc, CODE_A, "code")
    assert shown["reason"] == "refused" and "notes" not in shown["message"] and code.opened == []
    assert account.path.read_text(encoding="utf-8") == '{"mine": 1}' and (await row(pc, CODE_A, "code"))["deletable"] is False


async def test_a_code_account_that_answers_is_not_removed(pc, code):
    account_id = await add_code(pc)
    code.approve(SPARE)
    await over(pc, account_id, "code")
    summary = eventlog.RequestSummary("1", "t", "/v1/chat/completions", account=account_id)
    eventlog.REQUESTS.begin(summary)
    message = refused(await change(pc.http, "DELETE", f"/{account_id}", {"delete_credentials": True}), 409, "account_conflict")
    assert "spare-code is answering" in message and accounts.load().find(account_id).path.exists()
    eventlog.REQUESTS.add(summary)
    assert (await change(pc.http, "DELETE", f"/{account_id}", {"delete_credentials": True})).status_code == 200


@pytest.mark.parametrize("delete", [True, False])
async def test_removing_a_code_account(pc, code, delete):
    account_id = await add_code(pc)
    code.approve(SPARE)
    await over(pc, account_id, "code")
    path = accounts.load().find(account_id).path
    reply = await change(pc.http, "DELETE", f"/{account_id}", {"delete_credentials": delete})
    assert reply.status_code == 200 and [r["id"] for r in reply.json()["code"]] == [DEFAULT] and account_id not in RUNTIMES._code
    assert path.exists() is not delete and len(code.fake.revoked) == int(delete)
    assert ("ended and deleted" if delete else "still valid") in reply.json()["notice"]


@pytest.mark.parametrize(("how", "words", "file"), [
    ("locked", "could not be ended and deleted", True), ("unwritable", "could not be ended and deleted", True),
    ("qwen", "Qwen could not be told to end it", False), ("held", "was ended at Qwen, but its file", True),
    ("close", "was ended and deleted", False)])
async def test_a_code_login_that_cannot_be_deleted_after_the_account_is_gone_is_said(pc, code, monkeypatch, how, words, file):
    account_id = await add_code(pc)
    code.approve(SPARE)
    await over(pc, account_id, "code")
    path, runtime = accounts.load().find(account_id).path, RUNTIMES._code[account_id]

    def denied(*args, **kwargs):
        raise PermissionError(13, "in use", str(path))

    async def unavailable(*args, **kwargs):
        raise code_auth.AuthUnavailable("revoke: HTTP 503", status=503)

    async def broken_close():
        raise RuntimeError(str(path))

    if how == "locked":
        monkeypatch.setattr(code_auth, "_LOCK_WAIT", 0.1)
        held = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT)   # another qwen-proxy
        assert code_auth._try_lock(held)
    elif how == "unwritable":
        monkeypatch.setattr(runtime.route.auth, "_lock_file", denied)
    elif how == "qwen":
        monkeypatch.setattr(runtime.route.auth, "_ask", unavailable)
    elif how == "held":
        monkeypatch.setattr(runtime.route.auth, "_unlink", lambda waits: False)
        monkeypatch.setattr(runtime.route.auth, "_write", denied)
    else:
        monkeypatch.setattr(runtime, "close", broken_close)
    reply = await change(pc.http, "DELETE", f"/{account_id}", {"delete_credentials": True})
    if how == "locked":
        os.close(held)
    assert reply.status_code == 200 and words in reply.json()["notice"], reply.text
    assert not accounts.load() and account_id not in RUNTIMES._code and path.exists() is file
    assert len(code.fake.revoked) == int(how in ("held", "close"))


async def test_the_login_file_the_person_chose_survives_a_later_hand_edit(pc, code, tmp_path):
    mine = tmp_path / "mine.json"
    configure(accounts.CodeAccount(CODE_A, "work code", str(mine), custom_path=True))
    await change(pc.http, "POST", f"/{CODE_A}/login", {})
    await waiting(CODE_A)
    code.approve(SPARE)
    assert (await over(pc, CODE_A, "code"))["state"] == "confirmed" and mine.exists()
    configure(code_account(CODE_A, "work code"))                               # now the proxy's own place, without a login
    now = await row(pc, CODE_A, "code")
    assert (now["deletable"], now["logged_in"]) == (True, False)
    old = RUNTIMES._code[CODE_A]
    reply = await change(pc.http, "DELETE", f"/{CODE_A}", {"delete_credentials": True})
    assert reply.status_code == 200 and "was ended" not in reply.json().get("notice", "")
    assert mine.exists() and code.fake.revoked == [] and RUNTIMES._replaced == [old]
    closed, real = [], old.close

    async def close():
        closed.append(1)
        await real()

    old.close = close
    await RUNTIMES.close()
    assert closed == [1] and RUNTIMES._replaced == []


async def test_a_login_file_that_changes_during_the_sign_in_is_not_called_confirmed(pc, code, tmp_path):
    configure(accounts.CodeAccount(CODE_A, "work code", str(tmp_path / "mine.json"), custom_path=True))
    await change(pc.http, "POST", f"/{CODE_A}/login", {})
    await waiting(CODE_A)
    configure(code_account(CODE_A, "work code"))
    code.approve(SPARE)
    shown = await over(pc, CODE_A, "code")
    assert shown["reason"] == "refused" and "changed in accounts.json meanwhile" in shown["message"]


# -- taking over ----------------------------------------------------------------------------------------------------------


async def test_a_new_account_can_take_over_in_the_same_step(pc):
    account_id = await add(pc, take_over=True)
    assert accounts.load().groups == (Group("main", (DEFAULT, account_id), (DEFAULT,), other_projects=True),)
    second = await add(pc, label="third", take_over=True)
    assert accounts.load().groups[0].browser == (DEFAULT, account_id, second)
    reply = await change(pc.http, "PATCH", f"/{account_id}", {"take_over": False})
    assert reply.json()["groups"][0]["browser"] == [DEFAULT, second]
    reply = await change(pc.http, "PATCH", f"/{account_id}", {"take_over": True, "enabled": False})
    assert reply.json()["groups"][0]["browser"] == [DEFAULT, second, account_id] and accounts.load().find(account_id).enabled is False


def test_which_group_an_account_joins():
    one, two = browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302)
    code = code_account(CODE_A, "code", ID_A)

    def joined(who: str, *groups: Group, code=code) -> tuple[Group, ...]:
        return account_changes.taking_over(accounts.Accounts((one, two), (code,), groups), who).groups

    mine, others = Group("mine", (DEFAULT,), projects=("app",)), Group("others", (ID_B,), other_projects=True)
    assert joined(ID_A, others, mine) == (others, Group("mine", (DEFAULT, ID_A), projects=("app",)))
    assert joined(ID_A, others) == (Group("others", (ID_B, ID_A), other_projects=True),)              # the default account is in none
    assert joined(ID_B, Group("others", projects=("x",))) == (
        Group("others", projects=("x",)), Group("main", (DEFAULT, ID_B), (DEFAULT,), other_projects=True))
    assert joined(ID_B, Group("Main", projects=("x",)))[1].name == "main 2"
    # The same login belongs into one group, whichever came first.
    assert joined(CODE_A, mine, Group("work", (ID_A,)))[1] == Group("work", (ID_A,), (CODE_A,))
    assert joined(ID_A, mine, Group("work", (), (CODE_A,)))[1] == Group("work", (ID_A,), (CODE_A,))
    assert joined(CODE_A) == (Group("main", (DEFAULT,), (DEFAULT, CODE_A), other_projects=True),)
    assert joined(ID_B, others, mine) == (others, mine)                                                # it has one


# -- who may, and what is refused -------------------------------------------------------------------------------------------

NEW_ROUTES = [("POST", "", BROWSER), ("POST", f"/{ID_A}/login", {}), ("POST", "/default/login", {}), ("POST", f"/{ID_A}/login/cancel", {}),
              ("DELETE", f"/{ID_A}", KEEP)]


@pytest.mark.parametrize(("method", "path", "body"), NEW_ROUTES)
async def test_only_a_trusted_caller_with_the_pages_token(pc, method, path, body):
    configure(browser_account(ID_A, "work", pc.ports[0]))
    before = accounts.accounts_path().read_bytes()
    async with local(pc.app, client=("192.168.1.9", 5)) as there:
        reply = await change(there, method, path, body)
        assert (reply.status_code, reply.json()["error"]["code"]) == (403, "account_forbidden") and "work" not in reply.text
        assert "signin" in (await there.get("/ui/api/accounts")).json()["browser"][0]
    token = (await pc.http.get("/ui/api/session")).json()["token"]
    for headers in ({"Sec-Fetch-Site": "same-origin"}, {"X-QP-Token": "x", "Sec-Fetch-Site": "same-origin"}, {"X-QP-Token": token}):
        assert (await pc.http.request(method, f"/ui/api/accounts{path}", json=body, headers=headers)).status_code == 403
    assert accounts.accounts_path().read_bytes() == before and SIGNINS._all == {} and pc.computer.launched == []


async def test_a_trusted_wireguard_peer_adds_signs_in_and_removes(pc):
    set_settings(Settings(chat_title="", update_check=False, port=PORT, wireguard=TUNNEL))
    async with local(pc.app, client=(PEER, 5), base=ROOT) as phone:
        reply = await change(phone, "POST", "", BROWSER, Origin=ROOT)
        assert reply.status_code == 200, reply.text
        account_id = reply.json()["added"]
        await waiting(account_id)
        reply = await change(phone, "POST", f"/{account_id}/login/cancel", {}, Origin=ROOT)
        assert reply.json()["browser"][1]["signin"]["reason"] == "cancelled"
        assert (await change(phone, "POST", f"/{account_id}/login", {}, Origin=ROOT)).status_code == 200
        await waiting(account_id)
        # The same peer from another site's page, or without the page's Origin.
        for headers in ({"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}, {}):
            for method, path, body in (("POST", "", BROWSER | {"label": "evil"}), ("DELETE", f"/{account_id}", KEEP)):
                assert (await change(phone, method, path, body, **headers)).status_code == 403
        assert (await change(phone, "DELETE", f"/{account_id}", {"delete_profile": True}, Origin=ROOT)).status_code == 200
    assert not accounts.load() and not pc.computer.chromes[pc.ports[0]].runs


@pytest.mark.parametrize(("method", "path", "body"), NEW_ROUTES)
async def test_a_peer_outside_the_wireguard_network_is_refused(pc, method, path, body):
    set_settings(Settings(chat_title="", update_check=False, port=PORT, wireguard=TUNNEL))
    configure(browser_account(ID_A, "work", pc.ports[0]))
    before = accounts.accounts_path().read_bytes()
    async with local(pc.app, client=(PEER, 5), base=ROOT) as phone:
        token = (await phone.get("/ui/api/session")).json()["token"]
    async with local(pc.app, client=("10.77.1.9", 5), base=ROOT) as other:
        reply = await other.request(method, f"/ui/api/accounts{path}", json=body,
                                    headers={"X-QP-Token": token, "Origin": ROOT, "Sec-Fetch-Site": "same-origin"})
        assert reply.status_code == 403 and "work" not in reply.text
    assert accounts.accounts_path().read_bytes() == before and SIGNINS._all == {} and pc.computer.launched == []


async def test_a_viewer_who_may_not_use_the_accounts_sees_no_sign_in(pc):
    pc.home.sign_in("")
    await change(pc.http, "POST", "/default/login", {})
    await waiting(DEFAULT)
    async with local(pc.app, client=("192.168.1.9", 5)) as there:
        assert (await there.get("/ui/api/accounts")).json()["browser"][0]["signin"] is None


@pytest.mark.parametrize(("method", "path", "body", "status", "field", "words"), [
    ("POST", "", {}, 400, "kind", "browser or code"), ("POST", "", BROWSER | {"label": " "}, 400, "label", "a name"),
    ("POST", "", BROWSER | {"label": 5}, 400, "label", "a name"), ("POST", "", BROWSER | {"label": "jane@example.com"}, 400, "label", "a name has"),
    ("POST", "", BROWSER | {"label": "default"}, 400, "label", "a name has"), ("POST", "", BROWSER | {"label": "WORK"}, 400, "label", "this name"),
    ("POST", "", BROWSER | {"port": 9400}, 400, "port", "not a field"), ("POST", "", BROWSER | {"browser": ID_A}, 400, "browser", "not a field"),
    ("POST", "", BROWSER | {"take_over": 1}, 400, "take_over", "true or false"),
    ("POST", "", {"kind": "code", "label": "x", "browser": ID_B}, 400, "browser", "no such browser account"),
    ("POST", "", {"kind": "code", "label": "x", "browser": CODE_A}, 400, "browser", "no such browser account"),
    ("POST", "", {"kind": "code", "label": "x", "browser": 5}, 400, "browser", "must be the id"),
    ("POST", f"/{ID_B}/login", {}, 409, None, "no account"), ("POST", f"/{ID_B}/login/cancel", {}, 409, None, "no account"),
    ("DELETE", f"/{ID_B}", KEEP, 409, None, "no account"), ("DELETE", "/default", KEEP, 400, None, "default account"),
    ("DELETE", f"/{ID_A}", {"delete_credentials": True}, 400, "delete_credentials", "has no"),
    ("DELETE", f"/{CODE_A}", {"forget_chats": True}, 400, "forget_chats", "has no"),
    ("DELETE", f"/{ID_A}", {"delete_profile": "yes"}, 400, "delete_profile", "true or false"),
    ("PATCH", f"/{ID_A}", {"take_over": "yes"}, 400, "take_over", "true or false")])
async def test_bad_input_says_which_field_and_changes_nothing(pc, caplog, method, path, body, status, field, words):
    caplog.set_level(logging.DEBUG)
    configure(browser_account(ID_A, "work", pc.ports[0]), code_account(CODE_A, "work code", ID_A))
    before = accounts.accounts_path().read_bytes()
    reply = await change(pc.http, method, path, body)
    error = reply.json()["error"]
    assert (reply.status_code, error["type"]) == (status, "invalid_request_error"), reply.text
    assert words in (error["fields"][field] if field else error["message"])
    assert accounts.accounts_path().read_bytes() == before and SIGNINS._all == {} and pc.computer.launched == []
    assert not [r for r in caplog.records if r.name.startswith("qwen_proxy") and "jane" in r.getMessage()]


async def test_a_damaged_file_stops_every_change_without_its_path(pc):
    accounts.accounts_path().parent.mkdir(parents=True, exist_ok=True)
    accounts.accounts_path().write_text("{", encoding="utf-8")
    for method, path, body in NEW_ROUTES:
        if "default" in path:
            continue
        reply = await change(pc.http, method, path, body)
        assert reply.status_code == 409 and "invalid JSON" in reply.text and str(accounts.accounts_path().parent) not in reply.text
    assert accounts.accounts_path().read_text(encoding="utf-8") == "{"


def test_the_request_list_knows_who_is_answering():
    log, one = eventlog.RequestLog(), eventlog.RequestSummary("1", "t", "/v1/chat/completions")
    log.begin(one)
    assert not log.answering(ID_A)
    one.account = ID_A
    assert log.answering(ID_A) and not log.answering(ID_B)
    log.add(one)
    assert not log.answering(ID_A)
