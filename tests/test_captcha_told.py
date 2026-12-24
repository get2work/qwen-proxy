"""How often the person is told of the same captcha while clients give up and ask again, or wait on: one raised window and one phone
alert in 3 minutes, each counted from when it got through (``captcha._Way``), the sound whenever somebody waits, and what
makes it a new captcha. Through test_captcha_chain.py's three accounts, with rotation off unless a test turns it on, or over
test_front_window.py's windows with a fake phone."""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from account_fakes import ID_A, ID_B
from qwen_proxy import captcha, notify, phone_alert
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.captcha import _TELL_AGAIN, _TELL_EVERY, _Way
from qwen_proxy.errors import TransportError
from qwen_proxy.front_window import FRONT
from test_accounts_server import ask
from test_b_browser import CHALLENGE, Resp, quiet_captcha  # noqa: F401  (autouse fixture)
from test_b_captcha import FakePage
from test_captcha_accounts import FOCUS, click, fronts
from test_captcha_chain import COMPLETIONS, WORK, three, use  # noqa: F401  (fixture: three)
from test_front_window import breaks, failing, settle, windows  # noqa: F401  (fixtures: failing, windows)
from test_integration_chat import fresh_state  # noqa: F401  (autouse fixture)
from test_moving_start import until

ACCOUNTS = pytest.mark.parametrize("account", [None, "work"])
KEPT = pytest.mark.parametrize("kept", [False, True])


@pytest.fixture
def sounds(monkeypatch) -> list[int]:
    """One entry for each alert sound that goes on now."""
    running: list[int] = []

    async def loop() -> None:
        running.append(1)
        try:
            await asyncio.sleep(3600)
        finally:
            running.pop()

    monkeypatch.setattr(captcha, "_alert_loop", loop)
    return running


@pytest.fixture
def phone(monkeypatch):
    """The alert service: ``answers`` in turn, then it takes every one. ``sends``: how often it was asked."""
    use()
    service = SimpleNamespace(sends=0, answers=[])

    async def send(*about, **more) -> bool:
        service.sends += 1
        answer = service.answers.pop(0) if service.answers else True
        return await answer if isinstance(answer, asyncio.Future) else answer

    monkeypatch.setattr(phone_alert, "send", send)
    return service


def meets(chrome) -> None:
    """The next message there meets a new captcha, and every later one the same, until the person solves it."""
    real, chrome.new = chrome.routes[COMPLETIONS], True

    def answer(args):
        if chrome.new:
            chrome.new, chrome.tab().captcha = False, "puzzle"
        return real(args) if chrome.tab().captcha is None else Resp(ct="text/html", chunks=[CHALLENGE])

    chrome.routes[COMPLETIONS] = answer


def state_of(account: str | None) -> captcha.CaptchaState:
    return captcha.CAPTCHA if account is None else RUNTIMES._web[{"work": ID_A, "home": ID_B}[account]].captcha


def later(monkeypatch, state, seconds: float) -> None:
    monkeypatch.setattr(state, "_clock", lambda: time.time() + seconds)


async def gives_up(three, sounds, account: str | None = None) -> None:  # noqa: F811
    """A client that asks, waits until all that is to happen has happened, and leaves."""
    turn = asyncio.ensure_future(ask(three.http, account))
    await until(lambda: sounds)                                                       # it begins once the window was raised
    await until(lambda: state_of(account)._phone.task is None)
    await asyncio.sleep(0.02)
    assert not turn.done()
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await until(lambda: not state_of(account).pending)
    await until(lambda: not sounds)


def links(three) -> list[str]:  # noqa: F811
    return [alert["headers"]["Click"].split("#")[1] for _, alert in three.posts]


# -- through the server -------------------------------------------------------------------------


@ACCOUNTS
async def test_a_client_that_comes_back_again_and_again_tells_the_person_once(three, sounds, account, monkeypatch):  # noqa: F811
    chrome, name = (three.main, "main") if account is None else (three.a, "a")
    meets(chrome)
    for _ in range(4):
        await gives_up(three, sounds, account)
        assert three.raised == [name] and fronts(chrome) == 1 and len(three.posts) == 1
    assert await click(three.http, FOCUS, {} if account is None else {"account": ID_A}) == {"ok": True}
    assert three.raised == [name] * 2                                                 # a click is not held back
    later(monkeypatch, state_of(account), _TELL_EVERY)
    for _ in range(2):
        await gives_up(three, sounds, account)
        assert three.raised == [name] * 3 and len(three.posts) == 2
    chrome.tab().captcha = None
    assert (await ask(three.http, account)).status_code == 200


