"""front_window.py: whose Chrome comes to the front when several accounts need the person at once. The real wait for a captcha,
the real focus code and the order between them; the pages and the system's part are fakes."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qwen_proxy import captcha, front_window, notify, relogin, tab_state
from qwen_proxy.captcha import CaptchaState, wait_for_human
from qwen_proxy.errors import CaptchaRequired, QwenBlocked
from qwen_proxy.front_window import FRONT
from test_accounts_state import until


class Account:
    """What the captcha, the login and the order of the windows look at of an added account."""

    def __init__(self, label: str, tmp_path) -> None:
        self.id, self.label = f"browser-{label}", label
        self.captcha = CaptchaState()
        self.relogin = relogin.ReloginState(path=tmp_path / f"{label}.json")


class Window:
    """The Chrome tab of one account, with a captcha in it until ``kind`` is None."""

    def __init__(self, label: str, raised: list[str], tmp_path) -> None:
        self.label, self.raised = label, raised
        self.account = None if label == "default" else Account(label, tmp_path)
        self.kind: str | None = "slider"
        self.closed = self.blocks = False
        self.sent: list[str] = []
        self.hold: tuple[str, int, asyncio.Event] | None = None           # it hangs in this command, the n-th time

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        if expression == captcha._VISIBLE_JS:
            return self.kind
        if expression == tab_state.TAB_JS:
            return {"state": "visible", "hidden": False, "focus": True, "input_s": 1.0}
        return "Qwen" if expression == "document.title" else {"state": "blocked" if self.blocks else "waiting"}

    async def send(self, method, params=None, *, timeout=30):
        self.sent.append(method)
        if self.hold is not None and (method, self.sent.count(method)) == self.hold[:2]:
            await self.hold[2].wait()
        return {}

    def focus(self, **how):
        return notify.focus_chrome(self, **how)

    def wait(self, timeout: float = 30) -> asyncio.Task:
        return asyncio.ensure_future(wait_for_human(self, timeout=timeout))


@pytest.fixture
async def windows(monkeypatch, tmp_path):
    """``raised``: the windows the system was asked to bring forward, in order."""
    raised: list[str] = []
    monkeypatch.setattr(captcha, "_POLL", 0.002)
    monkeypatch.setattr(captcha, "_BLOCK_CHECK", 0.01)
    monkeypatch.setattr(captcha, "CAPTCHA", CaptchaState())
    monkeypatch.setattr(front_window, "_POLL", 0.002)
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: raised.append(page.label))
    notify.set_sound(False)
    notify.set_focus(True)
    made = {name: Window(name, raised, tmp_path) for name in ("a", "b", "c", "default")}
    yield SimpleNamespace(raised=raised, **made)
    for window in made.values():
        window.kind = None
        captcha._state(window).unblock()
    notify.set_sound(None)
    notify.set_focus(None)


async def settle() -> None:
    """Long enough for whatever would come forward by mistake."""
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("how", ["solved", "timeout", "cancelled"])
async def test_the_first_window_stays_and_the_next_comes_when_it_is_over(windows, how):
    w = windows
    first = w.a.wait(2.0 if how == "timeout" else 30)
    await until(lambda: w.raised == ["a"])
    for later in (w.b, w.c):
        later.wait()
        await until(lambda later=later: captcha._state(later).pending)
        await settle()
    assert w.raised == ["a"] and w.b.sent.count("Page.bringToFront") == 0
    if how == "solved":
        w.a.kind = None
        await first
    elif how == "cancelled":
        first.cancel()
    else:
        with pytest.raises(CaptchaRequired):
            await first
    await until(lambda: w.raised == ["a", "b"])
    await settle()
    assert w.raised == ["a", "b"]
    w.b.kind = None
    await until(lambda: w.raised == ["a", "b", "c"])


async def test_between_two_looks_a_later_account_does_not_jump_the_queue(windows, monkeypatch):
    w = windows
    monkeypatch.setattr(front_window, "_POLL", 60)                        # nobody looks again during this test
    first = w.a.wait()
    await until(lambda: w.raised == ["a"])
    for later in (w.b, w.c):
        later.wait()
        await until(lambda later=later: later.account in FRONT._waiting)
    w.a.kind = None
    await first
    await w.c.focus()                                                     # one more request there meets the captcha
    assert w.raised == ["a"] and "Page.bringToFront" not in w.c.sent
    await w.b.focus()
    assert w.raised == ["a", "b"]


async def test_a_window_that_waits_its_turn_holds_up_no_request(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    second = w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    w.b.kind = None                                                       # solved where it is, in the background
    await asyncio.wait_for(second, 1)
    w.a.kind = None
    await settle()
    assert w.raised == ["a"]                                              # nothing is left to show


async def test_a_click_goes_first_and_the_others_come_after_it(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    await w.b.focus(asked=True)
    assert w.raised == ["a", "b"]
    w.a.wait()                                                            # one more request on A, and a new captcha on C
    w.c.wait()
    await settle()
    assert w.raised == ["a", "b"]
    w.b.kind = None
    await until(lambda: w.raised == ["a", "b", "a"])
    w.a.kind = None
    await until(lambda: w.raised == ["a", "b", "a", "c"])


async def test_a_click_for_an_account_that_waits_for_nothing_only_shows_it(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await w.c.focus(asked=True)
    w.a.kind = None
    await until(lambda: w.raised == ["a", "c", "b"])


@pytest.mark.parametrize(("at", "count"), [("Browser.getWindowForTarget", 2), ("Page.bringToFront", 1)])
async def test_a_click_beats_a_window_that_is_just_being_raised(windows, at, count):
    w, go_on = windows, asyncio.Event()                                   # (the first getWindowForTarget only reads the tab)
    w.b.hold = (at, count, go_on)
    w.b.wait()
    await until(lambda: w.b.sent.count(at) == count)
    w.a.wait()
    await until(lambda: captcha._state(w.a).pending)
    await w.a.focus(asked=True)
    go_on.set()
    await settle()
    assert w.raised == ["a"] and w.b.sent.count("Page.bringToFront") == (at == "Page.bringToFront")


async def test_a_click_ends_on_top_of_a_window_the_system_is_already_raising(windows, monkeypatch):
    w = windows
    started, go_on = threading.Event(), threading.Event()

    def slow(title, page):
        if page is w.b:
            started.set()
            go_on.wait(5)
        w.raised.append(page.label)

    monkeypatch.setattr(notify, "_focus_os_window", slow)
    w.b.wait()
    await until(started.is_set)
    click = asyncio.ensure_future(w.c.focus(asked=True))
    await settle()
    go_on.set()
    await click
    assert w.raised == ["b", "c"]


async def test_a_block_alone_comes_to_the_front_as_ever(windows):
    w = windows
    w.a.kind = "block"
    with pytest.raises(QwenBlocked):
        await w.a.wait()
    await until(lambda: w.raised == ["a"])


async def test_a_block_never_covers_a_captcha_that_can_be_solved(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.kind = "block"
    with pytest.raises(QwenBlocked):
        await w.b.wait()
    w.c.wait()
    await settle()
    assert w.raised == ["a"]
    w.a.kind = None
    await until(lambda: w.raised == ["a", "c"])                           # C came after the block, and can be solved
    w.c.kind = None
    await until(lambda: w.raised == ["a", "c", "b"])


async def test_a_captcha_covers_a_block_which_does_not_come_back(windows):
    w = windows
    w.a.kind = "block"
    with pytest.raises(QwenBlocked):
        await w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: w.raised == ["a", "b"])
    w.b.kind = None
    await settle()
    assert w.raised == ["a", "b"]


async def test_a_captcha_that_ends_in_a_block_makes_room(windows):
    w = windows
    first = w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    w.a.blocks = True                                                     # the person's drag was refused for good
    with pytest.raises(QwenBlocked):
        await first
    await until(lambda: w.raised == ["a", "b"])
    await settle()
    assert w.raised == ["a", "b"]


async def test_a_block_somebody_asked_to_see_gives_way_to_a_captcha_too(windows):
    w = windows
    w.a.kind = "block"
    with pytest.raises(QwenBlocked):
        await w.a.wait()
    await until(lambda: w.raised == ["a"])
    await w.a.focus(asked=True)
    w.b.wait()                                                            # the block outlasts all the time this one has
    await until(lambda: w.raised == ["a", "a", "b"])


async def test_a_click_on_a_block_shows_it_and_the_captcha_in_front_keeps_its_place_in_the_order(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.kind = "block"
    with pytest.raises(QwenBlocked):
        await w.b.wait()
    await w.b.focus(asked=True)
    await settle()
    assert w.raised == ["a", "b"]                                         # not taken away from the person at once
    w.c.wait()
    await settle()
    assert w.raised == ["a", "b"]
    w.a.kind = None
    await until(lambda: w.raised == ["a", "b", "c"])


async def test_a_captcha_a_later_request_still_waits_for_keeps_the_front_when_the_first_gives_up(windows):
    w = windows
    first = w.a.wait(1.0)
    await until(lambda: w.raised == ["a"])
    w.a.wait()                                                            # the same captcha, with its own time
    await until(lambda: captcha._state(w.a)._waiters == 2)
    with pytest.raises(CaptchaRequired):
        await first
    assert captcha._state(w.a).pending
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    await settle()
    assert "b" not in w.raised
    w.a.kind = None
    await until(lambda: w.raised[-1] == "b")


@pytest.fixture
def failing(windows, monkeypatch):
    """The system's part fails for the labels in ``fails``, as often as each has a way to; ``tried`` has every try."""
    def raise_it(title, page):
        failing.tried.append(page.label)
        ways = failing.fails.get(page.label)
        if ways:
            return ways.pop(0)()
        windows.raised.append(page.label)

    failing = SimpleNamespace(tried=[], fails={})
    monkeypatch.setattr(notify, "_focus_os_window", raise_it)
    return failing


