"""Selected Qwen chats: preview and apply over ASGI with fake Qwen and fake Chromes, including a real BrowserTransport."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from account_fakes import ID_A, ID_B, configure, local
from fakes import FAKE_OWNER
from qwen_proxy import accounts
from qwen_proxy.apikey import account_id
from qwen_proxy.browser import RUNNING_ONLY
from qwen_proxy.chat_log import CHATS, ChatLog, ChatRecord
from qwen_proxy.chats import chat_path
from qwen_proxy.contracts import AUTHS_URL
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import Resp, quiet_captcha  # noqa: F401
from test_chat_accounts import OK, turn, world  # noqa: F401
from test_chat_owner import change, default  # noqa: F401
from test_integration_chat import fresh_state, jwt  # noqa: F401

APPLY = "/ui/api/chats/retitle"
PREVIEW = APPLY + "/preview"


def chat(account=None, **changes):
    owner = accounts.confirmed_login(account) if account in (ID_A, ID_B) else FAKE_OWNER
    at = time.time() - 86400
    row = ChatRecord(str(uuid.uuid4()), account, None, "work", None, "qwen4-max", at, at, "Fix the login", owner)
    row = replace(row, **changes)
    CHATS.add(row)
    return row.id


async def made(default):
    response = await default.http.post("/v1/chat/completions", json=turn(None))
    assert response.status_code == 200, response.text
    return response.json()["conversation_id"]


async def post(http, path, **body):
    token = (await http.get("/ui/api/session")).json()["token"]
    return await http.post(path, headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"}, json=body)


async def preview(world, ids, account="default"):
    response = await post(world.http, PREVIEW, account=account, ids=ids)
    assert response.status_code == 200, response.text
    assert response.json()["account"] == account
    return response.json()


async def apply(world, changes, account="default"):
    response = await post(world.http, APPLY, account=account, changes=changes, confirm=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account"] == account
    ids = [*body["renamed"], *(item["id"] for key in ("skipped", "failed") for item in body[key])]
    assert sorted(ids) == sorted(c["id"] for c in changes)
    return body


async def test_only_selected_chats_that_need_a_title_and_have_a_source(world):
    set_settings(Settings(title_skip="^Build:"))
    first, second = chat(), chat(title="[context]", title_source="Why is it slow?")
    clock = chat(title="Untitled chat", title_source="", project=None)
    skip = chat(title_source="Build: SECRET")
    other = chat(title_source="This one was not chosen")
    busy, legacy, good, unknown = chat(), chat(title_source=None), chat(title="Great"), chat(owner=None)
    foreign, odd = chat(ID_A), chat(id="batch_delete")
    with CHATS.running(busy):
        body = await preview(world, [first, second, clock, skip, busy, legacy, good, unknown, foreign, odd])
    assert body["stopped"] is None
    assert {x["id"]: x["reason"] for x in body["skipped"]} == {
        busy: "running", legacy: "no_source", good: "already_titled", unknown: "owner_unknown", foreign: "changed", odd: "invalid_id"}
    changes = body["changes"]
    assert [x["id"] for x in changes] == [first, second, clock, skip]
    assert [x["before"] for x in changes] == ["", "[context]", "Untitled chat", ""]
    assert [x["title"] for x in changes[:2]] == ["work: Fix the login", "work: Why is it slow?"]
    assert changes[2]["title"].startswith("Chat at ") and changes[3]["title"].startswith("work: chat at ")
    assert not any(s in json.dumps(body) for s in ("SECRET", FAKE_OWNER, "not chosen", "title_source"))
    assert not world.default.called("fetch_json") and not world.started
    world.default.json_routes["POST", chat_path(first)] = OK
    result = await apply(world, changes[:1])
    assert result == {"account": "default", "renamed": [first], "skipped": [], "failed": [], "stopped": None}
    assert world.default.called("fetch_json") == [{"path": chat_path(first), "payload": {"title": "work: Fix the login"},
                                                   "method": "POST", "token": None}]
    saved = {r["id"]: r.get("title") for r in json.loads(CHATS.path.read_text(encoding="utf-8"))["chats"]}
    assert saved[first] == "work: Fix the login" and saved[other] is None
    assert (await apply(world, changes[:1]))["renamed"] == []
    assert len(world.default.called("fetch_json")) == 1


async def test_titles_off_and_no_op(world):
    row = chat(title="[work]")
    assert (await preview(world, [row]))["skipped"] == [{"id": row, "reason": "titles_off"}]
    set_settings(Settings(chat_title="[work]"))
    assert (await preview(world, [row]))["skipped"] == [{"id": row, "reason": "unchanged"}]
    assert not world.default.called("fetch_json")


async def test_writes_trust_explicit_ids_and_confirmation_even_on_default(world):
    set_settings(Settings())
    row = chat()
    changes = (await preview(world, [row]))["changes"]
    async with local(world.app, client=("192.168.1.3", 1234)) as remote:
        for path, fields in ((PREVIEW, {"ids": [row]}), (APPLY, {"changes": changes, "confirm": True})):
            body = {"account": "default", **fields}
            assert (await world.http.post(path, json=body)).status_code == 403
            assert (await post(remote, path, **body)).status_code == 403
    for account in ("all", "browser-ffffffffffff", None):
        assert (await post(world.http, PREVIEW, ids=[row], account=account)).status_code == 400
    for ids in ([], [row, row], [str(uuid.uuid4()) for _ in range(201)]):
        assert (await post(world.http, PREVIEW, account="default", ids=ids)).status_code == 400
    for fields in ({"changes": changes}, {"changes": changes, "confirm": 1}, {"ids": [row], "confirm": True},
                   {"changes": changes * 2, "confirm": True}, {"changes": [{"id": row}], "confirm": True}):
        assert (await post(world.http, APPLY, account="default", **fields)).status_code == 400
    assert not world.default.called("fetch_json")


@pytest.mark.parametrize("what", ["id", "title", "before", "proof", "account", "settings", "used", "removed", "owner", "running"])
async def test_a_changed_preview_or_record_cannot_be_used(world, what):
    set_settings(Settings())
    row = chat()
    changes = (await preview(world, [row]))["changes"]
    if what == "settings":
        set_settings(Settings(chat_title="{model}"))
    elif what == "used":
        CHATS.touch(row)
    elif what == "removed":
        await CHATS.remove_apart([row])
    elif what == "owner":
        CHATS.add(replace(CHATS.get(row), owner="0" * 64))
    elif what in changes[0]:
        changes[0][what] = chat() if what == "id" else "changed"
    with CHATS.running(row if what == "running" else None):
        body = await apply(world, changes, ID_A if what == "account" else "default")
    assert not body["renamed"] and len(body["skipped"]) == 1
    assert not world.default.called("fetch_json") and not world.a.asked()


async def test_partial_refused_unconfirmed_and_limited(world):
    set_settings(Settings())
    ids = [chat() for _ in range(5)]
    replies = [OK, {"success": True, "data": {"status": False}}, {}, {"status": 429, "raw": "SECRET"}, OK]
    for row, answer in zip(ids, replies):
        world.default.json_routes["POST", chat_path(row)] = answer
    body = await apply(world, (await preview(world, ids))["changes"])
    assert body["renamed"] == ids[:1] and body["stopped"]["reason"] == "limit"
    assert [x["id"] for x in body["failed"]] == ids[1:4] and body["skipped"] == [{"id": ids[-1], "reason": "stopped"}]
    assert "SECRET" not in json.dumps(body)
    assert [c["path"] for c in world.default.called("fetch_json")] == list(map(chat_path, ids[:-1]))
    assert [CHATS.get(row).title for row in ids] == ["work: Fix the login", None, None, None, None]


@pytest.mark.parametrize("point", ["pace", "send", "captcha", "unchecked", "signed_out", "closed", "changed", "running", "ok"])
async def test_original_login_at_send_also_for_default(default, world, monkeypatch, point):
    row = await made(default)
    set_settings(Settings())
    tab, chrome = default.tab, default.chrome
    path = chat_path(row)
    chrome.routes[path] = Resp(text=json.dumps(OK))
    asked = chrome.asked()
    changes = (await preview(default, [row]))["changes"]
    assert chrome.asked() == asked and not chrome.requests(path) and len(changes) == 1
    relogins = []

    async def login(page):
        relogins.append(1)
        return False

    async def swap():
        change(tab)

    monkeypatch.setattr(default.transport, "_log_back_in", login)
    with CHATS.running(None) as hold:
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
            chrome.routes[path] = Resp(text=json.dumps(OK), parked=True, on_start=swap)
        elif point == "unchecked":
            tab.says = (500, {})
        elif point == "signed_out":
            tab.token = None
        elif point == "closed":
            await chrome.crash()
        elif point in ("changed", "running"):
            async def late():
                if point == "running":
                    hold(row)
                else:
                    CHATS.set_title(row, "[someone else]")

            monkeypatch.setattr(default.transport, "_pace", late)
        body = await apply(default, changes)
    assert not world.started and not relogins and not RUNNING_ONLY.get() and default.transport.deleting.get() is None
    assert len(chrome.requests(path)) == int(point in ("captcha", "ok"))
    if point == "ok":
        assert body["renamed"] == [row] and CHATS.get(row).title == changes[0]["title"]
        [send] = chrome.requests(path)
        assert send["method"] == "POST" and json.loads(send["body"]) == {"title": changes[0]["title"]}
    elif point in ("changed", "running"):
        assert body["skipped"] == [{"id": row, "reason": point}]
    else:
        assert not body["renamed"] and not CHATS.get(row).title
        assert body["stopped"]["reason"] == (point if point in ("unchecked", "signed_out", "closed") else "wrong_login")


@pytest.mark.parametrize("problem", ["removed", "off", "unchecked", "wrong_login", "closed", "ok"])
async def test_only_the_owning_added_account(world, problem):
    set_settings(Settings())
    row = chat(ID_A)
    changes = (await preview(world, [row], ID_A))["changes"]
    assert changes and not world.a.asked()
    world.a.routes[chat_path(row)] = Resp(text=json.dumps(OK))
    if problem == "removed":
        configure(world.configs[1])
    elif problem == "off":
        configure(replace(world.configs[0], enabled=False), world.configs[1])
    elif problem == "unchecked":
        accounts.mark_unverified(ID_A)
    elif problem == "wrong_login":
        change(world.a.tab())
    elif problem == "closed":
        await world.a.crash()
    body = await apply(world, changes, ID_A)
    if problem == "ok":
        assert body["renamed"] == [row] and len(world.a.requests(chat_path(row))) == 1
    else:
        assert body["stopped"]["reason"] == problem and not world.a.requests(chat_path(row))
    assert not world.started and not world.b.asked() and not world.default.called("fetch_json")


@pytest.mark.parametrize("same", [True, False])
async def test_exact_key_checked_before_a_rename(world, same):
    key = jwt()
    set_settings(Settings(api_key=key))
    row = chat(account_id(key))
    world.default.json_routes["POST", chat_path(row)] = OK
    if not same:
        world.default.json_routes["GET", AUTHS_URL] = {"success": True, "data": {"email": "different@example.com"}}
    changes = (await preview(world, [row]))["changes"]
    assert not world.default.called("fetch_json")
    body = await apply(world, changes)
    assert key not in json.dumps([body, changes])
    sent = world.default.called("fetch_json")
    assert [(c["path"], c["token"]) for c in sent] == [(AUTHS_URL, key)] + ([(chat_path(row), key)] if same else [])
    assert body["renamed"] == ([row] if same else [])
    if not same:
        assert body["stopped"]["reason"] == "wrong_login"


async def test_concurrent_apply_and_a_chat_forgotten_while_waiting(default, world, monkeypatch):
    row = await made(default)
    set_settings(Settings())
    default.chrome.routes[chat_path(row)] = Resp(text=json.dumps(OK))
    changes = (await preview(default, [row]))["changes"]
    waiting, go = asyncio.Event(), asyncio.Event()

    async def wait():
        waiting.set()
        await asyncio.wait_for(go.wait(), 60)

    monkeypatch.setattr(default.transport, "_pace", wait)
    first = asyncio.create_task(apply(default, changes))
    try:
        await asyncio.wait_for(waiting.wait(), 60)
        second = await apply(default, changes)
        assert second["skipped"] == [{"id": row, "reason": "running"}]
        await CHATS.remove_apart([row])
    finally:
        go.set()
    assert (await first)["skipped"] == [{"id": row, "reason": "changed"}]
    assert not default.chrome.requests(chat_path(row)) and CHATS.get(row) is None


async def test_lost_answer_keeps_prior_results_and_never_retries(world):
    set_settings(Settings())
    first, lost, last = ids = [chat() for _ in range(3)]

    def disconnected(payload, token):
        raise RuntimeError("PRIVATE")

    world.default.json_routes["POST", chat_path(first)] = OK
    world.default.json_routes["POST", chat_path(lost)] = disconnected
    body = await apply(world, (await preview(world, ids))["changes"])
    assert body["renamed"] == [first] and body["failed"] == [{"id": lost, "reason": "unconfirmed"}]
    assert body["skipped"] == [{"id": last, "reason": "stopped"}] and "PRIVATE" not in json.dumps(body)
    assert [c["path"] for c in world.default.called("fetch_json")] == [chat_path(first), chat_path(lost)]


async def test_account_switched_off_during_a_wait(world, monkeypatch):
    from qwen_proxy.browser import BrowserTransport

    set_settings(Settings())
    row = chat(ID_A)
    changes = (await preview(world, [row], ID_A))["changes"]
    assert changes

    async def disable(self):
        configure(replace(world.configs[0], enabled=False), world.configs[1])

    monkeypatch.setattr(BrowserTransport, "_pace", disable)
    body = await apply(world, changes, ID_A)
    assert body["stopped"]["reason"] == "off" and not world.a.requests(chat_path(row))


@pytest.mark.parametrize("during", ["touch", "title", "owner", "replacement"])
async def test_confirmed_rename_preserves_concurrent_edits(world, during):
    set_settings(Settings())
    row = chat()
    await CHATS.save_apart()
    changes = (await preview(world, [row]))["changes"]
    previous = CHATS.get(row).last_used

    def concurrent(payload, token):
        if during == "touch":
            CHATS.touch(row)
        elif during == "title":
            CHATS.set_title(row, "Chosen elsewhere")
        elif during == "owner":
            CHATS.add(replace(CHATS.get(row), owner="1" * 64))
        else:
            CHATS.add(replace(CHATS.get(row), created=previous + 1))
        return OK

    world.default.json_routes["POST", chat_path(row)] = concurrent
    result = await apply(world, changes)
    assert result["renamed"] == [row] and result["stopped"] is None
    [saved] = await CHATS.records_apart()
    if during == "touch":
        assert saved.last_used > previous and saved.title == changes[0]["title"]
        assert not (await preview(world, [row]))["changes"]
    elif during == "title":
        assert saved.title == "Chosen elsewhere"
    else:
        assert saved.title is None
        assert (saved.owner == "1" * 64) if during == "owner" else (saved.created == previous + 1)


@pytest.mark.parametrize("field", ["title", "owner"])
async def test_locked_write_checks_again_after_the_last_read(world, monkeypatch, field):
    set_settings(Settings())
    monkeypatch.setattr(CHATS, "flush_every", 3600)
    row = chat()
    await CHATS.save_apart()
    changes = (await preview(world, [row]))["changes"]
    world.default.json_routes["POST", chat_path(row)] = OK
    save = CHATS.save_apart

    def edit():
        other = ChatLog(CHATS.path)
        try:
            if field == "title":
                other.set_title(row, "From the CLI")
            else:
                other.add(replace(other.get(row), owner="2" * 64))
        finally:
            other.close()

    async def after_edit():
        await asyncio.to_thread(edit)
        await save()

    monkeypatch.setattr(CHATS, "save_apart", after_edit)
    assert (await apply(world, changes))["renamed"] == [row]
    [saved] = await CHATS.records_apart()
    if field == "title":
        assert saved.title == "From the CLI"
    else:
        assert saved.owner == "2" * 64 and saved.title is None


async def test_added_login_file_is_never_read_on_the_loop(world, monkeypatch):
    set_settings(Settings())
    row = chat(ID_A)
    world.a.routes[chat_path(row)] = Resp(text=json.dumps(OK))
    read, loop, workers = Path.read_text, threading.current_thread(), []

    def trace(self, *args, **kwargs):
        if self.name == "login.json":
            workers.append(threading.current_thread())
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", trace)
    changes = (await preview(world, [row], ID_A))["changes"]
    assert (await apply(world, changes, ID_A))["renamed"] == [row]
    assert workers and loop not in workers


async def test_final_history_read_failure_skips_unsent_names(world, monkeypatch):
    set_settings(Settings())
    ids = [chat(), chat()]
    await CHATS.save_apart()
    changes = (await preview(world, ids))["changes"]
    read, calls = CHATS._read, 0

    def fail_final(path):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise PermissionError("PRIVATE")
        return read(path)

    monkeypatch.setattr(CHATS, "_read", fail_final)
    body = await apply(world, changes)
    assert not world.default.called("fetch_json") and calls == 2
    assert not body["renamed"] and not body["failed"]
    assert body["skipped"] == [{"id": row, "reason": "stopped"} for row in ids]
    assert body["stopped"]["reason"] == "error" and "local chat list" in body["stopped"]["message"]
    assert "PRIVATE" not in json.dumps(body)


async def test_turn_starting_during_the_final_login_read_stops_the_send(world, monkeypatch):
    set_settings(Settings())
    row = chat(ID_A)
    changes = (await preview(world, [row], ID_A))["changes"]
    loop, refresh, confirm = asyncio.get_running_loop(), CHATS.records_apart, accounts.confirmed_login
    reads = 0

    async def counted():
        nonlocal reads
        result = await refresh()
        reads += 1
        return result

    with CHATS.running(None) as hold:
        def while_reading(account):
            if reads == 2:
                loop.call_soon_threadsafe(hold, row)
            return confirm(account)

        monkeypatch.setattr(CHATS, "records_apart", counted)
        monkeypatch.setattr(accounts, "confirmed_login", while_reading)
        result = await apply(world, changes, ID_A)
        assert CHATS.is_running(row) and result["skipped"] == [{"id": row, "reason": "running"}]
    assert not world.a.requests(chat_path(row))
