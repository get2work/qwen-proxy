"""Per-request timing (qwen_proxy.timing): measured at the decoder in QwenClient, kept on the dashboard's request
summary, logged at INFO and summarised in /health. Upstream time runs on a fake clock that the fake transport moves."""

from __future__ import annotations

import json
import logging
import random

import pytest
from fastapi.testclient import TestClient

from fakes import Call, FakeTransport
from qwen_proxy import captcha, notify, timing
from qwen_proxy.captcha import CaptchaState
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS
from qwen_proxy.contracts import ContentEvent, ReasoningEvent, TokenPair
from qwen_proxy.errors import AuthError, QwenError, RateLimited
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_concurrency_pacing import Clock
from test_integration_chat import LOOKUP, jwt

TASK = "zds_timing"
VIDEO = "https://cdn.qwenlm.ai/output/x/t2v/timing.mp4?key=k"


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(timing, "clock", fake)
    eventlog.REQUESTS.clear()
    set_settings(Settings())
    yield fake
    eventlog.REQUESTS.clear()


def created(rid: str = "r") -> dict:
    return {"response.created": {"response_id": rid, "response_index": 0}}


def delta(rid: str = "r", **fields) -> dict:
    return {"response_id": rid, "choices": [{"index": 0, "delta": fields}]}


def think(text: str) -> dict:
    return delta(phase="think", content=text)


def answer(text: str) -> dict:
    return delta(phase="answer", content=text)


USAGE = {"response_id": "r", "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}}


class TimedQwen(FakeTransport):
    """Each completion stream is a list of ``(seconds, item)``: the clock moves by ``seconds``, then the item (a
    chunk dict, an exception to raise, or an async callable to await) is delivered. ``on_poll`` answers video task
    polls."""

    def __init__(self, clock: FakeClock, *replies, on_poll=None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.clock = clock
        self.replies = list(replies)
        if on_poll is not None:
            self.json_routes[("GET", f"/api/v1/tasks/status/{TASK}")] = on_poll

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        for seconds, item in self.replies.pop(0):
            self.clock.now += seconds
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                await item()
                continue
            yield f"data: {json.dumps(item)}\n\n"
        yield "data: [DONE]\n\n"


def serve(qwen: FakeTransport, **client_attrs) -> TestClient:
    backend = QwenClient(qwen)
    for name, value in client_attrs.items():
        setattr(backend, name, value)
    return TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090")


def last_timing(http: TestClient) -> dict:
    return http.get("/ui/api/requests").json()["requests"][0]["timing"]


def chat(http: TestClient, *, stream: bool, **body):
    body = {"messages": [{"role": "user", "content": "hi"}], "stream": stream, **body}
    response = http.post("/v1/chat/completions", json=body)
    assert response.status_code == 200, response.text
    return response


SPLIT = [(1.5, created()), (0.5, think("abc")), (2.0, think("de")), (4.0, answer("Hel")), (1.0, answer("lo")),
         (0.25, USAGE)]


def assert_split(got: dict) -> None:
    # sent at 0; first chunk 1.5; reasoning from 2.0; answer from 8.0; stream over at 9.25
    assert (got["first_byte_ms"], got["thinking_ms"], got["answer_ms"]) == (1500, 6000, 1250)
    assert (got["reasoning_chars"], got["answer_chars"], got["attempts"], got["retry_ms"]) == (5, 5, 1, 0)
    assert got["captcha_ms"] == 0 and got["queued_ms"] == 0 and isinstance(got["total_ms"], int)


def test_streamed_reasoning_then_content_is_split(clock):
    qwen = TimedQwen(clock, SPLIT)
    with serve(qwen) as http:
        text = chat(http, stream=True, model="qwen4-max-thinking").text
        got = last_timing(http)
    assert '"reasoning_content": "abc"' in text
    assert_split(got)


def test_non_streaming_request_gets_the_same_split(clock):
    qwen = TimedQwen(clock, SPLIT)
    with serve(qwen) as http:
        assert chat(http, stream=False).json()["choices"][0]["message"]["content"] == "Hello"
        got = last_timing(http)
    assert_split(got)


def test_a_reply_without_reasoning_has_no_thinking_time(clock):
    qwen = TimedQwen(clock, [(3.0, created()), (1.0, answer("hi")), (2.0, answer(" there"))])
    with serve(qwen) as http:
        chat(http, stream=True)
        got = last_timing(http)
    assert (got["first_byte_ms"], got["thinking_ms"], got["answer_ms"]) == (3000, 0, 2000)
    assert (got["reasoning_chars"], got["answer_chars"]) == (0, 8)


CALL_TEXT = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "weather"}}]})
NATIVE = delta(function_call={"name": "lookup", "arguments": json.dumps({"q": "weather"})})


