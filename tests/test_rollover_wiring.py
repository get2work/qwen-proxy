"""QWEN_PROXY_ROLLOVER wired into the chat cache: through create_app + the real ChatCache and QwenClient over a fake
chat.qwen.ai. A conversation over the reuse cap rolls over ONCE, with a summary asked in the old chat; the next turns
continue the new chat (the loop of a rollover per turn is gone, and still there with ``full``); every failure falls
back to the whole history with one WARNING; an account-wide error from the summary turn reaches the client."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from fakes import Call
from qwen_proxy import rollover
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS
from qwen_proxy.errors import CaptchaRequired, QuotaExhausted, QwenBlocked, UpstreamRejected
from qwen_proxy.server import app as server_app
from qwen_proxy.server import eventlog
from qwen_proxy.settings import Settings, set_settings
from summary_corpus import BAD, GOOD
from test_integration_chat import LOOKUP, FakeQwen, fresh_state, qwen_sse, serve  # noqa: F401  (fresh_state is autouse)

CAP = 100_000
SYSTEM = {"role": "system", "content": "You are a coding agent."}
FIRST = {"role": "user", "content": "FIRST-ASK Port the proxy to the new API. " + "x" * 60_000}
SUMMARY = "HANDOFF-SUMMARY\n" + "\n".join(f"- settled fact {n}: offset 0x{n:04x}, value {n * 7}" for n in range(30))
ASK = "Summarize everything we have established so far into a dense, structured handoff"


class RollQwen(FakeQwen):
    """Answers the summary turn with ``summary`` (text, None for an empty reply, or an exception) after ``delay``
    seconds, every other turn with ``A<n>`` or ``texts[n]``; ``fail`` maps a stream call number (1-based) to an
    exception."""

    def __init__(self, summary: str | BaseException | None = SUMMARY, *, delay: float = 0.0, **kwargs) -> None:
        super().__init__(**kwargs)
        self.summary, self.delay = summary, delay
        self.fail: dict[int, BaseException] = {}
        self.texts: dict[int, str] = {}

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        n = len(self.called("stream"))
        if n in self.fail:
            raise self.fail.pop(n)
        rid = f"resp-{n}"
        if ASK in payload["messages"][0]["content"]:
            await asyncio.sleep(self.delay)
            if isinstance(self.summary, BaseException):
                raise self.summary
            reply = qwen_sse(rid=rid) if self.summary is None else qwen_sse(self.summary, rid=rid)
        else:
            reply = qwen_sse(self.texts.get(n, f"A{n}"), rid=rid)
        for i in range(0, len(reply), 50):
            yield reply[i:i + 50]

    def asks(self) -> list[dict]:
        return [s["payload"] for s in self.called("stream") if ASK in s["payload"]["messages"][0]["content"]]

    def turns(self) -> list[dict]:
        return [s["payload"] for s in self.called("stream") if ASK not in s["payload"]["messages"][0]["content"]]


@pytest.fixture(autouse=True)
def records_in_time(monkeypatch) -> None:
    """A busy disk must not add its own WARNING at the shutdown to the one these tests count."""
    monkeypatch.setattr(server_app, "RECORDS_SECONDS", 30)


@pytest.fixture(autouse=True)
def settings() -> Settings:
    value = Settings(reuse_max_chars=CAP)
    set_settings(value)
    eventlog.REQUESTS.clear()
    yield value
    eventlog.REQUESTS.clear()


def post(http, messages, **body) -> dict:
    response = http.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": messages, **body})
    assert response.status_code == 200, response.text
    return response.json()


def reply_of(body: dict) -> dict:
    message = body["choices"][0]["message"]
    return {"role": "assistant", "content": message.get("content"),
            **({"tool_calls": message["tool_calls"]} if message.get("tool_calls") else {})}


def user(text: str) -> dict:
    return {"role": "user", "content": text}


def cross_the_cap(http) -> list[dict]:
    """Turn 1 (a new chat), then turn N, whose new message takes the conversation over the cap. Returns the
    client's history after turn N's reply."""
    history = [SYSTEM, FIRST]
    history.append(reply_of(post(http, history)))
    history.append(user("SECOND-ASK now the tests. " + "y" * 45_000))
    history.append(reply_of(post(http, history)))
    return history


def warnings(caplog) -> list[str]:
    """WARNINGs about the turn: not the fake's missing rename route or its non-UUID chat ids, or a slow disk
    at the shutdown."""
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and r.name.startswith("qwen_proxy")
            and "title" not in r.getMessage() and "not on disk yet" not in r.getMessage() and r.name != "qwen_proxy.chat_log"]


def chat_ids(qwen: RollQwen) -> list[str]:
    return [s["payload"]["chat_id"] for s in qwen.called("stream")]


# ---------------------------------------------------------------------------
# The rollover, and the loop it ends


def test_a_conversation_over_the_cap_rolls_over_once_with_a_summary(caplog):
    qwen = RollQwen()
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = cross_the_cap(http)
        health = http.get("/health").json()["chat_reuse"]
    # turn 1 in chat-0001; the summary asked in chat-0001 under turn 1's reply; turn N in chat-0002
    assert chat_ids(qwen) == ["chat-0001", "chat-0001", "chat-0002"]
    [asked] = qwen.asks()
    assert (asked["parent_id"], asked["messages"][0]["content"]) == ("resp-1", "[User]\n" + rollover.summary_prompt(10_000))
    opened = qwen.turns()[-1]["messages"][0]["content"]
    assert "You are a coding agent." in opened and f"{rollover.SUMMARY_LABEL}\n\n{SUMMARY}" in opened
    assert "[Assistant]\nA1" in opened and opened.rstrip().endswith("y" * 1000)
    assert "FIRST-ASK" not in opened                         # the old turn went into the summary
    assert history[-1]["content"] == "A3"
    assert health["rollovers"] == {"summary": 1, "full": 0}
    assert not warnings(caplog) and "Chat rollover: chat chat-0001 summarized" in caplog.text
    # the outgrown chat is forgotten; the new one counts what it holds, not the client's history
    [record] = CACHE._records.values()
    assert record.chat_id == "chat-0002" and record.handoff == SUMMARY and record.tail == 1
    assert record.chars < CAP * 3 // 4


@pytest.mark.parametrize("key", ["policy_we", "rules_against", "zh_cannot_support"])
@pytest.mark.parametrize("tools", [None, [LOOKUP]], ids=["no tools", "tools"])
def test_a_summary_that_names_a_policy_or_a_limit_opens_the_new_chat(key, tools, caplog):
    """It is asked twice: the check of ordinary turns (client) takes such a reply for a refusal and sends the turn again."""
    qwen = RollQwen(GOOD[key])
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history, tools=tools)))
        history.append(user("SECOND-ASK now the tests. " + "y" * 45_000))
        history.append(reply_of(post(http, history, tools=tools)))
        history.append(user("NEXT"))
        post(http, history, tools=tools)
        health = http.get("/health").json()["chat_reuse"]
    opened, last = (t["messages"][0]["content"] for t in qwen.turns()[1:])
    assert GOOD[key].strip() in opened and "FIRST-ASK" not in opened
    assert last.startswith("[User]\nNEXT") and "SECOND-ASK" not in last  # with tools their format follows
    assert health["rollovers"] == {"summary": 1, "full": 0} and [p["chat_id"] for p in qwen.asks()] == ["chat-0001"] * 2
    [warning] = warnings(caplog)
    assert "refused the request; sending the turn to qwen4-max as an edit" in warning


def test_health_reports_rollovers_from_the_start_and_in_its_fallback(monkeypatch):
    """The live /health (8258931) had no ``rollovers`` until the first rollover; the docs promise it always."""
    qwen = RollQwen()
    with serve(qwen) as http:
        before = http.get("/health").json()["chat_reuse"]
        post(http, [SYSTEM, user("short")])
        after = http.get("/health").json()["chat_reuse"]
        monkeypatch.setattr(CACHE, "health", lambda: 1 / 0)
        broken = http.get("/health").json()["chat_reuse"]
    zero = {"summary": 0, "full": 0}
    assert before == {"enabled": True, "cached_chats": 0, "reused": 0, "new": 0, "last_reason": None,
                      "rollovers": zero}
    assert after["new"] == 1 and after["rollovers"] == zero
    assert set(broken) == set(before) and broken["rollovers"] == zero


def test_the_next_turns_continue_the_new_chat_and_never_roll_over_again():
    qwen = RollQwen()
    with serve(qwen) as http:
        history = cross_the_cap(http)
        for n in range(4):
            history.append(user(f"NEXT-{n} " + "z" * 5_000))
            history.append(reply_of(post(http, history)))
        health = http.get("/health").json()["chat_reuse"]
    assert len(qwen.called("create_chat")) == 2 and len(qwen.asks()) == 1
    assert chat_ids(qwen)[3:] == ["chat-0002"] * 4
    prompts = [t["messages"][0]["content"] for t in qwen.turns()[2:]]
    assert prompts[0] == "[User]\nNEXT-0 " + "z" * 5_000       # only the new message
    assert all("SECOND-ASK" not in p and "HANDOFF" not in p for p in prompts)
    assert qwen.turns()[2]["parent_id"] == "resp-3"
    assert health["rollovers"] == {"summary": 1, "full": 0} and health["reused"] == 4


def test_with_full_every_later_turn_rolls_over_again_and_nothing_is_asked(settings):
    settings.rollover = "full"
    qwen = RollQwen()
    with serve(qwen) as http:
        history = cross_the_cap(http)
        for n in range(3):
            history.append(user(f"NEXT-{n}"))
            history.append(reply_of(post(http, history)))
        health = http.get("/health").json()["chat_reuse"]
    assert not qwen.asks() and len(qwen.called("create_chat")) == 5   # the loop the live log showed
    assert all("FIRST-ASK" in t["messages"][0]["content"] for t in qwen.turns()[1:])
    assert health["rollovers"] == {"summary": 0, "full": 4}
    # the outgrown chats stay cached, as before the setting existed
    assert [r.chat_id for r in CACHE._records.values()] == [f"chat-000{n}" for n in range(1, 6)]
    assert health["cached_chats"] == 5


def test_a_summary_that_did_not_shrink_the_chat_enough_is_not_asked_again_at_once(caplog):
    qwen = RollQwen()
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = cross_the_cap(http)
        history.append(user("NEXT-0 " + "z" * 55_000))             # the summary chat is over the cap at once
        history.append(reply_of(post(http, history)))
        health = http.get("/health").json()["chat_reuse"]
    assert len(qwen.asks()) == 1 and chat_ids(qwen)[-1] == "chat-0003"
    assert "FIRST-ASK" in qwen.turns()[-1]["messages"][0]["content"]   # the whole history
    [warning] = warnings(caplog)
    assert "chat chat-0002" in warning and "a summary asked 1 turn(s) ago did not shrink the chat enough" in warning
    assert health["rollovers"] == {"summary": 1, "full": 1}


def test_a_summary_too_long_for_the_cap_is_refused_and_not_asked_for_every_turn(caplog):
    """The review's case: a 45 KB summary at a 100 KB cap was taken, and the new chat rolled over on every turn."""
    qwen = RollQwen("BIG-SUMMARY " + "s" * 45_000)
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = cross_the_cap(http)
        for n in range(6):
            history.append(user(f"NEXT-{n} " + "z" * 20_000))
            history.append(reply_of(post(http, history)))
        health = http.get("/health").json()["chat_reuse"]
    assert all("BIG-SUMMARY" not in t["messages"][0]["content"] for t in qwen.turns())
    assert len(qwen.asks()) == 3                                # turns 2, 5 and 8; never two within 3 turns
    said = warnings(caplog)
    assert sum("over the 10000 allowed under the 100000 cap" in w for w in said) == 3
    assert sum("did not shrink the chat enough" in w for w in said) == 4 and len(said) == 7
    assert health["rollovers"] == {"summary": 0, "full": 7}


