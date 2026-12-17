"""Live-test fixes: images that arrive as one finished chunk, and video tasks that must be polled.

Fixtures are real, redacted SSE captures from chat.qwen.ai (``tests/fixtures/live``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import (
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    MediaDoneEvent,
    MediaEvent,
)
from qwen_proxy.errors import UpstreamTimeout
from qwen_proxy.settings import get_settings
from qwen_proxy.sse import ChunkDecoder

LIVE = Path(__file__).parent / "fixtures" / "live"
COMPLETIONS = "/api/v2/chat/completions"
TASK = "zds_73111fe7b2d055169d32a53e5a65d2fc"
STATUS = ("GET", f"/api/v1/tasks/status/{TASK}")
IMAGE = ("https://cdn.qwenlm.ai/output/3d7e5a31-5cfa-4e60-9ac2-047d55780225/t2i/aa81a011-4d9e-41d3-81f9-340073d8e107/"
         "tsk_6ce0197a8171a463cfd97822af7c5e95.png?key=[redacted-jwt]")
VIDEO = "https://cdn.qwenlm.ai/output/x/t2v/2f24f202/zds_73111fe7.mp4?key=k"


def capture(name: str) -> list[str]:
    text = (LIVE / name).read_text(encoding="utf-8")
    return [text[i:i + 97] for i in range(0, len(text), 97)]  # odd-sized pieces exercise the framing


def request(chat_type: str, prompt: str = "a small red apple on a white table") -> ChatRequest:
    return ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": prompt}], chat_type=chat_type)


@pytest.fixture
def fast_poll(monkeypatch):
    monkeypatch.setattr(QwenClient, "video_poll_interval", 0.0)


async def test_t2i_single_finished_chunk_yields_the_image_once():
    transport = FakeTransport(streams={COMPLETIONS: capture("t2i_finished_only.sse")})
    events = await collect(QwenClient(transport).create_chat(request("t2i")))
    media = [e for e in events if isinstance(e, MediaEvent)]
    # content and both tool_result copies carry the same URL: one event
    assert media == [MediaEvent(IMAGE, "image")]
    assert MediaDoneEvent("image") in events and isinstance(events[-1], DoneEvent)


def finished_image_chunk() -> dict:
    """The one content chunk of the t2i capture, decoded."""
    text = (LIVE / "t2i_finished_only.sse").read_text(encoding="utf-8")
    [line] = [x for x in text.splitlines() if '"image_gen"' in x]
    return json.loads(line.removeprefix("data: "))


def test_finished_chunk_url_in_content_only():
    chunk = finished_image_chunk()
    chunk["choices"][0]["delta"].pop("extra")
    assert ChunkDecoder().feed(chunk) == [MediaEvent(IMAGE, "image"), MediaDoneEvent("image")]


def test_finished_chunk_url_in_tool_result_only():
    chunk = finished_image_chunk()
    chunk["choices"][0]["delta"]["content"] = ""
    assert ChunkDecoder().feed(chunk) == [MediaEvent(IMAGE, "image"), MediaDoneEvent("image")]


async def test_image_edit_reports_the_result_not_the_reference_image():
    transport = FakeTransport(streams={COMPLETIONS: capture("image_edit_finished_only.sse")})
    events = await collect(QwenClient(transport).create_chat(request("image_edit", "add a small white circle")))
    urls = [e.url for e in events if isinstance(e, MediaEvent)]
    assert len(urls) == 1 and "/output/" in urls[0] and "tsk_3ebc5c961e687a644eb972dc233617d9" in urls[0]


async def test_video_task_is_polled_until_it_has_a_url(fast_poll):
    answers = iter([
        {"success": True, "data": {"task_status": "running", "remaining_time": 40}},
        {"success": True, "data": {"task_status": "running", "remaining_time": 5}},
        {"success": True, "data": {"task_status": "success", "content": VIDEO}},
    ])
    transport = FakeTransport(streams={COMPLETIONS: capture("t2v_task_processing.sse")},
                              json_routes={STATUS: lambda payload, token: next(answers)})
    events = await collect(QwenClient(transport).create_chat(request("t2v", "a leaf falling")))
    assert isinstance(events[0], ContentEvent) and "30 Credits" in events[0].text
    assert MediaEvent(VIDEO, "video") in events and MediaDoneEvent("video") in events
    assert isinstance(events[-1], DoneEvent)
    polls = [c for c in transport.called("fetch_json") if c["path"].startswith("/api/v1/tasks/status/")]
    assert len(polls) == 3 and all(c["method"] == "GET" for c in polls)


async def test_video_url_found_outside_content(fast_poll):
    answer = {"success": True, "data": {"task_status": "success", "content": "",
                                         "resource_infos": [{"type": "generate_video", "video": VIDEO}]}}
    transport = FakeTransport(streams={COMPLETIONS: capture("t2v_task_processing.sse")}, json_routes={STATUS: answer})
    events = await collect(QwenClient(transport).create_chat(request("t2v")))
    assert MediaEvent(VIDEO, "video") in events


async def test_video_timeout_names_the_task_and_never_resends(fast_poll, monkeypatch):
    monkeypatch.setattr(QwenClient, "video_timeout", 0.001)
    monkeypatch.setattr(get_settings(), "video_timeout", 0.001)  # QWEN_PROXY_VIDEO_TIMEOUT wins over the class default
    transport = FakeTransport(streams={COMPLETIONS: capture("t2v_task_processing.sse")},
                              json_routes={STATUS: {"success": True, "data": {"task_status": "running"}}})
    events = await collect(QwenClient(transport).create_chat(request("t2v")))
    assert isinstance(events[-1], ErrorEvent) and isinstance(events[-1].error, UpstreamTimeout)
    assert TASK in events[-1].error.message and "do not resend" in events[-1].error.message
    assert len(transport.called("stream")) == 1 and len(transport.called("create_chat")) == 1


async def test_failed_video_task_is_an_error_event(fast_poll):
    failed = {"success": True, "data": {"task_status": "failed", "message": "content risk", "error_code": "X"}}
    transport = FakeTransport(streams={COMPLETIONS: capture("t2v_task_processing.sse")}, json_routes={STATUS: failed})
    events = await collect(QwenClient(transport).create_chat(request("t2v")))
    assert isinstance(events[-1], ErrorEvent) and "content risk" in events[-1].error.message
    assert TASK in events[-1].error.message
