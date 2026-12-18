"""Checks taken off the request path: the 60 s project re-check (projects.ProjectRegistry._lookup) and the API-key
access-token refresh ahead of expiry (apikey.KeyStore.access_token). Both run in the background, one at a time per
project / key, log their failures, and are cancelled at shutdown (QwenClient.close) before the transport closes."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from fastapi.testclient import TestClient

from fakes import FakeTransport
from qwen_proxy import apikey, timing
from qwen_proxy.apikey import EARLY_REFRESH, REFRESH_MARGIN, KeyStore
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import QwenError
from qwen_proxy.projects import PROJECTS, ProjectRef, ProjectRegistry
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_e_apikey import NOW, Clock as KeyClock, jwt as key_jwt
from test_e_projects import Clock, Qwen
from test_integration_chat import FakeQwen, jwt, project_routes, qwen_sse

REF = ProjectRef("work", None, "default", True)
RECHECK = ("GET", "/api/v2/projects/a")


class Gate:
    """Holds every call routed through it until :meth:`open`; counts the calls."""

    def __init__(self) -> None:
        self.calls = 0
        self.opened = asyncio.Event()

    async def wait(self) -> None:
        self.calls += 1
        await self.opened.wait()

    def open(self) -> None:
        self.opened.set()


def gated_recheck(qwen: Qwen, gate: Gate, answer=None) -> None:
    """GET /projects/a waits at ``gate``, then answers ``answer`` (default: the project exists; an exception is raised)."""
    original = qwen.transport.fetch_json

    async def fetch_json(path, payload=None, *, method="POST", token=None):
        if (method, path) == RECHECK:
            await gate.wait()
            if isinstance(answer, BaseException):
                raise answer
            if answer is not None:
                return answer
        return await original(path, payload, method=method, token=token)

    qwen.transport.fetch_json = fetch_json


async def settle(registry: ProjectRegistry) -> None:
    await asyncio.gather(*list(registry._rechecks.values()))


async def stale(registry: ProjectRegistry, clock: Clock, qwen: Qwen) -> None:
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    clock.now += 61


# --- the project re-check ------------------------------------------------------


async def test_a_stale_project_id_is_returned_at_once_and_rechecked_in_the_background():
    clock = Clock()
    registry, qwen, gate = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}]), Gate()
    gated_recheck(qwen, gate)
    await stale(registry, clock, qwen)
    # The request does not wait for the re-check, which is held at the gate.
    assert await asyncio.wait_for(registry.ensure(REF, qwen.transport, token="t", account=None), 1) == "a"
    await asyncio.sleep(0)
    assert gate.calls == 1
    gate.open()
    await settle(registry)
    calls = len(qwen.transport.calls)
    clock.now += 30  # the re-check's answer counts from when it came: still fresh
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    assert len(qwen.transport.calls) == calls and gate.calls == 1


async def test_a_project_the_background_recheck_finds_deleted_is_resolved_again_by_the_next_request(caplog):
    clock = Clock()
    registry, qwen = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}])
    await stale(registry, clock, qwen)
    qwen.deleted.add("a")
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"  # this one goes on with it
    await settle(registry)
    assert "Qwen project work (a) was deleted; the next request resolves it again" in caplog.text
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "p2"
    assert qwen.count("POST", "/api/v2/projects/") == 1


async def test_a_failing_recheck_is_logged_and_the_next_request_is_unaffected(caplog):
    clock = Clock()
    registry, qwen, gate = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}]), Gate()
    gate.open()
    gated_recheck(qwen, gate, QwenError("the tab went away"))
    await stale(registry, clock, qwen)
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    await settle(registry)
    assert "could not re-check Qwen project work (a): the tab went away" in caplog.text
    # The id stays; the next request still gets it at once and asks again in the background.
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    await settle(registry)
    assert gate.calls == 2


async def test_only_one_recheck_runs_per_project():
    clock = Clock()
    registry, qwen, gate = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}]), Gate()
    gated_recheck(qwen, gate)
    await stale(registry, clock, qwen)
    ids = await asyncio.gather(*(registry.ensure(REF, qwen.transport, token="t", account=None) for _ in range(5)))
    await asyncio.sleep(0)
    assert ids == ["a"] * 5 and gate.calls == 1
    gate.open()
    await settle(registry)


async def test_close_cancels_a_running_recheck():
    clock = Clock()
    registry, qwen, gate = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}]), Gate()
    gated_recheck(qwen, gate)
    await stale(registry, clock, qwen)
    await registry.ensure(REF, qwen.transport, token="t", account=None)
    [task] = registry._rechecks.values()
    await registry.close()
    assert task.cancelled() and not registry._rechecks


# --- the API-key refresh ahead of expiry -------------------------------------------


EXPIRES = NOW + 900
KEY = f"{key_jwt(exp=EXPIRES)}|r1"
FRESH = TokenPair(key_jwt(exp=EXPIRES + 900, sub="fresh"), "r1")


class GatedRefresh(FakeTransport):
    def __init__(self, gate: Gate, fail: BaseException | None = None) -> None:
        super().__init__(refresh={"r1": FRESH})
        self.gate, self.fail = gate, fail

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        await self.gate.wait()
        if self.fail is not None:
            raise self.fail
        return await super().refresh_tokens(refresh_token)


def key_clock(before_expiry: float) -> KeyClock:
    return KeyClock(EXPIRES - before_expiry)


async def settle_keys(store: KeyStore) -> None:
    await asyncio.gather(*list(store._background))


async def test_a_token_past_the_early_threshold_is_refreshed_in_the_background():
    assert REFRESH_MARGIN < 200 < EARLY_REFRESH
    gate = Gate()
    store, transport = KeyStore(clock=key_clock(200)), GatedRefresh(gate)
    old = await asyncio.wait_for(store.access_token(KEY, transport), 1)  # does not wait for the refresh
    assert old.access == KEY.split("|")[0]
    await asyncio.sleep(0)
    assert gate.calls == 1
    gate.open()
    await settle_keys(store)
    assert await store.access_token(KEY, transport) == FRESH
    assert gate.calls == 1


async def test_a_fresh_token_starts_no_refresh():
    gate = Gate()
    store, transport = KeyStore(clock=key_clock(EARLY_REFRESH + 1)), GatedRefresh(gate)
    await store.access_token(KEY, transport)
    await asyncio.sleep(0)
    assert gate.calls == 0 and not store._background


async def test_only_one_background_refresh_runs_per_key_and_a_due_request_waits_for_it():
    gate = Gate()
    clock = key_clock(200)
    store, transport = KeyStore(clock=clock), GatedRefresh(gate)
    await asyncio.gather(*(store.access_token(KEY, transport) for _ in range(5)))
    await asyncio.sleep(0)
    assert gate.calls == 1 and len(store._background) == 1  # one task, not five queued on the key's lock
    clock.now = EXPIRES - 60  # now inside the margin: this request waits, on the refresh already running
    due = asyncio.ensure_future(store.access_token(KEY, transport))
    await asyncio.sleep(0)
    assert not due.done()
    gate.open()
    assert await due == FRESH and gate.calls == 1


async def test_a_failing_background_refresh_is_logged_once_and_the_due_request_refreshes(caplog):
    gate = Gate()
    gate.open()
    clock = key_clock(200)
    store, transport = KeyStore(clock=clock), GatedRefresh(gate, fail=QwenError("Qwen is down", status=503))
    old = await store.access_token(KEY, transport)
    await settle_keys(store)
    assert f"could not refresh the Qwen access token for key ...{KEY[-6:]} ahead of time (QwenError, status 503)" \
        in caplog.text
    # The next requests still get the valid token, without another background try for it.
    assert await store.access_token(KEY, transport) == old
    await asyncio.sleep(0)
    assert gate.calls == 1 and not store._background
    transport.fail = None
    clock.now = EXPIRES - 60
    assert await store.access_token(KEY, transport) == FRESH  # the synchronous refresh, as before
    for secret in (KEY.split("|")[0], FRESH.access):
        assert secret not in caplog.text


async def test_close_cancels_a_running_background_refresh():
    gate = Gate()
    store, transport = KeyStore(clock=key_clock(200)), GatedRefresh(gate)
    await store.access_token(KEY, transport)
    [task] = store._background
    await store.close()
    assert task.cancelled() and not store._background


# --- through the server: requests do not wait, and shutdown stops both before the transport closes -------


HOLD = 10.0  # far beyond the test: a request that waited for a held call would fail on time instead of hanging


class Watched(FakeQwen):
    """FakeQwen whose project re-check and token refresh hold for :data:`HOLD` s, then fail; ``close`` records what
    was still running."""

    def __init__(self, *replies, **kwargs) -> None:
        super().__init__(*replies, **kwargs)
        self.running_at_close: list[asyncio.Future] | None = None
        self.held: list[asyncio.Future] = []

    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        if (method, path) == ("GET", "/api/v2/projects/p-main"):
            self.held.append(asyncio.current_task())
            await asyncio.sleep(HOLD)
            raise TimeoutError("held")
        return await super().fetch_json(path, payload, method=method, token=token)

    async def refresh_tokens(self, refresh_token):
        self.held.append(asyncio.current_task())
        await asyncio.sleep(HOLD)
        raise TimeoutError("held")

    async def close(self) -> None:
        self.running_at_close = [t for t in self.held if not t.done()]
        await super().close()


@pytest.fixture
def projects_clock(monkeypatch):
    clock = Clock()
    PROJECTS.clear()
    monkeypatch.setattr(PROJECTS, "_clock", clock)
    monkeypatch.setattr(apikey, "KEYS", KeyStore())
    settings = Settings(project_header=True, projects_allowed=("main",))
    set_settings(settings)
    yield clock
    PROJECTS.clear()


def ask(http: TestClient, headers: dict | None = None):
    response = http.post("/v1/chat/completions", headers=headers or {},
                         json={"model": "qwen4-max@main", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 200, response.text
    return response


def test_shutdown_stops_a_held_recheck_and_refresh_before_the_transport_closes(projects_clock):
    key = f"{jwt(exp=int(time.time()) + 200)}|refresh-1"  # inside EARLY_REFRESH, outside REFRESH_MARGIN
    qwen = Watched(qwen_sse("one"), qwen_sse("two"), json_routes=project_routes([{"id": "p-main", "name": "main"}]))
    login = {"Authorization": f"Bearer {key}"}
    with TestClient(create_app(backend_factory=lambda: QwenClient(qwen)), base_url="http://127.0.0.1:8090") as http:
        ask(http, login)
        projects_clock.now += 61
        ask(http, login)  # neither the held refresh nor the held re-check is waited for
        deadline = time.monotonic() + 5
        while len(qwen.held) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(qwen.held) == 2
    assert qwen.closed and qwen.running_at_close == []
    assert all(task.cancelled() for task in qwen.held)


def test_the_turn_sent_with_a_deleted_projects_stale_id_goes_to_that_id_and_the_next_turn_resolves_again(
        projects_clock, caplog):
    """Qwen accepts a chat in a deleted project, so the one turn after the interval still goes there; the
    background re-check then drops the id and the next turn finds (here: creates) the project again."""
    caplog.set_level(logging.INFO)
    routes = project_routes([{"id": "p-main", "name": "main"}])
    qwen = FakeQwen(qwen_sse("one"), qwen_sse("two"), qwen_sse("three"), json_routes=routes)
    with TestClient(create_app(backend_factory=lambda: QwenClient(qwen)), base_url="http://127.0.0.1:8090") as http:
        ask(http)
        qwen.json_routes.update({("GET", "/api/v2/projects/"): {"success": True, "data": []},
                                 ("GET", "/api/v2/projects/p-main"): {"success": False, "data": {"code": "Not_Found"}}})
        projects_clock.now += 61
        ask(http)
        deadline = time.monotonic() + 5
        while "was deleted" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        ask(http)
    assert [c["project_id"] for c in qwen.called("create_chat")] == ["p-main", "p-main", "p-new"]
    assert "Qwen project main (p-main) was deleted; the next request resolves it again" in caplog.text


# --- the background checks never touch the request that started them ---------------------------------------


def as_a_request():
    """Like eventlog.RequestRecorder: the request's record and timing in the context; returns them and an undo."""
    summary = eventlog.RequestSummary("abc", "t", "/v1/chat/completions")
    tokens = eventlog._CURRENT.set(summary), timing.CURRENT.set(summary.timing)

    def over() -> None:
        timing.CURRENT.reset(tokens[1])
        eventlog._CURRENT.reset(tokens[0])

    return summary, over