@pytest.mark.parametrize(("value", "asked"), [("bogus", False), ("FULL", False), (" Summary ", True), ("", True),
                                             (None, True)])
def test_the_mode_is_read_per_request_and_anything_unknown_is_full(settings, value, asked):
    settings.rollover = value
    qwen = RollQwen()
    with serve(qwen) as http:
        cross_the_cap(http)
    assert bool(qwen.asks()) is asked


def test_the_request_record_and_timing_carry_the_rollover(caplog):
    qwen = RollQwen(delay=0.2)
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        cross_the_cap(http)
        rows = http.get("/ui/api/requests").json()["requests"]
    latest, first = rows[0], rows[1]
    assert latest["rollover"] == "summary" and first["rollover"] is None
    assert 200 <= latest["timing"]["rollover_ms"] < latest["timing"]["total_ms"]
    assert latest["timing"]["attempts"] == 1               # the summary turn is not an attempt of this turn
    assert first["timing"]["rollover_ms"] == 0
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("timing ")][1:]
    assert " + rollover 0." in line and ", rollover summary)" in line


def test_a_tool_result_turn_keeps_its_call_and_the_title_comes_from_the_clients_history():
    qwen = RollQwen()
    qwen.texts[2] = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "weather"}}]})
    with serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history, tools=[LOOKUP])))
        history.append(user("Look it up in the archive please. " + "w" * 30_000))  # too big for the tail
        history.append(reply_of(post(http, history, tools=[LOOKUP])))
        [call] = history[-1]["tool_calls"]
        history.append({"role": "tool", "tool_call_id": call["id"], "content": "RESULT " + "r" * 25_000})
        post(http, history, tools=[LOOKUP])
    assert len(qwen.asks()) == 1
    opened = qwen.turns()[-1]
    text = opened["messages"][0]["content"]
    assert opened["chat_id"] == "chat-0002" and "Look it up" not in text and "FIRST-ASK" not in text
    assert text.index('"name": "lookup"') < text.index(f"[Tool response: lookup (id={call['id']})]\nRESULT")
    record = CHATS.get("chat-0002")
    assert record is not None and record.title_source == "Look it up in the archive please."


