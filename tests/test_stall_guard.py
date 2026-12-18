"""The stall guard of the web route (stall.py, QWEN_PROXY_STALL_TIMEOUT): a turn whose reply has sent nothing usable
for the limit after Qwen's first byte is stopped, sent once more in a new chat with the whole history, then handed to
Qwen Code (when QWEN_CODE_MODE allows) or failed with a 504.

Driven through create_app + QwenClient over a fake Qwen whose stream moves a fake ``timing.clock`` (``StallQwen``), and
at the transport level through BrowserTransport over test_b_browser's FakeChrome. What the fakes cannot show: how the
real tab and the real chat.qwen.ai react to an aborted fetch, to the stop request (``client.STOP_PATH``, read from the
FE 0.3.65 bundle: _scratch/stall_guard/stop_request_evidence.md) and to the resend."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import pytest

from fakes import Call, FakeTransport
from qwen_proxy import apikey, captcha, stall, timing
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent
from qwen_proxy.errors import UpstreamTimeout
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.usage import USAGE
from test_b_browser import FakeChrome, Resp, fast, quiet_captcha, sse  # noqa: F401 (autouse fixture)
from test_code_wiring import code, fake, last_row, post  # noqa: F401
from test_integration_chat import LOOKUP

SILENT = object()
PROMPT = "VERMILION question"  # must never reach a log line
CALL_TEXT = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "weather"}}]})
PHASES = ("queued_ms", "retry_ms", "rollover_ms", "upload_ms", "setup_ms", "first_byte_ms", "waiting_ms",
          "thinking_ms", "answer_ms")


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    fake_clock = FakeClock()
    monkeypatch.setattr(timing, "clock", fake_clock)
    monkeypatch.setattr(stall, "TICK", 0.0)  # look at the fake clock at every turn of the loop
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    set_settings(Settings())
    CACHE.clear()
    eventlog.REQUESTS.clear()
    yield fake_clock
    CACHE.clear()
    eventlog.REQUESTS.clear()


def created(rid: str = "r", index: int = 0) -> dict:
    return {"response.created": {"response_id": rid, "response_index": index}}


def delta(rid: str = "r", **fields) -> dict:
    return {"response_id": rid, "choices": [{"index": 0, "delta": fields}]}


def answer(text: str, rid: str = "r") -> dict:
    return delta(rid, phase="answer", content=text)


def think(text: str, rid: str = "r") -> dict:
    return delta(rid, phase="think", content=text)


EMPTY = delta()  # bytes that decode to nothing


def frame(item: dict) -> str:
    return f"data: {json.dumps(item)}\n\n"


def reply(text: str = "Fresh answer.", rid: str = "r2") -> list:
    return [(1.0, created(rid)), (2.0, answer(text, rid))]


def stalled(*before, then: str = "LATE ANSWER", silence: float = 1000.0) -> list:
    """Qwen's first byte, ``before``, then ``silence`` s of nothing; then a late answer nobody may see."""
    return [(1.0, created()), *before, (silence, SILENT), (1.0, answer(then))]


class StallQwen(FakeTransport):
    """chat.qwen.ai with scripted completion streams of ``(seconds, item)``: the clock moves by ``seconds``, then the
    item (a chunk dict, an exception, a callable) comes; ``SILENT`` moves the clock 1 s at a time, yielding to the loop
    after each, and sends nothing. ``abandoned``: streams closed before their script ended; ``stops``: stop requests."""

    def __init__(self, clock: FakeClock, *scripts, **kwargs) -> None:
        super().__init__(**kwargs)
        self.clock = clock
        self.scripts = list(scripts)
        self.delivered: list[tuple[int, dict]] = []
        self.abandoned: list[int] = []
        self.stops: list[dict] = []

    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        if path.startswith("/api/v2/chat/completions/stop"):
            self.stops.append({"path": path, "payload": payload})
            return {"success": True, "data": {"status": True}}
        return await super().fetch_json(path, payload, method=method, token=token)

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        number = len(self.called("stream"))
        ended = False
        try:
            for seconds, item in self.scripts.pop(0):
                if item is SILENT:
                    for _ in range(int(seconds)):
                        self.clock.now += 1.0
                        await asyncio.sleep(0)
                    continue
                self.clock.now += seconds
                if isinstance(item, BaseException):
                    raise item
                if callable(item):
                    item()
                    continue
                self.delivered.append((number, item))
                yield frame(item)
            ended = True
        finally:
            if not ended:
                self.abandoned.append(number)

    def payloads(self) -> list[dict]:
        return [s["payload"] for s in self.called("stream")]


