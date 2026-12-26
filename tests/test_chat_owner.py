"""A record belongs to the login at chats/new, including on the default account. Real routes over local fake Chromes."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest

from account_fakes import ID_A, LoginChrome, configure, local
from qwen_proxy import accounts, cli, client
from qwen_proxy.browser import RUNNING_ONLY, BrowserTransport
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import AUTHS_URL
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import Resp, quiet_captcha  # noqa: F401
from test_chat_accounts import BATCH, OK, OLD, batches, left, prune, record, shown, turn, world  # noqa: F401
from test_integration_chat import fresh_state, jwt, qwen_sse  # noqa: F401


@pytest.fixture
async def default(world):
    async with LoginChrome("c") as chrome:
        tab = chrome.add_tab("https://chat.qwen.ai/")
        chrome.routes[BATCH] = Resp(text=json.dumps(OK))
        transport = BrowserTransport(Settings(), port=chrome.port)
        backend = QwenClient(transport)
        async with local(create_app(backend_factory=lambda: backend)) as http:
            yield SimpleNamespace(http=http, chrome=chrome, tab=tab, transport=transport)
        await backend.close()


async def made(default):
    response = await default.http.post("/v1/chat/completions", json=turn(None))
    assert response.status_code == 200, response.text
    chat = response.json()["conversation_id"]
    CHATS.close()
    # A normal write keeps the later last_used on disk. Age the file itself, preserving the actual creation proof.
    data = json.loads(CHATS.path.read_text(encoding="utf-8"))
    row = next(r for r in data["chats"] if r["id"] == chat)
    row["created"] = row["last_used"] = time.time() - OLD
    CHATS.path.write_text(json.dumps(data), encoding="utf-8")
    await CHATS.ready()
    assert time.time() - CHATS.get(chat).last_used >= OLD - 1
    return chat


def change(tab):
    tab.email, tab.token = "someone-else@example.com", "different-token"


@pytest.mark.parametrize("account", ["default", None])
@pytest.mark.parametrize("age", [{"older_than": "7d"}, {}])
async def test_default_login_changed_after_creation(default, account, age):
    chat = await made(default)
    change(default.tab)
    answer = (await prune(default, [chat], account, **age)).json()
    assert batches(default.chrome) == [] and left() == {chat}
    if account:
        assert answer["stopped"]["reason"] == "wrong_login"
    else:
        assert answer["errors"] == ["stopped: wrong_login"]
    asked = default.chrome.asked()
    [row] = (await shown(default))["chats"]
    assert not row["prunable"] and row["reason"] == "wrong_login" and default.chrome.asked() == asked
    default.tab.email, default.tab.token = default.chrome.email, "renewed"
    assert (await prune(default, [chat], account, **age)).json()["deleted"] == 1
    assert batches(default.chrome) == [[chat]] and not left()


async def test_without_added_accounts_the_original_login_is_confirmed_too(default):
    configure()
    chat = await made(default)
    saved = CHATS.path.read_text(encoding="utf-8")
    assert default.tab.email not in saved and default.tab.token not in saved
    change(default.tab)
    assert (await prune(default, [chat], "default")).json()["stopped"]["reason"] == "wrong_login"
    assert batches(default.chrome) == [] and left() == {chat}
    assert CHATS.get(chat).owner and CHATS.get(chat).owner not in json.dumps(await shown(default))


@pytest.mark.parametrize("how", ["unknown", "changed_at_send", "legacy"])
async def test_no_proof_at_creation_never_guesses_from_the_current_login(default, how):
    if how == "legacy":
        chat = str(uuid.uuid4())
        CHATS.add(ChatRecord(chat, None, None, None, "t", "m", 1, 1))
    else:
        if how == "unknown":
            default.tab.says = (500, {})
        else:
            start = default.tab.op_start

            def switched(args):
                if args["url"].endswith("chats/new"):
                    change(default.tab)
                return start(args)

            default.tab.op_start = switched
        chat = await made(default)  # neither failure refuses the turn
        default.tab.says = None
    CHATS.touch(chat)
    for account in (None, "default"):
        answer = (await prune(default, [chat], account)).json()
        assert batches(default.chrome) == [] and left() == {chat}
        if account:
            assert answer["stopped"]["reason"] == "owner_unknown"
    [row] = (await shown(default))["chats"]
    assert not row["prunable"] and row["reason"] == "owner_unknown"
    token = (await default.http.get("/ui/api/session")).json()["token"]
    reply = await default.http.post("/ui/api/chats/forget", headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"},
                                    json={"ids": [chat]})
    assert reply.json() == {"forgotten": 1} and not left()


@pytest.mark.parametrize("point", ["pace", "send", "captcha", "gone", "single", "signed_out", "unconfirmed"])
async def test_check_again_after_every_wait_and_before_gone_and_single(default, point, monkeypatch):
    chat = await made(default)
    tab, chrome = default.tab, default.chrome
    relogins = []

    async def login(page):
        relogins.append(1)
        return False

    async def swap():
        change(tab)

    monkeypatch.setattr(default.transport, "_log_back_in", login)
    if point == "pace":
        monkeypatch.setattr(default.transport, "_pace", swap)
    elif point == "send":
        start = tab.op_start

        def switch(args):
            change(tab)
            return start(args)

        tab.op_start = switch
    elif point == "captcha":
        tab.captcha, tab.solve_after = "puzzle", 6
        chrome.routes[BATCH] = Resp(text=json.dumps(OK), parked=True, on_start=swap)
    elif point in ("gone", "single"):
        chrome.routes[BATCH] = Resp(text="no", status=404 if point == "gone" else 500, on_start=swap)
        chrome.routes[f"/api/v2/chats/{chat}"] = Resp(status=404)
    elif point == "signed_out":
        tab.token = None
    else:
        tab.says = (500, {})
    answer = (await prune(default, [chat], None if point == "signed_out" else "default")).json()
    assert not relogins and left() == {chat} and not chrome.requests(f"/api/v2/chats/{chat}")
    assert batches(chrome) == ([[chat]] if point in ("captcha", "gone", "single") else [])
    reason = {"signed_out": "signed_out", "unconfirmed": "unchecked"}.get(point, "wrong_login")
    if point == "signed_out":
        assert answer["errors"] == ["stopped: signed_out"]
    else:
        assert answer["stopped"]["reason"] == reason


async def test_old_caller_does_not_launch_a_browser(default, world):
    chat = await made(default)
    await default.chrome.crash()
    answer = (await prune(default, [chat], None)).json()
    assert world.started == [] and answer["errors"] == ["stopped: closed"] and left() == {chat}


async def test_default_cli_rechecks_login(default, monkeypatch):
    chat = await made(default)
    change(default.tab)
    monkeypatch.setattr(client, "make_transport", lambda settings: BrowserTransport(settings, port=default.chrome.port))
    assert await asyncio.to_thread(cli.main, ["chats", "prune", "--yes"]) == 1
    assert not batches(default.chrome) and left() == {chat}


async def test_unknown_id_is_not_a_removed_account(world):
    reply = await prune(world, record(None), "browser-ffffffffffff")
    assert reply.status_code == 400 and "unknown account" in reply.text and "removed" not in reply.text
    listing = await world.http.get("/ui/api/chats", params={"account": "browser-ffffffffffff"})
    assert listing.status_code == 400 and "unknown account" in listing.text


async def test_listing_a_running_chat_and_an_unverified_account(world):
    [busy], [work] = record(None), record(ID_A)
    accounts.mark_unverified(ID_A)
    with CHATS.running(busy):
        listed = await shown(world)
        row = next(c for c in listed["chats"] if c["id"] == busy)
        assert not row["prunable"] and row["reason"] == "running"
    assert next(a for a in listed["accounts"] if a["id"] == ID_A)["reason"] == "unchecked"
    assert world.a.asked() == 0 and left() == {busy, work}


async def test_activity_tick_does_not_inherit_the_prune(world, monkeypatch):
    seen = []

    async def tick(self):
        seen.append(RUNNING_ONLY.get())

    monkeypatch.setattr(BrowserTransport, "_keep_active", tick)
    assert (await prune(world, record(ID_A), ID_A)).json()["deleted"] == 1
    assert seen == [False]


async def test_a_key_that_now_names_another_login_cannot_delete(world):
    key = jwt()
    set_settings(Settings(api_key=key, chat_title="", update_check=False))
    world.default._chat_ids = iter([str(uuid.uuid4())])
    world.default.replies.append(qwen_sse("hello"))
    chat = await made(world)
    world.default.json_routes["GET", AUTHS_URL] = {"success": True, "data": {"email": "another@example.com"}}
    answer = (await prune(world, [chat], "default")).json()
    assert left() == {chat} and answer["stopped"]["reason"] == "wrong_login"
    assert not [c for c in world.default.called("fetch_json") if c["path"] == BATCH]


async def test_verifying_an_added_login_today_does_not_adopt_its_old_records(world):
    old = str(uuid.uuid4())
    CHATS.add(ChatRecord(old, ID_A, None, None, "t", "m", 1, 1))
    response = await world.http.post("/v1/chat/completions", headers={"X-Qwen-Account": "work"}, json=turn(None))
    assert response.status_code == 200, response.text
    new = response.json()["conversation_id"]
    answer = (await prune(world, [old], ID_A, older_than="7d")).json()
    assert batches(world.a) == [] and left() == {old, new}
    assert answer["stopped"]["reason"] == "owner_unknown"
    assert (await prune(world, [new], ID_A)).json()["deleted"] == 1
    assert batches(world.a) == [[new]] and left() == {old}


async def test_no_deletion_when_the_default_cli_has_only_legacy_records(default, monkeypatch):
    chat = str(uuid.uuid4())
    CHATS.add(ChatRecord(chat, None, None, None, "t", "m", 1, 1))
    CHATS.close()
    monkeypatch.setattr(client, "make_transport", lambda settings: BrowserTransport(settings, port=default.chrome.port))
    result = await asyncio.to_thread(cli.main, ["chats", "prune", "--yes"])
    assert not batches(default.chrome) and left() == {chat} and result == 1
