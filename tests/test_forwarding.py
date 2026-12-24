"""Forwarding to the next backup model instead of failing the request, through create_app + QwenClient over the fake
Qwen: a remembered per-model limit (also in the summary turn of a chat rollover, the live 17:09:56 failure: a 429 in
50 ms with no switch) and every model error another model could answer (an empty reply, a content refusal, a stall
before output, a 5xx, a content verdict that is not about the input) go to the next model, and the client gets that
model's answer; errors no model can fix (401, 400, the account's chat limit, a project error, an input verdict) stand
with nothing forwarded; the client gets an error only when the plan ran out, the requested model's limit when it was
limited; QWEN_PROXY_FALLBACK_NOTE names the backup in reasoning_content only. The row keeps the limit and the switch."""

from __future__ import annotations

import json

import pytest

from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import (AuthError, InvalidRequest, ModelQuotaExhausted, ProjectNotFound, QuotaExhausted, QwenError,
                               UpstreamRejected)
from qwen_proxy.fallback import MAX_SENDS
from qwen_proxy.settings import Settings, set_settings
from test_code_wiring import last_row, post
from test_dashboard_api import fresh_state, serve  # noqa: F401  (autouse fixture)
from test_model_limit import a_slow_machine_changes_no_status  # noqa: F401  (autouse fixture)
from test_integration_chat import LOOKUP, frames, qwen_sse
from test_model_limit import assert_limited, captured, soon_ms
from test_rollover_wiring import SUMMARY
from test_stall_guard import StallQwen, clock, reply, stalled  # noqa: F401  (fixture)
from test_usage_server import UsageQwen

BACKUPS = "qwen3.8-max,qwen3.7-max"
REFUSAL = "I'm sorry, but I can't help with that."
CALL_TEXT = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "weather in Paris"}}]})
NOTE = "answered instead of"


def ask(http, messages=None, *, stream=False, tools=False, model="qwen4-max", **body):
    out = {"model": model, "stream": stream, "messages": messages or [{"role": "user", "content": "hi"}], **body}
    if tools:
        out["tools"] = [LOOKUP]
    return http.post("/v1/chat/completions", json=out)


def content_of(response, *, stream: bool) -> str:
    assert response.status_code == 200, response.text
    if stream:
        out = frames(response.text)
        assert out[-1] == "[DONE]" and not any(isinstance(f, dict) and "error" in f for f in out)
        return "".join(c["choices"][0]["delta"].get("content") or "" for c in out[:-1] if c.get("choices"))
    return response.json()["choices"][0]["message"]["content"] or ""


def reasoning_of(response, *, stream: bool) -> str:
    if stream:
        return "".join(c["choices"][0]["delta"].get("reasoning_content") or ""
                       for c in frames(response.text)[:-1] if c.get("choices"))
    return response.json()["choices"][0]["message"].get("reasoning_content") or ""


def models_sent(qwen) -> list[str]:
    return [s["payload"]["model"] for s in qwen.called("stream")]


# ---------------------------------------------------------------------------
# A remembered limit forwards


@pytest.mark.parametrize("stream", [False, True])
def test_a_remembered_limit_in_the_rollover_summary_turn_forwards_to_the_backup(stream):
    """The 17:09:56 failure: the conversation outgrew its chat, the summary turn asked the remembered-limited
    requested model with backups off, and its 429 reached the client in 50 ms with no switch."""
    qwen = UsageQwen(captured(soon_ms()), qwen_sse("A1", rid="r1"), qwen_sse(SUMMARY, rid="r2"),
                     qwen_sse("A2 from the backup", rid="r3"))
    with serve(Settings(fallback_models=BACKUPS, reuse_max_chars=100_000), qwen) as http:
        history = [{"role": "user", "content": "task " + "x" * 60_000}]
        assert content_of(ask(http, history, stream=stream), stream=stream) == "A1"
        history += [{"role": "assistant", "content": "A1"}, {"role": "user", "content": "next " + "y" * 45_000}]
        second = ask(http, history, stream=stream)
        rows = http.get("/ui/api/requests").json()["requests"]
        health = http.get("/health").json()
    assert content_of(second, stream=stream) == "A2 from the backup"
    # qwen4-max once (the live limit); the summary and the turn went to the backup without a send to qwen4-max
    assert models_sent(qwen) == ["qwen4-max", "qwen3.8-max", "qwen3.8-max", "qwen3.8-max"]
    switch = {"from": "qwen4-max", "to": "qwen3.8-max", "reason": "rate_limit"}
    assert rows[0]["status"] == 200 and switch in rows[0]["switches"] and rows[0]["error"] is None
    assert [m["model"] for m in health["usage"]["models"]] == ["qwen4-max"]  # the limit is still shown