@ACCOUNTS
async def test_an_alert_that_failed_is_sent_again_when_a_client_comes_back(three, sounds, phone, account):  # noqa: F811
    chrome, name = (three.main, "main") if account is None else (three.a, "a")
    meets(chrome)
    phone.answers = [False] * 3
    for sends in (1, 2, 3, 4, 4, 4):
        await gives_up(three, sounds, account)
        assert phone.sends == sends and three.raised == [name]                        # the window got through the first time


@ACCOUNTS
async def test_a_new_captcha_is_told_at_once_although_nobody_saw_the_last_one_go(three, sounds, account):  # noqa: F811
    chrome, name = (three.main, "main") if account is None else (three.a, "a")
    meets(chrome)
    await gives_up(three, sounds, account)
    chrome.new, chrome.tab().captcha = True, None                                     # solved while nobody waited
    await gives_up(three, sounds, account)
    assert three.raised == [name] * 2 and len(three.posts) == 2


async def test_the_window_of_the_account_that_asks_comes_over_the_one_of_another(three, sounds):  # noqa: F811
    """The user's rule: the captcha page that is shown is the one of the account whose request needs it."""
    meets(three.a)
    meets(three.b)
    for account in ("work", "home", "work", "work", "home"):
        await gives_up(three, sounds, account)
    assert three.raised == ["a", "b", "a", "b"] and links(three) == [f"verify/{ID_A}", f"verify/{ID_B}"]


async def test_a_new_captcha_that_replaces_a_left_over_one_is_told_at_once(three, sounds, monkeypatch):  # noqa: F811
    """The keeper looks every 2 s then, so it can miss that the old one went."""
    use(rotate=True, rotate_captcha="now")
    meets(three.a)
    assert (await ask(three.http, headers=WORK)).headers["X-Qwen-Account"] == ID_B
    state = state_of("work")
    await until(lambda: three.raised == ["a"] and len(three.posts) == 1)
    later(monkeypatch, state, _TELL_EVERY)
    monkeypatch.setattr(captcha, "_KEEP_POLL", 60.0)
    await until(lambda: state.left_over and not sounds)
    for count in (2, 3):
        turn = asyncio.ensure_future(ask(three.http, "work"))
        await until(lambda count=count: three.raised == ["a"] * count and len(three.posts) == count)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        await until(lambda: state.left_over and not sounds)
        three.a.new, three.a.tab().captcha = True, None
    state._calls.set()


# -- one window and a phone ---------------------------------------------------------------------


def waits(window, kept: bool = False) -> asyncio.Task:
    """A request that has only the person. ``kept``: a keeper does the telling after the first time."""
    async def wait() -> None:
        if kept:
            use(rotate=True, rotate_captcha="wait")
            captcha.LEAVES.set(lambda posting: None)
        await captcha.wait_for_human(window, timeout=60)

    return asyncio.ensure_future(wait())


async def comes_and_leaves(window) -> None:
    wait, state = waits(window), captcha._state(window)
    await until(lambda: state._attending and state._window.task is None and state._phone.task is None)
    await settle()
    wait.cancel()
    await asyncio.gather(wait, return_exceptions=True)


async def test_a_raise_that_failed_is_tried_again_when_a_client_comes_back(windows, failing, phone):  # noqa: F811
    failing.fails["a"] = [breaks, lambda: False]
    for tries in (1, 2, 3, 3, 3):
        await comes_and_leaves(windows.a)
        assert failing.tried == ["a"] * tries and phone.sends == 1                    # the phone got it the first time
    assert windows.raised == ["a"]


@KEPT
async def test_what_failed_is_tried_again_while_somebody_waits_but_not_at_once(windows, failing, phone, monkeypatch, kept):  # noqa: F811
    w, state = windows, captcha._state(windows.a)
    failing.fails["a"], phone.answers = [breaks, breaks], [False]
    wait = waits(w.a, kept)
    for seconds, tries, sends in ((0, 1, 1), (_TELL_AGAIN - 5, 1, 1), (_TELL_AGAIN + 5, 2, 2), (2 * _TELL_AGAIN, 2, 2),
                                  (2 * _TELL_AGAIN + 10, 3, 2), (100, 3, 2)):
        later(monkeypatch, state, seconds)
        await until(lambda tries=tries, sends=sends: (len(failing.tried), phone.sends) == (tries, sends))
        await settle()
        assert (len(failing.tried), phone.sends) == (tries, sends), seconds
    assert w.raised == ["a"] and state.kept is kept
    w.a.kind = None
    await wait


