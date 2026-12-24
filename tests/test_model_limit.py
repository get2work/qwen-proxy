"""Qwen's per-model limit ("You've reached the limit for Qwen4-Max. Quota resets: {time}. ..."), through create_app +
QwenClient over the fake Qwen: never an answer but a 429 model_quota_exhausted with the model, the reset time and
Retry-After, in every wire shape (the live capture, the error frame, a success:false body, and the backstop on a
whole answer without the marker), stream or not, with tools or not; remembered per model so later turns skip Qwen,
until the reset time or a good turn, with a probe turn every MODEL_PROBE_SECONDS; a backup model takes over when
configured, and when every listed model is limited the 429 is the requested one's; the marker after reasoning or
streamed text; bad or far reset times are unknown, never a 500; the Qwen Code route (code_fakes.FakeQwenCode) is not
used for it and ignores the mark; the chat is not advanced; the usage block lists the model; one WARNING per limit."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from pathlib import Path

import pytest

from qwen_proxy.errors import ModelQuotaExhausted, QuotaExhausted, iso_time
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.sse import RECOVERY_MAX_SECONDS, ChunkDecoder, iter_sse_json, quota_error, recovery_epoch
from qwen_proxy.usage import MODEL_PROBE_SECONDS, USAGE, model_key
from test_code_wiring import code, fake  # noqa: F401  (Qwen Code fixtures: router.CODE on FakeQwenCode)
from test_dashboard_api import fresh_state, serve  # noqa: F401  (autouse fixture)
from test_integration_chat import LOOKUP, frames, qwen_sse
from test_usage_server import UsageQwen

FIXTURE = Path(__file__).parent / "fixtures" / "model_limit" / "qwen4_max_limit.sse"
CAPTURED_MS = 1797639152000  # the recovery_time in the capture (2026-12-18 19:12:32 -05:00)
SENTENCE = "You've reached the limit for Qwen4-Max. Quota resets: {time}. Switch to another model to continue."
LIMIT_WORDS = "reached the limit for Qwen4-Max"


@pytest.fixture(autouse=True)
def a_slow_machine_changes_no_status(monkeypatch):
    """After PREFLIGHT_SECONDS a stream is a 200 with the error in it: a busy PC must not get there."""
    from qwen_proxy.server import app

    monkeypatch.setattr(app, "PREFLIGHT_SECONDS", 30)


def soon_ms(seconds: float = 3600) -> int:
    return int((time.time() + seconds) * 1000)


def when(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def created(rid: str) -> str:
    return f"data: {json.dumps({'response.created': {'response_id': rid, 'response_index': '0'}})}\n\n"


def captured(recovery_ms: int | None = None) -> str:
    """The live capture byte for byte, with its recovery_time moved when given (it is in the past by now)."""
    text = FIXTURE.read_text(encoding="utf-8")
    return text if recovery_ms is None else text.replace(str(CAPTURED_MS), str(recovery_ms))


def member(recovery_ms: int, flag: bool = True, rid: str = "resp-lim") -> str:
    delta = {"role": "assistant", "content": SENTENCE, "phase": "answer", "status": "finished",
             "extra": {"update_member": flag, "recovery_time": recovery_ms, "lang": "en-US"}}
    chunk = {"choices": [{"delta": delta}], "response_id": rid, "usage": {}}
    return created(rid) + f"data: {json.dumps(chunk)}\n\n"


def error_frame(recovery_ms: int) -> str:
    error = {"code": "quota_exhausted", "details": SENTENCE, "recovery_time": recovery_ms}
    return created("resp-lim") + f"data: {json.dumps({'error': error, 'response_id': 'resp-lim'})}\n\n"


def failure_body(recovery_ms: int) -> str:
    return json.dumps({"success": False, "data": {"code": "quota_exhausted", "details": SENTENCE,
                                                  "recovery_time": recovery_ms}}) + "\n\n"


def bare(text: str = SENTENCE, rid: str = "resp-lim", pieces: int = 3) -> str:
    """The sentence as an ordinary answer: no extra, empty usage (the backstop's case)."""
    size = -(-len(text) // pieces)
    chunks = [{"choices": [{"delta": {"phase": "answer", "content": text[i:i + size]}}], "response_id": rid}
              for i in range(0, len(text), size)]
    chunks.append({"choices": [{"delta": {"phase": "answer", "content": "", "status": "finished"}}],
                   "response_id": rid, "usage": {}})
    return created(rid) + "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


# name -> (reply for a recovery time, whether the reset time reaches the client)
SHAPES = {
    "captured": (lambda ms: captured(ms), True),
    "member_true": (lambda ms: member(ms, True), True),
    "error_frame": (error_frame, True),
    "failure_body": (failure_body, True),
    "backstop": (lambda ms: bare(), False),
}


def ask(http, model="qwen4-max", *, stream=False, tools=False, messages=None):
    body = {"model": model, "stream": stream, "messages": messages or [{"role": "user", "content": "hi"}]}
    if tools:
        body["tools"] = [LOOKUP]
    return http.post("/v1/chat/completions", json=body)


def assert_limited(answer, recovery_ms: int | None, *, asked: float | None = None) -> dict:
    """``asked``: the time before the request, needed for a reset that comes before the next probe."""
    assert answer.status_code == 429, answer.text
    assert "{time}" not in answer.text
    error = answer.json()["error"]
    assert (error["code"], error["type"], error["model"]) == ("model_quota_exhausted", "rate_limit_error", "qwen4-max")
    assert "Qwen4-Max" in error["message"]
    if recovery_ms is None:
        assert error["recovers_at"] is None and answer.headers["Retry-After"] == str(int(MODEL_PROBE_SECONDS))
        assert "did not say when" in error["message"]
    else:
        assert error["recovers_at"] == iso_time(recovery_ms / 1000)
        assert when(recovery_ms) in error["message"]
        # Until the reset, but never past the next probe; the proxy worked it out between ``asked`` and now.
        most = MODEL_PROBE_SECONDS if asked is None else min(recovery_ms / 1000 - asked, MODEL_PROBE_SECONDS)
        least = min(recovery_ms / 1000 - time.time(), MODEL_PROBE_SECONDS)
        assert math.ceil(least) <= int(answer.headers["Retry-After"]) <= math.ceil(most)
    return error


# ---------------------------------------------------------------------------
# Detection: every wire shape, stream or not, tools or not


@pytest.mark.parametrize("tools", [False, True])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_limit_reply_is_a_429_never_an_answer(shape, stream, tools):
    build, timed = SHAPES[shape]
    ms = soon_ms()
    qwen = UsageQwen(build(ms))
    with serve(Settings(), qwen) as http:
        answer = ask(http, stream=stream, tools=tools)
        rows = http.get("/ui/api/requests").json()["requests"]
    assert_limited(answer, ms if timed else None)
    assert "Switch to another model" in answer.json()["error"]["message"]  # Qwen's words, filled in
    assert "data:" not in answer.text  # nothing of it went out as a stream
    assert rows[0]["status"] == 429 and rows[0]["error"].startswith("model_quota_exhausted: ")
    assert len(qwen.called("stream")) == 1


def test_the_live_capture_verbatim_names_the_model_and_its_reset_time():
    events = []

    async def decode():
        async def source():
            yield FIXTURE.read_text(encoding="utf-8")

        decoder = ChunkDecoder()
        async for chunk in iter_sse_json(source()):
            events.extend(decoder.feed(chunk))

    with pytest.raises(ModelQuotaExhausted) as raised:
        asyncio.run(decode())
    assert events == []
    error = raised.value
    # recovery_time is epoch ms; once it is in the past recovery_epoch makes it an hour from now
    expected = CAPTURED_MS / 1000 if CAPTURED_MS / 1000 > time.time() else None
    assert error.recovers_at is not None and (expected is None or error.recovers_at == expected)
    assert error.said == SENTENCE.replace("{time}", when(error.recovers_at * 1000))
    assert "{time}" not in error.message and error.model is None  # the client names the model


def test_the_account_chat_limit_text_stays_the_account_limit():
    assert type(quota_error("You have reached the limit. Try again at {time}.", soon_ms())) is QuotaExhausted
    assert isinstance(quota_error(SENTENCE, soon_ms()), ModelQuotaExhausted)
    assert isinstance(quota_error(SENTENCE.replace("'", "\u2019").replace("{time}", "Dec 18, 7:12 PM"), None),
                      ModelQuotaExhausted)


QUOTES = {
    "quoted": "Qwen sometimes says: " + SENTENCE + " That is a server message.",
    "longer": SENTENCE + "\n\nAnyway, the answer is 42.",
    "with_usage": None,  # the sentence exactly, but with real usage: a model writing it, not the limit
}


@pytest.mark.parametrize("tools", [False, True])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", list(QUOTES))
def test_an_answer_that_merely_quotes_the_sentence_passes(case, stream, tools):
    text = QUOTES[case] or SENTENCE
    qwen = UsageQwen(qwen_sse(text[:30], text[30:]) if case == "with_usage" else bare(text, rid="resp-1"))
    with serve(Settings(), qwen) as http:
        answer = ask(http, stream=stream, tools=tools)
        health = http.get("/health").json()
    assert answer.status_code == 200, answer.text
    if stream:
        out = frames(answer.text)
        content = "".join(c["choices"][0]["delta"].get("content") or "" for c in out[:-1] if c.get("choices"))
    else:
        content = answer.json()["choices"][0]["message"]["content"]
    assert content == text
    assert health["usage"]["models"] == []


# ---------------------------------------------------------------------------
# Remembered per model


def test_later_turns_for_the_model_and_its_variants_skip_qwen(caplog):
    ms = soon_ms()
    qwen = UsageQwen(captured(ms), qwen_sse("other model answers"))
    caplog.set_level(logging.INFO)
    with serve(Settings(), qwen) as http:
        assert_limited(ask(http), ms)
        for model in ("qwen4-max", "qwen4-max-thinking", "qwen4-max-fast"):
            error = assert_limited(ask(http, model, messages=[{"role": "user", "content": model}]), ms)
            assert "not sent to Qwen" in error["message"]
        assert len(qwen.called("stream")) == 1 and len(qwen.called("create_chat")) == 1
        other = ask(http, "qwen3.8-max")
    assert other.status_code == 200 and len(qwen.called("stream")) == 2
    warnings = [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and "limit for qwen4-max" in r.getMessage()]
    assert len(warnings) == 1 and iso_time(ms / 1000) in warnings[0]


def test_model_key_ignores_suffixes_and_projects():
    assert {model_key(m) for m in ("qwen4-max", "qwen4-max-thinking", "qwen4-max-fast@rt_sp", "qwen4-max@rt_sp")} \
        == {"qwen4-max"}
    USAGE.note_model_limit(ModelQuotaExhausted("x", model="qwen4-max", recovers_at=time.time() + 60))
    assert USAGE.model_limit("qwen4-max-thinking@rt_sp") is not None and USAGE.model_limit("qwen3.8-max") is None


def test_the_limit_ends_at_its_reset_time(monkeypatch):
    ms = soon_ms()
    qwen = UsageQwen(captured(ms), qwen_sse("back again"))
    with serve(Settings(), qwen) as http:
        assert_limited(ask(http), ms)
        assert http.get("/ui/api/usage").json()["models"][0]["model"] == "qwen4-max"
        monkeypatch.setattr(USAGE, "_wall", lambda: ms / 1000 + 1)
        assert http.get("/ui/api/usage").json()["models"] == []
        again = ask(http, messages=[{"role": "user", "content": "again"}])
    assert again.status_code == 200 and len(qwen.called("stream")) == 2


def test_without_a_reset_time_one_turn_probes_later_and_a_good_turn_clears_it(monkeypatch):
    qwen = UsageQwen(bare(), qwen_sse("back again"))
    now = time.time()
    monkeypatch.setattr(USAGE, "_wall", lambda: now)
    with serve(Settings(), qwen) as http:
        assert_limited(ask(http), None)
        monkeypatch.setattr(USAGE, "_wall", lambda: now + MODEL_PROBE_SECONDS - 1)
        assert_limited(ask(http, messages=[{"role": "user", "content": "early"}]), None)
        assert len(qwen.called("stream")) == 1
        [entry] = http.get("/health").json()["usage"]["models"]
        assert entry["recovers_at"] is None and entry["exhausted"] is True
        assert entry["message"] == SENTENCE.replace("{time}", "later")
        monkeypatch.setattr(USAGE, "_wall", lambda: now + MODEL_PROBE_SECONDS + 1)
        probe = ask(http, messages=[{"role": "user", "content": "probe"}])
        assert probe.status_code == 200 and len(qwen.called("stream")) == 2
        assert http.get("/health").json()["usage"]["models"] == []


# ---------------------------------------------------------------------------
# Backup models and the Qwen Code route


@pytest.mark.parametrize("stream", [False, True])
def test_a_backup_model_takes_the_turn_and_later_turns_go_straight_to_it(stream):
    ms = soon_ms()
    qwen = UsageQwen(captured(ms), qwen_sse("from the backup"), qwen_sse("backup again", rid="resp-2"))
    with serve(Settings(fallback_models="qwen3.8-max"), qwen) as http:
        first = ask(http, stream=stream)
        second = ask(http, stream=stream, messages=[{"role": "user", "content": "next"}])
        rows = http.get("/ui/api/requests").json()["requests"]
        health = http.get("/health").json()
    assert [first.status_code, second.status_code] == [200, 200]
    text = first.text + second.text
    assert "from the backup" in text and "backup again" in text and LIMIT_WORDS not in text
    assert [s["payload"]["model"] for s in qwen.called("stream")] == ["qwen4-max", "qwen3.8-max", "qwen3.8-max"]
    switch = {"from": "qwen4-max", "to": "qwen3.8-max", "reason": "rate_limit"}
    assert rows[0]["switches"] == [switch] and rows[1]["switches"] == [switch]
    assert health["fallback"]["by_reason"]["rate_limit"] == 2
    assert [m["model"] for m in health["usage"]["models"]] == ["qwen4-max"]


def test_without_a_backup_the_remembered_limit_is_a_429_with_nothing_sent():
    ms = soon_ms()
    qwen = UsageQwen(captured(ms))
    with serve(Settings(fallback_models="qwen4-max="), qwen) as http:
        assert_limited(ask(http), ms)
        assert_limited(ask(http, stream=True), ms)
    assert len(qwen.called("stream")) == 1


# ---------------------------------------------------------------------------
# The chat


@pytest.mark.parametrize("then", ["after_reset", "other_model"])
def test_the_next_turn_is_not_answered_from_a_history_with_the_limit_text(then, monkeypatch):
    ms = soon_ms()
    qwen = UsageQwen(qwen_sse("first answer", rid="resp-1"), member(ms, False), qwen_sse("second answer", rid="resp-2"))
    one = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "first answer"},
           {"role": "user", "content": "second"}]
    with serve(Settings(), qwen) as http:
        assert ask(http, messages=one[:1]).status_code == 200
        assert_limited(ask(http, messages=one), ms)
        if then == "after_reset":
            monkeypatch.setattr(USAGE, "_wall", lambda: ms / 1000 + 1)
        model = "qwen4-max" if then == "after_reset" else "qwen3.8-max"
        answer = ask(http, model, messages=one)
    assert answer.status_code == 200 and answer.json()["choices"][0]["message"]["content"] == "second answer"
    sends = qwen.called("stream")
    assert (sends[1]["payload"]["chat_id"], sends[1]["payload"]["parent_id"]) == ("chat-0001", "resp-1")
    last = sends[2]["payload"]
    assert "reached the limit" not in last["messages"][0]["content"]
    if last["chat_id"] == "chat-0001":
        assert last["parent_id"] == "resp-1"  # a sibling of the refused turn, not a reply to the limit text


