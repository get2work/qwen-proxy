"""Send pacing in concurrency.TURNS (QWEN_PROXY_MIN_INTERVAL, QWEN_PROXY_MAX_PER_MINUTE), on a fake clock."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from qwen_proxy import concurrency
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS, TurnLimiter
from qwen_proxy.errors import ConfigError, RateLimited
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import SPECS_BY_KEY, Settings, load_settings, set_settings
from qwen_proxy.settings_store import set_value
from test_integration_chat import FakeQwen, qwen_sse


class Clock:
    """Virtual time: ``sleep`` parks the caller until :meth:`run` moves time to its wake-up."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        future = asyncio.get_running_loop().create_future()
        self.sleepers.append((self.now + seconds, future))
        await future

    async def settle(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)

    async def run(self, tasks) -> None:
        """Let the tasks run, moving time to the next sleeper whenever all are stuck, until they are done."""
        while True:
            await self.settle()
            if all(t.done() for t in tasks):
                return
            self.sleepers = [(at, f) for at, f in self.sleepers if not f.done()]
            if not self.sleepers:
                continue
            at, future = min(self.sleepers, key=lambda s: s[0])
            self.now = max(self.now, at)
            future.set_result(None)


def limiter(interval: float, per_minute: int = 0, limit: int = 4) -> tuple[TurnLimiter, Clock]:
    clock = Clock()
    gate = TurnLimiter(limit, min_interval=interval, per_minute=per_minute)
    gate.clock, gate.sleep = clock, clock.sleep
    return gate, clock


async def turn(gate: TurnLimiter, clock: Clock, name: object, starts: list, sends: int = 1) -> None:
    slot = gate.slot()
    await slot.acquire()
    try:
        for _ in range(sends):
            await slot.pace()
            starts.append((name, clock.now))
    finally:
        slot.release()


async def test_simultaneous_requests_start_an_interval_apart_in_order():
    gate, clock = limiter(1.0)
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, n, starts)) for n in range(5)]
    await clock.run(tasks)
    assert [n for n, _ in starts] == [0, 1, 2, 3, 4]
    assert [t for _, t in starts] == [0.0, 1.0, 2.0, 3.0, 4.0]
    health = gate.health()
    assert health["min_interval"] == 1.0 and health["waited_ms_avg"] == 2000 and health["queued"] == 0


async def test_the_per_minute_cap_holds_the_fourth_start():
    gate, clock = limiter(0.0, per_minute=3)
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, n, starts)) for n in range(5)]
    await clock.settle()
    assert [n for n, _ in starts] == [0, 1, 2] and gate.health()["per_minute"] == {"limit": 3, "used": 3}
    assert gate.health()["queued"] == 2
    await clock.run(tasks)
    assert starts == [(0, 0.0), (1, 0.0), (2, 0.0), (3, 60.0), (4, 60.0)]


async def test_re_sends_of_one_turn_are_paced_too():
    gate, clock = limiter(1.0)
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, "retrying", starts, sends=3)),
             asyncio.ensure_future(turn(gate, clock, "other", starts))]
    await clock.run(tasks)
    assert [t for _, t in starts] == [0.0, 1.0, 2.0, 3.0]  # 4 sends, each an interval after the one before
    assert [n for n, _ in starts].count("retrying") == 3


async def test_a_waiter_that_leaves_frees_its_place():
    gate, clock = limiter(1.0)
    starts: list = []
    first = asyncio.ensure_future(turn(gate, clock, "a", starts))
    await clock.settle()
    leaving = asyncio.ensure_future(turn(gate, clock, "b", starts))
    third = asyncio.ensure_future(turn(gate, clock, "c", starts))
    await clock.settle()
    assert gate.health()["queued"] == 2
    leaving.cancel()
    await clock.run([first, third])
    assert leaving.cancelled() and starts == [("a", 0.0), ("c", 1.0)]
    assert gate.active == 0 and gate.health()["queued"] == 0