@pytest.mark.parametrize("calls", [
    [(2.0, answer(CALL_TEXT[:20])), (3.0, answer(CALL_TEXT[20:]))],  # the call written as text
    [(2.0, NATIVE), (3.0, delta())],                                  # Qwen's own function_call
], ids=["text", "native"])
def test_a_tool_call_only_reply_times_the_call_as_the_answer(clock, calls):
    qwen = TimedQwen(clock, [(1.0, created()), (1.0, think("plan")), *calls])
    with serve(qwen) as http:
        out = chat(http, stream=True, tools=[LOOKUP]).text
        got = last_timing(http)
    assert '"tool_calls"' in out and '"finish_reason": "tool_calls"' in out
    assert (got["first_byte_ms"], got["thinking_ms"], got["answer_ms"]) == (1000, 2000, 3000)
    assert got["tool_calls"] == 1


def test_a_retry_counts_attempts_and_retry_time_and_first_byte_is_the_answering_attempts(clock):
    qwen = TimedQwen(
        clock,
        [(1.0, created()), (1.0, RateLimited("429"))],      # a first chunk, then the 429: 2 s lost
        [(0.75, created()), (0.25, answer("ok"))],
    )
    with serve(qwen, retry_delay=0.0) as http:
        chat(http, stream=False)
        got = last_timing(http)
    assert len(qwen.called("stream")) == 2
    assert (got["attempts"], got["retry_ms"], got["first_byte_ms"], got["answer_ms"]) == (2, 2000, 750, 0)


def test_image_generation_time_is_the_answer(clock):
    url = "https://cdn.qwen/img.png"
    qwen = TimedQwen(clock, [(1.0, created()), (2.0, delta(phase="image_gen", status="typing", content="")),
                             (5.0, delta(phase="image_gen", status="typing", content=url)),
                             (1.0, delta(phase="image_gen", status="finished"))])
    with serve(qwen) as http:
        assert http.post("/v1/images/generations", json={"prompt": "a cat"}).json()["data"] == [{"url": url}]
        got = last_timing(http)
    assert (got["first_byte_ms"], got["thinking_ms"], got["answer_ms"]) == (1000, 0, 6000)


def test_video_polling_counts_as_answer_time(clock, monkeypatch):
    monkeypatch.setattr(QwenClient, "video_poll_interval", 0.0)
    polls = []

    def poll(payload, token):
        clock.now += 30.0
        polls.append(1)
        status = "success" if len(polls) == 2 else "running"
        return {"success": True, "data": {"task_status": status, "content": VIDEO if status == "success" else ""}}

    task = delta(phase="video_gen", status="typing", content="", extra={"wanx": {"task_id": TASK}})
    qwen = TimedQwen(clock, [(1.0, created()), (2.0, task)], on_poll=poll)
    with serve(qwen) as http:
        assert http.post("/v1/videos/generations", json={"prompt": "a leaf"}).json()["data"] == [{"url": VIDEO}]
        got = last_timing(http)
    assert (got["first_byte_ms"], got["answer_ms"]) == (1000, 60000)


# ---------------------------------------------------------------------------
# Waiting: pacing and captchas


def paced(monkeypatch) -> Clock:
    turns = Clock()

    async def fast_sleep(seconds: float) -> None:
        turns.now += seconds

    monkeypatch.setattr(TURNS, "_fixed_interval", 1.0)
    monkeypatch.setattr(TURNS, "clock", turns)
    monkeypatch.setattr(TURNS, "sleep", fast_sleep)
    return turns