# ---------------------------------------------------------------------------
# The usage block


def test_the_usage_block_lists_the_model_everywhere():
    ms = soon_ms()
    qwen = UsageQwen(captured(ms))
    with serve(Settings(), qwen) as http:
        assert http.get("/health").json()["usage"]["models"] == []
        assert_limited(ask(http), ms)
        health = http.get("/health").json()["usage"]["models"]
        ui = http.get("/ui/api/usage").json()["models"]
        v1 = http.get("/v1/usage").json()["models"]
    assert health == ui == v1
    [entry] = health
    assert set(entry) == {"model", "exhausted", "recovers_at", "seen_at", "message"}
    assert (entry["model"], entry["exhausted"], entry["recovers_at"]) == ("qwen4-max", True, iso_time(ms / 1000))
    assert entry["message"] == SENTENCE.replace("{time}", when(ms))
    assert abs(time.mktime(time.strptime(entry["seen_at"][:19], "%Y-%m-%dT%H:%M:%S")) - time.time()) < 60


# ---------------------------------------------------------------------------
# The marker after reasoning or answer text


def after(kind: str, recovery_ms: int, rid: str = "resp-1") -> str:
    """A reply that streams ``kind`` (think / answer) first and then the limit chunk with the marker."""
    first = ({"phase": "think", "content": "Let me think."} if kind == "think"
             else {"phase": "answer", "content": "A long real answer. " * 30})
    limit = {"role": "assistant", "content": SENTENCE, "phase": "answer", "status": "finished",
             "extra": {"update_member": False, "recovery_time": recovery_ms, "lang": "en-US"}}
    chunks = [{"response_id": rid, "choices": [{"index": 0, "delta": first}]},
              {"response_id": rid, "choices": [{"index": 0, "delta": limit}], "usage": {}}]
    return created(rid) + "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)


