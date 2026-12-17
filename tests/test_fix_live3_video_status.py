"""Live test 3: GET /api/v1/tasks/status/{id} answers a FLAT object, and a paid video is polled until the timeout.

The fixture holds the four real answers of one t2v task (running, running, running with the watermark
message, success), so the old ``answer["data"]`` reading, which gave up after 3 polls, fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ErrorEvent, MediaDoneEvent, MediaEvent
from qwen_proxy.errors import UpstreamTimeout
from qwen_proxy.settings import get_settings

LIVE = Path(__file__).parent / "fixtures" / "live"
COMPLETIONS = "/api/v2/chat/completions"
CAPTURED_TASK = "zds_73111fe7b2d055169d32a53e5a65d2fc"  # the task id inside t2v_task_processing.sse
STATUS = ("GET", f"/api/v1/tasks/status/{CAPTURED_TASK}")
POLLS = json.loads((LIVE / "t2v_task_status_polls.json").read_text(encoding="utf-8"))["polls"]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(QwenClient, "video_poll_interval", 0.0)


def t2v() -> ChatRequest:
    return ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "a leaf falling"}], chat_type="t2v")


def transport(answers) -> FakeTransport:
    it = iter(answers)
    stream = (LIVE / "t2v_task_processing.sse").read_text(encoding="utf-8")
    return FakeTransport(streams={COMPLETIONS: [stream]}, json_routes={STATUS: lambda payload, token: next(it)})


def polls(t: FakeTransport) -> int:
    return sum(c["path"] == STATUS[1] for c in t.called("fetch_json"))


def test_the_fixture_is_the_real_flat_sequence():
    states = [(p["answer"]["task_status"], p["answer"]["message"]) for p in POLLS]
    assert [s for s, _ in states] == ["running", "running", "running", "success"]
    assert "watermark" in states[2][1]
    assert all("data" not in p["answer"] for p in POLLS)
    assert POLLS[3]["answer"]["content"].endswith(".mp4?key=[JWT-REDACTED]")


async def test_real_flat_status_answers_give_the_video():
    t = transport([p["answer"] for p in POLLS])
    events = await collect(QwenClient(t).create_chat(t2v()))
    url = POLLS[3]["answer"]["content"]
    assert MediaEvent(url, "video") in events and MediaDoneEvent("video") in events
    assert not any(isinstance(e, ErrorEvent) for e in events)
    assert polls(t) == 4 and len(t.called("stream")) == 1


async def test_data_wrapped_status_still_works():
    t = transport([{"success": True, "data": {"task_status": "running"}},
                   {"success": True, "data": {"task_status": "success", "content": "https://cdn/x.mp4"}}])
    events = await collect(QwenClient(t).create_chat(t2v()))
    assert MediaEvent("https://cdn/x.mp4", "video") in events


@pytest.mark.parametrize("odd", [
    {"success": False, "status": 500, "raw": "busy"},       # unreadable
    {"chat_type": "t2v", "task_status": "queued_by_new_name", "content": ""},  # unknown status
    {"chat_type": "t2v", "task_status": "success", "content": ""},  # success, URL not there yet
    {},
])
async def test_unreadable_or_unknown_status_keeps_polling_well_past_three(odd):
    t = transport([odd] * 6 + [POLLS[3]["answer"]])
    events = await collect(QwenClient(t).create_chat(t2v()))
    assert [e.url for e in events if isinstance(e, MediaEvent)] == [POLLS[3]["answer"]["content"]]
    assert polls(t) == 7


async def test_unreadable_until_the_deadline_is_a_timeout_not_a_502(monkeypatch):
    monkeypatch.setattr(get_settings(), "video_timeout", 0.05)
    t = FakeTransport(streams={COMPLETIONS: [(LIVE / "t2v_task_processing.sse").read_text(encoding="utf-8")]},
                      json_routes={STATUS: {"success": False, "status": 500, "raw": "busy"}})
    monkeypatch.setattr(QwenClient, "video_poll_interval", 0.01)
    events = await collect(QwenClient(t).create_chat(t2v()))
    error = events[-1]
    assert isinstance(error, ErrorEvent) and isinstance(error.error, UpstreamTimeout)
    assert CAPTURED_TASK in error.error.message and "do not resend" in error.error.message
    assert polls(t) > 3