async def test_a_late_arrival_does_not_jump_ahead_of_a_waiter():
    gate, clock = limiter(1.0)
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, n, starts)) for n in ("a", "b")]
    await clock.settle()
    clock.now = 1.0  # b's wait is over, but it has not run yet
    tasks.append(asyncio.ensure_future(turn(gate, clock, "late", starts)))
    await clock.settle()
    assert starts == [("a", 0.0)]
    await clock.run(tasks)
    assert starts == [("a", 0.0), ("b", 1.0), ("late", 2.0)]


async def test_zero_turns_each_off():
    gate, clock = limiter(0.0, per_minute=0)
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, n, starts)) for n in range(6)]
    await clock.run(tasks)
    assert [t for _, t in starts] == [0.0] * 6 and not clock.sleepers


async def test_a_lowered_interval_takes_effect_while_waiting():
    gate, clock = limiter(1.0)
    gate._fixed_interval = None
    set_settings(Settings(min_interval=10.0))
    starts: list = []
    tasks = [asyncio.ensure_future(turn(gate, clock, n, starts)) for n in range(2)]
    await clock.settle()
    set_settings(Settings(min_interval=0.5))
    await clock.run(tasks)
    # The waiter slept the 10 s it was told, then saw 0.5 s had long passed.
    assert starts[1][1] == 10.0 and gate.min_interval == 0.5


def test_settings_are_soft_and_config_set_refuses_bad_values(monkeypatch, caplog):
    for key, bad in (("QWEN_PROXY_MIN_INTERVAL", "-1"), ("QWEN_PROXY_MIN_INTERVAL", "soon"),
                     ("QWEN_PROXY_MIN_INTERVAL", "nan"), ("QWEN_PROXY_MAX_PER_MINUTE", "-3")):
        with pytest.raises(ConfigError):
            set_value(key, bad)
        monkeypatch.setenv(key, bad)
        settings = load_settings()
        spec = SPECS_BY_KEY[key]
        assert settings.get(key) == spec.default_value() and settings.source_of(key) == "default"
        monkeypatch.delenv(key)
    set_value("QWEN_PROXY_MIN_INTERVAL", "2.5")
    assert load_settings().min_interval == 2.5


# ---------------------------------------------------------------------------
# Through the client and the server


def test_a_429_resend_is_paced_and_the_wait_is_reported(monkeypatch):
    clock = Clock()

    async def fast_sleep(seconds: float) -> None:  # real waiting would make this test slow; time still moves
        clock.now += seconds

    monkeypatch.setattr(TURNS, "_fixed_interval", 1.0)
    monkeypatch.setattr(TURNS, "clock", clock)
    monkeypatch.setattr(TURNS, "sleep", fast_sleep)
    eventlog.REQUESTS.clear()
    set_settings(Settings())
    qwen = FakeQwen(RateLimited("429"), qwen_sse("ok"),
                    json_routes={("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}]}}})
    backend = QwenClient(qwen)
    backend.retry_delay = 0.0
    with TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090") as http:
        reply = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        health = http.get("/health").json()["concurrency"]
        summary = http.get("/ui/api/requests").json()["requests"][0]
    assert reply.status_code == 200 and len(qwen.called("stream")) == 2
    assert clock.now == 1.0  # the re-send waited one interval after the first send
    assert health["min_interval"] == 1.0 and health["waited_ms_avg"] == 500  # 0 s, then 1 s
    assert summary["queued_ms"] == 1000


def test_turns_are_paced_from_the_settings_by_default():
    concurrency_default = SPECS_BY_KEY["QWEN_PROXY_MIN_INTERVAL"].default
    assert concurrency_default == 1.0 and SPECS_BY_KEY["QWEN_PROXY_MAX_PER_MINUTE"].default == 0
    assert TurnLimiter().min_interval == Settings().min_interval == 1.0
    assert concurrency.TURNS._fixed_interval == 0.0  # the suite's own opt-out (conftest)