def assert_marked(http, recovery_ms: int) -> None:
    [entry] = http.get("/health").json()["usage"]["models"]
    assert (entry["model"], entry["recovers_at"]) == ("qwen4-max", iso_time(recovery_ms / 1000))


@pytest.mark.parametrize(("stream", "tools"), [(False, False), (False, True), (True, True)])
@pytest.mark.parametrize("kind", ["think", "answer"])
def test_a_limit_chunk_after_text_that_never_reached_the_client_is_the_429_with_its_time(kind, stream, tools):
    """Non-stream: nothing was sent yet. With tools the answer is held. Reasoning is held with tools too."""
    ms = soon_ms()
    with serve(Settings(), UsageQwen(after(kind, ms))) as http:
        assert_limited(ask(http, "qwen4-max-thinking", stream=stream, tools=tools), ms)
        assert_marked(http, ms)


@pytest.mark.parametrize("kind", ["think", "answer"])
def test_a_limit_chunk_after_streamed_text_ends_the_stream_with_the_limit(kind):
    ms = soon_ms()
    qwen = UsageQwen(after(kind, ms))
    with serve(Settings(), qwen) as http:
        answer = ask(http, "qwen4-max-thinking", stream=True)
        assert_marked(http, ms)
        again = ask(http, messages=[{"role": "user", "content": "again"}])
    assert answer.status_code == 200 and "{time}" not in answer.text
    out = frames(answer.text)
    assert out[-1] == "[DONE]"
    error = out[-2]["error"]
    assert (error["code"], error["model"], error["recovers_at"]) == ("model_quota_exhausted", "qwen4-max",
                                                                     iso_time(ms / 1000))
    assert "Qwen4-Max" in error["message"] and when(ms) in error["message"]
    deltas = [c["choices"][0]["delta"] for c in out[:-2] if c.get("choices")]
    shown = "".join((d.get("content") or "") + (d.get("reasoning_content") or "") for d in deltas)
    assert shown == ("Let me think." if kind == "think" else "A long real answer. " * 30)
    assert_limited(again, ms)
    assert len(qwen.called("stream")) == 1  # the mark holds: the next turn is not sent