@pytest.mark.parametrize("stream", [False, True])
def test_a_remembered_limit_in_a_reused_chat_forwards_as_a_plain_turn_not_an_edit(stream):
    """Nothing was sent for the limited model, so the backup's send is the turn itself, not an edit of it."""
    qwen = UsageQwen(captured(soon_ms()), qwen_sse("A1", rid="r1"), qwen_sse("A2", rid="r2"))
    with serve(Settings(fallback_models=BACKUPS), qwen) as http:
        history = [{"role": "user", "content": "task"}]
        content_of(ask(http, history, stream=stream), stream=stream)
        history += [{"role": "assistant", "content": "A1"}, {"role": "user", "content": "next"}]
        assert content_of(ask(http, history, stream=stream), stream=stream) == "A2"
    last = qwen.called("stream")[-1]["payload"]
    assert (last["model"], last["chat_id"], last["parent_id"]) == ("qwen3.8-max", "chat-0001", "r1")
    assert last["messages"][0]["user_action"] == "chat" and len(qwen.called("stream")) == 3


def test_a_remembered_limit_forwards_in_a_chat_the_client_chose_with_undo_off():
    qwen = UsageQwen(captured(soon_ms()), qwen_sse("A1", rid="r1"), qwen_sse("A2", rid="r2"))
    with serve(Settings(fallback_models=BACKUPS, refusal_undo=False), qwen) as http:
        content_of(ask(http), stream=False)
        answer = ask(http, [{"role": "user", "content": "more"}], conversation_id="chat-0001", parent_id="r1")
        row = http.get("/ui/api/requests").json()["requests"][0]
    assert content_of(answer, stream=False) == "A2" and answer.json()["qwen_model"] == "qwen3.8-max"
    assert models_sent(qwen) == ["qwen4-max", "qwen3.8-max", "qwen3.8-max"]
    assert row["switches"] == [{"from": "qwen4-max", "to": "qwen3.8-max", "reason": "rate_limit"}]


def test_a_remembered_limited_backup_is_skipped_without_a_send():
    later = soon_ms(7200)
    qwen = UsageQwen(captured(soon_ms()), captured(later).replace("Qwen4-Max", "Qwen3.8-Max"),
                     qwen_sse("from the third", rid="r3"), qwen_sse("third again", rid="r4"))
    with serve(Settings(fallback_models=BACKUPS), qwen) as http:
        assert content_of(ask(http), stream=False) == "from the third"
        again = ask(http, [{"role": "user", "content": "again"}], stream=True)
        row = http.get("/ui/api/requests").json()["requests"][0]
    assert content_of(again, stream=True) == "third again"
    assert models_sent(qwen) == ["qwen4-max", "qwen3.8-max", "qwen3.7-max", "qwen3.7-max"]
    assert [s["to"] for s in row["switches"]] == ["qwen3.8-max", "qwen3.7-max"]


@pytest.mark.parametrize("stream", [False, True])
def test_when_the_requested_model_is_limited_and_the_last_backup_fails_the_client_gets_the_requested_limit(stream):
    ms = soon_ms()
    qwen = UsageQwen(captured(ms), "data: [DONE]\n\n")
    with serve(Settings(fallback_models="qwen3.8-max"), qwen) as http:
        error = assert_limited(ask(http, stream=stream), ms)
    assert "the backup model qwen3.8-max failed too (Qwen sent an empty reply" in error["message"]
    assert models_sent(qwen) == ["qwen4-max", "qwen3.8-max"]


