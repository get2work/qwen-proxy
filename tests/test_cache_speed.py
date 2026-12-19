from __future__ import annotations

from dataclasses import replace

from qwen_proxy import chat_cache
from qwen_proxy.contracts import ChatRequest, DoneEvent
from qwen_proxy.settings import Settings, set_settings


def test_hit_counts_only_the_suffix_once_and_keeps_the_full_key(monkeypatch):
    cache = chat_cache.ChatCache()
    first = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "history " * 100}])
    reply = {"role": "assistant", "content": "ok"}
    suffix = [{"role": "tool", "content": "a   b"}, {"role": "user", "content": "next"}]
    request = replace(first, messages=[*first.messages, reply, *suffix])
    cold = cache._plan(request)
    # A summary-opened chat holds less than the history the client repeats.
    reduced = replace(cache._plan(first), chars=20, handoff="summary", tail=1)
    cache._store(reduced, DoneEvent("chat", "parent"), reply, previous=None, record=None)
    set_settings(Settings(reuse_max_chars=29))  # 20 + 2 + 3 + 4, exactly at the limit

    counted = []
    chars = chat_cache._chars

    def count(message):
        counted.append(message)
        return chars(message)

    monkeypatch.setattr(chat_cache, "_chars", count)
    hit = cache._plan(request)
    assert hit.record is not None and hit.suffix == suffix
    assert (hit.end, hit.chars, hit.handoff, hit.tail) == (cold.end, 29, "summary", 1)
    assert counted == suffix

    hit.record.busy = True
    assert cache._plan(request) == cold and cache.last_reason == "busy"
    set_settings(Settings(reuse_max_chars=28))
    assert cache._plan(request) == replace(cold, rollover=hit.record, rollover_key=hit.key, new=len(suffix))
    assert cache.last_reason == "too large"
