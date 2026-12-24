"""Fewer captchas (unattended running, part B): the page's readiness gate, the site's own headers, the activity tick
(QWEN_PROXY_ACTIVITY) and the new-chat jitter (QWEN_PROXY_NEWCHAT_JITTER).

Browser parts run BrowserTransport against test_b_browser's fake DevTools page; the tick's sleeps go through a fake
clock (``transport._sleep``), its CDP calls are real websocket round trips to the fake page.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid

import pytest

from fakes import collect
from qwen_proxy import browser as browser_mod
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.captcha import CAPTCHA
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS, TurnLimiter
from qwen_proxy.contracts import ChatRequest, completion_path, tts_path
from qwen_proxy.errors import RateLimited
from qwen_proxy.settings import SPECS_BY_KEY, Settings, load_settings, set_settings
from test_b_browser import CHALLENGE, FakeChrome, Resp, fast, quiet_captcha, sse  # noqa: F401 (autouse fixture)
from test_c_client import SequenceTransport, content, fake_tools  # noqa: F401 (fixture)
from test_c_client import sse as qwen_sse
from test_concurrency_pacing import Clock

DATE = re.compile(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d\d \d{4} "
                  r"\d\d:\d\d:\d\d GMT[+-]\d{4}")


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


def transport_for(chrome: FakeChrome, **settings) -> BrowserTransport:
    t = fast(BrowserTransport(Settings(**settings), port=chrome.port))
    t._BAXIA_POLL = 0.001
    return t


@pytest.fixture
async def transport(chrome):
    t = transport_for(chrome)
    yield t
    await t.close()


def ok(chrome: FakeChrome, path: str = "/api/v2/x") -> None:
    chrome.routes[path] = Resp(text='{"success": true}')


# -- 1. the readiness gate ---------------------------------------------------------------------


async def test_the_first_request_waits_until_the_page_is_ready(chrome, transport):
    tab = chrome.tab()
    tab.unready = 3
    ok(chrome)
    assert await transport.fetch_json("/api/v2/x") == {"success": True}
    gates = [e for e in tab.events if e[0] == "gate"]
    assert [ready for _, ready in gates[:4]] == [False, False, False, True]
    first_start = next(i for i, e in enumerate(tab.events) if e[0] == "start")
    assert tab.events[first_start - 1] == ("gate", True)          # nothing was sent before the page was ready
    assert all(not (e[0] == "gate" and not e[1]) for e in tab.events[first_start:])


async def test_start_waits_for_the_page_too(chrome, transport):
    tab = chrome.tab()
    tab.unready = 2
    await transport.start()
    assert [e for e in tab.events if e[0] == "gate"] == [("gate", False), ("gate", False), ("gate", True)]
    assert tab.started == []


async def test_a_page_that_never_gets_ready_is_waited_for_once_then_sent_anyway(chrome, transport, caplog):
    tab = chrome.tab()
    tab.unready = -1
    transport._BAXIA_TIMEOUT = 0.05
    ok(chrome)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.browser"):
        assert await transport.fetch_json("/api/v2/x") == {"success": True}
        waited = len(tab.events)
        assert await transport.fetch_json("/api/v2/x") == {"success": True}
    assert [m for m in caplog.messages if "anti-bot module was not ready" in m] == [
        "chat.qwen.ai's anti-bot module was not ready after 0.05 s; sending the request anyway"]
    assert waited > 5                                              # polled for the whole wait...
    assert tab.events[waited:] == [("gate", False), ("start", "https://chat.qwen.ai/api/v2/x")]  # ...once per load


async def test_after_a_reload_the_gate_waits_again(chrome, transport):
    tab = chrome.tab()
    ok(chrome)
    await transport.fetch_json("/api/v2/x")
    tab.load, tab.unready = 2000.25, 2                             # the tab reloaded between two requests
    tab.events.clear()
    await transport.fetch_json("/api/v2/x")
    assert tab.events == [("gate", False), ("gate", False), ("gate", True), ("start", "https://chat.qwen.ai/api/v2/x")]


async def test_non_qwen_hosts_are_not_gated(chrome, transport):
    await transport.start()
    tab = chrome.tab()
    tab.unready, tab.load = -1, 3000.5
    transport._BAXIA_TIMEOUT = 5.0
    url = "https://bucket.oss-ap-southeast-1.aliyuncs.com/u/file.png"
    chrome.routes[url] = Resp(status=200, body=b"x")
    tab.events.clear()
    assert (await transport.send_raw("PUT", url, body=b"x")).status == 200
    assert tab.events == [("start", url)]


# -- 2. the site's headers ----------------------------------------------------------------------


async def test_every_send_carries_the_sites_headers(chrome, transport):
    ok(chrome, "/api/v2/chats/new")
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}))
    chrome.routes["/api/v2/tts/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}))
    await transport.fetch_json("/api/v2/chats/new", {"x": 1})
    await collect(transport.stream(completion_path("chat-0001"), {}))
    await collect(transport.stream(tts_path("chat-0001"), {}))
    await transport.fetch_json("/api/v2/chats/new", {"x": 1})
    sent = chrome.tab().started
    for args in sent:
        headers = args["headers"]
        assert headers["Accept"] == "application/json"
        assert uuid.UUID(headers["X-Request-Id"]).version == 4 and str(uuid.UUID(headers["X-Request-Id"])) == headers["X-Request-Id"]
        assert DATE.fullmatch(headers["Timezone"]) and headers["Timezone"].endswith("GMT+0100")
        assert headers["Accept-Language"] == "de-DE,de;q=0.9"
        assert headers["source"] == "web" and headers["version"] == "0.3.99"
        assert not any(k.lower().startswith("bx-") for k in headers)
    assert len({a["headers"]["X-Request-Id"] for a in sent}) == 4    # new for every send
    assert [a["headers"].get("X-Accel-Buffering") for a in sent] == [None, "no", None, None]  # completions only


async def test_a_resend_gets_a_new_request_id(chrome, transport):
    tab = chrome.tab()
    answers = iter([Resp(ct="text/html", text=CHALLENGE), Resp(text="{}")])

    def route(args):
        tab.captcha, tab.solve_after = "slider", 2
        return next(answers)

    chrome.routes["/api/v2/x"] = route
    await transport.fetch_json("/api/v2/x")
    first, second = tab.started
    assert first["headers"]["X-Request-Id"] != second["headers"]["X-Request-Id"]


async def test_locale_and_offset_are_read_once_per_page_load(chrome, transport, monkeypatch):
    tab = chrome.tab()
    reads = []
    plain = type(tab).evaluate

    def evaluate(self, expression):
        if expression == browser_mod.PAGE_ENV_JS:
            reads.append(self.load)
        return plain(self, expression)

    monkeypatch.setattr(type(tab), "evaluate", evaluate)
    ok(chrome)
    for _ in range(3):
        await transport.fetch_json("/api/v2/x")
    assert reads == [1000.5]
    tab.load, tab.locale, tab.offset = 1001.5, "zh-CN", -330
    await transport.fetch_json("/api/v2/x")                       # the first send after a reload: still the old values
    await transport.fetch_json("/api/v2/x")
    assert reads == [1000.5, 1001.5]
    headers = tab.started[-1]["headers"]
    assert headers["Accept-Language"] == "zh-CN,zh;q=0.9" and headers["Timezone"].endswith("GMT-0530")


async def test_a_bad_locale_from_the_page_is_not_sent(chrome, transport):
    tab = chrome.tab()
    tab.locale, tab.offset = "en\r\nX-Evil: 1", "soon"
    ok(chrome)
    await transport.fetch_json("/api/v2/x")
    headers = tab.started[-1]["headers"]
    assert headers["Accept-Language"] == "en-US,en;q=0.9" and DATE.fullmatch(headers["Timezone"])


def test_timezone_is_formatted_like_the_page():
    assert browser_mod._date_string(60, 1_000_000_000) == "Sun Sep 09 2001 02:46:40 GMT+0100"
    assert browser_mod._date_string(-330, 1_000_000_000) == "Sat Sep 08 2001 20:16:40 GMT-0530"
    assert browser_mod._date_string(0, 1_000_000_000) == "Sun Sep 09 2001 01:46:40 GMT+0000"


# -- 3. the activity tick ---------------------------------------------------------------------


class FakeTime:
    """The tick's sleeps: time moves at once by what was asked, and stops (parks the tick) at ``stop_at``."""

    def __init__(self, stop_at: float) -> None:
        self.now = 0.0
        self.stop_at = stop_at
        self.asked: list[float] = []
        self.parked = False

    async def sleep(self, seconds: float) -> None:
        while self.now >= self.stop_at:
            self.parked = True
            await asyncio.sleep(0.001)
        self.parked = False
        self.asked.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)

    async def reach(self, at: float) -> None:
        """Let time run to ``at``, and return once the tick is parked in a sleep (not between two awaits)."""
        self.stop_at = at
        async with asyncio.timeout(10):
            while self.now < at or not self.parked:
                await asyncio.sleep(0.001)