# ---------------------------------------------------------------------------
# Every model error another model could answer forwards

ERRORS = {
    "empty": "data: [DONE]\n\n",
    "refusal": qwen_sse(REFUSAL, rid="r1"),
    "http_502": QwenError("HTTP 502", status=502),
    "output_verdict": UpstreamRejected("Qwen rejected the request: data_inspection_failed: Output data may contain "
                                       "inappropriate content."),
}
REASONS = {"empty": "upstream", "refusal": "refusal", "http_502": "upstream", "output_verdict": "upstream"}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", list(ERRORS))
def test_a_model_error_before_output_forwards_to_the_backup(case, stream):
    qwen = UsageQwen(ERRORS[case], qwen_sse("from the backup", rid="r2"))
    with serve(Settings(fallback_models=BACKUPS), qwen) as http:
        answer = ask(http, stream=stream)
        row = http.get("/ui/api/requests").json()["requests"][0]
    assert content_of(answer, stream=stream) == "from the backup" and answer.headers["X-Qwen-Model"] == "qwen3.8-max"
    assert models_sent(qwen) == ["qwen4-max", "qwen3.8-max"]
    assert row["status"] == 200 and row["switches"] == [{"from": "qwen4-max", "to": "qwen3.8-max",
                                                         "reason": REASONS[case]}]


@pytest.mark.parametrize("stream", [False, True])
async def test_a_stall_before_output_forwards_to_the_backup_in_a_new_chat(clock, stream):
    set_settings(Settings(fallback_models=BACKUPS))
    qwen = StallQwen(clock, stalled(), reply("from the backup"))
    response = await post(QwenClient(qwen), {"model": "qwen4-max", "stream": stream,
                                             "messages": [{"role": "user", "content": "hi"}]})
    assert content_of(response, stream=stream) == "from the backup" and "LATE" not in response.text
    first, second = qwen.payloads()
    assert (first["model"], second["model"]) == ("qwen4-max", "qwen3.8-max")
    assert (first["chat_id"], second["chat_id"]) == ("chat-0001", "chat-0002")  # Qwen may still write in the first
    row = last_row()
    assert row["status"] == 200 and row["switches"] == [{"from": "qwen4-max", "to": "qwen3.8-max",
                                                         "reason": "upstream"}]


async def test_a_reused_chat_that_stalls_is_left_and_the_backup_answers_with_the_whole_history(clock):
    set_settings(Settings(fallback_models=BACKUPS))
    qwen = StallQwen(clock, reply("one", "r1"), stalled(), reply("two", "r2"), reply("three", "r3"))
    u1, u2, u3 = ({"role": "user", "content": text} for text in ("FIRST ask", "SECOND ask", "third ask"))
    turn = {"model": "qwen4-max"}
    await post(QwenClient(qwen), {**turn, "messages": [u1]})
    h2 = [u1, {"role": "assistant", "content": "one"}, u2]
    assert content_of(await post(QwenClient(qwen), {**turn, "messages": h2}), stream=False) == "two"
    stalled_turn, moved = qwen.payloads()[1:3]
    assert (stalled_turn["chat_id"], moved["chat_id"], moved["model"]) == ("chat-0001", "chat-0002", "qwen3.8-max")
    assert "FIRST ask" in moved["messages"][0]["content"] and "SECOND ask" in moved["messages"][0]["content"]
    assert CACHE.health()["last_reason"] == "follow-up stalled"
    h3 = [*h2, {"role": "assistant", "content": "two"}, u3]
    assert content_of(await post(QwenClient(qwen), {**turn, "messages": h3}), stream=False) == "three"
    last = qwen.payloads()[3]
    assert (last["chat_id"], last["parent_id"]) == ("chat-0002", "r2")