# ---------------------------------------------------------------------------
# Bad reset times, the cap and the probe


@pytest.mark.parametrize("value", [1e15, 1e18, float("inf"), float("nan"), -1, 0, 10 ** 400, "1797639152000",
                                   "soon", None, True])
def test_a_recovery_time_that_cannot_be_converted_is_unknown(value):
    assert recovery_epoch(value) is None
    assert quota_error(SENTENCE, value).recovers_at is None
    assert quota_error("Try again at {time}.", value).recovers_at is None


def test_a_reset_further_than_the_maximum_is_unknown():
    now = 1_800_000_000.0
    inside, beyond = now + RECOVERY_MAX_SECONDS - 60, now + RECOVERY_MAX_SECONDS + 60
    assert recovery_epoch(inside * 1000, now) == inside and recovery_epoch(beyond * 1000, now) is None
    assert recovery_epoch(beyond, now) is None and recovery_epoch(RECOVERY_MAX_SECONDS + 60, now) is None


TEN_YEARS_MS = "ten_years"


@pytest.mark.parametrize("value", [TEN_YEARS_MS, 1e15, 1e18, float("nan"), 10 ** 400, "1797639152000"])
def test_a_bad_recovery_time_through_the_server_is_a_429_with_an_unknown_time(value):
    value = int((time.time() + 10 * 365 * 86400) * 1000) if value == TEN_YEARS_MS else value
    qwen = UsageQwen(member(value, False), qwen_sse("fine"))
    with serve(Settings(), qwen) as http:
        first = ask(http)
        [entry] = http.get("/health").json()["usage"]["models"]
    assert_limited(first, None)
    assert entry["recovers_at"] is None