def moves(t: BrowserTransport, clock: FakeTime) -> list[float]:
    """Wrap ``_move`` to record when (fake time) each movement starts."""
    seen: list[float] = []
    real = t._move

    async def counting(page):
        seen.append(clock.now)
        await real(page)

    t._move = counting
    return seen


async def run_ticks(chrome, settings: dict, minutes: float) -> tuple[BrowserTransport, FakeTime, list[float]]:
    t = transport_for(chrome, **settings)
    clock = FakeTime(0.0)
    t._sleep = clock.sleep
    seen = moves(t, clock)
    await t.start()
    await clock.reach(minutes * 60)
    return t, clock, seen


async def test_the_tick_moves_the_mouse_at_the_set_rate_and_focuses_once_a_minute(chrome):
    t, clock, seen = await run_ticks(chrome, {}, 10)                # default: 4 a minute
    try:
        assert 35 <= len(seen) <= 45
        gaps = [b - a for a, b in zip(seen, seen[1:])]
        assert all(10 <= g <= 20 for g in gaps)                       # 15 s +-25%, plus the movement itself
        tab = chrome.tab()
        assert abs(tab.focuses - len(seen) / 4) <= 1                  # the first tick, then every 4th
        assert 4 * len(seen) <= tab.mouse <= 8 * len(seen)
    finally:
        await t.close()