async def test_a_stall_with_no_backup_still_moves_once_to_the_same_model(clock):
    qwen = StallQwen(clock, stalled(), reply("same model again"))
    response = await post(QwenClient(qwen), {"model": "qwen4-max", "messages": [{"role": "user", "content": "hi"}]})
    assert content_of(response, stream=False) == "same model again"
    assert [p["model"] for p in qwen.payloads()] == ["qwen4-max", "qwen4-max"]
    assert last_row()["switches"] == [{"from": "qwen4-max", "to": "qwen4-max", "reason": "stall"}]


# ---------------------------------------------------------------------------
# Errors no other model can fix stand

HARD = {
    "auth_401": (AuthError("Qwen refused the token (HTTP 401)", status=401), 401),
    "bad_request": (InvalidRequest("bad"), 400),
    "account_limit": (QuotaExhausted("You have reached the chat limit", recovers_at=None), 429),
    "project": (ProjectNotFound("no such project"), 400),
    "input_verdict": (UpstreamRejected("Qwen rejected the request: data_inspection_failed: Input data may contain "
                                       "inappropriate content."), 502),
}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", list(HARD))
def test_errors_no_other_model_can_fix_are_returned_without_forwarding(case, stream):
    error, status = HARD[case]
    qwen = UsageQwen(error, qwen_sse("never"))
    with serve(Settings(fallback_models=BACKUPS), qwen) as http:
        answer = ask(http, stream=stream)
        row = http.get("/ui/api/requests").json()["requests"][0]
    assert answer.status_code == status, answer.text
    assert models_sent(qwen) == ["qwen4-max"] and row["switches"] == []


# ---------------------------------------------------------------------------
# Bounded: every model failing the same way ends


def test_every_model_refusing_ends_with_the_last_refusal_within_the_send_budget():
    chain = "qwen3.8-max,qwen3.7-max,qwen3.7-plus,qwen3.5-plus,qwen3.5-flash"
    qwen = UsageQwen(*[qwen_sse(REFUSAL, rid=f"r{n}") for n in range(MAX_SENDS + 2)])
    with serve(Settings(fallback_models=chain), qwen) as http:
        answer = ask(http)
    assert content_of(answer, stream=False) == REFUSAL  # the last one is answered as it is
    assert models_sent(qwen) == ["qwen4-max", *chain.split(",")]


def test_every_model_failing_ends_with_an_error_within_the_send_budget():
    chain = "qwen3.8-max,qwen3.7-max,qwen3.7-plus,qwen3.5-plus,qwen3.5-flash"
    qwen = UsageQwen(*["data: [DONE]\n\n"] * (MAX_SENDS + 2))
    with serve(Settings(fallback_models=chain), qwen) as http:
        answer = ask(http, stream=True)
    assert answer.status_code == 502 and "empty reply" in answer.json()["error"]["message"]
    assert len(qwen.called("stream")) == 6 <= MAX_SENDS


CHAIN = "qwen3.8-max,qwen3.7-max,qwen3.7-plus,qwen3.5-plus,qwen3.5-flash"
BIG = [{"role": "user", "content": "task " + "x" * 60_000}]


def roll_over(http, *, stream=False):
    """Turn 1 in a new chat, then turn 2, which takes the conversation over the cap: the summary turn, then the turn."""
    assert content_of(ask(http, BIG), stream=False) == "A1"
    history = [*BIG, {"role": "assistant", "content": "A1"}, {"role": "user", "content": "next " + "y" * 45_000}]
    return ask(http, history, stream=stream)


@pytest.mark.parametrize("stream", [False, True])
def test_a_rollover_request_sends_at_most_the_budget_over_its_summary_turn_and_its_turn(stream):
    """The summary turn draws from the request's budget (half of it at most), not from a fresh one: every model
    failing in both turns once sent 6 + 6 times for one request."""
    qwen = UsageQwen(qwen_sse("A1", rid="r1"), *["data: [DONE]\n\n"] * (2 * MAX_SENDS + 2))
    with serve(Settings(fallback_models=CHAIN, reuse_max_chars=100_000), qwen) as http:
        answer = roll_over(http, stream=stream)
    assert answer.status_code == 502 and "empty reply" in answer.text
    sent = qwen.called("stream")[1:]
    assert len(sent) == MAX_SENDS
    summary = [s for s in sent if "x" * 1000 not in json.dumps(s["payload"])]  # the summary turn holds no history
    assert len(summary) == MAX_SENDS // 2