def breaks():
    raise OSError("no window yet")


async def b_and_c_wait_behind_a(w):
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    for later in (w.b, w.c):
        later.wait()
        await until(lambda later=later: later.account in FRONT._waiting)


@pytest.mark.parametrize("how", [breaks, lambda: False], ids=["an error", "the system says no"])
async def test_a_raise_that_fails_is_tried_once_more(windows, failing, how):
    w = windows
    failing.fails["b"] = [how]
    await b_and_c_wait_behind_a(w)
    w.a.kind = None
    await until(lambda: w.raised == ["a", "b"])
    await settle()
    assert failing.tried == ["a", "b", "b"]                               # and not again after it worked


async def test_a_raise_that_fails_again_is_left_at_that(windows, failing):
    w = windows
    failing.fails["b"] = [breaks] * 99
    await b_and_c_wait_behind_a(w)
    w.a.kind = None
    await until(lambda: len(failing.tried) >= 3)
    await settle()
    assert failing.tried == ["a", "b", "b"]
    w.b.kind = None
    await until(lambda: w.raised == ["a", "c"])


async def test_what_is_over_before_the_second_try_is_not_raised_and_the_last_one_still_comes(windows, failing):
    w = windows

    def over():
        w.b.closed = True
        raise OSError("gone")

    failing.fails["b"] = [over]
    await b_and_c_wait_behind_a(w)
    w.a.kind = None
    await until(lambda: w.raised == ["a", "c"])
    assert failing.tried == ["a", "b", "c"]


