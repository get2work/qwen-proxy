from __future__ import annotations

import itertools
import logging

import pytest

from fakes import FakeBackend, collect
from qwen_proxy.chat_cache import ChatCache, message_key
from qwen_proxy.contracts import (
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    ToolCall,
    ToolCallsEvent,
)
from qwen_proxy.errors import QwenError, UpstreamRejected
from qwen_proxy.settings import Settings, set_settings

TOOLS = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Qwen:
    """Scripts a FakeBackend: each turn answers ``reply-N`` in its own (or the continued) chat."""

    def __init__(self) -> None:
        self.n = itertools.count(1)
        self.chats = itertools.count(1)
        self.backend = FakeBackend()

    def answer(self, text=None, *, calls=(), reusable=True):
        def reply(request: ChatRequest):
            n = next(self.n)
            chat = request.conversation_id or f"chat-{next(self.chats):04d}"
            events = [ContentEvent(text if text is not None else f"reply-{n}")]
            if calls:
                events.append(ToolCallsEvent(tuple(calls)))
            return events + [DoneEvent(chat, f"resp-{n}", reusable)]
        self.backend.replies.append(reply)

    @property
    def requests(self):
        return self.backend.requests


def req(messages, **kw):
    return ChatRequest(model=kw.pop("model", "qwen4-max"), messages=messages, **kw)


def u(text):
    return {"role": "user", "content": text}


def a(text, tool_calls=None):
    message = {"role": "assistant", "content": text}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return message


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cache(clock):
    return ChatCache(clock=clock)


@pytest.fixture
def qwen():
    return Qwen()


async def turn(cache, qwen, messages, **kw):
    qwen.answer()
    return await collect(cache.chat(req(messages, **kw), qwen.backend))


# --- message_key ---------------------------------------------------------------

def test_message_key_ignores_whitespace_ids_and_name():
    assert message_key({"role": "user", "content": "a  b\n c"}) == message_key({"role": "user", "content": " a b c", "name": "x", "id": 7})
    assert message_key(u("a")) != message_key(u("b"))
    assert message_key(u("a")) != message_key({"role": "tool", "content": "a"})


def test_message_key_content_parts():
    parts = {"role": "user", "content": [{"type": "text", "text": "hi"}, {"type": "input_text", "text": "there"}]}
    assert message_key(parts) == message_key(u("hi there"))
    image = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x", "detail": "low"}}]}
    reordered = {"role": "user", "content": [{"image_url": {"detail": "low", "url": "x"}, "type": "image_url"}]}
    assert message_key(image) == message_key(reordered)


def test_message_key_tool_calls_canonical_args():
    one = a(None, [{"id": "call_1", "type": "function", "function": {"name": "read", "arguments": '{"b": 1, "a": 2}'}}])
    two = a("", [{"id": "call_2", "type": "function", "function": {"name": "read", "arguments": '{"a":2,"b":1}'}}])
    assert message_key(one) == message_key(two)
    other = a(None, [{"function": {"name": "read", "arguments": '{"a":3}'}}])
    assert message_key(one) != message_key(other)


# --- reuse -----------------------------------------------------------------------

async def test_second_turn_posts_only_new_messages(cache, qwen):
    first = await turn(cache, qwen, [u("hi")])
    assert first[-1] == DoneEvent("chat-0001", "resp-1")
    events = await turn(cache, qwen, [u("hi"), a("reply-1"), u("more")])
    follow = qwen.requests[-1]
    assert follow.followup and follow.conversation_id == "chat-0001" and follow.parent_id == "resp-1"
    assert follow.messages == [u("more")]
    assert events[-1] == DoneEvent("chat-0001", "resp-2")
    assert cache.health() == {"enabled": True, "cached_chats": 1, "reused": 1, "new": 1, "last_reason": "reused",
                              "rollovers": {"summary": 0, "full": 0}}
    # The record advanced: the third turn continues under resp-2.
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("more"), a("reply-2"), u("again"), u("and")])
    third = qwen.requests[-1]
    assert third.parent_id == "resp-2" and third.messages == [u("again"), u("and")]
    assert len(cache) == 1