def body(*, stream: bool, tools: bool = False, messages: list | None = None) -> dict:
    out = {"model": "qwen4-max", "stream": stream, "messages": messages or [{"role": "user", "content": PROMPT}]}
    if tools:
        out["tools"] = [LOOKUP]
    return out


def frames(text: str) -> list:
    return [b[6:] if b[6:] == "[DONE]" else json.loads(b[6:]) for b in text.split("\n\n") if b.startswith("data: ")]


def deltas(text: str) -> list[dict]:
    return [f["choices"][0]["delta"] for f in frames(text)[:-1] if isinstance(f, dict) and f.get("choices")]


def content_of(response, *, stream: bool) -> str:
    assert response.status_code == 200, response.text
    if stream:
        return "".join(d.get("content") or "" for d in deltas(response.text))
    return response.json()["choices"][0]["message"]["content"] or ""


def calls_of(response, *, stream: bool) -> list:
    if stream:
        return [d["tool_calls"][0] for d in deltas(response.text) if "tool_calls" in d]
    return response.json()["choices"][0]["message"].get("tool_calls") or []


async def settle(condition, rounds: int = 200) -> None:
    for _ in range(rounds):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError("never happened")


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and r.name.startswith("qwen_proxy")]


# -- 1. silence after the first byte -> sent once more -> one clean reply ----------------


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
@pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
async def test_a_silent_turn_is_sent_once_more_and_the_client_sees_one_clean_reply(clock, stream, tools):
    fresh = reply(CALL_TEXT) if tools else reply()
    qwen = StallQwen(clock, stalled(), fresh)
    response = await post(QwenClient(qwen), body(stream=stream, tools=tools))
    if tools:
        [call] = calls_of(response, stream=stream)
        assert json.loads(call["function"]["arguments"]) == {"q": "weather"} and content_of(response, stream=stream) == ""
    else:
        assert content_of(response, stream=stream) == "Fresh answer."
    if stream:
        out = frames(response.text)
        assert out[-1] == "[DONE]" and out.count("[DONE]") == 1 and not any("error" in f for f in out[:-1])
        assert [d for d in deltas(response.text) if "role" in d] == [{"role": "assistant", "content": ""}]
    assert "LATE" not in response.text
    # The resend went to a new chat with the whole history; the stalled stream was closed and Qwen told to stop.
    first, second = qwen.payloads()
    assert (first["chat_id"], second["chat_id"]) == ("chat-0001", "chat-0002") and len(qwen.called("create_chat")) == 2
    assert PROMPT in second["messages"][0]["content"]
    assert qwen.abandoned == [1] and (2, answer("LATE ANSWER")) not in qwen.delivered
    await settle(lambda: qwen.stops)
    assert qwen.stops == [{"path": "/api/v2/chat/completions/stop?chat_id=chat-0001",
                           "payload": {"chat_id": "chat-0001", "response_id": "r"}}]
    row = last_row()
    assert (row["timing"]["attempts"], row["timing"]["stalls"]) == (2, 1) and row["status"] == 200
    assert row["switches"] == [{"from": "qwen4-max", "to": "qwen4-max", "reason": "stall"}]