async def test_the_tick_never_clicks_or_types(chrome):
    t, _, seen = await run_ticks(chrome, {"activity": 20}, 5)
    try:
        inputs = chrome.tab().inputs
        assert seen and inputs
        assert {method for method, _ in inputs} == {"Input.dispatchMouseEvent"}
        assert {params["type"] for _, params in inputs} == {"mouseMoved"}
        assert all("button" not in params and "clickCount" not in params for _, params in inputs)
    finally:
        await t.close()


async def test_zero_turns_the_tick_off(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 0}, 10)
    try:
        assert seen == [] and chrome.tab().inputs == [] and chrome.tab().focuses == 0
        assert set(clock.asked) == {t._ACTIVITY_OFF_CHECK}            # it only looks at the setting again
        t._cfg().activity = 6                                         # a live change takes effect
        await clock.reach(clock.now + 120)
        assert 8 <= len(seen) <= 16
    finally:
        await t.close()


async def test_the_tick_stops_on_close(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 60}, 1)
    task = t._activity
    assert seen and task is not None and not task.done()
    await t.close()
    assert task.done() and t._activity is None
    count, inputs = len(seen), len(chrome.tab().inputs)
    clock.stop_at = float("inf")                                    # time would move on, but nothing runs any more
    await asyncio.sleep(0.05)
    assert len(seen) == count and len(chrome.tab().inputs) == inputs


async def test_close_during_an_attach_leaves_no_tick_and_a_later_attach_starts_none(chrome, transport):
    tab = chrome.tab()
    tab.unready = -1                                                # the attach holds the lock in the readiness gate
    transport._BAXIA_TIMEOUT = 0.3
    attaching = asyncio.ensure_future(transport.start())
    async with asyncio.timeout(5):
        while not any(e[0] == "gate" for e in tab.events):
            await asyncio.sleep(0.005)
    await transport.close()                                         # shutdown while the attach is still running
    await attaching
    assert transport._activity is None
    await transport.start()                                         # a request racing shutdown
    assert transport._activity is None


