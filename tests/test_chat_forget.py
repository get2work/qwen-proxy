"""Forget is local. Both Forget and a successful prune stop automatic reuse on the account that held the chat."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from account_fakes import ID_A, local
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.chat_log import CHATS, ChatRecord
from test_b_browser import Resp, quiet_captcha  # noqa: F401
from test_chat_accounts import BATCH, batches, left, prune, record, slow, turn, world  # noqa: F401
from test_chat_owner import default  # noqa: F401
from test_integration_chat import fresh_state, qwen_sse  # noqa: F401


async def forget(http, *ids):
    token = (await http.get("/ui/api/session")).json()["token"]
    response = await http.post("/ui/api/chats/forget", headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"},
                               json={"ids": ids})
    assert response.status_code == 200, response.text
    return response.json()


async def listed(http, chat):
    rows = (await http.get("/ui/api/chats", params={"account": "all"})).json()["chats"]
    return next(row for row in rows if row["id"] == chat)


@pytest.mark.parametrize("legacy", [False, True])
async def test_a_turn_that_starts_after_selection_keeps_its_record(slow, legacy):
    qwen, app = slow("reply", qwen_sse("hello"))
    [idle] = record(None)
    if legacy:
        busy = str(uuid.uuid4())
        CHATS.add(ChatRecord(busy, None, None, None, "t", "m", 1, 1))
    else:
        [busy] = record(None)
    async with local(app) as http:
        assert (await listed(http, busy)).get("reason") == ("owner_unknown" if legacy else None)
        run = asyncio.create_task(http.post("/v1/chat/completions", json=turn(busy)))
        try:
            await asyncio.wait_for(qwen.asked.wait(), 60)
            row = await listed(http, busy)
            assert not row["prunable"] and row["reason"] == "running"
            assert await forget(http, idle, busy) == {"forgotten": 1, "kept": 1}
            assert await forget(http, busy) == {"forgotten": 0, "kept": 1}
            assert left() == {busy}
        finally:
            qwen.go.set()
            await run
        assert not CHATS.is_running(busy)
        assert await forget(http, busy) == {"forgotten": 1} and not left()


async def test_forgetting_a_cold_account_starts_nothing(world):
    [chat] = record(ID_A)
    assert ID_A not in RUNTIMES._web
    assert await forget(world.http, chat) == {"forgotten": 1}
    assert ID_A not in RUNTIMES._web and not world.started and not world.a.asked()


async def ask(http, body, headers=None):
    response = await http.post("/v1/chat/completions", json=body, headers=headers)
    assert response.status_code == 200, response.text
    answer = response.json()
    return answer["conversation_id"], {**body, "messages": [*body["messages"],
        {"role": "assistant", "content": answer["choices"][0]["message"]["content"]}, {"role": "user", "content": "another"}]}


@pytest.mark.parametrize("work", [False, True])
@pytest.mark.parametrize("how", ["forget", "deleted", "gone", "limit"])
async def test_matching_history_after_cleanup(default, world, work, how):
    http, chrome = (world.http, world.a) if work else (default.http, default.chrome)
    headers = {"X-Qwen-Account": "work"} if work else {}
    chat, next_turn = await ask(http, turn(None), headers)
    other, other_turn = await ask(http, turn(None, messages=[{"role": "user", "content": "unrelated"}]), headers)
    if how == "forget":
        assert await forget(http, chat) == {"forgotten": 1} and not batches(chrome)
    else:
        if how == "gone":
            chrome.routes[BATCH] = chrome.routes[f"/api/v2/chats/{chat}"] = Resp(status=404)
        if how == "limit":
            chrome.routes[BATCH] = Resp(status=429)
        result = (await prune(world, [chat], ID_A if work else "default", http=http)).json()
        assert result["stopped"]["reason"] == "limit" if how == "limit" else result[how] == 1
    assert (chat in left()) == (how == "limit")
    assert (await ask(http, other_turn, headers))[0] == other  # a different conversation still matches
    after, _ = await ask(http, next_turn, headers)
    assert (after == chat) == (how == "limit") and after in left()
    if how == "forget":
        assert (await ask(http, turn(chat), headers))[0] == chat  # explicitly requested, not an automatic match
        assert chat not in left()


async def test_a_reply_after_a_successful_delete_cannot_put_the_chat_back_in_the_cache(slow):
    qwen, app = slow("none", *(qwen_sse(str(n), rid=f"r{n}") for n in range(3)))
    async with local(app) as http:
        chat, again = await ask(http, turn(None))
        sent, deleted = asyncio.Event(), asyncio.Event()
        fetch = qwen.fetch_json

        async def delayed(path, *args, **kwargs):
            answer = await fetch(path, *args, **kwargs)
            if path == BATCH:
                sent.set()
                await deleted.wait()
            return answer

        qwen.fetch_json = delayed
        removing = asyncio.create_task(prune(None, [chat], "default", http=http))
        await asyncio.wait_for(sent.wait(), 60)
        qwen.at = "reply"
        answering = asyncio.create_task(ask(http, again))
        try:
            await asyncio.wait_for(qwen.asked.wait(), 60)
            assert CHATS.is_running(chat)
            deleted.set()
            assert (await removing).json()["deleted"] == 1
        finally:
            deleted.set()
            qwen.go.set()
        same, more = await answering
        assert same == chat and chat not in left()
        assert (await ask(http, more))[0] != chat