async def test_whitespace_differences_still_match(cache, qwen):
    await turn(cache, qwen, [u("hi there")])
    await turn(cache, qwen, [u("hi\n there "), a(" reply-1\n"), u("more")])
    assert qwen.requests[-1].followup


async def test_longest_cached_prefix_wins(cache, qwen):
    await turn(cache, qwen, [u("q1")])
    await turn(cache, qwen, [u("q1"), a("reply-1"), u("q2")])
    await turn(cache, qwen, [u("q1"), a("reply-1"), u("q2"), a("reply-2"), u("q3")])
    assert qwen.requests[-1].parent_id == "resp-2"
    assert qwen.requests[-1].messages == [u("q3")]


async def test_tool_turn_is_reused(cache, qwen):
    qwen.answer("", calls=[ToolCall("read", {"path": "a"}, id="call_x")])
    await collect(cache.chat(req([u("go")], tools=TOOLS), qwen.backend))
    history = [
        u("go"),
        a(None, [{"id": "call_x", "type": "function", "function": {"name": "read", "arguments": '{"path": "a"}'}}]),
        {"role": "tool", "tool_call_id": "call_x", "content": "file text"},
    ]
    await turn(cache, qwen, history, tools=TOOLS)
    follow = qwen.requests[-1]
    # The follow-up omits the assistant turn, so the result carries its call's name.
    assert follow.followup and follow.messages == [{**history[2], "name": "read"}]


@pytest.mark.parametrize("change, reason", [
    ({"model": "qwen3-coder"}, "model changed"),
    ({"chat_type": "search"}, "model changed"),
    ({"account": "someone-else"}, "login changed"),
    ({"project_id": "p2"}, "project changed"),
    ({"tools": TOOLS}, "tools changed"),
])
async def test_mismatch_reasons(cache, qwen, change, reason):
    await turn(cache, qwen, [u("hi")], account="me", project_id="p1")
    kw = {"account": "me", "project_id": "p1", **change}
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("more")], **kw)
    assert not qwen.requests[-1].followup
    assert len(qwen.requests[-1].messages) == 3
    assert cache.last_reason == reason


async def test_token_hash_is_the_login_without_account(cache, qwen):
    await turn(cache, qwen, [u("hi")], token="t1")
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("more")], token="t2")
    assert cache.last_reason == "login changed"


async def test_system_changed(cache, qwen):
    await turn(cache, qwen, [{"role": "system", "content": "v1"}, u("hi")])
    await turn(cache, qwen, [{"role": "system", "content": "v2"}, u("hi"), a("reply-1"), u("more")])
    assert cache.last_reason == "system changed"


async def test_same_system_is_reused_and_not_resent(cache, qwen):
    system = {"role": "developer", "content": "rules"}
    await turn(cache, qwen, [system, u("hi")])
    await turn(cache, qwen, [system, u("hi"), a("reply-1"), u("more")])
    assert qwen.requests[-1].messages == [u("more")]


async def test_not_a_user_or_tool_turn(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    await turn(cache, qwen, [u("hi"), a("reply-1")])
    assert cache.last_reason == "not a user or tool turn"
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("x"), a("made up")])
    assert cache.last_reason == "not a user or tool turn"


