"""captcha.py: challenge markers, the refcounted CaptchaState and the wait-for-a-human flow."""

from __future__ import annotations

import asyncio

import pytest

from qwen_proxy import captcha, notify
from qwen_proxy.captcha import CAPTCHA, CHALLENGE_MARKERS, CaptchaState, is_challenge, visible_captcha, wait_for_human
from qwen_proxy.errors import CaptchaRequired


@pytest.mark.parametrize("marker", CHALLENGE_MARKERS)
def test_each_marker_is_a_challenge(marker):
    assert is_challenge(f'{{"ret": ["{marker}::x"]}}')


def test_markers_only_count_in_the_first_800_chars():
    assert not is_challenge('data: {"choices": []}\n\n')
    assert not is_challenge("x" * 800 + "RGV587")
    assert is_challenge("x" * 790 + "RGV587")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_state_snapshot_and_refcount():
    clock = Clock()
    state = CaptchaState(clock)
    assert state.snapshot() == {"pending": False, "since": None, "waited": 0.0, "remaining": 0.0,
                                "count": 0, "last_outcome": None, "state": "none", "blocked": None, "blocks": 0,
                                "tab": {"hidden": 0, "visible": 0, "unknown": 0}, "last_tab": None,
                                "solver": {"enabled": False, "solving": False, "attempts": 0, "solved": 0, "failed": 0,
                                           "handed_to_human": 0, "last": None}}
    state.begin(timeout=180)
    clock.now += 10
    state.begin(timeout=60)              # a second waiter on the same captcha
    snap = state.snapshot()
    assert snap["pending"] and snap["since"] == 1000.0 and snap["waited"] == 10.0
    assert snap["remaining"] == 170.0 and snap["count"] == 1
    state.end("solved")
    assert state.snapshot()["pending"] and state.snapshot()["last_outcome"] == "solved"
    state.end("solved")
    snap = state.snapshot()
    assert not snap["pending"] and snap["since"] is None and snap["count"] == 1
    state.end("extra")                   # never goes negative
    state.begin()
    assert state.snapshot()["count"] == 2 and state.snapshot()["pending"]


class FakePage:
    """Answers the captcha DOM check from a script of values (the last one repeats)."""

    def __init__(self, script):
        self.script = list(script)
        self.checks = 0
        self.sent: list[str] = []

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        if expression == "document.title":
            return "Qwen"
        assert expression == captcha._VISIBLE_JS
        self.checks += 1
        return self.script.pop(0) if len(self.script) > 1 else self.script[0]

    async def send(self, method, params=None, *, timeout=30):
        self.sent.append(method)
        return {}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(captcha, "_POLL", 0.001)
    monkeypatch.setattr(captcha, "_BEEP_EVERY", 0.005)
    monkeypatch.setattr(captcha, "CAPTCHA", CaptchaState())
    beeps: list[int] = []
    monkeypatch.setattr(notify, "beep", lambda: beeps.append(1))
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: None)
    yield beeps
    notify.set_sound(None)
    notify.set_focus(None)


async def test_visible_captcha_kinds():
    for value, expected in (("puzzle", "puzzle"), ("slider", "slider"), ("block", "block"), (None, None), ("x", None)):
        assert await visible_captcha(FakePage([value])) == expected


async def test_no_captcha_appearing_raises_without_counting():
    page = FakePage([None])
    with pytest.raises(CaptchaRequired, match="no captcha appeared"):
        await wait_for_human(page, appear_timeout=0.02)
    assert captcha.CAPTCHA.snapshot()["count"] == 0


async def test_solved_captcha_focuses_alerts_and_records_outcome(fast):
    page = FakePage([None, "slider", "slider", "slider", None])
    await wait_for_human(page, appear_timeout=1, timeout=5)
    snap = captcha.CAPTCHA.snapshot()
    assert snap["count"] == 1 and snap["last_outcome"] == "solved" and not snap["pending"]
    assert "Page.bringToFront" in page.sent
    assert fast                                   # beeped at least once


async def test_toggles_are_read_at_each_captcha(fast):
    notify.set_sound(False)
    notify.set_focus(False)
    page = FakePage(["puzzle", None])                  # ("block" is a hard block: tests/test_hidden_tab.py)
    await wait_for_human(page, timeout=5)
    assert page.sent == ["Browser.getWindowForTarget"] and fast == []   # the tab is read; no focus, no beep


async def test_unsolved_captcha_times_out_as_captcha_required():
    page = FakePage(["puzzle"])
    with pytest.raises(CaptchaRequired) as info:
        await wait_for_human(page, timeout=0.05)
    assert info.value.code == "captcha_required" and info.value.http_status == 503
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "timeout"
    assert not captcha.CAPTCHA.snapshot()["pending"]


async def test_cancelled_wait_ends_the_state():
    task = asyncio.ensure_future(wait_for_human(FakePage(["slider"]), timeout=30))
    await asyncio.sleep(0.05)
    assert captcha.CAPTCHA.snapshot()["pending"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert captcha.CAPTCHA.snapshot()["last_outcome"] == "cancelled" and not captcha.CAPTCHA.snapshot()["pending"]


async def test_two_waiters_share_one_captcha():
    page = FakePage(["slider"] * 20 + [None])
    await asyncio.gather(wait_for_human(page, timeout=5), wait_for_human(page, timeout=5))
    assert captcha.CAPTCHA.snapshot()["count"] == 1


def test_module_state_is_a_captcha_state():
    assert isinstance(CAPTCHA, CaptchaState)
