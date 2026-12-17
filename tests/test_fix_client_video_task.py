"""Review fix: once Qwen has started a (charged) video task, the turn never raises and never resends."""

from __future__ import annotations

import pytest

from fakes import Call, FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ErrorEvent, MediaEvent
from qwen_proxy.errors import RateLimited, TransportError, UpstreamRejected
from test_fix_client_media import LIVE, STATUS, TASK, VIDEO

TOOLS = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}]
DONE = {"success": True, "data": {"task_status": "success", "content": VIDEO}}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(QwenClient, "video_poll_interval", 0.0)
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)


class Breaking(FakeTransport):
    """Streams ``pieces``, then raises ``error`` on the first send only."""

    def __init__(self, pieces, error, **kw):
        super().__init__(**kw)
        self.pieces, self.error = pieces, error

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path}))
        for piece in self.pieces:
            yield piece
        if self.error is not None and len(self.called("stream")) == 1:
            raise self.error


def t2v(tools=None) -> ChatRequest:
    return ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "leaf"}], chat_type="t2v", tools=tools)


def capture() -> str:
    return (LIVE / "t2v_task_processing.sse").read_text(encoding="utf-8")


@pytest.mark.parametrize("tools", [None, TOOLS])
@pytest.mark.parametrize("error", [RateLimited("429"), TransportError("reset")])
async def test_failure_after_the_task_started_polls_it_and_never_resends(tools, error):
    t = Breaking([capture()], error, json_routes={STATUS: DONE})
    events = await collect(QwenClient(t).create_chat(t2v(tools)))
    assert len(t.called("stream")) == 1 and len(t.called("create_chat")) == 1
    assert [e.url for e in events if isinstance(e, MediaEvent)] == [VIDEO]
    assert not any(isinstance(e, ErrorEvent) for e in events)


async def test_task_chunk_without_any_text_chunk_is_still_polled():
    blocks = [b for b in capture().split("\n\n") if "video_gen" in b or "response.created" in b]
    t = FakeTransport(streams={"/api/v2/chat/completions": ["\n\n".join(blocks) + "\n\n"]}, json_routes={STATUS: DONE})
    events = await collect(QwenClient(t).create_chat(t2v()))
    assert [e.url for e in events if isinstance(e, MediaEvent)] == [VIDEO]
    assert t.called("fetch_json")[0]["path"].endswith(TASK)


async def test_failed_poll_after_a_broken_stream_names_the_task():
    t = Breaking([capture()], TransportError("reset"), json_routes={STATUS: {"success": True, "data": {"task_status": "failed"}}})
    events = await collect(QwenClient(t).create_chat(t2v(TOOLS)))
    [error] = [e for e in events if isinstance(e, ErrorEvent)]
    assert TASK in error.error.message and len(t.called("stream")) == 1


async def test_a_sent_video_request_is_not_resent_on_a_429_before_the_task():
    t = FakeTransport(streams={"/api/v2/chat/completions": RateLimited("429")})
    with pytest.raises(RateLimited):
        await collect(QwenClient(t).create_chat(t2v()))
    assert len(t.called("stream")) == 1


class Flaky(FakeTransport):
    """A 429 on the first send, an answer on the next."""

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path}))
        if len(self.called("stream")) == 1:
            raise RateLimited("429")
        yield 'data: {"choices":[{"delta":{"content":"hi","phase":"answer"}}]}\n\n'


async def test_other_chat_types_still_retry_a_429():
    t = Flaky()
    events = await collect(QwenClient(t).create_chat(ChatRequest(model="m", messages=[{"role": "user", "content": "x"}])))
    assert len(t.called("stream")) == 2 and events[0].text == "hi"


async def test_error_before_the_task_still_raises():
    t = FakeTransport(streams={"/api/v2/chat/completions": UpstreamRejected("bad")})
    with pytest.raises(UpstreamRejected):
        await collect(QwenClient(t).create_chat(t2v()))