@pytest.mark.parametrize("value", [1e15, float("inf"), 10 ** 400])
@pytest.mark.parametrize("wire", ["error_frame", "member"])
def test_a_bad_recovery_time_on_the_account_limit_is_a_429_not_a_500(value, wire):
    said = "You have reached the limit. Try again at {time}."
    if wire == "error_frame":
        error = {"code": "quota_exhausted", "details": said, "recovery_time": value}
        reply = created("resp-lim") + f"data: {json.dumps({'error': error, 'response_id': 'resp-lim'})}\n\n"
    else:
        reply = member(value, True).replace(json.dumps(SENTENCE)[1:-1], said)
    with serve(Settings(), UsageQwen(reply)) as http:
        answer = ask(http)
    assert answer.status_code == 429, answer.text
    assert answer.json()["error"]["code"] == "quota_exhausted" and answer.headers["Retry-After"] == "3600"
    assert "did not say when" in answer.json()["error"]["message"]


def test_a_known_reset_time_is_probed_and_a_good_probe_clears_it(monkeypatch, caplog):
    ms = soon_ms(3 * 3600)
    qwen = UsageQwen(captured(ms), captured(ms), qwen_sse("back early"))
    now = time.time()
    monkeypatch.setattr(USAGE, "_wall", lambda: now)
    caplog.set_level(logging.INFO)
    with serve(Settings(), qwen) as http:
        assert_limited(ask(http), ms)
        monkeypatch.setattr(USAGE, "_wall", lambda: now + MODEL_PROBE_SECONDS - 1)
        assert_limited(ask(http, messages=[{"role": "user", "content": "early"}]), ms)
        assert len(qwen.called("stream")) == 1
        monkeypatch.setattr(USAGE, "_wall", lambda: now + MODEL_PROBE_SECONDS + 1)
        assert_limited(ask(http, messages=[{"role": "user", "content": "probe 1"}]), ms)  # refused: the same 429
        assert_limited(ask(http, messages=[{"role": "user", "content": "right after"}]), ms)
        assert len(qwen.called("stream")) == 2
        monkeypatch.setattr(USAGE, "_wall", lambda: now + 2 * MODEL_PROBE_SECONDS + 2)
        probe = ask(http, messages=[{"role": "user", "content": "probe 2"}])
        assert probe.status_code == 200 and len(qwen.called("stream")) == 3
        assert http.get("/health").json()["usage"]["models"] == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "limit for qwen4-max" in r.getMessage()]
    assert len(warnings) == 1  # a refused probe of the same limit is not a new WARNING