async def test_the_tick_waits_while_a_request_runs(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    try:
        chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}), stall=True)
        stream = t.stream(completion_path("chat-0001"), {})
        assert '"a": 1' in await stream.__anext__()
        assert t._busy == 1
        before = len(seen)
        await clock.reach(clock.now + 120)
        assert len(seen) == before                                    # two minutes passed: not one movement
        await stream.aclose()
        assert t._busy == 0
        await clock.reach(clock.now + 60)
        assert len(seen) > before
    finally:
        await t.close()


async def test_the_tick_waits_while_a_captcha_is_waited_for(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    try:
        t._humans = 1                                                 # what _human sets around wait_for_human
        before = len(seen)
        await clock.reach(clock.now + 120)
        assert len(seen) == before
        t._humans = 0
        await clock.reach(clock.now + 60)
        assert len(seen) > before
    finally:
        await t.close()


async def test_the_tick_skips_a_captcha_on_the_page(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    try:
        tab = chrome.tab()
        tab.captcha = "slider"                                        # e.g. another qwen-proxy on the tab waits on it
        before, mouse = len(seen), tab.mouse
        await clock.reach(clock.now + 120)
        assert len(seen) == before and tab.mouse - mouse <= 8         # at most the end of a movement already begun
        tab.captcha = None
        await clock.reach(clock.now + 60)
        assert len(seen) > before
    finally:
        await t.close()


async def test_the_tick_waits_while_a_captcha_is_pending_or_being_solved(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    solving = asyncio.get_running_loop().create_future()
    try:
        for start, stop in ((lambda: CAPTCHA.begin(), lambda: CAPTCHA.end("solved")),
                            (lambda: setattr(CAPTCHA, "_solve", solving), lambda: solving.set_result(None))):
            start()
            before = len(seen)
            await clock.reach(clock.now + 120)
            assert len(seen) == before
            stop()
            await clock.reach(clock.now + 60)
            assert len(seen) > before
    finally:
        CAPTCHA.__init__()
        await t.close()


async def test_a_movement_stops_when_the_auto_solver_starts(chrome):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    tab = chrome.tab()
    solving = asyncio.get_running_loop().create_future()
    real = tab.command
    first: list[int] = []

    def command(conn, method, params):
        out = real(conn, method, params)
        if method == "Input.dispatchMouseEvent" and not first:
            first.append(len(tab.inputs))
            CAPTCHA._solve = solving                                  # the solver starts right after one step
        return out

    tab.command = command
    try:
        before = len(seen)
        await clock.reach(clock.now + 120)
        assert first and len(seen) <= before + 1 and len(tab.inputs) == first[0]  # one step went out, then nothing
    finally:
        solving.cancel()
        CAPTCHA.__init__()
        await t.close()


async def test_human_marks_a_captcha_wait(chrome, transport, monkeypatch):
    seen = []

    async def wait(page, *, appear_timeout, **more):
        seen.append(transport._humans)

    monkeypatch.setattr(browser_mod, "wait_for_human", wait)
    await transport._human(await transport._ensure(), seen=True)
    assert seen == [1] and transport._humans == 0


# -- 4. new-chat jitter ------------------------------------------------------------------------


def limiter(interval: float, jitter: float, draw: float) -> tuple[TurnLimiter, Clock, list]:
    clock = Clock()
    gate = TurnLimiter(4, min_interval=interval, newchat_jitter=jitter)
    asked: list = []

    def uniform(a: float, b: float) -> float:
        asked.append((a, b))
        return draw

    gate.clock, gate.sleep, gate.jitter = clock, clock.sleep, uniform
    return gate, clock, asked


async def sends(gate: TurnLimiter, clock: Clock, kinds: list[bool]) -> list[float]:
    starts: list[float] = []

    async def run() -> None:
        for new_chat in kinds:
            slot = gate.slot()
            await slot.acquire()
            await slot.pace(new_chat=new_chat)
            starts.append(clock.now)
            slot.release()

    await clock.run([asyncio.ensure_future(run())])
    return starts


async def test_new_chats_wait_a_random_extra_gap_and_follow_ups_do_not():
    gate, clock, asked = limiter(1.0, 1.0, 0.7)
    assert await sends(gate, clock, [True, True, False, True]) == [0.0, 1.7, 2.7, 4.4]
    assert asked == [(0.2, 1.5)] * 3                                  # drawn for each new chat only


async def test_the_jitter_scales_with_the_setting_and_zero_is_off():
    gate, clock, _ = limiter(0.0, 2.0, 1.5)
    assert await sends(gate, clock, [True, True]) == [0.0, 3.0]
    gate, clock, asked = limiter(1.0, 0.0, 1.5)
    assert await sends(gate, clock, [True, True]) == [0.0, 1.0] and asked == []


async def test_an_idle_gap_is_not_lengthened():
    gate, clock, _ = limiter(1.0, 1.0, 1.5)
    starts = await sends(gate, clock, [True])
    clock.now = 100.0
    starts += await sends(gate, clock, [True])
    assert starts == [0.0, 100.0]


async def test_the_client_jitters_only_sends_that_create_a_chat(fake_tools, monkeypatch):
    clock = Clock()

    async def fast_sleep(seconds: float) -> None:
        clock.now += seconds

    monkeypatch.setattr(TURNS, "_fixed_interval", 1.0)
    monkeypatch.setattr(TURNS, "_fixed_jitter", 1.0)
    monkeypatch.setattr(TURNS, "clock", clock)
    monkeypatch.setattr(TURNS, "sleep", fast_sleep)
    monkeypatch.setattr(TURNS, "jitter", lambda a, b: 0.5)
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)
    starts = []
    transport = SequenceTransport([qwen_sse(content("a"))], RateLimited("429"), [qwen_sse(content("b"))],
                                  [qwen_sse(content("c"))])
    real = transport.create_chat

    async def create_chat(**kw):
        starts.append(("new", clock.now))
        return await real(**kw)

    transport.create_chat = create_chat
    real_stream = transport.stream

    def stream(path, payload, *, token=None):
        starts.append(("send", clock.now))
        return real_stream(path, payload, token=token)

    transport.stream = stream
    client = QwenClient(transport)
    await collect(client.create_chat(ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "1"}])))
    await collect(client.create_chat(ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "2"}])))
    await collect(client.create_chat(ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "3"}],
                                                 followup=True, conversation_id="chat-0007", parent_id="r1")))
    # new chat at 0; a new chat 1.0 + 0.5 later; its 429 re-send goes into that chat (1.0); a follow-up (1.0)
    assert starts == [("new", 0.0), ("send", 0.0), ("new", 1.5), ("send", 1.5), ("send", 2.5), ("send", 3.5)]