# ---------------------------------------------------------------------------
# Failures: the whole history, one WARNING, the user's turn sent once


@pytest.mark.parametrize(("summary", "why"), [
    (UpstreamRejected("Qwen rejected the request: chat in progress"), "chat in progress"),
    (None, "empty reply"),
    ('{"tool_calls": [{"name": "lookup", "arguments": {"q": "x"}}]}', "the reply contains a tool call"),
    ("Sure, here it is.", "the reply has only 17 characters"),
])
def test_a_failed_summary_sends_the_whole_history_once_with_one_warning(summary, why, caplog):
    qwen = RollQwen(summary)
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history, tools=[LOOKUP])))
        history.append(user("SECOND-ASK now the tests. " + "y" * 45_000))
        body = post(http, history, tools=[LOOKUP])
        health = http.get("/health").json()["chat_reuse"]
    assert body["choices"][0]["message"]["content"] == "A3"
    assert len(qwen.asks()) == 1 and len(qwen.turns()) == 2       # the user's turn went out once
    assert qwen.asks()[0]["messages"][0]["content"] == "[User]\n" + rollover.summary_prompt(10_000)  # no tools offered
    assert "FIRST-ASK" in qwen.turns()[-1]["messages"][0]["content"]
    [warning] = warnings(caplog)
    assert "chat chat-0001" in warning and why in warning and "whole history" in warning
    assert health["rollovers"] == {"summary": 0, "full": 1}
    assert [r.chat_id for r in CACHE._records.values()] == ["chat-0002"]


