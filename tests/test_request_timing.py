"""Per-request timing (qwen_proxy.timing): measured at the decoder in QwenClient, kept on the dashboard's request
summary, logged at INFO and summarised in /health. Upstream time runs on a fake clock that the fake transport moves."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from fakes import Call, FakeTransport
from qwen_proxy import captcha, notify, timing
from qwen_proxy.captcha import CaptchaState
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import AuthError, RateLimited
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
    line = eventlog.timing_line(summary_with(attempts=1, sent=0.0, first_byte=4.1, thought=4.1, answered=22.8,
                                             ended=35.2))
    assert line == ("timing qwen4-max@rt_sp: total 35.2s = wait 0.0 + first byte 4.1 + thinking 18.7 + answer 12.4 "
                    "+ other 0.0 (attempts 1, captcha 0.0)")
    retried = summary_with(attempts=2, queued=1.0, retry=3.25, captcha=12.0, sent=10.0, first_byte=11.0, answered=11.0,
                           ended=20.0)
    retried.project = None
    # other = what no phase covers (chat creation, the readiness gate, a captcha on chats/new): 35.2 - 14.25
    assert eventlog.timing_line(retried) == ("timing qwen4-max: total 35.2s = wait 1.0 + retry 3.2 + first byte 1.0 "
                                             "+ thinking 0.0 + answer 9.0 + other 20.9 (attempts 2, captcha 12.0)")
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
    assert len(lines) == 1 and "= wait 0.0 + first byte 1.5 + thinking 6.0 + answer 1.2" in lines[0]
    assert lines[0].startswith("timing qwen4-max: total ") and lines[0].endswith("(attempts 1, captcha 0.0, mode Auto)")


def test_health_has_medians_of_the_last_50_chat_requests(clock):
    def add(total, first_byte, thinking, answer, queued):
        summary = summary_with(attempts=1, queued=queued, sent=0.0, first_byte=first_byte, thought=first_byte,
                               answered=first_byte + thinking, ended=first_byte + thinking + answer)
        summary.duration_ms = total
        eventlog.REQUESTS.add(summary)

    for _ in range(10):
        add(999_000, 99.0, 99.0, 99.0, 9.0)  # older than the last 50: left out
    for n in range(50):
        add(1000 + n, 1.0 + n / 10, 2.0, 3.0 if n % 2 else 5.0, 0.0)
    eventlog.REQUESTS.add(eventlog.RequestSummary("models", "t", "/v1/models"))  # not a chat request
    with serve(TimedQwen(clock)) as http:
        health = http.get("/health").json()["timing"]
    # medians of 1000..1049, 1.0..5.9 s, 2 s, half 3 s / half 5 s
    assert health == {"requests": 50, "total": 1024, "first_byte": 3450, "thinking": 2000, "answer": 4000, "wait": 0}


def test_health_timing_before_any_chat(clock):
    with serve(TimedQwen(clock)) as http:
        health = http.get("/health").json()["timing"]
    assert health == {"requests": 0, "total": None, "first_byte": None, "thinking": None, "answer": None, "wait": None}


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
                                      "tool_calls", "finish_reason", "thinking_mode", "rollover_ms"}
    assert summary["timing"].pop("thinking_mode") == "Auto"  # the one string: a fixed name, never text
    assert summary["timing"].pop("finish_reason") is None  # the web route has none
    assert all(type(value) is int for value in summary["timing"].values())
    assert summary["timing"]["reasoning_chars"] == len("MAGENTA reasoning")
