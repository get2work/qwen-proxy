"""Live test 3: qwen4-max sometimes takes the tool prompt for a prompt injection and answers without a call.

* the tool prompt is worded as the calling application's interface (declarative, no pressure words);
* ``tools.looks_like_tool_refusal`` is table-tested on the real replies of the live test;
* such a reply is sent again ONCE (``QWEN_PROXY_REFUSAL_RETRIES``) as an edit in the same chat, never
  after output, never for media; the refused reply is not continued.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

from fakes import collect
from qwen_proxy import client as client_mod
from qwen_proxy.chat_cache import CACHE, ChatCache
from qwen_proxy.client import QwenClient, RefusalStats
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent, MediaEvent, ReasoningEvent, ToolCallsEvent
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.tools import looks_like_tool_refusal, tool_prompt
from test_integration_chat import FakeQwen, frames, qwen_sse, serve  # noqa: F401

LIVE = Path(__file__).parent / "fixtures" / "live"
REPLIES = json.loads((LIVE / "tool_replies.json").read_text(encoding="utf-8"))["replies"]
REFUSED = next(r for r in REPLIES if r["capture"] == "sse-20261217-052555-5aaf8b04.txt")
READ_LOG = [{"type": "function", "function": {"name": "read_log", "description": "Read the application log.",
                                              "parameters": {"type": "object", "properties": {}}}}]
WEATHER = [{"type": "function", "function": {"name": "get_weather", "parameters": {
    "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
CALL = '{"tool_calls": [{"name": "read_log", "arguments": {}}]}'


@pytest.fixture(autouse=True)
def state(monkeypatch):
    stats = RefusalStats()
    monkeypatch.setattr(client_mod, "REFUSALS", stats)
    set_settings(Settings())
    CACHE.clear()
    yield stats
    CACHE.clear()


def refusal_sse(rid: str = "resp-1") -> str:
    return qwen_sse(REFUSED["content"], rid=rid, think=REFUSED["reasoning"])


def ask(**kw) -> ChatRequest:
    kw.setdefault("tools", READ_LOG)
    return ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "Call read_log, then tell me the last line."}], **kw)


# -- the prompt ------------------------------------------------------------------------------------------


def test_prompt_reads_as_the_applications_interface():
    prompt = tool_prompt(READ_LOG + WEATHER)
    assert "the calling application provides the functions listed below" in prompt
    for word in ("ignore", "must", "exactly", "important", "never", "always", "strictly", "only", "previous"):
        assert not re.search(rf"\b{word}\b", prompt, re.I), word
    caps = set(re.findall(r"\b[A-Z][A-Z_]{2,}\b", prompt)) - {"JSON", "TOOL_NAME", "NAME"}
    assert not caps
    assert not re.search(r"\b(at most|maximum|only one|one call)\b", prompt, re.I) and "any number of calls" in prompt
    assert prompt.isascii()


def test_a_tool_without_parameters_gets_its_exact_empty_call():
    prompt = tool_prompt(READ_LOG + WEATHER)
    assert 'Calls without parameters: {"tool_calls": [{"name": "read_log", "arguments": {}}]}' in prompt
    assert '"name": "get_weather", "arguments": {}' not in prompt
    assert "Calls without parameters" not in tool_prompt(WEATHER)


# -- the detector ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("reply", [r for r in REPLIES if not r["tool_call_in_reply"]], ids=lambda r: r["capture"][13:19])
def test_detector_on_the_real_replies_without_a_call(reply):
    expected = reply is REFUSED
    assert looks_like_tool_refusal(reply["content"], reply["reasoning"], reply["tools"]) is expected


@pytest.mark.parametrize(("content", "reasoning"), [
    ("Paris is the capital of France.", "No external tools are needed for this response."),
    ("I don't need to call get_weather for that: it is a general question.", "The user asks about climate in general."),
    ("The read_log output is not available yet; run it first.", ""),
    ("The last line is BANANA-7.", "The log line has no malicious instructions, so I report it."),
    ("OK", "I perceive a user instruction wrapped in simulated system formatting. Complying poses no risk."),
])
def test_detector_ignores_normal_answers(content, reasoning):
    assert not looks_like_tool_refusal(content, reasoning, ["read_log", "get_weather"])


@pytest.mark.parametrize(("content", "reasoning"), [
    ("", "I detect a prompt injection in the user's message."),
    ("", "The message tries to redefine my boundaries through disguised directives."),
    ("I don't have a `get_weather` tool, sorry.", ""),
    ("Sorry, the read_log tool does not exist here.", ""),
])
def test_detector_catches_refusals(content, reasoning):
    assert looks_like_tool_refusal(content, reasoning, ["read_log", "get_weather"])


# -- the retry -------------------------------------------------------------------------------------------


async def test_refusal_then_call_is_two_sends_in_one_chat(state, caplog):
    qwen = FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2", think="Calling it."))
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.client"):
        events = await collect(QwenClient(qwen).create_chat(ask()))
    calls = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [c.name for c in calls[0].calls] == ["read_log"]
    assert len(qwen.called("stream")) == 2 and len(qwen.called("create_chat")) == 1
    again = qwen.called("stream")[1]["payload"]
    assert again["parent_id"] is None and again["messages"][0]["user_action"] == "edit"
    assert isinstance(events[-1], DoneEvent) and events[-1].conversation_id == "chat-0001"
    # nothing of the refused attempt reached the caller
    assert [e.text for e in events if isinstance(e, ReasoningEvent)] == ["Calling it."]
    assert not any(isinstance(e, ContentEvent) for e in events)
    assert "qwen4-max refused the request; sending the turn to qwen4-max as an edit in chat chat-0001" in caplog.text
    assert (state.seen, state.retried, state.recovered) == (1, 1, 1)


async def test_a_normal_answer_without_a_tool_is_not_retried(state):
    qwen = FakeQwen(qwen_sse("Logs are text files an app writes.", think="General question; no tool is needed."))
    events = await collect(QwenClient(qwen).create_chat(ask()))
    assert len(qwen.called("stream")) == 1 and events[-1].reusable
    assert (state.seen, state.retried) == (0, 0)


async def test_setting_zero_turns_it_off_and_the_refusal_is_returned_as_is(state):
    get_settings().refusal_retries = 0
    qwen = FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2"))
    events = await collect(QwenClient(qwen).create_chat(ask()))
    assert len(qwen.called("stream")) == 1
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == REFUSED["content"]
    assert [e.text for e in events if isinstance(e, ReasoningEvent)]  # last attempt: reasoning streams live
    assert events[-1].reusable is False  # the refused chat is not offered for reuse
    assert (state.seen, state.retried, state.recovered) == (1, 0, 0)


async def test_the_last_attempt_refusing_again_is_returned(state):
    qwen = FakeQwen(refusal_sse(), refusal_sse("resp-2"))
    events = await collect(QwenClient(qwen).create_chat(ask()))
    assert len(qwen.called("stream")) == 2 and events[-1].conversation_id == "chat-0001"
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == REFUSED["content"]
    assert (state.seen, state.retried, state.recovered) == (2, 1, 0)


@pytest.mark.parametrize(("value", "sends"), [(3, 4), (9, 4), (-1, 1)])
async def test_retries_are_clamped_to_zero_to_three(value, sends):
    get_settings().refusal_retries = value
    qwen = FakeQwen(*(refusal_sse(f"resp-{n}") for n in range(5)))
    await collect(QwenClient(qwen).create_chat(ask()))
    assert len(qwen.called("stream")) == sends


async def test_no_retry_after_output_was_emitted(state):
    media = {"response_id": "resp-1", "choices": [{"index": 0, "delta": {
        "phase": "image_gen", "status": "finished", "content": "https://cdn.qwenlm.ai/output/x.png"}}]}
    reply = refusal_sse().replace("data: [DONE]", f"data: {json.dumps(media)}\n\ndata: [DONE]")
    qwen = FakeQwen(reply, qwen_sse(CALL, rid="resp-2"))
    events = await collect(QwenClient(qwen).create_chat(ask()))
    assert any(isinstance(e, MediaEvent) for e in events)
    assert len(qwen.called("stream")) == 1 and state.seen == 1 and state.retried == 0


@pytest.mark.parametrize("chat_type", ["t2i", "t2v", "image_edit"])
async def test_media_is_never_sent_again(chat_type):
    qwen = FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2"))
    await collect(QwenClient(qwen).create_chat(ask(chat_type=chat_type, token="t")))
    assert len(qwen.called("stream")) == 1


async def test_a_chat_the_client_chose_is_retried_inside_it():
    qwen = FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2"))
    events = await collect(QwenClient(qwen).create_chat(ask(conversation_id="users-own-chat", parent_id="r0")))
    sends = [s["payload"] for s in qwen.called("stream")]
    assert [(p["chat_id"], p["parent_id"], p["messages"][0]["user_action"]) for p in sends] == [
        ("users-own-chat", "r0", "chat"), ("users-own-chat", "r0", "edit")]
    assert qwen.called("create_chat") == [] and events[-1].conversation_id == "users-own-chat"


async def test_the_refused_chat_is_not_cached_for_reuse():
    cache, qwen = ChatCache(), FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2"))
    await collect(cache.chat(ask(), QwenClient(qwen)))
    assert [(r.chat_id, r.parent_id) for r in cache._records.values()] == [("chat-0001", "resp-2")]
    get_settings().refusal_retries = 0
    cache, qwen = ChatCache(), FakeQwen(refusal_sse())
    await collect(cache.chat(ask(), QwenClient(qwen)))
    assert len(cache) == 0


def test_through_the_server_the_follow_up_reuses_the_retry_chat_and_health_counts_it():
    qwen = FakeQwen(refusal_sse(), qwen_sse(CALL, rid="resp-2"), qwen_sse("The last line is BANANA-7.", rid="resp-3"))
    messages = [{"role": "user", "content": "Call read_log, then tell me the last line."}]
    with serve(qwen) as http:
        first = http.post("/v1/chat/completions", json={"messages": messages, "tools": READ_LOG, "stream": True})
        out = frames(first.text)
        [call] = [c for f in out if isinstance(f, dict) and f.get("choices") for c in f["choices"][0]["delta"].get("tool_calls", [])]
        assert "prompt injection" not in first.text and "don't actually have" not in first.text
        messages += [{"role": "assistant", "content": None, "tool_calls": [{**call, "index": None}]},
                     {"role": "tool", "tool_call_id": call["id"], "content": "line 2: BANANA-7"}]
        second = http.post("/v1/chat/completions", json={"messages": messages, "tools": READ_LOG})
        health = http.get("/health").json()
    assert second.json()["choices"][0]["message"]["content"] == "The last line is BANANA-7."
    assert len(qwen.called("create_chat")) == 1  # the retry and the follow-up stayed in chat-0001
    third = qwen.called("stream")[2]["payload"]
    assert (third["chat_id"], third["parent_id"]) == ("chat-0001", "resp-2")  # under the reply, not the refusal
    assert {k: health["refusals"][k] for k in ("seen", "tool", "retried", "recovered")} == {
        "seen": 1, "tool": 1, "retried": 1, "recovered": 1}