@pytest.mark.parametrize("stream", [False, True])
def test_a_refused_probe_still_falls_back_to_a_backup(monkeypatch, stream):
    ms = soon_ms(3 * 3600)
    qwen = UsageQwen(captured(ms), qwen_sse("backup 1", rid="resp-2"), captured(ms), qwen_sse("backup 2", rid="resp-3"))
    now = time.time()
    monkeypatch.setattr(USAGE, "_wall", lambda: now)
    with serve(Settings(fallback_models="qwen3.8-max"), qwen) as http:
        assert "backup 1" in ask(http, stream=stream).text
        monkeypatch.setattr(USAGE, "_wall", lambda: now + MODEL_PROBE_SECONDS + 1)
        answer = ask(http, stream=stream, messages=[{"role": "user", "content": "probe"}])
        [entry] = http.get("/health").json()["usage"]["models"]
    assert answer.status_code == 200 and "backup 2" in answer.text and LIMIT_WORDS not in answer.text
    assert [s["payload"]["model"] for s in qwen.called("stream")] == ["qwen4-max", "qwen3.8-max"] * 2
    assert entry["recovers_at"] == iso_time(ms / 1000)


# ---------------------------------------------------------------------------
# Every listed model limited


@pytest.mark.parametrize("stream", [False, True])
def test_when_every_listed_model_is_limited_the_429_is_the_requested_models(stream):
    mine, backup = soon_ms(600), soon_ms(5400)
    qwen = UsageQwen(captured(mine), member(backup, False, rid="r2").replace("Qwen4-Max", "Qwen3.8-Max"))
    answers = []
    with serve(Settings(fallback_models="qwen3.8-max"), qwen) as http:
        for text in ("hi", "both known"):
            asked = time.time()
            answers.append((ask(http, stream=stream, messages=[{"role": "user", "content": text}]), asked))
    assert len(qwen.called("stream")) == 2
    for answer, asked in answers:
        error = assert_limited(answer, mine, asked=asked)
        assert "the backup model qwen3.8-max is limited too" in error["message"]
        assert "Qwen3.8-Max" not in error["message"].split("; the backup")[0]


