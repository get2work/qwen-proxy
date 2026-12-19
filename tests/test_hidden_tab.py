"""The Qwen tab's visibility, focus emulation, no ticks into a hidden tab, and the fast 503 on a captcha hard block.

Transport parts run BrowserTransport against test_b_browser's fake DevTools page (FakeTab answers TAB_JS and
BAXIA_READY_JS with ``tab.hidden``/``has_focus``/``input_s`` and Browser.getWindowForTarget with ``tab.window``).
TAB_JS itself, and focus emulation, run in a real headless Chrome (test_captcha_solver's fixtures); a page that is
really hidden, and what baxia makes of focus emulation, can only be seen live.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from fakes import collect
from qwen_proxy import browser as browser_mod
from qwen_proxy import captcha, cdp, tab_state
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.captcha import CaptchaState
from qwen_proxy.contracts import completion_path
from qwen_proxy.errors import QwenBlocked
from qwen_proxy.mcp.agent import HttpStatusError
from qwen_proxy.mcp.server import explain
from qwen_proxy.server import eventlog
from qwen_proxy.server.errors import error_response
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import CHALLENGE, FakeChrome, Resp, fast, quiet_captcha  # noqa: F401 (autouse fixture)
from test_b_captcha import Clock
from test_captcha_solver import headless_chrome, open_page, site  # noqa: F401 (fixtures)
from test_dashboard_api import serve
from test_fewer_challenges import run_ticks
from test_integration_chat import FakeQwen, qwen_sse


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


@pytest.fixture
def state(monkeypatch):
    """A fresh captcha state on a clock the test moves; a block it starts is ended afterwards."""
    clock = Clock()
    fresh = CaptchaState(clock)
    monkeypatch.setattr(captcha, "CAPTCHA", fresh)
    monkeypatch.setattr(captcha, "_BEEP_EVERY", 0.01)
    yield fresh, clock
    fresh.unblock()


def expressions(tab) -> list[str]:
    seen: list[str] = []
    plain = tab.evaluate

    def evaluate(expression):
        seen.append(expression)
        return plain(expression)

    tab.evaluate = evaluate
    return seen


def commands(tab) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    plain = tab.command

    def command(conn, method, params):
        seen.append((method, params))
        return plain(conn, method, params)

    tab.command = command
    return seen


# -- tab_state -------------------------------------------------------------------------------


@pytest.mark.parametrize("tab, hidden", [
    (None, None), ({}, None), ({"window": "normal"}, None),
    ({"state": "visible", "hidden": False, "window": "normal"}, False),
    ({"state": "hidden", "hidden": True}, True),
    ({"state": "visible", "hidden": False, "window": "minimized"}, True),     # what focus emulation cannot hide
    ({"state": "visible", "hidden": False, "focus": False}, False),          # unfocused is not hidden
])
def test_hidden_is_the_page_or_a_minimised_window(tab, hidden):
    assert tab_state.is_hidden(tab) is hidden


def test_describe_reads_like_a_log_line():
    tab = {"state": "hidden", "hidden": True, "focus": False, "input_s": 75.2, "window": "minimized", "tick_s": None}
    assert tab_state.describe(tab) == ("tab hidden (hidden, window minimized), focus no, last input 75.2 s ago, "
                                       "no last tick seen")
    assert tab_state.describe(None) == "tab state unknown"


# -- TAB_JS in a real page ------------------------------------------------------------------------


async def test_tab_js_reads_the_page_and_sees_trusted_input(open_page):
    page = await open_page("mode=nowidget")
    keys = await page.look("Object.getOwnPropertyNames(window).join(',')")
    first = await page.look(tab_state.TAB_JS)
    assert first["hidden"] == (first["state"] == "hidden") and isinstance(first["focus"], bool)
    assert first["input_s"] is None                                     # no input since the listener came
    await cdp.CDPPage.send(page, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 30, "y": 40})
    await asyncio.sleep(0.05)
    after = await page.look(tab_state.TAB_JS)
    assert after["input_s"] is not None and 0 <= after["input_s"] < 5
    # No named global: only a Symbol.for key.
    assert await page.look("Object.getOwnPropertyNames(window).join(',')") == keys
    assert await page.look("typeof window[Symbol.for('input-seen')]") == "object"
    gate = await page.look(browser_mod.BAXIA_READY_JS)
    assert set(gate) == {"page", "tab", "ready"} and gate["ready"] is False and gate["tab"]["state"] == after["state"]


async def test_focus_emulation_makes_the_page_report_focus(open_page):
    page = await open_page("mode=nowidget")
    await cdp.CDPPage.send(page, "Emulation.setFocusEmulationEnabled", {"enabled": True})
    assert (await page.look(tab_state.TAB_JS))["focus"] is True


# -- 1. the tab at every send, and at a captcha ------------------------------------------------------


async def recorded(transport: BrowserTransport, path: str = "/api/v2/x") -> eventlog.RequestSummary:
    """Send one request inside a /v1 request, through the real RequestRecorder."""
    async def route(_request):
        return JSONResponse(await transport.fetch_json(path))

    app = eventlog.RequestRecorder(Starlette(routes=[Route("/v1/x", route)]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        assert (await http.get("/v1/x")).status_code == 200
    return eventlog.REQUESTS.recent(1)[0]


async def test_every_send_records_the_tab_without_an_extra_round_trip(chrome, transport, caplog):
    tab = chrome.tab()
    tab.hidden, tab.has_focus, tab.input_s = True, False, 75.0
    chrome.routes["/api/v2/x"] = Resp(text='{"success": true}')
    await transport.start()
    seen = expressions(tab)
    with caplog.at_level(logging.DEBUG, logger="qwen_proxy.browser"):
        summary = await recorded(transport)
    assert summary.tab == {"state": "hidden", "hidden": True, "focus": False, "input_s": 75.0, "tick_s": None}
    assert summary.as_dict()["tab"]["hidden"] is True
    assert tab_state.TAB_JS not in seen and seen.count(browser_mod.BAXIA_READY_JS) == 1   # rides on the gate
    assert "sending /api/v2/x: tab hidden (hidden), focus no, last input 75.0 s ago, no last tick seen" in caplog.text
    tab.hidden = False
    assert (await recorded(transport)).tab["hidden"] is False


async def test_a_new_tab_records_the_warm_up_as_our_last_input():
    async with FakeChrome() as chrome:                                  # no chat.qwen.ai tab: one is opened
        chrome.routes["/api/v2/x"] = Resp(text='{"success": true}')
        t = transport_for(chrome)
        try:
            summary = await recorded(t)
        finally:
            await t.close()
    assert chrome.tab().mouse >= 10 and 0 <= summary.tab["tick_s"] < 5


async def test_the_ticks_moves_are_our_last_input(chrome):
    chrome.routes["/api/v2/x"] = Resp(text='{"success": true}')
    t, _, seen = await run_ticks(chrome, {"activity": 6}, 1)
    try:
        assert seen
        assert 0 <= (await recorded(t)).tab["tick_s"] < 5
    finally:
        await t.close()


@pytest.mark.parametrize("hidden, window, counted", [(True, "normal", "hidden"), (False, "normal", "visible"),
                                                     (False, "minimized", "hidden")])
async def test_a_captcha_counts_how_the_tab_was(chrome, transport, state, caplog, hidden, window, counted):
    fresh, _ = state
    tab = chrome.tab()
    tab.hidden, tab.window = hidden, window
    answers = iter([Resp(ct="text/html", text=CHALLENGE), Resp(text='{"success": true}')])

    def route(args):
        tab.captcha, tab.solve_after = "puzzle", 3
        return next(answers)

    chrome.routes["/api/v2/x"] = route
    with caplog.at_level(logging.INFO, logger="qwen_proxy.captcha"):
        assert await transport.fetch_json("/api/v2/x") == {"success": True}
    snap = fresh.snapshot()
    assert snap["tab"] == {"hidden": 0, "visible": 0, "unknown": 0, counted: 1}
    assert snap["last_tab"]["window"] == window and snap["last_tab"]["hidden"] is hidden
    assert f"captcha (puzzle) appeared: tab {counted}" in caplog.text


def test_health_and_the_dashboard_show_the_tab_counts_and_the_block(state):
    fresh, _ = state
    fresh.note_tab({"state": "hidden", "hidden": True})
    fresh.note_tab({"state": "visible", "hidden": False})
    fresh.note_tab(None)
    fresh.block(300, "300", "aB3xYz")
    with serve(Settings()) as http:
        health = http.get("/health").json()["captcha"]
        status = http.get("/ui/api/status").json()["health"]["captcha"]
    for snap in (health, status):
        assert snap["tab"] == {"hidden": 1, "visible": 1, "unknown": 1} and snap["state"] == "blocked"
        assert snap["blocked"]["code"] == "300" and snap["blocked"]["remaining"] == 300.0 and snap["blocks"] == 1


# -- 2. focus emulation and the Chrome we launch ----------------------------------------------------


async def test_focus_emulation_on_attach_reload_and_reattach(chrome, transport):
    tab = chrome.tab()
    seen = commands(tab)
    chrome.routes["/api/v2/x"] = Resp(text='{"success": true}')
    emulated = lambda: [p for m, p in seen if m == "Emulation.setFocusEmulationEnabled"]  # noqa: E731
    await transport.start()
    assert emulated() == [{"enabled": True}]
    await transport.fetch_json("/api/v2/x")
    assert len(emulated()) == 1                                         # once per page load
    tab.load = 2000.5                                                   # the tab reloaded
    await transport.fetch_json("/api/v2/x")
    assert len(emulated()) == 2
    await tab.kill()                                                    # the session dropped: a new one
    await asyncio.sleep(0.05)
    await transport.fetch_json("/api/v2/x")
    assert len(emulated()) == 3
    methods = [m for m, _ in seen]
    assert methods.index("Emulation.setFocusEmulationEnabled") < methods.index("Runtime.evaluate", methods.index(
        "Emulation.setFocusEmulationEnabled"))


def test_a_chrome_we_launch_is_not_throttled_in_the_background():
    args = cdp._chrome_args(Path("chrome.exe"), 9333, Path("profile"), False)
    for flag in ("--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                 "--disable-backgrounding-occluded-windows"):
        assert flag in args
    assert args[-1] == "about:blank"


async def test_attaching_to_the_users_chrome_logs_the_window_hint_once(chrome, transport, caplog):
    chrome.routes["/api/v2/x"] = Resp(text='{"success": true}')
    with caplog.at_level(logging.INFO, logger="qwen_proxy.browser"):
        await transport.start()
        await transport.fetch_json("/api/v2/x")
    assert len([m for m in caplog.messages if "in a window of its own and do not minimise it" in m]) == 1


async def test_a_chrome_we_launched_gets_no_hint(chrome, monkeypatch, caplog):
    chrome.alive = False

    class Proc:
        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    async def fake_launch(**kw):
        chrome.alive = True
        return Proc()

    monkeypatch.setattr(cdp, "launch_chrome", fake_launch)
    t = transport_for(chrome)
    try:
        with caplog.at_level(logging.INFO, logger="qwen_proxy.browser"):
            await t.start()
    finally:
        await t.close()
    assert "launching one" in caplog.text and "window of its own" not in caplog.text


# -- 3. no ticks into a hidden tab --------------------------------------------------------------------


async def test_the_tick_sends_nothing_into_a_hidden_or_minimised_tab(chrome):
    tab = chrome.tab()
    tab.hidden = True
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 2)
    try:
        assert seen == [] and tab.inputs == [] and tab.focuses == 0      # two minutes hidden: nothing
        tab.hidden = False
        await clock.reach(clock.now + 60)
        assert seen and tab.inputs
        tab.window = "minimized"                                        # the page may still say visible
        before, inputs = len(seen), len(tab.inputs)
        await clock.reach(clock.now + 120)
        assert len(seen) == before and len(tab.inputs) - inputs <= 8  # at most the end of a movement already begun
    finally:
        await t.close()


# -- 4. a hard block answers at once -------------------------------------------------------------------


def blocking_route(chrome: FakeChrome, kind: str = "block"):
    tab = chrome.tab()
    answers = iter([Resp(ct="text/html", text=CHALLENGE), Resp(text='{"success": true}')])

    def route(args):
        tab.captcha = kind if not tab.started[:-1] else None
        return next(answers)

    chrome.routes["/api/v2/x"] = route
    return tab


async def test_a_hard_block_fails_every_request_at_once_until_it_ends(chrome, transport, state):
    fresh, clock = state
    tab = blocking_route(chrome)
    with pytest.raises(QwenBlocked) as first:
        await transport.fetch_json("/api/v2/x")
    assert first.value.http_status == 503 and first.value.code == "qwen_blocked" and first.value.retry_after == 300
    assert fresh.snapshot()["state"] == "blocked" and fresh.snapshot()["blocked"]["code"] == "waf_nc_block"
    loop = asyncio.get_running_loop()
    began = loop.time()
    for _ in range(3):
        with pytest.raises(QwenBlocked, match="retry later"):
            await transport.fetch_json("/api/v2/x")
    with pytest.raises(QwenBlocked):
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert loop.time() - began < 1 and len(tab.started) == 1            # nothing more went to Qwen
    clock.now += 301                                                    # the backoff ended
    assert await transport.fetch_json("/api/v2/x") == {"success": True}
    assert fresh.snapshot()["state"] == "none" and len(tab.started) == 2


async def test_reloading_the_tab_ends_a_block(chrome, transport, state, caplog):
    fresh, _ = state
    tab = blocking_route(chrome)
    with pytest.raises(QwenBlocked):
        await transport.fetch_json("/api/v2/x")
    with pytest.raises(QwenBlocked):                                    # same page load: still blocked
        await transport.fetch_json("/api/v2/x")
    tab.captcha, tab.load = None, 5000.5                                # the person reloaded the tab
    with caplog.at_level(logging.INFO, logger="qwen_proxy.captcha"):
        assert await transport.fetch_json("/api/v2/x") == {"success": True}
    assert not fresh.blocked and "captcha hard block cleared: the Qwen tab was reloaded" in caplog.text


async def test_the_block_beeps_and_brings_the_window_forward(chrome, transport, state, monkeypatch):
    from qwen_proxy import notify

    beeps: list[int] = []
    focused: list[object] = []
    monkeypatch.setattr(notify, "beep", lambda: beeps.append(1))

    async def focus(page):
        focused.append(page)

    monkeypatch.setattr(notify, "focus_chrome", focus)
    notify.set_sound(True)
    notify.set_focus(True)
    blocking_route(chrome)
    with pytest.raises(QwenBlocked):
        await transport.fetch_json("/api/v2/x")
    await asyncio.sleep(0.05)
    assert focused and len(beeps) >= 2


class PuzzlePage:
    """A puzzle captcha that stays up; nothing else on the page."""

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        return "puzzle" if expression == captcha._VISIBLE_JS else None

    async def send(self, method, params=None, *, timeout=30):
        return {}


async def test_a_waiter_ends_as_soon_as_another_one_sees_a_block(state, monkeypatch):
    fresh, _ = state
    monkeypatch.setattr(captcha, "_BLOCK_CHECK", 60.0)                  # not by its own periodic check
    waiting = asyncio.ensure_future(captcha.wait_for_human(PuzzlePage(), timeout=30))
    await asyncio.sleep(0.05)
    assert fresh.pending and not waiting.done()
    fresh.block(300, "300")
    with pytest.raises(QwenBlocked):
        await asyncio.wait_for(waiting, 1)
    assert fresh.snapshot()["last_outcome"] == "blocked"


async def test_block_backoff_zero_waits_for_a_person_as_before(chrome, state):
    set_settings(Settings(block_backoff=0))                             # read now, like QWEN_PROXY_CAPTCHA_SOLVE
    t = transport_for(chrome)
    try:
        tab = blocking_route(chrome)
        tab.solve_after = 3
        assert await t.fetch_json("/api/v2/x") == {"success": True}
    finally:
        await t.close()
    assert not state[0].blocked and state[0].snapshot()["last_outcome"] == "solved"


@pytest.mark.parametrize("stream", [False, True])
def test_the_server_answers_503_with_retry_after_and_no_backup(stream):
    qwen = FakeQwen(QwenBlocked("Qwen is blocking requests from this browser for now; retry later", retry_after=120.2),
                    qwen_sse("from the backup"))
    with serve(Settings(fallback_models="qwen3.7-max"), qwen) as http:
        answer = http.post("/v1/chat/completions", json={"model": "qwen4-max", "stream": stream,
                                                          "messages": [{"role": "user", "content": "hi"}]})
    assert answer.status_code == 503 and answer.headers["Retry-After"] == "121"
    retry_at = answer.json()["error"]["retry_at"]
    assert datetime.fromisoformat(retry_at).tzinfo is not None
    assert answer.json() == {"error": {"message": "Qwen is blocking requests from this browser for now; retry later",
                                       "type": "server_error", "code": "qwen_blocked", "scope": "proxy_web_session",
                                       "retry_after": 121, "retry_at": retry_at}}
    assert [c["model"] for c in qwen.called("create_chat")] == ["qwen4-max"]


def test_error_response_sets_retry_after_from_the_block():
    response = error_response(QwenBlocked("x", retry_after=0.2))
    assert response.status_code == 503 and response.headers["Retry-After"] == "1"


def test_the_mcp_tool_tells_the_agent_to_retry_later():
    text = explain(HttpStatusError(503, "Qwen is blocking", "qwen_blocked"), root="http://x", timeout=5)
    assert "blocking" in text and "Retry this call later" in text and "solve" not in text
