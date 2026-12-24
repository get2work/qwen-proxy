"""The slider auto-solver in captcha.py (QWEN_PROXY_CAPTCHA_SOLVE).

Most tests drive the REAL solver, through ``wait_for_human`` (what BrowserTransport calls), against
tests/fixtures/captcha/: a fake chat page with baxia's dialog and a punish page whose nc_fake.js
reproduces nc.js's DOM, drag handler, snap-back and verdict classes. A local HTTP server serves it to a
headless Chrome launched for this module on its own port and profile (never the user's 9222). Every CDP
call the solver makes is recorded and audited. Those tests skip when no Chromium-based browser is found.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import http.server
import json
import logging
import random
import socket
import subprocess
import threading
import warnings
from pathlib import Path

import aiohttp
import pytest

from qwen_proxy import captcha, cdp, notify, tab_state
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.captcha import CaptchaState, solve_attempts, wait_for_human
from qwen_proxy.cdp import CDPPage
from qwen_proxy.errors import CaptchaRequired, QwenBlocked, TransportError
from qwen_proxy.settings import Settings, set_settings

FIXTURES = Path(__file__).parent / "fixtures" / "captcha"
NC_PREFIX = captcha._NC_JS.split("__ARGS__", 1)[0]


def solver_on(attempts: int | None = None, *, block_backoff: int = 300) -> None:
    settings = Settings()
    settings.captcha_solve = True  # declared by settings.py with part B; setattr works before and after
    if attempts is not None:
        settings.captcha_solve_attempts = attempts
    settings.block_backoff = block_backoff
    set_settings(settings)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name, value in {"_POLL": 0.02, "_BEEP_EVERY": 0.05, "_PACE": 0.3, "_SOLVE_POLL": 0.05,
                        "_WIDGET_WAIT": 3.0, "_VERDICT_WAIT": 4.0, "_GONE_WAIT": 3.0, "_ESCALATION_WAIT": 0.5,
                        "_BLOCK_CHECK": 0.1}.items():
        monkeypatch.setattr(captcha, name, value)
    monkeypatch.setattr(captcha, "CAPTCHA", CaptchaState())
    beeps: list[int] = []
    monkeypatch.setattr(notify, "beep", lambda: beeps.append(1))
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: None)
    notify.set_focus(False)
    yield beeps
    notify.set_sound(None)
    notify.set_focus(None)


def solver() -> dict:
    return captcha.CAPTCHA.snapshot()["solver"]


# -- settings and the drag path (no browser) ------------------------------------------------


def test_solver_is_off_by_default_and_attempts_are_clamped():
    assert solve_attempts() == 0 and solver()["enabled"] is False
    for wanted, used in ((None, 1), (1, 1), (2, 2), (5, 2), (0, 1), ("x", 1)):
        solver_on(wanted)
        assert solve_attempts() == used, wanted
    assert solver()["enabled"] is True


@pytest.mark.parametrize("seed", range(40))
def test_drag_path_is_monotonic_bounded_and_humanly_timed(seed):
    rng = random.Random(seed)
    distance = rng.uniform(150, 330)
    path = captcha._drag_path(distance, rng)
    xs = [dx for dx, _, _ in path]
    assert xs == sorted(xs) and xs[-1] == round(distance, 1) and max(xs) <= round(distance, 1)
    assert 22 + 6 + 1 <= len(path) <= 38 + 10 + 1
    assert all(abs(dy) <= 2.5 for _, dy, _ in path)
    assert 0.45 <= sum(p for _, _, p in path) <= 1.6
    knee = next(i for i, x in enumerate(xs) if x >= 0.85 * distance)
    slow = [p for _, _, p in path[knee + 1:]]
    fast_part = [p for _, _, p in path[3:knee]]
    assert sum(slow) / len(slow) > sum(fast_part) / len(fast_part)     # it settles onto the end


# -- the fake punish page in a private headless Chrome --------------------------------------


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(FIXTURES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class Chrome:
    """The module's headless Chrome (own port and profile, never 9222), launched again when it died.

    Once, mid-suite, it went away ("DevTools socket closed", then connection refused) and every later test of
    the module failed; :meth:`port` checks it before each page is opened.
    """

    def __init__(self, executable: str, profiles) -> None:
        self.executable = executable
        self.profiles = profiles
        self.proc: subprocess.Popen | None = None
        self._port = 0
        self.launches = 0

    async def port(self) -> int:
        if self.proc is not None and self.proc.poll() is None and await cdp.probe(self._port) is not None:
            return self._port
        if self.proc is not None:
            # The exit code tells a crash from a kill by something else; keep it for whoever reads the run.
            warnings.warn(f"headless Chrome on port {self._port} is gone (exit code {self.proc.poll()}); "
                          "launching another", stacklevel=1)
            cdp._terminate(self.proc)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self._port = sock.getsockname()[1]
        assert self._port != cdp.DEFAULT_PORT
        self.proc = await cdp.launch_chrome(port=self._port, profile=self.profiles.mktemp("chrome-profile"),
                                            headless=True, executable=self.executable)
        self.launches += 1
        return self._port

    def stop(self) -> None:
        if self.proc is not None:
            cdp._terminate(self.proc)


@pytest.fixture(scope="module")
def headless_chrome(tmp_path_factory):
    try:
        executable = cdp.find_browser(None)
    except TransportError:
        pytest.skip("no Chromium-based browser installed")
    browser = Chrome(executable, tmp_path_factory)
    yield browser
    browser.stop()


class RecordingPage(CDPPage):
    """A real DevTools session that keeps every command sent through it."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[tuple[str, dict]] = []

    async def send(self, method, params=None, *, timeout=30):
        self.calls.append((method, dict(params or {})))
        return await super().send(method, params, timeout=timeout)

    async def look(self, expression: str):
        """Read the page without the read showing up in ``calls``."""
        result = await CDPPage.send(self, "Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return (result.get("result") or {}).get("value")


@pytest.fixture
async def open_page(headless_chrome, site):
    pages: list[RecordingPage] = []

    async def opener(query: str) -> RecordingPage:
        port = await headless_chrome.port()
        async with aiohttp.ClientSession() as session:
            async with session.put(f"http://127.0.0.1:{port}/json/new?about:blank") as resp:
                target = await resp.json(content_type=None)
        page = await RecordingPage.connect(target["webSocketDebuggerUrl"], _target=target)
        pages.append(page)
        await CDPPage.send(page, "Page.navigate", {"url": f"{site}/top.html?{query}"})
        for _ in range(200):
            if await page.look("typeof window.__verifications === 'number' && document.readyState === 'complete'"):
                break
            await asyncio.sleep(0.025)
        else:
            raise AssertionError("the fake page did not load")
        return page

    yield opener
    for page in pages:
        if not page.closed:
            with contextlib.suppress(Exception):
                await CDPPage.send(page, "Page.close", timeout=5)
        await page.close()


FOCUS = {"Browser.getWindowForTarget", "Page.bringToFront"}   # notify.focus_chrome, for the person
READS = {captcha._VISIBLE_JS, tab_state.TAB_JS}                 # + _NC_JS probes; the tab read adds getWindowForTarget


async def audit(page: RecordingPage, *, presses: int, index: int = 1, frame: str = "punish",
                focus: bool = False) -> list[dict]:
    """Only reads, the slider handle's drag and (with focus on) bringToFront were sent; only the handle was pressed."""
    methods = {method for method, _ in page.calls}
    assert methods <= {"Runtime.evaluate", "Input.dispatchMouseEvent", "Page.bringToFront", "Browser.getWindowForTarget"} \
        | (FOCUS if focus else set())
    for method, params in page.calls:
        if method == "Runtime.evaluate":
            expr = params["expression"]
            assert expr in READS or expr.startswith(NC_PREFIX) or (focus and expr == "document.title"), expr[:80]
    mouse = [p for m, p in page.calls if m == "Input.dispatchMouseEvent"]
    assert [p["type"] for p in mouse if p["type"] != "mouseMoved"] == ["mousePressed", "mouseReleased"] * presses
    assert all(p.get("button") in ("left", "none") for p in mouse)
    events = await page.look("window.__events")
    assert [e for e in events if e["type"] not in ("mousedown", "mouseup", "click")] == []        # no key, no input
    handle = f"nc_{index}_n1z"
    downs = [e for e in events if e["type"] == "mousedown"]
    assert downs == [{"type": "mousedown", "id": handle, "frame": frame}] * presses
    # A click can only land on the handle or what holds it (press and release on the moved handle).
    allowed = {handle, f"nc_{index}_n1t", f"nc_{index}_wrapper", f"nc_{index}__scale_text", ""}
    assert all(e["id"] in allowed for e in events if e["type"] == "click"), events
    return mouse


async def person_solves(page: RecordingPage, *waiting: asyncio.Future) -> list:
    """Once the captcha is handed over, the person in Chrome solves it; returns what each waiter ended with."""
    for _ in range(800):
        if solver()["handed_to_human"] or all(w.done() for w in waiting):
            break
        await asyncio.sleep(0.02)
    assert solver()["handed_to_human"] == 1 and captcha.CAPTCHA.pending
    await asyncio.sleep(0.12)                     # a beep or two
    await page.look("document.getElementById('dialog').style.display = 'none'")
    results = await asyncio.gather(*waiting, return_exceptions=True)
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "solved" and not captcha.CAPTCHA.pending
    return results


def waiter(page: RecordingPage, timeout: float = 30) -> asyncio.Future:
    return asyncio.ensure_future(wait_for_human(page, timeout=timeout))


async def test_clean_solve_lets_the_page_resend(open_page, fast, caplog, monkeypatch):
    monkeypatch.setattr(captcha, "_PACE", 1.0)          # the real timing once
    solver_on()
    page = await open_page("mode=ok")
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.captcha"):
        await wait_for_human(page, timeout=30)
    snap = captcha.CAPTCHA.snapshot()
    assert snap["last_outcome"] == "auto-solved" and not snap["pending"] and snap["count"] == 1
    assert snap["solver"] == {"enabled": True, "solving": False, "attempts": 1, "solved": 1, "failed": 0,
                              "handed_to_human": 0, "last": "solved"}
    assert fast == []                                    # no beep: nobody was called
    assert await page.look("window.__resent") == 1 and await page.look("window.__verifications") == 1
    await audit(page, presses=1)
    moves = await page.look("window.__moves")
    xs = [x for x, _ in moves]
    assert len(moves) >= 22 and xs == sorted(xs)
    assert 0.5 <= (moves[-1][1] - moves[0][1]) / 1000 <= 2.5
    assert any("captcha auto-solve: solved (slider nc_1, distance 258 px," in r.getMessage() for r in caplog.records)


async def test_a_dead_browser_is_launched_again_for_the_next_page(open_page, headless_chrome):
    await open_page("mode=ok")
    launches, old = headless_chrome.launches, headless_chrome.proc
    old.kill()                                           # what the review run saw: Chrome gone mid-module
    old.wait(timeout=10)
    with pytest.warns(UserWarning, match=r"is gone \(exit code"):
        page = await open_page("mode=ok")
    assert headless_chrome.launches == launches + 1 and headless_chrome.proc is not old
    solver_on()
    await wait_for_human(page, timeout=30)
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "auto-solved"


async def test_rotating_index_is_read_from_the_dom(open_page):
    solver_on()
    page = await open_page("mode=ok&index=2")
    await wait_for_human(page, timeout=30)
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "auto-solved"
    await audit(page, presses=1, index=2)


async def test_scaled_dialog_and_late_widget(open_page):
    solver_on()
    page = await open_page("mode=ok&scale=0.8&mount=700")
    await wait_for_human(page, timeout=30)
    assert solver()["solved"] == 1
    mouse = await audit(page, presses=1)
    press = next(p for p in mouse if p["type"] == "mousePressed")
    release = next(p for p in mouse if p["type"] == "mouseReleased")
    assert release["x"] - press["x"] == pytest.approx(259 * 0.8, abs=0.2)      # (258 + overshoot) scaled


async def test_slider_rendered_in_the_page_itself(open_page):
    solver_on()
    page = await open_page("mode=ok&nc=page")
    await wait_for_human(page, timeout=30)
    assert solver()["solved"] == 1
    await audit(page, presses=1, frame="top")


async def test_short_drag_snaps_back_and_goes_to_the_person(open_page, fast):
    solver_on()
    page = await open_page("mode=ok&extra=30")          # the handle would have to go 30 px past the track
    waiting = waiter(page)
    for _ in range(400):
        if solver()["handed_to_human"]:
            break
        await asyncio.sleep(0.02)
    left = "document.querySelector('iframe').contentDocument.getElementById('nc_1_n1z').style.left"
    assert await page.look(left) == "0px" and await page.look("window.__verifications") == 0
    await person_solves(page, waiting)
    assert solver() == {"enabled": True, "solving": False, "attempts": 1, "solved": 0, "failed": 1,
                        "handed_to_human": 1, "last": "short"}
    assert fast                                          # the person was called
    await audit(page, presses=1)


async def test_unsolved_after_a_failed_drag_times_out_as_before(open_page, fast):
    solver_on()
    page = await open_page("mode=warn")
    with pytest.raises(CaptchaRequired, match="not solved within"):
        await wait_for_human(page, timeout=2.5)
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "timeout" and fast
    await audit(page, presses=1)


async def test_two_attempts_allowed_retry_a_snapped_widget(open_page):
    solver_on(2)
    page = await open_page("mode=ok&extra=30")
    await person_solves(page, waiter(page))
    assert solver()["attempts"] == 2 and solver()["failed"] == 2
    await audit(page, presses=2)


async def test_failure_class_hands_over_with_beep_and_focus(open_page, fast):
    solver_on()
    notify.set_focus(True)
    page = await open_page("mode=warn")
    await person_solves(page, waiter(page))
    assert solver()["last"] == "failed" and solver()["failed"] == 1
    assert fast                                          # beeped for the person
    methods = [m for m, _ in page.calls]
    assert "Browser.getWindowForTarget" in methods[methods.index("Input.dispatchMouseEvent"):]   # focused after the drag
    await audit(page, presses=1, focus=True)


async def test_hard_block_after_the_drag_answers_every_waiter_at_once(open_page, caplog, fast):
    solver_on(2)
    page = await open_page("mode=block")
    first = [waiter(page), waiter(page)]
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.captcha"):
        results = await asyncio.wait_for(asyncio.gather(*first, return_exceptions=True), 10)
    try:
        assert all(isinstance(r, QwenBlocked) for r in results), results
        assert solver()["last"] == "blocked:300" and solver()["attempts"] == 1 and solver()["handed_to_human"] == 0
        assert "captcha auto-solve: blocked:300 (hard block) (slider nc_1, distance 258 px" in caplog.text
        snap = captcha.CAPTCHA.snapshot()
        assert snap["state"] == "blocked" and snap["last_outcome"] == "blocked" and not snap["pending"]
        assert snap["blocked"]["code"] == "300" and snap["blocked"]["detail"] == "aB3xYz"
        assert 295 < results[0].retry_after <= 300 and results[0].http_status == 503
        calls = len(page.calls)
        with pytest.raises(QwenBlocked):                  # a later waiter: no wait, no page read
            await wait_for_human(page, timeout=30)
        assert len(page.calls) == calls
        await asyncio.sleep(0.12)
        assert fast                                      # the beep goes on during the block
        await audit(page, presses=1)
    finally:
        captcha.CAPTCHA.unblock()


@pytest.mark.parametrize("solve", [True, False])
async def test_a_block_already_showing_is_never_dragged_or_waited_on(open_page, solve):
    if solve:
        solver_on()
    page = await open_page("mode=blocknow")
    began = asyncio.get_running_loop().time()
    with pytest.raises(QwenBlocked, match="Qwen is blocking requests"):
        await wait_for_human(page, timeout=30)
    try:
        assert asyncio.get_running_loop().time() - began < 2
        assert solver()["attempts"] == 0 and solver()["handed_to_human"] == 0
        await audit(page, presses=0)
    finally:
        captcha.CAPTCHA.unblock()


async def test_a_persons_drag_that_ends_in_a_block_ends_the_wait(open_page):
    page = await open_page("mode=ok")                   # solver off: the person drags
    waiting = waiter(page)
    await asyncio.sleep(0.3)
    assert not waiting.done()
    frame = "document.querySelector('iframe').contentDocument"
    await page.look(f"{frame}.getElementById('nocaptcha').innerHTML = '<div class=\"errloading\">blocked (error:xY12ab)</div>'")
    with pytest.raises(QwenBlocked):
        await asyncio.wait_for(waiting, 5)
    try:
        assert captcha.CAPTCHA.snapshot()["blocked"]["detail"] == "xY12ab"
    finally:
        captcha.CAPTCHA.unblock()


async def test_block_backoff_zero_keeps_the_old_wait_for_a_person(open_page):
    solver_on(block_backoff=0)
    page = await open_page("mode=blocknow")
    await person_solves(page, waiter(page))
    assert solver()["attempts"] == 0 and solver()["handed_to_human"] == 1 and not captcha.CAPTCHA.blocked


@pytest.mark.parametrize("esc", [100, 200, 260])
async def test_an_escalation_is_named(open_page, caplog, esc):
    solver_on(2)
    page = await open_page(f"mode=warn&esc={esc}")
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.captcha"):
        await person_solves(page, waiter(page))
    assert solver()["last"] == f"escalated:{esc}" and solver()["attempts"] == 1      # never dragged again
    assert f"captcha auto-solve: escalated:{esc} ({captcha.ESCALATIONS[esc]})" in caplog.text
    await audit(page, presses=1)


@pytest.mark.parametrize("query, reason", [("mode=nowidget", "no_widget"), ("mode=ok&cover=1", "skipped:covered")])
async def test_no_drag_without_a_ready_slider(open_page, monkeypatch, caplog, query, reason):
    monkeypatch.setattr(captcha, "_WIDGET_WAIT", 1.0)
    solver_on()
    page = await open_page(query)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.captcha"):
        await person_solves(page, waiter(page))
    assert solver()["attempts"] == 0 and solver()["handed_to_human"] == 1
    assert f"captcha auto-solve: no drag ({reason}); leaving it to a person" in caplog.text
    assert not [p for m, p in page.calls if m == "Input.dispatchMouseEvent"]
    await audit(page, presses=0)


async def test_solver_off_by_default_never_touches_the_page(open_page, fast):
    page = await open_page("mode=ok")
    with pytest.raises(CaptchaRequired):
        await wait_for_human(page, timeout=1)
    assert solver() == {"enabled": False, "solving": False, "attempts": 0, "solved": 0, "failed": 0,
                        "handed_to_human": 1, "last": None}
    assert fast and page.calls and {m for m, _ in page.calls} == {"Runtime.evaluate", "Browser.getWindowForTarget"}
    assert all(p["expression"] in READS or p["expression"].startswith(NC_PREFIX)
               for m, p in page.calls if m == "Runtime.evaluate")
    await audit(page, presses=0)


async def test_waiters_share_one_attempt(open_page):
    solver_on()
    page = await open_page("mode=warn")
    first = [waiter(page), waiter(page)]
    await asyncio.sleep(0.3)
    assert captcha.CAPTCHA.solving
    late = waiter(page)                                  # joins the same captcha mid-drag
    assert await person_solves(page, *first, late) == [None, None, None]
    assert solver()["attempts"] == 1 and captcha.CAPTCHA.count == 1
    await audit(page, presses=1)


async def test_passed_but_dialog_never_closes_goes_to_the_person(open_page, monkeypatch):
    monkeypatch.setattr(captcha, "_GONE_WAIT", 1.0)
    solver_on()
    page = await open_page("mode=stuck")
    await person_solves(page, waiter(page))
    assert solver()["last"] == "stuck" and solver()["failed"] == 1


async def test_focus_setting_brings_the_tab_forward_before_the_drag(open_page):
    solver_on()
    notify.set_focus(True)
    page = await open_page("mode=ok")
    await wait_for_human(page, timeout=30)
    methods = [m for m, _ in page.calls]
    front = methods.index("Page.bringToFront")
    assert page.calls[0] == ("Runtime.evaluate", {"expression": captcha._VISIBLE_JS, "returnByValue": True,
                                                  "awaitPromise": False, "userGesture": True})
    assert front < methods.index("Input.dispatchMouseEvent")       # forward before the drag...
    assert methods.index("Browser.getWindowForTarget") < front     # ...and the tab read before that
    await audit(page, presses=1)


# -- through BrowserTransport (the caller), on the fake DevTools of test_b_browser -----------------


async def test_browser_transport_request_goes_through_after_an_auto_solve(fast):
    from test_b_browser import CHALLENGE, FakeChrome, Resp
    from test_b_browser import fast as fast_transport

    solver_on()
    async with FakeChrome() as chrome:
        tab = chrome.add_tab("https://chat.qwen.ai/c/abc")
        plain = tab.evaluate
        probes: list = []

        def evaluate(expression):
            if "/*nc*/" in expression:
                args = json.loads(expression.split("/*nc*/", 1)[1][:-1])
                probes.append(args)
                base = {"index": 1, "distance": 260, "left": 0}
                if args:
                    return {"state": "ready", "x": 300.0, "y": 200.0, "scale": 1, **base}
                if not any(probes):                      # the hard-block check before the drag
                    return {"state": "waiting", **base}
                tab.captcha = None                       # nc.js passed; baxia closes the dialog
                return {"state": "passed", **base, "left": 260}
            return plain(expression)

        tab.evaluate = evaluate
        answers = iter([Resp(ct="text/html", text=CHALLENGE), Resp(text='{"success": true}')])

        def route(args):
            if not probes:
                tab.captcha = "slider"
            return next(answers)

        chrome.routes["/api/v2/x"] = route
        transport = fast_transport(BrowserTransport(Settings(), port=chrome.port))
        try:
            assert await transport.fetch_json("/api/v2/x") == {"success": True}
        finally:
            await transport.close()
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "auto-solved" and solver()["solved"] == 1
    assert probes[0] is None and probes[1] and probes[-1] is None and tab.mouse >= 22 + 4 + 2 and fast == []


def test_health_and_dashboard_status_carry_the_solver_counters():
    from test_dashboard_api import serve

    captcha.CAPTCHA.record("solved")
    captcha.CAPTCHA.record("short")
    captcha.CAPTCHA.begin()
    captcha.CAPTCHA.hand_to_human()
    captcha.CAPTCHA.hand_to_human()                      # once per captcha
    settings = Settings()
    settings.captcha_solve = True
    with serve(settings) as http:
        health = http.get("/health").json()["captcha"]
        status = http.get("/ui/api/status").json()["health"]["captcha"]
    expected = {"enabled": True, "solving": False, "attempts": 2, "solved": 1, "failed": 1, "handed_to_human": 1,
                "last": "short"}
    assert health["solver"] == expected and status["solver"] == expected and health["pending"] is True