def test_the_pacing_wait_lands_in_queued_ms(clock, monkeypatch):
    paced(monkeypatch)
    qwen = TimedQwen(clock, [(0.0, RateLimited("429"))], [(1.0, answer("ok"))])
    with serve(qwen, retry_delay=0.0) as http:
        chat(http, stream=False)
        summary = http.get("/ui/api/requests").json()["requests"][0]
    assert summary["timing"]["queued_ms"] == summary["queued_ms"] == 1000  # the re-send waited one interval


def test_the_wait_of_a_re_run_after_a_401_is_added_not_replaced(clock, monkeypatch):
    turns = paced(monkeypatch)
    monkeypatch.setattr(TURNS, "_last_start", turns.now)  # a send just went out: the first send waits 1 s too
    old, new = jwt(tag="old"), jwt(tag="new")
    qwen = TimedQwen(clock, [(0.5, AuthError("Qwen refused the token (HTTP 401)", status=401))],
                     [(1.0, answer("fresh"))], refresh={"refresh-1": TokenPair(new)}, logged_in=False)
    with serve(qwen) as http:
        http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {old}|refresh-1"},
                  json={"messages": [{"role": "user", "content": "hi"}]})
        summary = http.get("/ui/api/requests").json()["requests"][0]
    assert summary["status"] == 200 and len(qwen.called("stream")) == 2
    assert summary["queued_ms"] == summary["timing"]["queued_ms"] == 2000
    assert summary["timing"]["attempts"] == 2 and summary["timing"]["retry_ms"] == 500