# -- the settings ------------------------------------------------------------------------------


def test_settings_defaults_and_bad_values(monkeypatch):
    assert SPECS_BY_KEY["QWEN_PROXY_ACTIVITY"].default == 4 == Settings().activity
    assert SPECS_BY_KEY["QWEN_PROXY_NEWCHAT_JITTER"].default == 1.0 == Settings().newchat_jitter
    assert TurnLimiter().newchat_jitter == 1.0
    monkeypatch.setenv("QWEN_PROXY_ACTIVITY", "0")
    monkeypatch.setenv("QWEN_PROXY_NEWCHAT_JITTER", "0")
    settings = load_settings()
    assert settings.activity == 0 and settings.newchat_jitter == 0.0
    for key, bad in (("QWEN_PROXY_ACTIVITY", "-1"), ("QWEN_PROXY_ACTIVITY", "61"), ("QWEN_PROXY_ACTIVITY", "often"),
                     ("QWEN_PROXY_NEWCHAT_JITTER", "-0.5"), ("QWEN_PROXY_NEWCHAT_JITTER", "nan")):
        monkeypatch.setenv(key, bad)
        assert load_settings().get(key) == SPECS_BY_KEY[key].default   # soft: logged, the default used
        monkeypatch.delenv(key)
    set_settings(Settings(newchat_jitter=2.5))
    assert TurnLimiter().newchat_jitter == 2.5