async def test_edited_history_is_no_match(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    await turn(cache, qwen, [u("hi"), a("edited reply"), u("more")])
    assert cache.last_reason == "no cached chat"
    assert not qwen.requests[-1].followup


async def test_too_large_uses_reuse_max_chars(cache, qwen):
    set_settings(Settings(reuse_max_chars=20))
    await turn(cache, qwen, [u("0123456789")])                 # 10 + "reply-1" 7 = 17
    await turn(cache, qwen, [u("0123456789"), a("reply-1"), u("abcd")])
    assert cache.last_reason == "too large"
    await turn(cache, qwen, [u("0123")])
    await turn(cache, qwen, [u("0123"), a("reply-3"), u("ab")])  # 4 + 7 + 2 = 13
    assert qwen.requests[-1].followup


async def test_busy_chat_starts_a_new_one(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    history = [u("hi"), a("reply-1"), u("more")]
    qwen.answer()
    qwen.answer()
    first = cache.chat(req(history), qwen.backend)
    assert isinstance(await first.__anext__(), ContentEvent)   # follow-up is mid-stream
    second = await collect(cache.chat(req(history), qwen.backend))
    assert cache.last_reason == "busy"
    assert not qwen.requests[-1].followup and second[-1].conversation_id == "chat-0002"
    rest = [e async for e in first]
    assert rest[-1] == DoneEvent("chat-0001", "resp-2")


async def test_closing_the_stream_early_releases_the_chat(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    history = [u("hi"), a("reply-1"), u("more")]
    qwen.answer()
    stream = cache.chat(req(history), qwen.backend)
    await stream.__anext__()
    await stream.aclose()
    await turn(cache, qwen, history)
    assert qwen.requests[-1].followup


async def test_tool_calls_held_until_done_and_stored_first(cache, qwen):
    call = ToolCall("read", {"path": "a"}, id="call_y")
    qwen.answer("", calls=[call])
    stream = cache.chat(req([u("go")], tools=TOOLS), qwen.backend)
    events = []
    async for event in stream:
        events.append(event)
        if isinstance(event, ToolCallsEvent):
            break   # streaming clients stop reading here
    assert [type(e) for e in events] == [ContentEvent, ToolCallsEvent]
    assert len(cache) == 1    # stored before tool_calls reached the client
    await stream.aclose()


async def test_order_is_tool_calls_then_done(cache, qwen):
    qwen.answer("", calls=[ToolCall("read", {}, id="call_z")])
    events = await collect(cache.chat(req([u("go")], tools=TOOLS), qwen.backend))
    assert [type(e) for e in events] == [ContentEvent, ToolCallsEvent, DoneEvent]


async def test_non_primary_reply_is_not_stored(cache, qwen):
    qwen.answer(reusable=False)
    await collect(cache.chat(req([u("hi")]), qwen.backend))
    assert len(cache) == 0


async def test_followup_with_non_primary_reply_drops_the_chat(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    qwen.answer(reusable=False)
    await collect(cache.chat(req([u("hi"), a("reply-1"), u("more")]), qwen.backend))
    assert len(cache) == 0


async def test_a_followup_carries_its_history_and_a_reply_from_a_new_chat_is_cached_there(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    history = [u("hi"), a("reply-1"), u("more")]
    # The backend (client.py) leaves a chat that rejects the follow-up: its reply comes from chat-0002.
    qwen.backend.replies.append(lambda request: [ContentEvent("reply-2"), DoneEvent("chat-0002", "resp-2")])
    events = await collect(cache.chat(req(history), qwen.backend))
    assert qwen.requests[-1].followup and qwen.requests[-1].history == history
    assert events[-1].conversation_id == "chat-0002"
    assert cache.last_reason == "follow-up rejected"
    await turn(cache, qwen, history + [a("reply-2"), u("next")])
    assert (qwen.requests[-1].conversation_id, qwen.requests[-1].parent_id) == ("chat-0002", "resp-2")
    assert len(cache) == 1


@pytest.mark.parametrize(("why", "reason", "said"), [
    ("rejected", "follow-up rejected", "which Qwen rejected a turn in"),
    ("stalled", "follow-up stalled", "where Qwen's reply stalled"),
], ids=["rejected", "stalled"])
async def test_a_chat_the_backend_leaves_is_forgotten_with_its_own_reason(cache, qwen, caplog, why, reason, said):
    caplog.set_level(logging.INFO)
    await turn(cache, qwen, [u("hi")])

    def moved(request: ChatRequest):
        request.on_leave(request.conversation_id, why)  # as client.py does before it moves the turn
        return [ContentEvent("reply-2"), DoneEvent("chat-0002", "resp-2")]

    qwen.backend.replies.append(moved)
    await collect(cache.chat(req([u("hi"), a("reply-1"), u("more")]), qwen.backend))
    assert cache.last_reason == reason and cache.health()["last_reason"] == reason
    assert f"Chat reuse: forgot chat chat-0001, {said}" in caplog.text
    assert ("rejected a turn" in caplog.text) == (why == "rejected") and len(cache) == 1


async def test_a_rejected_followup_is_not_retried_by_the_cache(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    qwen.backend.replies.append(UpstreamRejected("Qwen rejected the request", status=400))
    with pytest.raises(UpstreamRejected):
        await collect(cache.chat(req([u("hi"), a("reply-1"), u("more")]), qwen.backend))
    assert len(qwen.requests) == 2  # the one attempt loop is client.py's


async def test_rejection_of_new_chat_is_raised(cache, qwen):
    qwen.backend.replies.append(UpstreamRejected("no"))
    with pytest.raises(UpstreamRejected):
        await collect(cache.chat(req([u("hi")]), qwen.backend))
    assert len(qwen.requests) == 1


async def test_other_followup_errors_are_not_retried(cache, qwen):
    await turn(cache, qwen, [u("hi")])
    qwen.backend.replies.append(QwenError("boom"))
    with pytest.raises(QwenError):
        await collect(cache.chat(req([u("hi"), a("reply-1"), u("more")]), qwen.backend))
    assert len(qwen.requests) == 2


async def test_rejection_after_output_is_not_retried(cache, qwen):
    await turn(cache, qwen, [u("hi")])

    async def partial(request):
        yield ContentEvent("half")
        raise UpstreamRejected("late")

    qwen.backend.create_chat = lambda request: (qwen.backend.requests.append(request), partial(request))[1]
    with pytest.raises(UpstreamRejected):
        await collect(cache.chat(req([u("hi"), a("reply-1"), u("more")]), qwen.backend))
    assert len(qwen.requests) == 2


async def test_error_event_does_not_store(cache, qwen):
    qwen.backend.replies.append([ContentEvent("x"), ErrorEvent(QwenError("cut"))])
    events = await collect(cache.chat(req([u("hi")]), qwen.backend))
    assert isinstance(events[-1], ErrorEvent)
    assert len(cache) == 0


# --- pass-through ------------------------------------------------------------------

@pytest.mark.parametrize("kw", [
    {"conversation_id": "given", "parent_id": "p"},
    {"files": [{"id": "f"}]},
    {"chat_type": "t2i"},
])
async def test_requests_outside_reuse_pass_through(cache, qwen, kw):
    await turn(cache, qwen, [u("hi")])
    request = req([u("hi"), a("reply-1"), u("more")], **kw)
    qwen.answer()
    await collect(cache.chat(request, qwen.backend))
    assert qwen.requests[-1] is request


async def test_disabled_by_setting(cache, qwen):
    set_settings(Settings(reuse_chats=False))
    await turn(cache, qwen, [u("hi")])
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("more")])
    assert not qwen.requests[-1].followup
    assert len(cache) == 0 and cache.health()["enabled"] is False


# --- limits --------------------------------------------------------------------

async def test_idle_expiry(cache, qwen, clock):
    await turn(cache, qwen, [u("hi")])
    clock.now += 7199
    await turn(cache, qwen, [u("hi"), a("reply-1"), u("more")])
    assert qwen.requests[-1].followup
    clock.now += 7201
    assert cache.health()["cached_chats"] == 0


async def test_lru_cap(qwen):
    cache = ChatCache(max_chats=3)
    for i in range(4):
        await turn(cache, qwen, [u(f"q{i}")])
    assert len(cache) == 3
    await turn(cache, qwen, [u("q0"), a("reply-1"), u("more")])
    assert not qwen.requests[-1].followup          # q0 was evicted
    await turn(cache, qwen, [u("q3"), a("reply-4"), u("more")])
    assert qwen.requests[-1].followup


def test_defaults():
    cache = ChatCache()
    assert cache.max_chats == 256 and cache.idle_seconds == 7200