class CaptchaPage:
    """The captcha DOM check: shows a slider for two checks, then none; every check moves the clock 5 s."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.script = ["slider", "slider", None]

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        if expression != captcha._VISIBLE_JS:  # the tab read and the hard-block check: nothing to report
            return None
        self.clock.now += 5.0
        return self.script.pop(0) if len(self.script) > 1 else self.script[0]


@pytest.fixture
def quiet_captcha(monkeypatch):
    monkeypatch.setattr(captcha, "_POLL", 0.001)
    monkeypatch.setattr(captcha, "CAPTCHA", CaptchaState())
    notify.set_sound(False)
    notify.set_focus(False)
    yield
    notify.set_sound(None)
    notify.set_focus(None)


def test_a_captcha_wait_lands_in_captcha_ms(clock, quiet_captcha):
    async def solve() -> None:  # the browser transport parks the stream behind a captcha like this
        await captcha.wait_for_human(CaptchaPage(clock), timeout=30)

    qwen = TimedQwen(clock, [(1.0, created()), (0.0, solve), (2.0, answer("ok"))])
    with serve(qwen) as http:
        chat(http, stream=True)
        got = last_timing(http)
    assert got["captcha_ms"] == 15000
    assert got["first_byte_ms"] == 1000 and got["answer_ms"] == 0


async def test_a_captcha_outside_a_request_is_not_counted_anywhere(clock, quiet_captcha):
    await captcha.wait_for_human(CaptchaPage(clock), timeout=30)
    assert timing.CURRENT.get() is None


# ---------------------------------------------------------------------------
# Where it shows: the log line, /health, the summary


def summary_with(**stamps) -> eventlog.RequestSummary:
    summary = eventlog.RequestSummary("abc", "t", "/v1/chat/completions", model="qwen4-max", model_used="qwen4-max",
                                      project="rt_sp", duration_ms=35200)
    summary.timing = timing.Timing(**stamps)
    return summary


def test_the_log_line_format(clock):
    line = eventlog.timing_line(summary_with(attempts=1, sent=0.0, first_byte=0.8, thought=4.1, answered=22.8,
                                             ended=35.2))
    assert line == ("timing qwen4-max@rt_sp: total 35.2s = wait 0.0 + first byte 0.8 + waiting 3.3 + thinking 18.7 "
                    "+ answer 12.4 + other 0.0 (attempts 1, captcha 0.0)")
    retried = summary_with(attempts=2, queued=1.0, retry=3.25, captcha=12.0, sent=10.0, first_byte=11.0, answered=11.0,
                           ended=20.0)
    retried.project = None
    # other = what no phase covers (chat creation, the readiness gate, a captcha on chats/new): 35.2 - 14.25
    assert eventlog.timing_line(retried) == ("timing qwen4-max: total 35.2s = wait 1.0 + retry 3.2 + first byte 1.0 "
                                             "+ waiting 0.0 + thinking 0.0 + answer 9.0 + other 20.9 (attempts 2, "
                                             "captcha 12.0)")
    staged = summary_with(attempts=1, upload=2.5, uploads=3, began=1.0, sent=1.5, first_byte=2.0, thought=12.0,
                          answered=12.0, ended=20.0)
    # upload and setup join the sum; other stays the true remainder: 35.2 - (2.5 + 0.5 + 0.5 + 10.0 + 8.0)
    assert eventlog.timing_line(staged) == ("timing qwen4-max@rt_sp: total 35.2s = wait 0.0 + upload 2.5 + setup 0.5 "
                                            "+ first byte 0.5 + waiting 10.0 + thinking 0.0 + answer 8.0 + other 13.7 "
                                            "(attempts 1, uploads 3, captcha 0.0)")
    quick = summary_with(attempts=1, began=1.0, sent=1.04, first_byte=2.0, answered=2.0, ended=3.0)
    assert "wait 0.0 + first byte 1.0 +" in eventlog.timing_line(quick)  # setup under 0.05 s is left out of the line
    short = summary_with(attempts=1, sent=0.0, first_byte=30.0, answered=30.0, ended=40.0)
    assert "+ answer 10.0 + other 0.0 (" in eventlog.timing_line(short)   # never negative, as on the page
    assert eventlog.timing_line(summary_with()) is None  # nothing was sent to Qwen


def test_one_timing_line_is_logged_per_chat_request(clock, caplog):
    caplog.set_level(logging.INFO, logger="qwen_proxy.server.eventlog")
    qwen = TimedQwen(clock, SPLIT, json_routes={("GET", "/api/v2/models/"): {"success": True, "data": {"data": []}}})
    with serve(qwen) as http:
        chat(http, stream=True)
        http.get("/v1/models")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("timing ")]
    assert len(lines) == 1 and "= wait 0.0 + first byte 1.5 + waiting 0.5 + thinking 6.0 + answer 1.2" in lines[0]
    assert lines[0].startswith("timing qwen4-max: total ") and lines[0].endswith("(attempts 1, captcha 0.0, mode Auto)")


def test_health_has_medians_of_the_last_50_chat_requests(clock):
    def add(total, first_byte, waiting, thinking, answer, queued, setup, upload):
        thought = first_byte + waiting
        summary = summary_with(attempts=1, queued=queued, upload=upload, uploads=1 if upload else 0, began=-setup,
                               sent=0.0, first_byte=first_byte, thought=thought, answered=thought + thinking,
                               ended=thought + thinking + answer)
        summary.duration_ms = total
        eventlog.REQUESTS.add(summary)

    for _ in range(10):
        add(999_000, 99.0, 99.0, 99.0, 99.0, 9.0, 9.0, 9.0)  # older than the last 50: left out
    for n in range(50):
        add(1000 + n, 1.0 + n / 10, 4.0 if n % 2 else 6.0, 2.0, 3.0 if n % 2 else 5.0, 0.0, 0.25,
            0.5 if n < 30 else 0.0)
    eventlog.REQUESTS.add(eventlog.RequestSummary("models", "t", "/v1/models"))  # not a chat request
    with serve(TimedQwen(clock)) as http:
        health = http.get("/health").json()["timing"]
    # medians of 1000..1049, 1.0..5.9 s, half 4 s / half 6 s, 2 s, half 3 s / half 5 s, 0, 0.25 s, 30 of 50 at 0.5 s
    assert health == {"requests": 50, "total": 1024, "first_byte": 3450, "waiting": 5000, "thinking": 2000,
                      "answer": 4000, "wait": 0, "setup": 250, "upload": 500}


NO_TIMING = {"requests": 0, "total": None, "first_byte": None, "waiting": None, "thinking": None, "answer": None,
             "wait": None, "setup": None, "upload": None}


def test_health_timing_before_any_chat(clock):
    with serve(TimedQwen(clock)) as http:
        health = http.get("/health").json()["timing"]
    assert health == NO_TIMING


def test_health_timing_keeps_its_keys_when_reading_it_fails(clock, monkeypatch):
    def broken() -> dict:
        raise RuntimeError("boom")

    monkeypatch.setattr(eventlog, "timing_health", broken)
    with serve(TimedQwen(clock)) as http:
        health = http.get("/health").json()
    assert health["status"] == "ok" and health["timing"] == NO_TIMING


def test_the_summary_and_the_log_never_contain_text(clock, caplog):
    caplog.set_level(logging.DEBUG)
    qwen = TimedQwen(clock, [(1.0, created()), (1.0, think("MAGENTA reasoning")),
                             (1.0, answer("TURQUOISE " + CALL_TEXT.replace("weather", "OCHRE")))])
    with serve(qwen) as http:
        chat(http, stream=True, tools=[LOOKUP], messages=[{"role": "user", "content": "VERMILION question"}])
        summary = http.get("/ui/api/requests").json()["requests"][0]
    timing_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("timing ")]
    dumped = json.dumps(summary) + "\n".join(timing_lines)
    assert len(timing_lines) == 1
    for word in ("MAGENTA", "TURQUOISE", "OCHRE", "VERMILION"):
        assert word not in dumped
    assert set(summary["timing"]) == {"total_ms", "queued_ms", "retry_ms", "first_byte_ms", "thinking_ms",
                                      "answer_ms", "captcha_ms", "attempts", "reasoning_chars", "answer_chars",
                                      "tool_calls", "finish_reason", "thinking_mode", "rollover_ms", "waiting_ms",
                                      "setup_ms", "upload_ms", "uploads", "bytes", "empty_chunks",
                                      "alternative_chunks", "stalls"}
    assert summary["timing"].pop("thinking_mode") == "Auto"  # the one string: a fixed name, never text
    assert summary["timing"].pop("finish_reason") is None  # the web route has none
    assert all(type(value) is int for value in summary["timing"].values())
    assert summary["timing"]["reasoning_chars"] == len("MAGENTA reasoning")


# ---------------------------------------------------------------------------
# The silent wait, setup and uploads (waiting_ms, setup_ms, upload_ms, uploads)


def summary_chunk(text: str) -> dict:
    """The web route's reasoning: a thinking summary, sent only after a stretch of hidden thinking."""
    return delta(phase="thinking_summary", extra={"summary_thought": {"content": [text]}})