@KEPT
async def test_who_waits_on_and_on_has_the_person_told_every_three_minutes(windows, phone, monkeypatch, kept):  # noqa: F811
    w, state = windows, captcha._state(windows.a)
    wait = waits(w.a, kept)
    for seconds, times in ((0, 1), (_TELL_EVERY - 9, 1), (_TELL_EVERY + 9, 2), (2 * _TELL_EVERY, 2), (2 * _TELL_EVERY + 18, 3)):
        later(monkeypatch, state, seconds)
        await until(lambda times=times: len(w.raised) == phone.sends == times)
        await settle()
        assert len(w.raised) == phone.sends == times, seconds
    w.a.kind = None
    await wait


async def test_while_one_is_on_its_way_nobody_starts_a_second(windows, phone):  # noqa: F811
    w, go_on, answer = windows, asyncio.Event(), asyncio.get_running_loop().create_future()
    w.a.hold = ("Browser.getWindowForTarget", 2, go_on)                               # (the first one only reads the tab)
    phone.answers = [answer]
    first = waits(w.a)
    await until(lambda: w.a.sent.count("Browser.getWindowForTarget") == 2 and phone.sends == 1)
    first.cancel()                                                                    # which cuts neither off
    await asyncio.gather(first, return_exceptions=True)
    second = waits(w.a)
    await until(lambda: captcha._state(w.a)._attending)
    await settle()
    assert w.raised == [] and phone.sends == 1 and w.a.sent.count("Browser.getWindowForTarget") == 3
    go_on.set()
    answer.set_result(True)
    await until(lambda: w.raised == ["a"])
    second.cancel()
    await asyncio.gather(second, return_exceptions=True)
    await comes_and_leaves(w.a)
    assert w.raised == ["a"] and phone.sends == 1


async def test_nobody_starts_a_second_beside_one_that_comes_in_its_turn(windows):  # noqa: F811
    w, go_on = windows, asyncio.Event()
    w.b.hold = ("Browser.getWindowForTarget", 2, go_on)
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()
    await until(lambda: captcha._state(w.b)._attending)
    w.a.kind = None
    await until(lambda: w.b.sent.count("Browser.getWindowForTarget") == 2)
    w.b.wait()
    await until(lambda: captcha._state(w.b)._attending == 2)
    go_on.set()
    await until(lambda: w.raised == ["a", "b"])
    await settle()
    assert w.raised == ["a", "b"]


async def test_a_window_that_a_click_showed_is_not_raised_again(windows, monkeypatch):  # noqa: F811
    w = windows
    w.a.wait()
    await until(lambda: w.raised == ["a"])
    w.b.wait()                                                                        # it waits for its turn
    await until(lambda: captcha._state(w.b)._attending)
    await settle()
    await w.b.focus(asked=True)
    later(monkeypatch, captcha._state(w.b), _TELL_AGAIN + 1)
    await settle()
    assert w.raised == ["a", "b"]


async def test_without_a_topic_there_is_nothing_to_send_again(windows, monkeypatch):  # noqa: F811
    use(ntfy_url="")
    asked, real = [], phone_alert.schedule
    monkeypatch.setattr(phone_alert, "schedule", lambda *about: asked.append(real(*about)))
    windows.a.wait()
    await until(lambda: asked == [None])
    later(monkeypatch, captcha._state(windows.a), _TELL_AGAIN + 1)
    await settle()
    assert asked == [None]


async def test_a_system_that_always_refuses_does_not_fill_the_log(windows, failing, monkeypatch, caplog):  # noqa: F811
    failing.fails["a"] = [lambda: False] * 9
    with caplog.at_level(logging.INFO):
        windows.a.wait()
        for tries in range(1, 5):
            later(monkeypatch, captcha._state(windows.a), tries * (_TELL_AGAIN + 1))
            await until(lambda tries=tries: len(failing.tried) >= tries)
    assert not [r for r in caplog.records if r.name.startswith("qwen_proxy") and r.levelno >= logging.WARNING]


async def test_a_captcha_that_was_told_keeps_its_place_in_front(windows):  # noqa: F811
    w = windows
    await comes_and_leaves(w.a)
    assert FRONT.free(w.b)                                                            # so its place is given up
    w.a.wait()                                                                        # its window is there already
    await until(lambda: captcha._state(w.a)._attending)
    w.b.wait()
    await until(lambda: captcha._state(w.b)._attending)
    await settle()
    assert w.raised == ["a"]
    w.a.kind = None
    await until(lambda: w.raised == ["a", "b"])


async def test_a_window_that_came_in_its_turn_covers_the_one_before_it(windows):  # noqa: F811
    w = windows
    first = w.a.wait()
    await until(lambda: w.raised == ["a"])
    second = w.b.wait()
    await until(lambda: captcha._state(w.b)._attending)
    first.cancel()
    await until(lambda: w.raised == ["a", "b"])
    second.cancel()
    await asyncio.gather(first, second, return_exceptions=True)
    await comes_and_leaves(w.a)
    assert w.raised == ["a", "b", "a"]


