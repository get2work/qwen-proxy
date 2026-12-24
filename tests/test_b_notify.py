"""notify.py: the sound/focus toggles and the best-effort Chrome focus."""

from __future__ import annotations

import io
import subprocess
import sys
from types import SimpleNamespace

import pytest

from qwen_proxy import notify
from qwen_proxy.errors import ConnectionLost
from qwen_proxy.settings import Settings, set_settings


@pytest.fixture(autouse=True)
def reset_overrides(monkeypatch):
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: FocusLog.titles.append(title))
    FocusLog.titles.clear()
    yield
    notify.set_sound(None)
    notify.set_focus(None)


class FocusLog:
    titles: list[str] = []


def test_toggles_default_on():
    assert notify.sound_enabled() and notify.focus_enabled()


def test_settings_are_read_at_use_time():
    set_settings(Settings(captcha_sound=False, captcha_focus=True))
    assert not notify.sound_enabled() and notify.focus_enabled()
    set_settings(Settings(captcha_sound=True, captcha_focus=False))
    assert notify.sound_enabled() and not notify.focus_enabled()


def test_override_beats_settings_and_none_restores():
    set_settings(Settings(captcha_sound=True, captcha_focus=True))
    notify.set_sound(False)
    notify.set_focus(False)
    assert not notify.sound_enabled() and not notify.focus_enabled()
    notify.set_sound(None)
    notify.set_focus(None)
    assert notify.sound_enabled() and notify.focus_enabled()
    set_settings(Settings(captcha_sound=False))
    notify.set_sound(True)
    assert notify.sound_enabled()


def test_beep_never_raises(monkeypatch, capsys):
    if sys.platform == "win32":
        import winsound

        monkeypatch.setattr(winsound, "MessageBeep", lambda kind: (_ for _ in ()).throw(RuntimeError("no audio")))
    notify.beep()


class Page:
    def __init__(self, state="minimized", fail=()):
        self.state = state
        self.fail = set(fail)
        self.sent: list[tuple[str, dict | None]] = []

    async def send(self, method, params=None, *, timeout=30):
        self.sent.append((method, params))
        if method in self.fail:
            raise ConnectionLost("gone")
        if method == "Browser.getWindowForTarget":
            return {"windowId": 3, "bounds": {"windowState": self.state}}
        return {}

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        assert expression == "document.title"
        return "Qwen Chat"


async def test_focus_restores_a_minimised_window_then_brings_tab_forward():
    page = Page("minimized")
    await notify.focus_chrome(page)
    methods = [m for m, _ in page.sent]
    assert methods == ["Browser.getWindowForTarget", "Browser.setWindowBounds", "Page.bringToFront"]
    assert page.sent[1][1] == {"windowId": 3, "bounds": {"windowState": "normal"}}
    assert FocusLog.titles == ["Qwen Chat"]


async def test_focus_leaves_a_normal_window_alone():
    page = Page("normal")
    await notify.focus_chrome(page)
    assert [m for m, _ in page.sent] == ["Browser.getWindowForTarget", "Page.bringToFront"]


async def test_focus_is_best_effort():
    page = Page(fail={"Browser.getWindowForTarget", "Page.bringToFront"})
    await notify.focus_chrome(page)
    assert FocusLog.titles == ["Qwen Chat"]


# -- the sound on a Mac ----------------------------------------------------------------------------------


class Player:
    """afplay: what was started, and whether it still plays."""

    started: list[Player] = []

    def __init__(self, args, **options) -> None:
        assert set(options.values()) == {subprocess.DEVNULL} and len(options) == 3
        self.args, self.playing, self.killed = args, True, False
        Player.started.append(self)

    def poll(self):
        return None if self.playing else 0

    def kill(self):
        self.killed = True


class Stderr(io.StringIO):
    def __init__(self, terminal: bool) -> None:
        super().__init__()
        self.isatty = lambda: terminal


@pytest.fixture
def mac(monkeypatch):
    Player.started = []
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(notify, "_player", None)
    monkeypatch.setattr(notify, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(notify, "subprocess", SimpleNamespace(Popen=Player, DEVNULL=subprocess.DEVNULL))

    def use(terminal: bool, platform: str = "darwin") -> SimpleNamespace:
        clock.err = Stderr(terminal)
        monkeypatch.setattr(notify, "sys", SimpleNamespace(platform=platform, stderr=clock.err))
        return clock
    return use


def test_a_mac_without_a_terminal_plays_a_system_sound_one_at_a_time(mac):
    clock = mac(terminal=False)                                            # the tray's stderr is /dev/null
    for _ in range(3):                                                     # three accounts at once
        notify.beep()
    [first] = Player.started
    assert first.args == ("/usr/bin/afplay", "/System/Library/Sounds/Glass.aiff") and clock.err.getvalue() == ""
    first.playing = False
    notify.beep()
    assert len(Player.started) == 2 and not first.killed


def test_a_sound_that_hangs_is_ended_and_does_not_silence_the_next(mac):
    clock = mac(terminal=False)
    notify.beep()
    clock.now += notify._MAC_SOUND_SECONDS
    notify.beep()
    first, second = Player.started
    assert first.killed and not second.killed


@pytest.mark.parametrize(("terminal", "platform"), [(True, "darwin"), (True, "linux"), (False, "linux")])
def test_a_terminal_keeps_its_bell(mac, terminal, platform):
    clock = mac(terminal, platform)
    notify.beep()
    assert clock.err.getvalue() == "\a" and Player.started == []


def test_a_mac_without_the_sound_player_is_only_quiet(mac, monkeypatch):
    mac(terminal=False)

    def missing(*args, **options):
        raise FileNotFoundError("afplay")

    monkeypatch.setattr(notify.subprocess, "Popen", missing)
    notify.beep()