async def a_captcha_in_the_background(seen: list) -> None:
    """What captcha.wait_for_human and the request record's note() do in a call that hit a captcha."""
    seen.append((timing.CURRENT.get(), eventlog._CURRENT.get()))
    timing.note_captcha(timing.clock() - 7.0)
    eventlog.note(error="the background check's")


async def test_a_captcha_in_the_background_recheck_leaves_the_finished_requests_timing_alone():
    clock = Clock()
    registry, qwen, gate = ProjectRegistry(clock=clock), Qwen([{"id": "a", "name": "work"}]), Gate()
    gated_recheck(qwen, gate)
    await stale(registry, clock, qwen)
    seen: list = []
    held = gate.wait

    async def wait() -> None:
        await held()
        await a_captcha_in_the_background(seen)

    gate.wait = wait
    summary, over = as_a_request()
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    over()  # the request is over before the re-check gets its answer
    gate.open()
    await settle(registry)
    assert seen == [(None, None)]
    assert summary.timing.captcha == 0.0 and summary.error is None
    clock.now += 30
    calls = len(qwen.transport.calls)
    assert await registry.ensure(REF, qwen.transport, token="t", account=None) == "a"
    assert len(qwen.transport.calls) == calls  # the re-check still did its work: the id counts as fresh


async def test_a_captcha_in_the_background_refresh_leaves_the_finished_requests_timing_alone():
    seen: list = []

    class Captcha(GatedRefresh):
        async def refresh_tokens(self, refresh_token: str) -> TokenPair:
            await a_captcha_in_the_background(seen)
            return await super().refresh_tokens(refresh_token)

    gate = Gate()
    store, transport = KeyStore(clock=key_clock(200)), Captcha(gate)
    summary, over = as_a_request()
    await store.access_token(KEY, transport)
    over()
    gate.open()
    await settle_keys(store)
    assert seen == [(None, None)]
    assert summary.timing.captcha == 0.0 and summary.error is None
    assert await store.access_token(KEY, transport) == FRESH  # refreshed all the same
