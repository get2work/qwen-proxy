from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from unittest.mock import AsyncMock

import pytest

from qwen_proxy.contracts import ContentEvent, DoneEvent
from qwen_proxy.server import app


async def test_backlog_yields_each_time_without_scheduling_gets(monkeypatch):
    async def source():
        for text in "abc":
            yield ContentEvent(text)

    pump = app._EventPump(source())
    try:
        await pump._task  # three events and the end marker
        get = AsyncMock(wraps=pump._queue.get)
        monkeypatch.setattr(pump._queue, "get", get)
        for text in "abc":
            tick = asyncio.Event()
            asyncio.get_running_loop().call_soon(tick.set)
            assert await pump.next(1) == ContentEvent(text)
            assert tick.is_set()
        get.assert_not_called()
        assert await pump.next(1) is app._END
        get.assert_awaited_once()
    finally:
        await pump.close()


async def test_timeouts_keep_the_first_getter_ahead_of_the_backlog():
    release = asyncio.Event()

    async def source():
        await release.wait()
        for text in "abc":
            yield ContentEvent(text)
        raise ValueError("tail")

    pump = app._EventPump(source())
    try:
        assert await pump.next(0) is app._WAITING
        getter = pump._getter
        assert getter is not None
        assert await pump.next(0) is app._WAITING
        assert pump._getter is getter
        release.set()
        await getter  # owns 'a' even though 'b', 'c' and the error are already queued
        assert [await pump.next(1) for _ in range(3)] == [ContentEvent(t) for t in "abc"]
        with pytest.raises(ValueError, match="tail"):
            await pump.next(1)
    finally:
        await pump.close()


async def test_cancel_during_backlog_leaves_the_first_event_and_close_stops_upstream():
    stopped = asyncio.Event()

    async def source():
        try:
            yield ContentEvent("a")
            yield ContentEvent("b")
            await asyncio.Event().wait()
        finally:
            stopped.set()

    pump = app._EventPump(source())
    try:
        await asyncio.sleep(0)
        reader = asyncio.create_task(pump.next(1))
        asyncio.get_running_loop().call_soon(reader.cancel)
        with pytest.raises(asyncio.CancelledError):
            await reader
        assert await pump.next(1) == ContentEvent("a")
    finally:
        await pump.close()
    assert stopped.is_set()


async def test_sse_keepalives_only_during_silence_then_ordered_burst(monkeypatch):
    release = asyncio.Event()

    async def source():
        await release.wait()
        for text in "abc":
            yield ContentEvent(text)
        yield DoneEvent("chat", "reply")

    monkeypatch.setattr(app, "PREFLIGHT_SECONDS", 0)
    monkeypatch.setattr(app, "HEARTBEAT_SECONDS", 0)
    response = await app._sse(source(), app._ChatChunks("model"))
    async with aclosing(response.body_iterator) as frames:
        assert json.loads((await anext(frames))[6:])["choices"][0]["delta"]["role"] == "assistant"
        assert await anext(frames) == ": keep-alive\n\n"
        assert await anext(frames) == ": keep-alive\n\n"
        monkeypatch.setattr(app, "HEARTBEAT_SECONDS", 1)
        release.set()
        tail = [frame async for frame in frames]
    assert tail[-1] == "data: [DONE]\n\n"
    choices = [json.loads(frame[6:])["choices"][0] for frame in tail[:-1]]
    assert [choice["delta"] for choice in choices] == [{"content": t} for t in "abc"] + [{}]
    assert choices[-1]["finish_reason"] == "stop"