def test_a_refusal_is_not_the_summary(caplog):
    qwen = RollQwen(BAD["refusal_en"])
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        cross_the_cap(http)
        health = http.get("/health").json()["chat_reuse"]
    assert len(qwen.asks()) == 2 and len(qwen.turns()) == 2       # asked again once, as any refused turn
    opened = qwen.turns()[-1]["messages"][0]["content"]
    assert "FIRST-ASK" in opened and rollover.SUMMARY_LABEL not in opened and "keylogger" not in opened
    assert health["rollovers"] == {"summary": 0, "full": 1}
    assert "the reply is a refusal" in warnings(caplog)[-1]


def test_a_busy_old_chat_is_not_asked(caplog):
    qwen = RollQwen()
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history)))
        [record] = CACHE._records.values()
        record.busy = True                                     # another request's turn is running there
        history.append(user("SECOND-ASK " + "y" * 45_000))
        post(http, history)
    assert not qwen.asks() and len(qwen.turns()) == 2
    [warning] = warnings(caplog)
    assert "the old chat is busy" in warning


@pytest.mark.parametrize("error", [CaptchaRequired("captcha not solved"), QwenBlocked("blocked", retry_after=60),
                                   QuotaExhausted("chat limit reached")])
def test_an_account_wide_error_in_the_summary_turn_reaches_the_client(error):
    qwen = RollQwen(error)
    with serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history)))
        history.append(user("SECOND-ASK " + "y" * 45_000))
        response = http.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": history})
    assert response.status_code == error.http_status and response.json()["error"]["code"] == error.code
    assert len(qwen.turns()) == 1                              # no whole-history re-send into a blocked account
    assert len(qwen.called("create_chat")) == 1
    assert [r.chat_id for r in CACHE._records.values()] == ["chat-0001"]