async def test_the_stop_request_runs_outside_the_requests_timing_and_record(clock):
    seen: list = []

    class Captcha(StallQwen):
        async def fetch_json(self, path, payload=None, *, method="POST", token=None):
            if path.startswith("/api/v2/chat/completions/stop"):
                # What a captcha wait (captcha.wait_for_human) and the request record's note() do in a call that hit one.
                seen.append((timing.CURRENT.get(), eventlog._CURRENT.get()))
                timing.note_captcha(timing.clock() - 7.0)
                eventlog.note(error="the stop request's")
            return await super().fetch_json(path, payload, method=method, token=token)

    qwen = Captcha(clock, stalled(), reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "Fresh answer."
    await settle(lambda: qwen.stops)
    row = last_row()
    assert seen == [(None, None)] and row["timing"]["captcha_ms"] == 0 and row["error"] is None


async def test_the_guard_waits_for_the_limit_and_counts_from_the_first_byte(clock):
    # Pacing, chat creation and the wait for the first byte (here 50 s) are not the guard's: it starts at Qwen's
    # first byte and fires once 120 s pass without anything usable.
    qwen = StallQwen(clock, [(50.0, created()), (119.0, SILENT), (1.0, answer("just in time"))], reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "just in time" and len(qwen.called("stream")) == 1
    qwen = StallQwen(clock, [(50.0, created()), (125.0, SILENT), (1.0, answer("too late"))], reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "Fresh answer." and len(qwen.called("stream")) == 2
    assert 120_000 <= last_row()["timing"]["retry_ms"] - 50_000 <= 122_000


# -- 2. what does not count as usable --------------------------------------------------


async def test_bytes_that_decode_to_nothing_do_not_keep_a_turn_alive(clock):
    empties = [(5.0, EMPTY)] * 100  # 500 s of chunks with nothing in them
    qwen = StallQwen(clock, [(1.0, created()), *empties, (1.0, answer("LATE ANSWER"))], reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "Fresh answer."
    sent = [item for number, item in qwen.delivered if number == 1]
    assert 24 <= sent.count(EMPTY) <= 25 and qwen.abandoned == [1]
    assert last_row()["timing"]["empty_chunks"] >= 25  # response.created counts too


async def test_chunks_of_an_alternative_response_are_not_usable(clock):
    other = [(5.0, answer("ALTERNATIVE words", rid="alt"))] * 100
    qwen = StallQwen(clock, [(1.0, created()), (0.0, created("alt", 1)), *other], reply())
    response = await post(QwenClient(qwen), body(stream=True))
    assert content_of(response, stream=True) == "Fresh answer." and "ALTERNATIVE" not in response.text
    assert last_row()["timing"]["alternative_chunks"] >= 25 and qwen.abandoned == [1]


async def test_a_slow_but_live_turn_is_not_cut(clock):
    script = [(1.0, created()), (100.0, SILENT), (0.0, think("a")), (100.0, SILENT), (0.0, think("b")),
              (100.0, SILENT), (0.0, answer("done"))]
    qwen = StallQwen(clock, script)
    response = await post(QwenClient(qwen), body(stream=True))
    assert content_of(response, stream=True) == "done" and len(qwen.called("stream")) == 1
    assert last_row()["timing"]["stalls"] == 0 and qwen.stops == []


async def test_a_captcha_wait_during_the_stream_restarts_the_count(clock):
    def begin():
        captcha.CAPTCHA.begin()

    def end():
        captcha.CAPTCHA.end("solved")

    script = [(1.0, created()), (100.0, SILENT), (0.0, begin), (300.0, SILENT), (0.0, end), (100.0, SILENT),
              (0.0, answer("after the captcha"))]
    qwen = StallQwen(clock, script)
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "after the captcha" and len(qwen.called("stream")) == 1


# -- 3. a second stall: Qwen Code when allowed, else the error --------------------------


@pytest.fixture
def committed(monkeypatch):
    """The stream commits at once (no preflight wait), so a stall comes after the role chunk went out."""
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 0.0)


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
async def test_a_second_stall_goes_to_qwen_code_when_its_mode_allows(clock, fake, code, committed, stream):
    get_settings().code_mode = "fallback"
    qwen = StallQwen(clock, stalled(), stalled())
    response = await post(QwenClient(qwen), body(stream=stream, tools=stream))
    assert response.status_code == 200, response.text
    if stream:
        # One stream: the web route's id, model and role; Qwen Code's events go on in it.
        out = frames(response.text)
        chunks = [f for f in out[:-1] if isinstance(f, dict)]
        assert len({c["id"] for c in chunks}) == 1 and chunks[0]["id"].startswith("chatcmpl-")
        assert {c["model"] for c in chunks} == {"qwen4-max"}
        assert [d for d in deltas(response.text) if "role" in d] == [{"role": "assistant", "content": ""}]
        assert calls_of(response, stream=True)[0]["function"]["name"] == "get_time"
        assert out[-1] == "[DONE]" and out.count("[DONE]") == 1 and not any("error" in c for c in chunks)
    else:
        assert response.json()["choices"][0]["message"]["content"] == "OK"
        assert response.headers["X-Qwen-Backend"] == "code"
    assert "LATE" not in response.text and len(fake.chat_bodies) == 1 and qwen.abandoned == [1, 2]
    row = last_row()
    assert row["backend"] == "code" and row["backend_reason"].startswith("web route stalled, weekly Agent limit 80%")
    assert (row["timing"]["attempts"], row["timing"]["stalls"]) == (3, 2)


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
@pytest.mark.parametrize("why", ["off", "reserve"])
async def test_a_second_stall_fails_like_a_timeout_when_qwen_code_may_not_take_it(clock, fake, code, committed,
                                                                                    stream, why):
    if why == "reserve":
        get_settings().code_mode = "fallback"
        USAGE.parts["agent"]["remaining_percent"] = 10.0
    qwen = StallQwen(clock, stalled(), stalled())
    response = await post(QwenClient(qwen), body(stream=stream, tools=True))
    said = re.compile(r"Qwen stalled: nothing usable for 12\d s after its first byte \(\d+ bytes, ")
    if stream:
        out = frames(response.text)
        assert response.status_code == 200 and out[-1] == "[DONE]"
        error = out[-2]["error"]
        assert error["code"] == "upstream_timeout" and said.match(error["message"])
        assert not any(d.get("content") or d.get("tool_calls") for d in deltas(response.text))
    else:
        assert response.status_code == 504 and response.json()["error"]["code"] == "upstream_timeout"
        assert said.match(response.json()["error"]["message"])
    assert fake.chat_bodies == [] and len(qwen.called("stream")) == 2
    row = last_row()
    assert row["backend"] == "web" and row["timing"]["stalls"] == 2
    if why == "reserve":
        assert row["backend_reason"] == "web route stalled; weekly Agent limit 10% left, at or below the 20% reserve"


# -- 4. a stall after part of the answer went out ----------------------------------------


OPENING = "Here is the plan, step by step. " * 9  # past the refusal check's hold (refusals.REFUSAL_HOLD_CHARS)


@pytest.mark.parametrize("shown", [True, False], ids=["web-reasoning-shown", "none-shown"])
async def test_qwen_codes_reasoning_after_the_web_routes_is_marked_as_a_switch(clock, fake, code, committed, shown):
    get_settings().code_mode = "fallback"
    before = ((1.0, think("OLD ONE")),) if shown else ()
    again = ((1.0, think("OLD TWO")),) if shown else ()
    qwen = StallQwen(clock, stalled(*before), stalled(*again))
    response = await post(QwenClient(qwen), body(stream=True))
    said = [(k, v) for d in deltas(response.text) for k, v in d.items() if k in ("reasoning_content", "content") and v]
    switched = f"\n\n[switched to code/{last_row()['model_used']}]\n\n"
    if shown:
        assert said == [("reasoning_content", "OLD ONE"), ("reasoning_content", "\n\n[retrying qwen4-max]\n\n"),
                        ("reasoning_content", "OLD TWO"), ("reasoning_content", switched),
                        ("reasoning_content", "hm"), ("content", "OK")]
    else:
        assert said == [("reasoning_content", "hm"), ("content", "OK")]
    out = frames(response.text)
    assert len({f["id"] for f in out[:-1] if isinstance(f, dict)}) == 1 and out.count("[DONE]") == 1
    assert last_row()["backend"] == "code"


async def test_a_stall_after_content_reached_the_client_ends_the_stream_with_an_error(clock, fake, code, committed,
                                                                                       caplog):
    get_settings().code_mode = "fallback"
    qwen = StallQwen(clock, stalled((1.0, answer(OPENING))))
    response = await post(QwenClient(qwen), body(stream=True))
    out = frames(response.text)
    assert content_of(response, stream=True) == OPENING and out[-1] == "[DONE]"
    assert out[-2]["error"]["code"] == "upstream_timeout" and "Qwen stalled" in out[-2]["error"]["message"]
    assert len(qwen.called("stream")) == 1 and fake.chat_bodies == [] and "LATE" not in response.text
    assert any(m.endswith("ending the reply with an error: part of it already reached the client")
               for m in warnings(caplog))
    await settle(lambda: qwen.stops)


async def test_an_opening_still_held_for_the_refusal_check_has_not_gone_out(clock):
    qwen = StallQwen(clock, stalled((1.0, answer("Hel"))), reply())
    response = await post(QwenClient(qwen), body(stream=True))
    assert content_of(response, stream=True) == "Fresh answer." and len(qwen.called("stream")) == 2


async def test_a_whole_reply_that_stalls_mid_answer_goes_to_qwen_code_since_nothing_went_out(clock, fake, code):
    get_settings().code_mode = "fallback"
    qwen = StallQwen(clock, stalled((1.0, answer(OPENING))))
    response = await post(QwenClient(qwen), body(stream=False))
    assert response.json()["choices"][0]["message"]["content"] == "OK" and len(qwen.called("stream")) == 1


# -- 5. the setting at 0, and the transport's own no-data limit ---------------------------


@pytest.mark.parametrize("why", ["setting-0", "search"])
async def test_a_turn_the_guard_does_not_watch_logs_nothing_and_waits_as_before(clock, caplog, why):
    if why == "setting-0":
        get_settings().stall_timeout = 0
    request = body(stream=False)
    if why == "search":
        request["chat_type"] = "search"
    qwen = StallQwen(clock, stalled(silence=500, then="the slow answer"))
    response = await post(QwenClient(qwen), request)
    assert content_of(response, stream=False) == "the slow answer" and len(qwen.called("stream")) == 1
    assert qwen.stops == [] and last_row()["timing"]["stalls"] == 0
    assert not [m for m in warnings(caplog) if "nothing usable" in m or "stalled" in m]


async def test_with_the_setting_at_0_a_silent_turn_waits_as_before(clock):
    get_settings().stall_timeout = 0
    qwen = StallQwen(clock, stalled(silence=500, then="the slow answer"))
    response = await post(QwenClient(qwen), body(stream=True, tools=False))
    assert content_of(response, stream=True) == "the slow answer" and len(qwen.called("stream")) == 1
    assert qwen.stops == [] and last_row()["timing"]["stalls"] == 0
    quiet = StallQwen(clock, [(1.0, created()), (60.0, UpstreamTimeout("no data from Qwen for 60 s"))], reply())
    response = await post(QwenClient(quiet), body(stream=False))
    assert response.status_code == 504 and response.json()["error"]["message"] == "no data from Qwen for 60 s"
    assert len(quiet.called("stream")) == 1


async def test_the_transports_no_data_limit_after_the_first_byte_counts_as_a_stall(clock):
    qwen = StallQwen(clock, [(1.0, created()), (60.0, UpstreamTimeout("no data from Qwen for 60 s"))], reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "Fresh answer." and len(qwen.called("stream")) == 2
    assert last_row()["timing"]["stalls"] == 1


async def test_before_the_first_byte_the_transports_limit_ends_the_turn_as_before(clock):
    qwen = StallQwen(clock, [(60.0, UpstreamTimeout("no data from Qwen for 60 s"))], reply())
    response = await post(QwenClient(qwen), body(stream=False))
    assert response.status_code == 504 and len(qwen.called("stream")) == 1
    assert last_row()["timing"]["stalls"] == 0


# -- 6. the chat: the late answer, the cache ---------------------------------------------


async def test_the_late_answer_is_discarded_and_the_next_turn_continues_the_new_chat(clock):
    qwen = StallQwen(clock, stalled(silence=130), reply("Fresh answer.", "r2"), reply("next", "r3"))
    first = await post(QwenClient(qwen), body(stream=False))
    assert content_of(first, stream=False) == "Fresh answer."
    assert not any(item == answer("LATE ANSWER") for _, item in qwen.delivered)
    history = [{"role": "user", "content": PROMPT}, {"role": "assistant", "content": "Fresh answer."},
               {"role": "user", "content": "and then?"}]
    second = await post(QwenClient(qwen), body(stream=False, messages=history))
    assert content_of(second, stream=False) == "next"
    third = qwen.payloads()[2]
    assert (third["chat_id"], third["parent_id"]) == ("chat-0002", "r2") and len(qwen.called("create_chat")) == 2


async def test_a_reused_chat_that_stalls_is_left_for_a_new_chat_with_the_whole_history(clock):
    qwen = StallQwen(clock, reply("one", "r1"), stalled(), reply("two", "r2"), reply("three", "r3"))
    u1, u2, u3 = ({"role": "user", "content": text} for text in (PROMPT, "SECOND ask", "third ask"))
    await post(QwenClient(qwen), body(stream=False, messages=[u1]))
    h2 = [u1, {"role": "assistant", "content": "one"}, u2]
    assert content_of(await post(QwenClient(qwen), body(stream=False, messages=h2)), stream=False) == "two"
    stalled_turn, resent = qwen.payloads()[1:3]
    assert (stalled_turn["chat_id"], stalled_turn["parent_id"]) == ("chat-0001", "r1")
    assert PROMPT not in stalled_turn["messages"][0]["content"]                   # a follow-up: the new message only
    assert resent["chat_id"] == "chat-0002" and resent["parent_id"] is None
    assert PROMPT in resent["messages"][0]["content"] and "SECOND ask" in resent["messages"][0]["content"]
    assert CACHE.health()["last_reason"] == "follow-up stalled"  # not "follow-up rejected"
    h3 = [*h2, {"role": "assistant", "content": "two"}, u3]
    assert content_of(await post(QwenClient(qwen), body(stream=False, messages=h3)), stream=False) == "three"
    last = qwen.payloads()[3]
    assert (last["chat_id"], last["parent_id"]) == ("chat-0002", "r2") and len(qwen.called("create_chat")) == 2


async def test_a_reused_chat_that_stalls_twice_stores_nothing(clock):
    qwen = StallQwen(clock, reply("one", "r1"), stalled(), stalled(), reply("again", "r4"))
    u1, u2 = {"role": "user", "content": PROMPT}, {"role": "user", "content": "SECOND ask"}
    await post(QwenClient(qwen), body(stream=False, messages=[u1]))
    h2 = [u1, {"role": "assistant", "content": "one"}, u2]
    assert (await post(QwenClient(qwen), body(stream=False, messages=h2))).status_code == 504
    # The client tries again: neither the stalled chat nor the resend's chat is continued.
    assert content_of(await post(QwenClient(qwen), body(stream=False, messages=h2)), stream=False) == "again"
    last = qwen.payloads()[3]
    assert (last["chat_id"], last["parent_id"]) == ("chat-0003", None) and PROMPT in last["messages"][0]["content"]


# -- 7. the counters, the log lines and the timing ---------------------------------------


async def test_the_counters_and_both_log_lines(clock, caplog):
    caplog.set_level(logging.DEBUG)
    before = [(5.0, EMPTY)] * 3 + [(1.0, created("alt", 1))] + [(5.0, answer("ALTERNATIVE", rid="alt"))] * 2
    first, second = stalled(*before), reply()
    qwen = StallQwen(clock, first, second)
    response = await post(QwenClient(qwen), body(stream=False))
    assert content_of(response, stream=False) == "Fresh answer."
    sent = {n: sum(len(frame(item).encode()) for number, item in qwen.delivered if number == n) for n in (1, 2)}
    got = last_row()["timing"]
    # response.created of both attempts and the three empty deltas decode to nothing; the alternative is set aside.
    assert (got["bytes"], got["empty_chunks"], got["alternative_chunks"], got["stalls"]) == (sent[1] + sent[2], 5, 3, 1)
    said = warnings(caplog)
    counts = f"{sent[1]} bytes, 4 empty chunks, 3 alternative-response chunks"
    assert f"Qwen has sent nothing usable for 30 s: {counts} (chat chat-0001)" in said
    fired = [m for m in said if m.startswith("Qwen stalled:")]
    assert len(fired) == 1 and re.fullmatch(
        rf"Qwen stalled: nothing usable for 12\d s after its first byte \({counts}\); sending the turn once more to "
        r"qwen4-max in a new chat with the whole history", fired[0])
    assert sum("nothing usable for 30 s" in m for m in said) == 1
    assert not any(PROMPT.split()[0] in r.getMessage() or "ALTERNATIVE" in r.getMessage() for r in caplog.records)
    assert any(r.getMessage().startswith("timing qwen4-max:") and r.getMessage().endswith(", stalls 1, captcha 0.0, "
                                                                                          "mode Auto)")
               for r in caplog.records)


async def test_a_second_stall_names_what_comes_next(clock, caplog):
    qwen = StallQwen(clock, stalled(), stalled())
    assert (await post(QwenClient(qwen), body(stream=False))).status_code == 504
    fired = [m for m in warnings(caplog) if m.startswith("Qwen stalled:")]
    assert len(fired) == 2 and fired[1].endswith("; not sent to the web chat again (it stalled twice): Qwen Code takes "
                                                 "the turn if QWEN_CODE_MODE allows it, else it fails")


async def test_the_phases_add_up_with_the_stalled_attempt_as_retry_time(clock):
    start = clock.now
    qwen = StallQwen(clock, stalled(), reply())
    await post(QwenClient(qwen), body(stream=False))
    got = last_row()["timing"]
    assert sum(got[k] for k in PHASES) == round((clock.now - start) * 1000)
    assert 121_000 <= got["retry_ms"] <= 123_000
    assert (got["first_byte_ms"], got["waiting_ms"], got["answer_ms"], got["attempts"]) == (1000, 2000, 0, 2)


# -- 8. the transport: the real BrowserTransport aborts its in-page fetch -----------------


CHATS = ("0b6c2a3e-1f7a-4c8e-9d2b-5a1e3f4c6d7e", "1c7d3b4f-2a8b-4d9f-8e3c-6b2f4a5d7e8f")


async def until(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


async def test_through_the_browser_a_stall_aborts_the_in_page_fetch_and_the_resend_answers(monkeypatch):
    monkeypatch.setattr(stall, "TICK", 0.01)
    async with FakeChrome() as chrome:
        chrome.add_tab("https://chat.qwen.ai/c/abc")
        tab = chrome.tab()
        ids = iter(CHATS)
        chrome.routes["/api/v2/chats/new"] = lambda args: Resp(text=json.dumps({"success": True, "data": {"id": next(ids)}}))
        answers = iter([Resp(ct="text/event-stream", chunks=sse(created(), *[EMPTY] * 5000), stall=True),
                        Resp(ct="text/event-stream", chunks=sse(created("r2"), answer("Fresh answer.", "r2")))])
        chrome.routes["/api/v2/chat/completions"] = lambda args: next(answers)
        chrome.routes["/api/v2/chat/completions/stop"] = Resp(text='{"success": true, "data": {"status": true}}')
        transport = fast(BrowserTransport(Settings(), port=chrome.port))
        transport._IDLE_SECONDS = 60.0  # only the guard may end the first stream: its empty chunks keep coming
        client = QwenClient(transport, settings=Settings(stall_timeout=0.3))
        try:
            request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "hi"}])
            async with asyncio.timeout(5):
                events = [event async for event in client.create_chat(request)]
            await until(lambda: any("/chat/completions/stop" in s["url"] for s in tab.started))
        finally:
            await client.close()
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == "Fresh answer."
    assert isinstance(events[-1], DoneEvent) and events[-1].conversation_id == CHATS[1]
    streams = [s for s in tab.started if s["url"].split("?")[0].endswith("/chat/completions")]
    assert [s["url"].split("chat_id=")[1] for s in streams] == list(CHATS)
    assert streams[0]["id"] in tab.aborted and streams[0]["id"] not in tab.dropped
    stop = next(s for s in tab.started if "/chat/completions/stop" in s["url"])
    assert stop["url"].endswith(f"?chat_id={CHATS[0]}") and json.loads(stop["body"]) == {"chat_id": CHATS[0],
                                                                                         "response_id": "r"}
    # As the page's own stop request (_scratch/stall_guard/stop_request_evidence.md).
    assert stop["method"] == "POST" and stop["headers"]["X-Accel-Buffering"] == "no"


async def test_the_browsers_no_data_limit_is_seconds_on_the_clock_not_poll_ticks(monkeypatch):
    class Racing:
        now = 0.0

        def __call__(self) -> float:
            self.now += 7.0
            return self.now

    async with FakeChrome() as chrome:
        chrome.add_tab("https://chat.qwen.ai/c/abc")
        chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse(created()), stall=True)
        transport = fast(BrowserTransport(Settings(), port=chrome.port))
        transport._IDLE_SECONDS = 60.0
        monkeypatch.setattr(timing, "clock", Racing())
        try:
            with pytest.raises(UpstreamTimeout, match="no data from Qwen for 60 s"):
                async with asyncio.timeout(5):
                    async for _ in transport.stream("/api/v2/chat/completions?chat_id=chat-0001", {}):
                        pass
        finally:
            await transport.close()
        tab = chrome.tab()
        drains = tab.cdp_log.count("Runtime.evaluate")
    assert drains < 200  # ~10 polls at 7 s a read; 60 s of 1 ms ticks would be 60,000