class SlowCreate(TimedQwen):
    """Creating a chat takes ``create_seconds`` on the fake clock."""

    def __init__(self, clock: FakeClock, *replies, create_seconds: float = 0.5, **kwargs) -> None:
        super().__init__(clock, *replies, **kwargs)
        self.create_seconds = create_seconds

    async def create_chat(self, **kwargs) -> str:
        self.clock.now += self.create_seconds
        return await super().create_chat(**kwargs)


def phases(got: dict) -> tuple:
    return tuple(got[k] for k in ("setup_ms", "first_byte_ms", "waiting_ms", "thinking_ms", "answer_ms"))


def test_a_silent_gap_before_the_reasoning_is_waiting_time(clock):
    qwen = SlowCreate(clock, [(0.8, created()), (10.0, summary_chunk("plan")), (3.0, answer("Hel")),
                              (1.0, answer("lo"))])
    with serve(qwen) as http:
        chat(http, stream=True)
        got = last_timing(http)
    # created at 0.5 (chat creation), sent; response.created at 1.3; summary at 11.3; answer 14.3 -> 15.3
    assert phases(got) == (500, 800, 10000, 3000, 1000)
    assert (got["reasoning_chars"], got["uploads"], got["upload_ms"]) == (4, 0, 0)


def test_a_silent_gap_then_an_answer_without_reasoning(clock):
    qwen = TimedQwen(clock, [(0.8, created()), (5.0, answer("hi")), (1.0, answer("!"))])
    with serve(qwen) as http:
        chat(http, stream=True)
        got = last_timing(http)
    assert phases(got) == (0, 800, 5000, 0, 1000)


def test_reasoning_arriving_with_the_first_answer_chunk_leaves_its_silence_in_waiting(clock):
    # Qwen's summary and the first answer chunk in the same drain: no time between them on the clock.
    qwen = TimedQwen(clock, [(0.8, created()), (9.0, summary_chunk("thought hard")), (0.0, answer("Hi")),
                             (2.0, answer(" there"))])
    with serve(qwen) as http:
        chat(http, stream=True)
        got = last_timing(http)
    assert got["reasoning_chars"] == len("thought hard")
    assert phases(got) == (0, 800, 9000, 0, 2000)  # thinking never visibly streamed: its 9 s are waiting