# ---------------------------------------------------------------------------
# The Qwen Code route: a web model's limit is not its business


async def post_web(qwen: UsageQwen, body: dict):
    import httpx

    from qwen_proxy.client import QwenClient
    from qwen_proxy.server.app import create_app

    backend = QwenClient(qwen)
    app = create_app(backend_factory=lambda: backend)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8090") as client:
        return await client.post("/v1/chat/completions", json=body)


async def test_in_fallback_mode_a_web_model_limit_does_not_go_to_qwen_code(fake, code):
    from qwen_proxy.server import eventlog

    set_settings(Settings(code_mode="fallback"))
    ms = soon_ms()
    qwen = UsageQwen(captured(ms))
    for text in ("hi", "again"):
        answer = await post_web(qwen, {"model": "qwen4-max", "messages": [{"role": "user", "content": text}]})
        assert_limited(answer, ms)
        assert "X-Qwen-Backend" not in answer.headers
        row = eventlog.REQUESTS.recent()[0].as_dict()
        assert row["backend"] == "web" and "web route is up" in row["backend_reason"]
    assert len(qwen.called("stream")) == 1
    assert fake.chat_bodies == [] and code.state.requests == 0  # the weekly Agent limit is not spent
    assert USAGE.parts["agent"]["remaining_percent"] == 80.0


@pytest.mark.parametrize("mode", ["explicit", "fallback"])
async def test_a_code_model_is_unaffected_by_a_web_models_mark(fake, code, mode):
    set_settings(Settings(code_mode=mode))
    ms = soon_ms()
    qwen = UsageQwen(captured(ms))
    assert_limited(await post_web(qwen, {"model": "qwen4-max", "messages": [{"role": "user", "content": "hi"}]}), ms)
    assert USAGE.model_limit("qwen4-max") is not None
    answer = await post_web(qwen, {"model": "code/qwen4-max", "messages": [{"role": "user", "content": "hi"}]})
    assert answer.status_code == 200, answer.text
    assert answer.headers["X-Qwen-Backend"] == "code" and answer.json()["choices"][0]["message"]["content"] == "OK"
    assert len(fake.chat_bodies) == 1 and len(qwen.called("stream")) == 1
