"""New chats are recorded and titled in the background; DELETE /api/v2/chats/ is never sent."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.chat_cache import ChatCache
from qwen_proxy.chat_log import CHATS
from qwen_proxy.chats import chat_path, delete_chats
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, DoneEvent, refuse_delete_all
from qwen_proxy.errors import InvalidRequest, QwenError
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen, fresh_state, qwen_sse, serve  # noqa: F401  (fresh_state is autouse)

RENAME = ("POST", "/api/v2/chats/chat-0001")


def renames(qwen: FakeTransport) -> list[dict]:
    return [c for c in qwen.called("fetch_json") if c["path"].startswith("/api/v2/chats/") and c["method"] == "POST"]


def wait_for(condition, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


async def settle(client: QwenClient) -> None:
    while client._background:
        await asyncio.sleep(0.01)


@pytest.fixture
def settings() -> Settings:
    value = Settings()
    set_settings(value)
    return value


# ---------------------------------------------------------------------------
# Through the server


def test_a_new_chat_is_recorded_and_titled_once_and_a_reuse_is_not(settings, isolated_home):
    qwen = FakeQwen(qwen_sse("4"), qwen_sse("6", rid="resp-2"), json_routes={RENAME: {"success": True, "data": {}}})
    first = [{"role": "system", "content": "token=s3cr3t"}, {"role": "user", "content": "What is  2+2?\nThanks"}]
    with serve(qwen) as http:
        assert http.post("/v1/chat/completions", json={"messages": first}).status_code == 200
        wait_for(lambda: renames(qwen))
        second = [*first, {"role": "assistant", "content": "4"}, {"role": "user", "content": "And 3+3?"}]
        assert http.post("/v1/chat/completions", json={"messages": second}).json()["conversation_id"] == "chat-0001"
        time.sleep(0.1)
    assert len(qwen.called("create_chat")) == 1
    assert renames(qwen) == [{"path": "/api/v2/chats/chat-0001", "payload": {"title": "What is 2+2?"}, "method": "POST",
                              "token": None}]
    [chat] = CHATS.records()
    assert (chat.id, chat.title, chat.account, chat.model) == ("chat-0001", "What is 2+2?", None, "qwen4-max")
    assert chat.last_used >= chat.created
    assert (isolated_home / ".qwen-proxy" / "chats.json").is_file()  # written by the shutdown flush at the latest


def test_a_rename_failure_does_not_fail_the_request(settings, caplog):
    def refuse(payload, token):
        raise QwenError("Qwen is down")

    qwen = FakeQwen(qwen_sse("hello"), json_routes={RENAME: refuse})
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.client"), serve(qwen) as http:
        response = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        wait_for(lambda: renames(qwen))
        wait_for(lambda: any("Could not set the title of chat chat-0001" in r.getMessage() for r in caplog.records))
    assert response.status_code == 200 and response.json()["choices"][0]["message"]["content"] == "hello"
    [chat] = CHATS.records()
    assert chat.id == "chat-0001" and chat.title is None


class HangingRename(FakeQwen):
    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        if path == RENAME[1]:
            self.hung = True
            await asyncio.Event().wait()
        return await super().fetch_json(path, payload, method=method, token=token)


def test_a_hung_rename_delays_neither_the_reply_nor_shutdown(settings):
    qwen = HangingRename(qwen_sse("hello"))
    with serve(qwen) as http:
        response = http.post("/v1/chat/completions", json={"stream": True, "messages": [{"role": "user", "content": "hi"}]})
        assert response.status_code == 200 and "data: [DONE]" in response.text
        wait_for(lambda: getattr(qwen, "hung", False))
    # Leaving the block ran the shutdown, which cancelled the rename instead of waiting for it.


def test_renaming_off(settings):
    settings.chat_title = "0"
    qwen = FakeQwen(qwen_sse("hi"))
    with serve(qwen) as http:
        http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        time.sleep(0.1)
    assert renames(qwen) == [] and [c.id for c in CHATS.records()] == ["chat-0001"]


# ---------------------------------------------------------------------------
# The client directly


async def test_a_tool_result_first_turn_is_titled_and_an_explicit_chat_is_not(settings):
    qwen = FakeQwen(qwen_sse("a"), qwen_sse("b"), json_routes={RENAME: {"success": True}})
    client = QwenClient(qwen)
    tool_turn = [{"role": "user", "content": "weather?"},
                 {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "function": {"name": "f", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "1", "content": "sunny"}]
    await collect(client.create_chat(ChatRequest(model="m", messages=tool_turn)))
    await collect(client.create_chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}],
                                                 conversation_id="users-own-chat")))
    await settle(client)
    # A new chat that starts on tool results (a cache miss in an agent loop) used to stay "Untitled chat".
    assert [r["payload"] for r in renames(qwen)] == [{"title": "weather?"}]
    assert [c.id for c in CHATS.records()] == ["chat-0001"]  # the user's own chat is not recorded


async def test_image_chat_is_titled_from_the_prompt_with_the_project(settings):
    from qwen_proxy.projects import PROJECTS

    PROJECTS._names["p-9"] = "posters"
    qwen = FakeQwen(qwen_sse("done"), json_routes={RENAME: {"success": True}})
    client = QwenClient(qwen)
    await collect(client.create_chat(ChatRequest(model="m", chat_type="t2i", project_id="p-9", account="acc",
                                                 messages=[{"role": "user", "content": "A red fox in snow"}])))
    await settle(client)
    assert renames(qwen)[0]["payload"] == {"title": "posters: A red fox in snow"}
    [chat] = CHATS.records()
    assert (chat.project_id, chat.project, chat.account, chat.title) == ("p-9", "posters", "acc", "posters: A red fox in snow")


async def test_a_reuse_through_the_cache_touches_last_used(settings, monkeypatch):
    qwen = FakeQwen(qwen_sse("4"), qwen_sse("6", rid="resp-2"), json_routes={RENAME: {"success": True}})
    client, cache = QwenClient(qwen), ChatCache()
    first = [{"role": "user", "content": "2+2?"}]
    events = await collect(cache.chat(ChatRequest(model="m", messages=first), client))
    assert isinstance(events[-1], DoneEvent)
    created = CHATS.get("chat-0001").created
    monkeypatch.setattr(CHATS, "_clock", lambda: created + 3600)
    second = [*first, {"role": "assistant", "content": "4"}, {"role": "user", "content": "3+3?"}]
    await collect(cache.chat(ChatRequest(model="m", messages=second), client))
    await settle(client)
    assert cache.reused == 1 and len(renames(qwen)) == 1
    [chat] = CHATS.records()
    assert (chat.created, chat.last_used) == (created, created + 3600)


async def test_tts_chats_carry_the_login_and_are_titled_from_the_text(settings):
    from qwen_proxy.contracts import SpeechRequest
    from qwen_proxy.tts import _voice_target

    qwen = FakeQwen(qwen_sse("Good morning."), json_routes={RENAME: {"success": True}})
    client = QwenClient(qwen)
    await _voice_target(client, SpeechRequest(text="Good morning.\nSecond line", account="acc"))
    await settle(client)
    assert renames(qwen)[0]["payload"] == {"title": "Good morning."}
    assert CHATS.records()[0].account == "acc"


# ---------------------------------------------------------------------------
# The DELETE /chats/ guard


@pytest.mark.parametrize("path", [
    "/api/v2/chats/", "/api/v2/chats", "/api/v2/chats//", "/api/v2/chats/?page=1",
    "https://chat.qwen.ai/api/v2/chats/", "/chats/", "/chats", "/API/V2/CHATS/",
])
def test_delete_of_the_chat_collection_is_refused(path):
    with pytest.raises(InvalidRequest, match="all of the account's Qwen chats"):
        refuse_delete_all("DELETE", path)
    refuse_delete_all("GET", path)  # listing is fine
    refuse_delete_all("DELETE", "/api/v2/chats/abc-123")


async def test_both_transports_refuse_it_before_sending(monkeypatch):
    browser = BrowserTransport(Settings())

    async def no_page():
        raise AssertionError("the browser was used")

    monkeypatch.setattr(browser, "_ensure", no_page)
    with pytest.raises(InvalidRequest):
        await browser.fetch_json("/api/v2/chats/", method="DELETE")

    def no_session():
        raise AssertionError("a session was opened")

    http = HttpTransport(Settings(), session_factory=no_session)
    with pytest.raises(InvalidRequest):
        await http.fetch_json("/api/v2/chats/", method="DELETE")


@pytest.mark.parametrize("bad", ["", " ", "a/b", "?x", "..", "a#b"])
async def test_a_chat_id_that_could_address_all_chats_is_refused(bad):
    with pytest.raises(InvalidRequest):
        chat_path(bad)
    qwen = FakeTransport()
    with pytest.raises(InvalidRequest):
        await delete_chats(qwen, ["good-id", bad], token=None)
    assert qwen.calls == []