async def test_a_login_for_the_person_counts_like_a_captcha(windows):
    w = windows
    w.a.account.relogin.waiting = time.time()
    await w.a.focus()
    w.b.wait()
    await settle()
    assert w.raised == ["a"]
    w.a.account.relogin.waiting = None
    await until(lambda: w.raised == ["a", "b"])


async def test_one_account_is_as_before(windows):
    w = windows
    waits = [w.default.wait(), w.default.wait()]
    await until(lambda: w.raised == ["default"])                          # once for both, at once
    await settle()
    assert w.raised == ["default"] and FRONT._task is None and w.default.sent.count("Page.bringToFront") == 1
    w.default.kind = None
    await asyncio.gather(*waits)


async def test_with_focus_switched_off_meanwhile_nothing_comes_forward(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    notify.set_focus(False)
    w.a.kind = None
    await settle()
    assert w.raised == ["a"]


async def test_a_closed_window_keeps_nobody_waiting(windows):
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    w.a.closed = True
    await until(lambda: w.raised == ["a", "b"])


async def test_what_a_loop_that_is_gone_left_behind_stops_nothing(windows):
    w = windows
    old = asyncio.new_event_loop()
    FRONT._task = old.create_future()
    old.close()
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b).pending)
    w.a.kind = None
    await until(lambda: w.raised == ["a", "b"])


async def test_what_needs_no_person_brings_no_tab_over_the_window_in_use(windows, monkeypatch):
    """The solver, and the end of a login the proxy did itself."""
    w = windows
    monkeypatch.setattr(captcha, "_find_widget", AsyncMock(return_value={"state": "none"}))

    async def both(window) -> int:
        window.sent.clear()
        await captcha._solve(window, 1)
        popups = relogin._Popups(window)
        popups._ids = ["popup"]
        await popups.close(targets=True)
        return window.sent.count("Page.bringToFront")

    assert await both(w.b) == 2
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    assert await both(w.b) == 0 and await both(w.a) == 2
    w.a.kind = None
    await until(lambda: not captcha._state(w.a).pending)
    assert await both(w.b) == 2
