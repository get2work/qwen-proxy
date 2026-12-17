"""Live-test fix: one INFO line per request saying whether a chat was reused or why a new one was made."""

from __future__ import annotations

import logging

from fakes import FakeBackend, collect
from qwen_proxy.chat_cache import ChatCache
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent


def lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "qwen_proxy.chat_cache" and r.levelno == logging.INFO]


async def test_new_then_reused_chat_are_logged(caplog):
    cache = ChatCache()
    backend = FakeBackend(replies=[[ContentEvent("4"), DoneEvent("chat-0007", "resp-1")],
                                   [ContentEvent("6"), DoneEvent("chat-0007", "resp-2")]])
    first = [{"role": "user", "content": "2+2?"}]
    with caplog.at_level(logging.INFO, logger="qwen_proxy.chat_cache"):
        await collect(cache.chat(ChatRequest(model="m", messages=first), backend))
        second = [*first, {"role": "assistant", "content": "4"}, {"role": "user", "content": "3+3?"}]
        await collect(cache.chat(ChatRequest(model="m", messages=second), backend))
    assert lines(caplog) == ["Chat reuse: new chat (no cached chat)", "Chat reuse: reused chat chat-0007 (1 new message(s))"]


async def test_requests_the_cache_does_not_apply_to_are_logged_with_the_reason(caplog):
    cache = ChatCache()
    with caplog.at_level(logging.INFO, logger="qwen_proxy.chat_cache"):
        await collect(cache.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}], chat_type="t2i"),
                                 FakeBackend()))
        await collect(cache.chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}],
                                             conversation_id="c-1"), FakeBackend()))
    assert lines(caplog) == ["Chat reuse: new chat (chat type t2i)", "Chat reuse: client chose chat c-1"]