async def test_with_focus_off_nothing_was_shown_yet(windows):  # noqa: F811
    notify.set_focus(False)
    await comes_and_leaves(windows.a)
    notify.set_focus(True)
    await comes_and_leaves(windows.a)
    assert windows.raised == ["a"]


# -- what makes it a new one --------------------------------------------------------------------


async def test_the_solver_that_solves_it_ends_it_too(phone, monkeypatch):
    solved = AsyncMock(return_value=False)
    monkeypatch.setattr(FakePage, "target_id", "tab", raising=False)                  # the same one for every page object
    monkeypatch.setattr(captcha, "solve_attempts", lambda: 1)
    monkeypatch.setattr(captcha, "_auto_solve", solved)
    monkeypatch.setattr(captcha, "_hard_block", AsyncMock(return_value=False))
    for solves, sends in ((False, 1), (False, 1), (True, 1), (False, 2)):
        solved.return_value = solves
        wait = asyncio.ensure_future(captcha.wait_for_human(FakePage(["slider"])))
        await until(lambda: wait.done() or captcha.CAPTCHA._attending)
        await settle()
        wait.cancel()
        await asyncio.gather(wait, return_exceptions=True)
        assert phone.sends == sends


async def test_the_keeper_that_sees_it_go_ends_it(windows, phone):  # noqa: F811
    w, state = windows, captcha._state(windows.a)
    wait = waits(w.a, kept=True)
    await until(lambda: w.raised == ["a"] and state.kept and phone.sends == 1)
    wait.cancel()
    await asyncio.gather(wait, return_exceptions=True)
    w.a.kind = None
    await until(lambda: not state.pending)
    w.a.kind = "slider"
    await comes_and_leaves(w.a)
    assert w.raised == ["a", "a"] and phone.sends == 2


async def test_the_browser_that_closes_and_a_hard_block_end_it(windows, phone):  # noqa: F811
    w, state = windows, captcha._state(windows.a)
    await comes_and_leaves(w.a)
    state.forget()
    await comes_and_leaves(w.a)
    assert w.raised == ["a"] * 2 and phone.sends == 2
    assert state.block(300, "300")
    state.unblock()
    await comes_and_leaves(w.a)
    assert w.raised == ["a"] * 3 and phone.sends == 3


@pytest.mark.parametrize("error", [TransportError("gone"), asyncio.TimeoutError(), OSError("x")])
async def test_a_look_that_fails_stops_no_request_and_forgets_nothing(windows, phone, monkeypatch, error):  # noqa: F811
    await comes_and_leaves(windows.a)
    monkeypatch.setattr(windows.a, "evaluate", AsyncMock(side_effect=error))
    await captcha.look_again(windows.a)
    assert captcha._state(windows.a).told
    monkeypatch.setattr(windows.a, "evaluate", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await captcha.look_again(windows.a)


# -- the rule itself ----------------------------------------------------------------------------


ONE = ("one", "slider")


@pytest.mark.parametrize(("which", "seconds", "came", "late", "due"), [
    (ONE, 0, True, False, False),
    (ONE, _TELL_EVERY - 1, True, False, False),
    (ONE, _TELL_EVERY, False, False, True),
    (ONE, -3600, False, False, True),                                                 # the clock was set back
    (ONE, 5, True, True, True),                                                       # its time is over since
    (ONE, 5, False, True, False),                                                     # but not at the end of each wait
    (("two", "slider"), 5, False, False, True),                                       # Chrome was started again
    (("one", "puzzle"), 5, False, False, True),
])
def test_what_is_told_again_and_when(which, seconds, came, late, due):
    way = _Way()
    way.which = ONE
    way.start(None, 1000.0)
    assert way.due(which, late, 1000.0 + seconds, came) is due


async def test_a_new_tab_and_another_kind_are_told_at_once(windows, phone):  # noqa: F811
    w = windows
    for count, (tab, kind) in enumerate([("one", "slider"), ("two", "slider"), ("two", "puzzle")], 1):
        w.a.target_id, w.a.kind = tab, kind
        await comes_and_leaves(w.a)
        assert w.raised == ["a"] * count and phone.sends == count


async def test_the_same_tab_over_a_new_connection_is_the_same(windows):  # noqa: F811
    w = windows
    w.a.target_id = "one"
    await comes_and_leaves(w.a)
    again = type(w.a).__new__(type(w.a))
    again.__dict__.update(vars(w.a))                                                  # another page object, and its account
    await comes_and_leaves(again)
    assert w.raised == ["a"]
