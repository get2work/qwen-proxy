"""The timing fields added for the web route (waiting_ms, setup_ms, upload_ms, uploads) on the Qwen Code route, whose
code/router.py stamps the same Timing: attempt() and send() back to back (setup 0), no uploads, and its raw
reasoning streams, so waiting is only the gateway's own gap before the first reasoning or answer."""

from __future__ import annotations

import pytest

from code_fakes import TOOL_EVENTS, sse_bytes, stream_of
from test_code_empty import empty_raw
from test_code_wiring import USER, code, fake, last_row, post, web_backend  # noqa: F401
from qwen_proxy import timing
from qwen_proxy.client import QwenClient
from qwen_proxy.code import router
from qwen_proxy.errors import QwenError
from qwen_proxy.settings import get_settings
from test_request_timing import STAMPED, FakeClock, TimedQwen, failing_upload, slow_upload

PHASES = ("queued_ms", "retry_ms", "rollover_ms", "upload_ms", "setup_ms", "first_byte_ms", "waiting_ms",
          "thinking_ms", "answer_ms")


def test_the_code_routes_stamps_give_a_waiting_phase(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(timing, "clock", clock)
    stamps = timing.Timing()
    stamps.attempt()
    stamps.send("code budget 1024")
    watch = router._Watch(stamps)
    for seconds, delta in ((1.0, {"role": "assistant", "content": ""}), (2.0, {"reasoning_content": "hmm"}),
                           (3.0, {"content": "Hi"}), (1.0, {"content": "!"})):
        clock.now += seconds
        watch({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]})
    stamps.end()
    got = stamps.as_dict(7000)
    assert [got[k] for k in PHASES] == [0, 0, 0, 0, 0, 1000, 2000, 3000, 1000]
    assert got["uploads"] == 0


async def test_a_code_route_turn_has_no_setup_or_uploads_and_its_phases_fit_the_total(fake, code):
    get_settings().code_mode = "prefer"
    fake.chat = [stream_of(sse_bytes(TOOL_EVENTS))]
    reply = await post(web_backend(), {"model": "qwen4-max", "messages": USER, "stream": True})
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    got = last_row()["timing"]
    assert (got["setup_ms"], got["upload_ms"], got["uploads"]) == (0, 0, 0)
    assert got["waiting_ms"] >= 0 and sum(got[k] for k in PHASES) <= got["total_ms"]


class Ticking(FakeClock):
    """Every read moves the clock 1 s, so the Qwen Code route's stamps differ without a clock in the fake gateway."""

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


BIG_RESULT = [*USER, {"role": "assistant", "content": None, "tool_calls": [
    {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": "c1", "content": "x" * 30_001}]  # the web route uploads it


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("web_fails", ["before its attempt", "at its attempt"])
async def test_a_code_turn_that_goes_to_the_web_route_which_fails_too_counts_no_time_twice(fake, code, monkeypatch,
                                                                                           stream, web_fails):
    clock = Ticking()
    monkeypatch.setattr(timing, "clock", clock)
    get_settings().code_mode = "prefer"
    fake.chat = [stream_of(empty_raw()), stream_of(empty_raw("nothing at all"))]  # empty twice: on to the web
    seen: list = []
    if web_fails == "before its attempt":
        qwen, upload = TimedQwen(clock), failing_upload(clock, 1.5, seen, works=0)
    else:
        qwen, upload = TimedQwen(clock, [(0.5, QwenError("Qwen broke", status=500))]), slow_upload(clock, 1.5, seen)
    backend = QwenClient(qwen)
    backend.upload = upload
    start = clock.now
    reply = await post(backend, {"model": "qwen4-max", "messages": BIG_RESULT, "stream": stream})
    elapsed = round((clock.now - start) * 1000)
    row = last_row()
    got = row["timing"]
    assert len(fake.chat_bodies) == 2 and row["backend"] == "web"
    assert reply.status_code == (200 if stream else 502) and (not stream or b'"error"' in reply.content)
    assert got["retry_ms"] > 0 and got["upload_ms"] >= 1500
    assert all(got[k] >= 0 for k in PHASES) and sum(got[k] for k in PHASES) <= elapsed, got
    if web_fails == "before its attempt":
        # Qwen Code's two attempts are retry time; the web route never began one, so no phase has stamps
        assert got["attempts"] == 2 and [got[k] for k in STAMPED] == [0] * 5, got
    else:
        assert got["attempts"] == 3 and len(qwen.called("stream")) == 1