def test_the_new_fields_belong_to_the_answering_attempt(clock):
    qwen = SlowCreate(
        clock,
        [(1.0, created()), (4.0, think("plan")), (1.0, RateLimited("429"))],  # 0.5 create + 6 s lost
        [(0.75, created()), (2.0, answer("ok"))],                           # the same chat: no setup
    )
    with serve(qwen, retry_delay=0.0) as http:
        chat(http, stream=False)
        got = last_timing(http)
    assert (got["attempts"], got["retry_ms"], got["reasoning_chars"]) == (2, 6500, 0)
    assert phases(got) == (0, 750, 2000, 0, 0)


IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
IMAGES = [{"role": "user", "content": [{"type": "text", "text": "two pictures"}, IMAGE,
                                       {"type": "image_url", "image_url": {"url": "https://example.com/b.png"}}]}]


def slow_upload(clock: FakeClock, seconds: float, seen: list):
    async def upload(source, *, token=None):
        clock.now += seconds
        seen.append(source.filename or source.url)
        return {"id": f"file-{len(seen)}", "name": f"f{len(seen)}", "url": f"https://oss.example/f{len(seen)}"}

    return upload


def test_uploads_are_counted_and_timed_outside_every_other_phase(clock):
    seen: list = []
    big = "x" * 30_001
    messages = [*IMAGES, {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": big}]
    qwen = SlowCreate(clock, [(0.5, created()), (1.0, answer("ok"))])
    with serve(qwen, upload=slow_upload(clock, 1.5, seen)) as http:
        chat(http, stream=False, tools=[LOOKUP], messages=messages)
        got = last_timing(http)
    assert seen == ["tool-result-c1.txt", "data:image/png;base64,iVBORw0KGgo=", "https://example.com/b.png"]
    assert (got["uploads"], got["upload_ms"]) == (3, 4500)
    assert phases(got) == (500, 500, 1000, 0, 0)  # the uploads are in none of these


def test_the_uploads_of_a_re_run_after_a_401_are_not_retry_time(clock):
    seen: list = []
    old, new = jwt(tag="old"), jwt(tag="new")
    qwen = TimedQwen(clock, [(0.5, AuthError("Qwen refused the token (HTTP 401)", status=401))],
                     [(1.0, answer("fresh"))], refresh={"refresh-1": TokenPair(new)}, logged_in=False)
    with serve(qwen, upload=slow_upload(clock, 2.0, seen)) as http:
        response = http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {old}|refresh-1"},
                             json={"messages": IMAGES})
        got = http.get("/ui/api/requests").json()["requests"][0]["timing"]
    assert response.status_code == 200 and len(qwen.called("stream")) == 2
    assert (got["attempts"], got["retry_ms"], got["uploads"], got["upload_ms"]) == (2, 500, 4, 8000)


def test_the_phases_and_other_add_up_to_the_total(clock):
    t = timing.Timing()
    start = clock.now
    clock.now += 2.0
    t.uploaded(clock.now - 2.0)           # one upload, 2 s
    t.attempt()
    clock.now += 0.5                      # chat creation
    t.send("Auto")
    clock.now += 0.8
    t.chunk([])                           # response.created
    clock.now += 9.7
    t.chunk([ReasoningEvent("summary"), ContentEvent("Hi")])
    clock.now += 2.0
    t.end()
    clock.now += 0.25                     # the last body message
    total = round((clock.now - start) * 1000)
    got = t.as_dict(total)
    keys = ("queued_ms", "retry_ms", "rollover_ms", "upload_ms", "setup_ms", "first_byte_ms", "waiting_ms",
            "thinking_ms", "answer_ms")
    assert [got[k] for k in keys] == [0, 0, 0, 2000, 500, 800, 9700, 0, 2000]
    assert total - sum(got[k] for k in keys) == 250
    summary = summary_with()
    summary.timing, summary.duration_ms = t, total
    assert eventlog.timing_line(summary).endswith("+ answer 2.0 + other 0.2 (attempts 1, uploads 1, captcha 0.0, "
                                                  "mode Auto)")


def test_re_uploads_for_a_new_chat_after_a_refusal_are_upload_time_not_retry_time(clock):
    seen: list = []
    set_settings(Settings(fallback_models="qwen3.7-max", refusal_undo=False))
    qwen = TimedQwen(clock, [(0.5, created()), (1.0, answer("one"))],
                     [(0.5, created()), (1.0, answer("I'm sorry, but I can't help with that."))],
                     [(0.25, created()), (1.0, answer("Sure."))])
    with serve(qwen, upload=slow_upload(clock, 1.5, seen)) as http:
        chat(http, stream=False, messages=IMAGES)
        # A follow-up sends only its new message; refused, it moves to a new chat with the whole history.
        history = [*IMAGES, {"role": "assistant", "content": "one"}, {"role": "user", "content": "more"}]
        assert chat(http, stream=False, messages=history).json()["choices"][0]["message"]["content"] == "Sure."
        got = last_timing(http)
    assert len(seen) == 4 and len(qwen.called("create_chat")) == 2
    assert (got["attempts"], got["retry_ms"], got["uploads"], got["upload_ms"]) == (2, 1500, 2, 3000)


# ---------------------------------------------------------------------------
# A failed attempt's time is retry time, once: never also its stamps' phases (review of 2026-12-18)


PHASES = ("queued_ms", "retry_ms", "rollover_ms", "upload_ms", "setup_ms", "first_byte_ms", "waiting_ms",
          "thinking_ms", "answer_ms")
STAMPED = ("setup_ms", "first_byte_ms", "waiting_ms", "thinking_ms", "answer_ms")


def failing_upload(clock: FakeClock, seconds: float, seen: list, works: int):
    """Like :func:`slow_upload`, but every upload after the first ``works`` takes ``seconds`` and raises."""
    good = slow_upload(clock, seconds, seen)

    async def upload(source, *, token=None):
        if len(seen) >= works:
            clock.now += seconds
            raise QwenError("the upload failed")
        return await good(source, token=token)

    return upload


def posted(http: TestClient, clock: FakeClock, body: dict, **kwargs) -> tuple:
    """The response, its request's timing, and the fake-clock ms the request took: the phases must fit in those."""
    start = clock.now
    response = http.post("/v1/chat/completions", json=body, **kwargs)
    elapsed = round((clock.now - start) * 1000)
    return response, http.get("/ui/api/requests").json()["requests"][0]["timing"], elapsed


def assert_fits(got: dict, elapsed: int) -> None:
    assert all(got[k] >= 0 for k in PHASES), got
    assert sum(got[k] for k in PHASES) <= elapsed, {k: got[k] for k in PHASES}


def test_a_refused_follow_up_whose_re_upload_fails_counts_the_refused_attempt_once(clock):
    seen: list = []
    set_settings(Settings(fallback_models="qwen3.7-max", refusal_undo=False))
    qwen = TimedQwen(clock, [(0.5, created()), (1.0, answer("one"))],
                     [(0.5, created()), (1.0, answer("I'm sorry, but I can't help with that."))])
    with serve(qwen, upload=failing_upload(clock, 1.5, seen, works=2)) as http:
        chat(http, stream=False, messages=IMAGES)
        history = [*IMAGES, {"role": "assistant", "content": "one"}, {"role": "user", "content": "more"}]
        response, got, elapsed = posted(http, clock, {"messages": history, "stream": False})
    assert response.status_code == 502 and len(seen) == 2  # the failed upload is not in seen
    # the refused attempt (1.5 s) is retry; the failed re-upload (1.5 s) is upload; no phase counts either again
    assert (got["retry_ms"], got["upload_ms"], elapsed) == (1500, 1500, 3000)
    assert [got[k] for k in STAMPED] == [0] * 5
    assert_fits(got, elapsed)


def test_a_re_run_after_a_401_that_fails_before_its_attempt_counts_the_first_attempt_once(clock):
    seen: list = []
    old, new = jwt(tag="old"), jwt(tag="new")
    qwen = TimedQwen(clock, [(0.5, created()), (0.5, AuthError("Qwen refused the token (HTTP 401)", status=401))],
                     refresh={"refresh-1": TokenPair(new)}, logged_in=False)
    with serve(qwen, upload=failing_upload(clock, 1.5, seen, works=2)) as http:
        response, got, elapsed = posted(http, clock, {"messages": IMAGES},
                                        headers={"Authorization": f"Bearer {old}|refresh-1"})
    assert response.status_code == 502 and len(qwen.called("stream")) == 1 and len(seen) == 2
    assert (got["attempts"], got["retry_ms"], got["upload_ms"], elapsed) == (1, 1000, 4500, 5500)
    assert [got[k] for k in STAMPED] == [0] * 5
    assert_fits(got, elapsed)


def test_a_request_that_fails_on_its_only_attempt_keeps_that_attempts_phases(clock):
    qwen = TimedQwen(clock, [(0.5, created()), (1.0, QwenError("Qwen broke", status=500))])
    with serve(qwen) as http:
        response, got, elapsed = posted(http, clock, {"messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 502 and len(qwen.called("stream")) == 1
    # nothing came after it, so its stamps are the request's: first byte, then a silent wait until it broke
    assert (got["attempts"], got["retry_ms"], got["first_byte_ms"], got["waiting_ms"]) == (1, 0, 500, 1000)
    assert sum(got[k] for k in PHASES) == elapsed == 1500


# Timing's public calls in random orders: the caller's contract (stamps inside an open attempt, uploads and
# rollovers outside one), cut off anywhere, as when a request ends on an error.

EVENTS = ([], [ReasoningEvent("r")], [ContentEvent("c")], [ReasoningEvent("r"), ContentEvent("c")])


def random_run(rng, clock: FakeClock) -> tuple[timing.Timing, float, float | None, float]:
    """One request's calls; returns the timing, the retry the attempts that did not answer should have, when the
    attempt still open began (None: none is) and the request's start."""
    t, start = timing.Timing(), clock.now
    retry, began, sent = 0.0, None, False
    for _ in range(rng.randint(0, 30)):
        clock.now += rng.choice((0.0, 0.25, 0.5, 1.0, 2.0))
        if began is None:
            step = rng.choice(("queue", "upload", "rollover", "failed", "attempt", "attempt", "captcha", "idle"))
        else:
            step = rng.choice(("send", "chunk", "chunk", "end", "failed", "attempt", "captcha", "idle"))
        if step == "queue":
            seconds = rng.choice((0.25, 1.0))
            clock.now += seconds
            t.queued += seconds
        elif step == "upload":
            started = clock.now
            clock.now += rng.choice((0.0, 0.5, 1.5))
            t.uploaded(started)
        elif step == "rollover":
            seconds = rng.choice((0.5, 3.0))
            clock.now += seconds
            t.rollover += seconds
        elif step == "failed":
            if began is not None:
                retry += clock.now - began
            t.failed()
            began = None
        elif step == "attempt":
            if began is not None:  # a route that raised without closing its attempt, then another route's attempt
                retry += clock.now - began
            t.attempt()
            began, sent = clock.now, False
        elif step == "captcha":
            token = timing.CURRENT.set(t)
            timing.note_captcha(clock.now - 4.0)  # inside whichever phase it interrupted: in none of the sum
            timing.CURRENT.reset(token)
        elif step == "send" and not sent:
            t.send(rng.choice(("Auto", "Fast", None)))
            sent = True
        elif step == "chunk" and sent:
            t.chunk(rng.choice(EVENTS), rng.random() < 0.2)
        elif step == "end" and sent:
            t.end()
    clock.now += rng.choice((0.0, 0.25))  # the end of the response
    return t, retry, began, start


def test_random_call_orders_never_count_time_twice(clock):
    rng = random.Random(20261218)
    for _ in range(5000):
        t, retry, began, start = random_run(rng, clock)
        total = round((clock.now - start) * 1000)
        got = t.as_dict(total)
        assert all(got[k] >= 0 for k in PHASES), got
        assert sum(got[k] for k in PHASES) <= total, (got, total)
        assert got["retry_ms"] == round(retry * 1000)
        own = [got[k] for k in STAMPED]
        if began is None:
            assert own == [0] * 5, got  # a closed attempt's time is all in retry
        else:
            assert sum(own) <= round((clock.now - began) * 1000), got  # the open attempt's phases are its own time
