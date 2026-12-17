"""Review 3 fix: a chat or project management POST lost to a tab reload is NOT sent again (a second
``/chats/new`` left an unrecorded orphan chat); GETs and an unanswered completion stream still are."""

from __future__ import annotations

import pytest

from qwen_proxy.browser import BrowserTransport
from qwen_proxy.contracts import completion_path
from qwen_proxy.errors import ConnectionLost
from qwen_proxy.settings import Settings
from test_b_browser import FakeChrome, Resp, collect, fast, quiet_captcha, sse  # noqa: F401
from test_fix_browser_reload import reload_of

CHAT = "0b6c2a3e-1f7a-4c8e-9d2b-5a1e3f4c6d7e"
OK = Resp(text='{"success": true, "data": {"id": "' + CHAT + '"}}')


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def transport(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


def lost_then_ok(chrome, path: str) -> None:
    tab = chrome.tab()
    answers = iter([Resp(stall=True, on_start=reload_of(tab)), OK])
    chrome.routes[path] = lambda args: next(answers)


@pytest.mark.parametrize("path, payload", [
    ("/api/v2/chats/new", {"models": ["m"]}),
    (f"/api/v2/chats/{CHAT}", {"title": "renamed"}),
    ("/api/v2/chats/batch_delete", {"ids": [CHAT]}),
    ("/api/v2/projects/p-1/add_chat", {"chat_id": CHAT}),
    ("/api/v2/projects/", {"name": "my-app"}),
])
async def test_a_lost_chat_management_post_is_not_resent(chrome, transport, path, payload):
    lost_then_ok(chrome, path)
    with pytest.raises(ConnectionLost, match="not sent again"):
        await transport.fetch_json(path, payload)
    assert len(chrome.tab().started) == 1


async def test_create_chat_lost_to_a_reload_raises_but_gets_and_streams_are_still_resent(chrome, transport):
    tab = chrome.tab()
    lost_then_ok(chrome, "/api/v2/chats/new")
    with pytest.raises(ConnectionLost, match="creates or changes chats"):
        await transport.create_chat(model="m", chat_type="t2t", chat_mode="normal", token=None, project_id=None)
    assert len(tab.started) == 1
    tab.started.clear()
    lost_then_ok(chrome, "/api/v2/projects/")
    assert (await transport.fetch_json("/api/v2/projects/", method="GET"))["data"]["id"] == CHAT
    assert len(tab.started) == 2
    answers = iter([Resp(ct="text/event-stream", chunks=[None] * 50, stall=True, on_start=reload_of(tab)),
                    Resp(ct="text/event-stream", chunks=sse({"ok": 1}))])
    chrome.routes["/api/v2/chat/completions"] = lambda args: next(answers)
    assert '"ok": 1' in await collect(transport.stream(completion_path(CHAT), {"messages": [{"chat_type": "t2t"}]}))
    assert len(tab.started) == 4