def test_a_summary_turn_out_of_its_share_falls_back_to_the_whole_history_not_to_an_error():
    """Each model the summary turn tried was limited: its share ran out on a 429, which must not fail the request
    while the turn has sends and untried models left."""
    limits = [ModelQuotaExhausted("You've reached the limit", recovers_at=soon_ms() / 1000) for _ in range(4)]
    qwen = UsageQwen(qwen_sse("A1", rid="r1"), *limits, qwen_sse("A2 from the fifth", rid="r2"))
    with serve(Settings(fallback_models=CHAIN, reuse_max_chars=100_000), qwen) as http:
        answer = roll_over(http)
        health = http.get("/health").json()
    assert content_of(answer, stream=False) == "A2 from the fifth"
    assert models_sent(qwen) == ["qwen4-max", "qwen4-max", "qwen3.8-max", "qwen3.7-max", "qwen3.7-plus", "qwen3.5-plus"]
    assert health["chat_reuse"]["rollovers"] == {"summary": 0, "full": 1}


# ---------------------------------------------------------------------------
# QWEN_PROXY_FALLBACK_NOTE


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("on", [False, True])
def test_the_backup_note_is_reasoning_only_and_only_when_on(on, stream):
    qwen = UsageQwen(captured(soon_ms()), qwen_sse("from the backup", rid="r2", think="thinking"))
    with serve(Settings(fallback_models=BACKUPS, fallback_note=on), qwen) as http:
        answer = ask(http, stream=stream)
    assert content_of(answer, stream=stream) == "from the backup"
    reasoning = reasoning_of(answer, stream=stream)
    if on:
        assert reasoning == "thinking\n\n[qwen3.8-max answered instead of qwen4-max: rate_limit]\n\n"
    else:
        assert reasoning == "thinking" and NOTE not in answer.text


def test_no_note_when_the_requested_model_answers():
    qwen = UsageQwen(qwen_sse("mine", think="t"))
    with serve(Settings(fallback_models=BACKUPS, fallback_note=True), qwen) as http:
        answer = ask(http)
    assert NOTE not in answer.text


def _calls(response, *, stream: bool) -> list:
    if stream:
        calls = [c["choices"][0]["delta"]["tool_calls"][0] for c in frames(response.text)[:-1]
                 if c.get("choices") and "tool_calls" in c["choices"][0]["delta"]]
    else:
        calls = response.json()["choices"][0]["message"]["tool_calls"]
    return [{key: value for key, value in call.items() if key != "id"} for call in calls]  # ids are random


def _forget_state() -> None:
    """Between two servers in one test: the limit, the switch counts, the chats and the rows of the first."""
    from qwen_proxy import fallback, usage
    from qwen_proxy.server import eventlog

    usage.USAGE.clear()
    fallback.FALLBACKS.clear()
    CACHE.clear()
    eventlog.REQUESTS.clear()


@pytest.mark.parametrize("stream", [False, True])
def test_with_the_note_on_a_tool_call_reply_is_unchanged(stream):
    answers = {}
    for on in (False, True):
        qwen = UsageQwen(captured(soon_ms()), qwen_sse(CALL_TEXT[:20], CALL_TEXT[20:], rid="r2"))
        with serve(Settings(fallback_models=BACKUPS, fallback_note=on), qwen) as http:
            answers[on] = ask(http, stream=stream, tools=True)
        _forget_state()
    off, on = answers[False], answers[True]
    assert _calls(on, stream=stream) == _calls(off, stream=stream)
    assert json.loads(_calls(on, stream=stream)[0]["function"]["arguments"]) == {"q": "weather in Paris"}
    assert content_of(on, stream=stream) == content_of(off, stream=stream) == ""
    assert NOTE in reasoning_of(on, stream=stream) and NOTE not in off.text