def test_new_messages_over_the_cap_by_themselves_are_sent_whole_without_asking(caplog):
    qwen = RollQwen()
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = [SYSTEM, user("small start")]
        history.append(reply_of(post(http, history)))
        history.append(user("HUGE " + "h" * (CAP + 5_000)))
        history.append(reply_of(post(http, history)))         # no cached chat can hold it: not even a rollover
        assert not qwen.asks()
        history.append(user("after"))
        history.append(reply_of(post(http, history)))         # now the huge message is old: one summary
        history.append(user("after again"))
        post(http, history)
    assert len(qwen.asks()) == 1
    assert chat_ids(qwen)[-1] == chat_ids(qwen)[-2]          # the last turn continued the summary chat


def test_a_rerun_of_the_same_turn_does_not_ask_again(caplog):
    qwen = RollQwen()
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history)))
        history.append(user("SECOND-ASK " + "y" * 45_000))
        qwen.fail[3] = CaptchaRequired("captcha not solved")  # the new chat's first turn
        response = http.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": history})
        assert response.status_code == 503
        post(http, history)                                    # the client sends the turn again
    assert len(qwen.asks()) == 1                               # the old chat's answer was kept
    assert f"{rollover.SUMMARY_LABEL}\n\n{SUMMARY}" in qwen.turns()[-1]["messages"][0]["content"]


def test_a_rejected_follow_up_in_the_new_chat_moves_the_summary_not_the_whole_history():
    qwen = RollQwen()
    with serve(qwen) as http:
        history = cross_the_cap(http)
        history.append(user("NEXT-0"))
        qwen.fail[4] = UpstreamRejected("Qwen rejected the request", status=400)
        history.append(reply_of(post(http, history)))
        history.append(user("NEXT-1"))
        post(http, history)
    moved = qwen.turns()[3]
    text = moved["messages"][0]["content"]
    assert moved["chat_id"] == "chat-0003" and len(qwen.asks()) == 1
    assert f"{rollover.SUMMARY_LABEL}\n\n{SUMMARY}" in text and "SECOND-ASK" in text and "NEXT-0" in text
    assert "FIRST-ASK" not in text
    last = qwen.turns()[-1]
    assert last["chat_id"] == "chat-0003" and last["messages"][0]["content"] == "[User]\nNEXT-1"
    [record] = CACHE._records.values()
    assert record.chat_id == "chat-0003" and record.handoff == SUMMARY and record.chars < CAP * 3 // 4


# ---------------------------------------------------------------------------
# A streaming client while the old chat writes the summary


def test_a_streaming_client_gets_keep_alives_during_the_summary_turn(monkeypatch):
    monkeypatch.setattr(server_app, "PREFLIGHT_SECONDS", 0.05)
    monkeypatch.setattr(server_app, "HEARTBEAT_SECONDS", 0.05)
    qwen = RollQwen(delay=0.5)
    with serve(qwen) as http:
        history = [SYSTEM, FIRST]
        history.append(reply_of(post(http, history)))
        history.append(user("SECOND-ASK " + "y" * 45_000))
        response = http.post("/v1/chat/completions", json={"model": "qwen4-max", "messages": history, "stream": True})
    text = response.text
    assert response.status_code == 200 and text.count(": keep-alive") >= 3
    assert text.index(": keep-alive") < text.index("A3") and text.rstrip().endswith("data: [DONE]")
