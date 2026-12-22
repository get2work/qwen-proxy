"""Drive the tray callbacks and real worker with no desktop, browser, login changes or server."""

from __future__ import annotations

import io
import sys
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qwen_proxy import tray, tray_icon, tray_install, tray_process, tray_show, updates
from qwen_proxy.tray_process import ProxyStatus

URL = "http://127.0.0.1:8134/ui"
RUNNING = ProxyStatus("running", "Running on port 8134", URL)
STOPPED = ProxyStatus("stopped", "Stopped")
STOP_FAILED = ProxyStatus("stop_failed", "Server did not stop")
EXTERNAL = ProxyStatus("external", "Running outside the tray", URL)


def failed(message, retry):
    status = ProxyStatus("error", message)
    object.__setattr__(status, "retry", retry)
    return status


BUSY = failed("Port 8134 is still held by the previous server. Details: ~/.qwen-proxy/logs/tray-server.log", True)
BROKEN = failed("Cannot read server settings", False)


class Item:
    def __init__(self, text, action, **kwargs):
        self.action = action
        self.attrs = dict(text=text, **{"enabled": True, "visible": True, "checked": None, **kwargs})

    def __getattr__(self, name):
        value = self.attrs[name]
        return value(self) if callable(value) else value

    def __call__(self, icon):
        self.action()


class Menu(tuple):
    SEPARATOR = Item("-", None)

    def __new__(cls, *items):
        return super().__new__(cls, items)


class Icon:
    def __init__(self, name, icon, title, menu):
        self.name, self.icon, self.title, self.menu = name, icon, title, menu
        self.visible = self.stopped = False

    def __setattr__(self, key, value):
        assert threading.current_thread() is threading.main_thread()
        super().__setattr__(key, value)

    def update_menu(self):
        assert threading.current_thread() is threading.main_thread()
        self.labels()

    def stop(self):
        self.stopped = True

    def labels(self):
        return [i.text for i in self.menu if i.visible and i is not Menu.SEPARATOR]

    def __getitem__(self, label):
        return next(i for i in self.menu if i.text == label)

    def click(self, label):
        self[label](self)  # also exercise stale/disabled callbacks
        self.update_menu()


class Process:
    def __init__(self):
        self.snapshot = STOPPED
        self.calls = []
        self.threads = set()
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()
        self.login = False

    def record(self, name):
        self.threads.add(threading.current_thread())
        self.calls.append(name)

    def start(self):
        self.record("start")
        self.entered.set()
        assert self.gate.wait(3)
        if self.snapshot != EXTERNAL:
            self.snapshot = RUNNING

    def stop(self):
        self.record("stop")
        self.snapshot = STOPPED

    def restart(self):
        self.record("restart")
        self.snapshot = RUNNING

    def close(self):
        self.record("close")
        if self.snapshot in (RUNNING, STOP_FAILED):
            self.stop()

    def status(self):
        self.threads.add(threading.current_thread())
        return self.snapshot

    def set_login(self, enabled):
        self.record(("login", enabled))
        self.login = enabled


@pytest.fixture
def desktop(monkeypatch):
    process = Process()
    api = SimpleNamespace(Icon=Icon, Menu=Menu, MenuItem=Item)
    monkeypatch.setitem(sys.modules, "pystray", api)
    monkeypatch.setattr(tray_process, "single_instance", lambda: nullcontext(True))
    monkeypatch.setattr(tray_process, "ProxyProcess", lambda: process)
    monkeypatch.setattr(tray_install, "login_enabled", lambda: process.login)
    monkeypatch.setattr(tray_install, "set_login", process.set_login)
    monkeypatch.setattr(tray, "image", lambda state: state)
    monkeypatch.setattr(tray, "_POLL", 0.02)
    process.terminal = False
    process.alert = Mock()  # Never a real dialog, whatever main() runs into.
    monkeypatch.setattr(tray_show, "_terminal", lambda: process.terminal)
    monkeypatch.setattr(tray_show, "_alert", process.alert)
    return process


@pytest.fixture
def app(desktop):
    controller = tray._Tray(sys.modules["pystray"])
    controller.ready.set()
    yield controller
    desktop.gate.set()
    if controller.worker.is_alive():
        controller.commands.put(("shutdown", None))
        controller.worker.join(3)
    assert not controller.worker.is_alive()
    assert desktop.threads <= {controller.worker}


def pump(tick, done):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        tick()
        if done():
            return
        time.sleep(0.002)
    pytest.fail("tray did not settle")


def settle(app):
    pump(app.tick, lambda: not app.busy)
    assert app.failure is None


def test_mac_entrypoint_main_thread_and_quit(monkeypatch, desktop, no_real_tabs):
    from qwen_proxy import mac_window, tray_links

    window = Mock()
    monkeypatch.setattr(mac_window, "MacWindow", lambda controller: window)
    monkeypatch.setattr(tray_links, "links_for", lambda snapshot: ())
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="darwin", stderr=None))
    mac = Mock()
    monkeypatch.setitem(sys.modules, "AppKit", mac)
    timer = Mock()
    schedule = timer.scheduledTimerWithTimeInterval_repeats_block_
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSTimer=timer))

    def run(icon, setup):
        assert threading.current_thread() is threading.main_thread()
        thread = threading.Thread(target=setup, args=(icon,))
        thread.start()
        thread.join()
        assert not icon.visible
        callback = schedule.call_args.args[-1]
        pump(lambda: callback(None), lambda: icon.icon == "running")
        assert icon.visible and "8134" in icon.title
        assert icon.labels() == [icon.title, "Show Window", "Open Dashboard", "Start", "Stop", "Restart",
                                 "Check for Updates", "Launch at Login", "Quit Qwen Proxy"]
        window.show.assert_called_once()
        icon.click("Show Window")
        assert window.show.call_count == 2
        icon.click("Quit Qwen Proxy")
        pump(lambda: callback(None), lambda: icon.stopped)

    monkeypatch.setattr(Icon, "run", run, raising=False)
    assert tray.main() == 0
    schedule.return_value.invalidate.assert_called_once()
    assert desktop.calls == ["start", "close", "stop"]
    assert len(desktop.threads) == 1 and threading.main_thread() not in desktop.threads
    assert not no_real_tabs


def test_windows_menu_tracking_and_loop_exit(monkeypatch, desktop):
    import ctypes

    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="win32", stderr=None))
    # Missing Tk must not prevent the tray from running, even under pythonw without stderr.
    monkeypatch.setitem(sys.modules, "qwen_proxy.windows_window", None)
    user32 = Mock()
    user32.SetTimer.return_value = 37
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: user32, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *a: lambda f: f, raising=False)

    def run(icon, setup):
        setup(icon)
        callback = user32.SetTimer.call_args.args[-1]

        def tracking(tid, info):
            info._obj.flags = 0x10
            return True

        user32.GetGUIThreadInfo.side_effect = tracking
        callback()
        assert not icon.visible
        user32.GetGUIThreadInfo.side_effect = None
        user32.GetGUIThreadInfo.return_value = False
        pump(callback, lambda: icon.icon == "running")
        assert "Show Window" not in icon.labels()
        assert any("Tcl/Tk" in label for label in icon.labels())
        assert icon["Stop"].enabled and icon["Quit Qwen Proxy"].enabled
        # An unexpected event-loop exit must also close the owned process.

    monkeypatch.setattr(Icon, "run", run, raising=False)
    assert tray.main() == 0
    assert user32.KillTimer.call_args.args[-1].value == 37
    assert desktop.calls == ["start", "close", "stop"]


def test_duplicate_missing_extra_no_console_and_unsupported(monkeypatch, desktop, capsys):
    monkeypatch.setitem(sys.modules, "pystray", None)
    platform = SimpleNamespace(platform="win32", stderr=sys.stderr)
    monkeypatch.setattr(tray, "sys", platform)
    monkeypatch.setattr(tray_process, "single_instance", lambda: nullcontext(False))
    monkeypatch.setattr(tray_show, "ask", lambda: True)
    assert tray.main() == 0
    monkeypatch.setattr(tray_process, "single_instance", lambda: nullcontext(True))
    assert tray.main() == 1 and "[tray]" in capsys.readouterr().err
    platform.stderr = None
    assert tray.main() == 1
    assert desktop.alert.call_count == 2
    platform.platform = "linux"
    assert tray.main() == 1
    assert not desktop.calls and desktop.alert.call_count == 2


def test_actions_and_debounce(app, desktop, no_real_tabs, monkeypatch):
    monkeypatch.setattr(tray, "time", SimpleNamespace(monotonic=lambda: 1.0))
    icon = app.icon
    settle(app)
    assert not icon["Start"].enabled and icon["Stop"].enabled and icon["Restart"].enabled
    assert not no_real_tabs
    icon.click("Start")
    icon.click("Open Dashboard")
    icon.click("Open Dashboard")
    settle(app)
    icon.click("Open Dashboard")
    assert no_real_tabs == [URL] and not app.busy
    assert any("Could not open" in s for s in icon.labels())
    icon.click("Restart")
    assert not icon["Stop"].enabled and icon["Quit Qwen Proxy"].enabled
    icon.click("Stop")
    settle(app)
    icon.click("Stop")
    settle(app)
    assert icon.icon == "stopped" and icon["Start"].enabled
    assert not any(icon[key].enabled for key in ("Restart", "Stop", "Open Dashboard"))
    icon.click("Open Dashboard")
    icon.click("Start")
    settle(app)
    assert icon.icon == "running" and no_real_tabs == [URL]
    assert desktop.calls == ["start", "restart", "stop", "start"]


def test_slow_start_keeps_quit_responsive_and_serial(app, desktop):
    desktop.gate.clear()
    app.tick()
    assert desktop.entered.wait(1) and app.icon.visible and app.icon.icon == "starting"
    app.icon.click("Restart")
    app.icon.click("Quit Qwen Proxy")
    app.icon.click("Quit Qwen Proxy")
    app.tick()
    assert app.icon.icon == "stopping" and desktop.calls == ["start"]
    desktop.gate.set()
    pump(app.tick, lambda: app.icon.stopped)
    assert desktop.calls == ["start", "close", "stop"]


def test_external_is_read_only(app, desktop, monkeypatch):
    desktop.snapshot = EXTERNAL
    opened = Mock(return_value=True)
    monkeypatch.setattr(tray.webbrowser, "open", opened)
    settle(app)
    assert "externally" in app.icon.title and app.icon.icon == "external"
    for label in ("Start", "Stop", "Restart"):
        assert not app.icon[label].enabled
        app.icon.click(label)
    app.icon.click("Open Dashboard")
    settle(app)
    opened.assert_called_once_with(URL)
    app.icon.click("Quit Qwen Proxy")
    pump(app.tick, lambda: app.icon.stopped)
    assert desktop.snapshot == EXTERNAL and desktop.calls == ["start", "close"]


@pytest.mark.parametrize("action", ["Open Dashboard", "Restart", "Stop"])
def test_stale_callbacks_and_idle_crash(app, desktop, no_real_tabs, action):
    settle(app)
    desktop.snapshot = EXTERNAL
    app.icon.click(action)
    settle(app)
    assert app.icon.icon == "external" and not no_real_tabs and desktop.calls == ["start"]
    desktop.snapshot = ProxyStatus("error", "Server exited unexpectedly")
    pump(app.tick, lambda: app.icon.icon == "error")
    assert "Server exited unexpectedly" in app.icon.labels() and app.icon["Start"].enabled
    assert not app.icon["Stop"].enabled and not app.icon["Restart"].enabled
    app.icon.click("Start")
    settle(app)
    assert app.icon.icon == "running"


def test_disabled_dashboard(app, desktop, no_real_tabs):
    settle(app)
    desktop.snapshot = ProxyStatus("running", "Running on port 8000")
    pump(app.tick, lambda: "8000" in app.icon.title)
    assert "Dashboard disabled in Settings" in app.icon.labels()
    assert not app.icon["Open Dashboard"].enabled
    app.icon.click("Open Dashboard")
    assert not no_real_tabs

    desktop.snapshot = ProxyStatus("external", "Running outside the tray")
    pump(app.tick, lambda: app.icon.icon == "external")
    assert "Dashboard unavailable" in app.icon.labels()
    assert not app.icon["Open Dashboard"].enabled
    app.icon.click("Open Dashboard")
    assert not no_real_tabs


def test_login_checked_read_failure_and_toggle_failure(monkeypatch, app, desktop):
    login = "Launch at Login"
    with monkeypatch.context() as patch:
        patch.setattr(tray_install, "login_enabled", Mock(side_effect=OSError("read failed")))
        settle(app)
        assert not app.icon[login].enabled and any("read failed" in s for s in app.icon.labels())
    pump(app.tick, lambda: app.icon[login].enabled)
    assert app.icon[login].checked is False
    app.icon.click(login)
    settle(app)
    assert app.icon[login].checked is True and desktop.calls[-1] == ("login", True)
    app.icon.click("Stop")
    settle(app)
    app.icon.click(login)
    settle(app)
    assert app.icon[login].checked is False and desktop.calls[-1] == ("login", False)
    app.icon.click("Start")
    settle(app)
    monkeypatch.setattr(tray_install, "set_login", Mock(side_effect=OSError("permission denied\n" + "x" * 200)))
    app.icon.click(login)
    settle(app)
    assert app.icon[login].checked is False
    assert any("permission denied" in s and len(s) <= 72 and "\n" not in s for s in app.icon.labels())


def test_start_and_close_failure_can_retry(app, desktop, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(desktop, "start", Mock(side_effect=OSError("port in use")))
        settle(app)
        assert any("port in use" in s for s in app.icon.labels())
    app.icon.click("Start")
    settle(app)
    assert app.icon.icon == "running"
    with monkeypatch.context() as patch:
        patch.setattr(desktop, "close", Mock(side_effect=OSError("shutdown failed")))
        app.icon.click("Quit Qwen Proxy")
        settle(app)
        assert any("shutdown failed" in s for s in app.icon.labels()) and not app.icon.stopped
    app.icon.click("Quit Qwen Proxy")
    pump(app.tick, lambda: app.icon.stopped)


@pytest.mark.parametrize("action", ["Stop", "Restart"])
def test_failed_shutdown_can_only_retry_stop(app, desktop, monkeypatch, action):
    def failed_stop():
        desktop.record(action.lower())
        desktop.snapshot = STOP_FAILED

    monkeypatch.setattr(tray, "time", SimpleNamespace(monotonic=lambda: 1.0))
    icon = app.icon
    settle(app)
    with monkeypatch.context() as patch:
        patch.setattr(desktop, action.lower(), failed_stop)
        icon.click(action)
        settle(app)
    assert icon["Stop"].enabled and icon.icon == "error"
    assert "Stop failed" in icon.title and "Try Stop again." in icon.labels()
    for label in ("Start", "Restart", "Open Dashboard"):
        assert not icon[label].enabled
        icon.click(label)
    icon.click("Stop")
    settle(app)
    assert desktop.calls == ["start", action.lower(), "stop"]
    assert icon.icon == "stopped" and icon["Start"].enabled


@pytest.mark.parametrize("failure", [ProxyStatus("error", "Server did not stop"), STOP_FAILED])
def test_close_reporting_failure_in_status_can_retry(app, desktop, monkeypatch, failure):
    def failed_stop():
        desktop.record("stop")
        desktop.snapshot = failure

    settle(app)
    with monkeypatch.context() as patch:
        patch.setattr(desktop, "stop", failed_stop)
        app.icon.click("Quit Qwen Proxy")
        pump(app.tick, lambda: not app.busy or app.icon.stopped)
        assert not app.icon.stopped and "Server did not stop" in app.icon.labels()
    assert app.icon.icon == "error" and app.icon["Quit Qwen Proxy"].enabled
    assert any("try Quit again" in s for s in app.icon.labels())
    assert "Try Stop again." not in app.icon.labels()
    for label in ("Start", "Restart", "Stop"):
        assert not app.icon[label].enabled
        app.icon.click(label)
    if failure.state == "error":
        desktop.snapshot = RUNNING
    app.icon.click("Quit Qwen Proxy")
    pump(app.tick, lambda: app.icon.stopped)
    assert desktop.calls == ["start", "close", "stop", "close", "stop"]
    assert desktop.snapshot == STOPPED


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=100.0)
    monkeypatch.setattr(tray, "time", SimpleNamespace(monotonic=lambda: now.value))
    return now


def refuse(desktop, monkeypatch, *replies):
    """Each start reports the next status. The last one repeats."""
    replies = list(replies)

    def start():
        desktop.record("start")
        desktop.snapshot = replies.pop(0) if len(replies) > 1 else replies[0]

    monkeypatch.setattr(desktop, "start", start)


def idle(app, seconds=0.15):
    """Several worker polls (fake _POLL), so a wrong retry would have happened."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.tick()
        time.sleep(0.005)


def test_failed_start_retries_until_it_works(app, desktop, monkeypatch, clock):
    refuse(desktop, monkeypatch, BUSY, BUSY, RUNNING)
    settle(app)
    labels = app.icon.labels()
    assert "Error" in labels[0] and "Retrying" in labels[0] and labels[1].startswith("Port 8134 is still held")
    assert len(labels[1]) <= 72 and app.message() == BUSY.message
    clock.value += 4.9
    idle(app)
    assert desktop.calls == ["start"]
    clock.value += 0.1
    pump(app.tick, lambda: desktop.calls == ["start"] * 2)
    idle(app)
    assert desktop.calls == ["start"] * 2 and app.view.retrying
    clock.value += 5
    pump(app.tick, lambda: app.icon.icon == "running")
    clock.value += 60
    idle(app)
    assert desktop.calls == ["start"] * 3 and not app.view.retrying and not app.message()


def test_retry_gives_up_and_start_begins_again(app, desktop, monkeypatch, clock):
    refuse(desktop, monkeypatch, BUSY)
    settle(app)
    for _ in range(40):
        clock.value += 5
        idle(app, 0.05)
    assert 20 <= len(desktop.calls) <= 25 and not app.view.retrying
    assert app.message() == BUSY.message and "Retrying" not in app.icon.title
    assert any("Stopped retrying" in label for label in app.icon.labels())
    before = len(desktop.calls)
    app.icon.click("Start")
    settle(app)
    assert app.view.retrying and len(desktop.calls) == before + 1
    clock.value += 5
    pump(app.tick, lambda: len(desktop.calls) == before + 2)


def test_retry_ends_when_the_failure_cannot_clear(app, desktop, monkeypatch, clock):
    refuse(desktop, monkeypatch, BUSY, BROKEN)
    settle(app)
    clock.value += 5
    pump(app.tick, lambda: app.message() == BROKEN.message)
    clock.value += 60
    idle(app)
    assert desktop.calls == ["start"] * 2 and not app.view.retrying and not app.icon["Stop"].enabled


def test_crash_after_a_good_start_is_not_retried(app, desktop, clock):
    settle(app)
    desktop.snapshot = BUSY
    pump(app.tick, lambda: app.icon.icon == "error")
    clock.value += 60
    idle(app)
    assert desktop.calls == ["start"] and not app.view.retrying


def test_restart_retries_and_stop_cancels(app, desktop, monkeypatch, clock):
    settle(app)

    def restart():
        desktop.record("restart")
        desktop.snapshot = BUSY

    monkeypatch.setattr(desktop, "restart", restart)
    app.icon.click("Restart")
    settle(app)
    assert app.view.retrying and app.icon["Stop"].enabled and app.icon["Start"].enabled
    app.icon.click("Stop")
    settle(app)
    clock.value += 60
    idle(app)
    assert desktop.calls == ["start", "restart", "stop"] and app.icon.icon == "stopped"


@pytest.mark.parametrize("action", ["Start", "Stop", "Quit Qwen Proxy"])
def test_action_during_a_retry_that_succeeds(app, desktop, monkeypatch, clock, action):
    """The menu still shows the failure while the worker is inside start()."""
    refuse(desktop, monkeypatch, BUSY)
    settle(app)
    entered, resume = threading.Event(), threading.Event()

    def start():
        desktop.record("start")
        entered.set()
        assert resume.wait(3)
        desktop.snapshot = RUNNING

    monkeypatch.setattr(desktop, "start", start)
    clock.value += 5
    assert entered.wait(1)
    app.icon.click(action)
    assert app.busy
    resume.set()
    if action.startswith("Quit"):
        pump(app.tick, lambda: app.icon.stopped)
        assert desktop.calls == ["start", "start", "close", "stop"]
        return
    settle(app)
    assert desktop.calls == ["start", "start"] + (["stop"] if action == "Stop" else [])
    assert app.icon.icon == ("stopped" if action == "Stop" else "running") and not app.notice()


@pytest.fixture
def hung(desktop, monkeypatch):
    """start() hangs until cancel(), which only affects a start in progress."""
    state = SimpleNamespace(entered=threading.Event(), cancelled=threading.Event(), cancels=0)

    def start():
        desktop.record("start")
        state.cancelled.clear()
        state.entered.set()
        state.cancelled.wait(1)  # Check cancels in the test: the worker catches any error here.
        state.entered.clear()
        desktop.snapshot = STOPPED

    def cancel():
        if state.entered.is_set():
            state.cancels += 1
            state.cancelled.set()

    state.start = start
    monkeypatch.setattr(desktop, "cancel", cancel, raising=False)
    return state


@pytest.mark.parametrize("action", ["Start", "Stop", "Quit Qwen Proxy"])
def test_action_interrupts_a_hung_retry(app, desktop, monkeypatch, clock, hung, action):
    refuse(desktop, monkeypatch, BUSY)
    settle(app)
    monkeypatch.setattr(desktop, "start", hung.start)
    clock.value += 5
    assert hung.entered.wait(1)
    queued = []
    if action == "Start":
        put = app.commands.put

        def queue_start(command):
            queued.append(hung.cancels)
            refuse(desktop, monkeypatch, RUNNING)
            put(command)

        monkeypatch.setattr(app.commands, "put", queue_start)
    app.icon.click(action)
    if action.startswith("Quit"):
        pump(app.tick, lambda: app.icon.stopped)
        assert desktop.calls == ["start", "start", "close"] and hung.cancels
        return
    settle(app)
    # A cancel after queueing Start would stop the start that the user asked for.
    assert hung.cancels == 1 and queued == ([1] if action == "Start" else [])
    assert app.icon.icon == ("running" if action == "Start" else "stopped") and not app.notice()
    assert desktop.calls == ["start", "start", action.lower()] and not app.view.retrying


def test_quit_interrupts_a_hung_launch(app, desktop, monkeypatch, hung):
    monkeypatch.setattr(desktop, "start", hung.start)
    app.tick()
    assert hung.entered.wait(1)
    app.icon.click("Quit Qwen Proxy")
    pump(app.tick, lambda: app.icon.stopped)
    assert desktop.calls == ["start", "close"] and hung.cancels


def test_unexpected_loop_exit_interrupts_a_hung_launch(app, desktop, monkeypatch, hung):
    monkeypatch.setattr(desktop, "start", hung.start)
    monkeypatch.setattr(tray, "_timer", lambda tick, windowed: nullcontext())

    def run(icon, setup):
        setup(icon)
        app.tick()
        assert hung.entered.wait(1)

    monkeypatch.setattr(Icon, "run", run, raising=False)
    app.run()
    assert desktop.calls == ["start", "close"] and hung.cancels and not app.worker.is_alive()


def test_checking_for_updates_keeps_retrying(app, desktop, monkeypatch, clock):
    refuse(desktop, monkeypatch, BUSY)
    monkeypatch.setattr(tray, "_check", lambda: "Qwen Proxy is up to date")
    settle(app)
    app.icon.click("Check for Updates")
    settle(app)
    assert app.view.retrying
    clock.value += 5
    pump(app.tick, lambda: desktop.calls == ["start"] * 2)
    idle(app)
    assert "Qwen Proxy is up to date" in app.icon.labels()


def test_opening_again_restarts_only_a_failed_server(app, desktop, monkeypatch, clock):
    app.window = Mock()
    settle(app)
    shown = app.window.show.call_count
    app.reopen()
    idle(app)
    assert app.window.show.call_count == shown + 1 and desktop.calls == ["start"]

    # The last snapshot still says running: ask the worker, not the menu.
    desktop.snapshot = BROKEN
    app.reopen()
    pump(app.tick, lambda: desktop.calls == ["start"] * 2 and app.icon.icon == "running")
    app.icon.click("Stop")
    settle(app)
    app.reopen()
    idle(app)
    assert desktop.calls == ["start", "start", "stop"] and app.icon.icon == "stopped"

    # A server that ignored Stop can die later. It was still stopped on purpose.
    desktop.snapshot = BROKEN
    pump(app.tick, lambda: app.icon.icon == "error")
    app.reopen()
    idle(app)
    assert desktop.calls == ["start", "start", "stop"]
    clock.value += 1
    app.icon.click("Start")
    settle(app)
    assert app.icon.icon == "running" and app.window.show.call_count == shown + 4


def test_opening_again_without_a_window(app, desktop):
    settle(app)
    app.icon.notify = Mock()
    app.reopen()
    app.tick()
    assert "notification area" in app.icon.notify.call_args.args[0]


@pytest.mark.parametrize("quit_works", [True, False])
def test_opening_again_while_quitting(app, desktop, monkeypatch, quit_works):
    settle(app)
    app.window = Mock()
    gate = threading.Event()
    close = desktop.close

    def slow_close():
        assert gate.wait(3)
        if not quit_works and "close" not in desktop.calls:
            desktop.record("close")
            raise OSError("shutdown failed")
        close()

    monkeypatch.setattr(desktop, "close", slow_close)
    app.icon.click("Quit Qwen Proxy")
    app.reopen()
    app.tick()
    gate.set()
    if not quit_works:
        settle(app)
        app.icon.click("Quit Qwen Proxy")  # Quit again: the earlier request no longer applies.
    pump(app.tick, lambda: app.icon.stopped)
    assert app.relaunch == quit_works and desktop.calls[0] == "start" and desktop.calls.count("start") == 1


def test_dead_worker_does_not_leave_a_tray_that_cannot_quit(app, desktop, monkeypatch):
    settle(app)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    monkeypatch.setattr(tray_install, "login_enabled", Mock(side_effect=SystemExit))
    app.icon.click("Launch at Login")
    pump(app.tick, lambda: app.icon.stopped)
    assert app.failure and not app.worker.is_alive()


@pytest.mark.parametrize("enabled,behind,expected", [
    (False, 2, "disabled"), (True, 0, "up to date"), (True, None, "commit unknown"),
    (True, 1, "1 commit behind"), (True, 3, "3 commits behind"),
])
def test_updates_while_stopped(monkeypatch, desktop, app, enabled, behind, expected):
    async def fetch(url):
        desktop.record("fetch")
        return 200, {"sha": "b" * 40, "ahead_by": behind}

    commit = "a" * 40 if behind is not None else None
    state = updates.UpdateState(fetch=fetch, find=lambda: updates.Installed("1", commit, "test"))
    state.checked_mono = time.monotonic()  # fresh enough that a non-forced check would do nothing
    monkeypatch.setattr(updates, "UPDATES", state)
    settle(app)
    app.icon.click("Stop")
    settle(app)
    monkeypatch.setenv("QWEN_PROXY_UPDATE_CHECK", "on" if enabled else "off")
    app.icon.click("Check for Updates")
    assert "Checking for updates…" in app.icon.labels()
    settle(app)
    assert any(expected in s for s in app.icon.labels())
    assert bool(state.requests) == enabled and app.icon.icon == "stopped"


def test_update_failure_beats_stale_result(monkeypatch, app):
    async def denied(url):
        return 429, {}

    state = updates.UpdateState(fetch=denied, find=lambda: updates.Installed("1", "a" * 40, "test"))
    state.behind = 4
    monkeypatch.setattr(updates, "UPDATES", state)
    settle(app)
    app.icon.click("Check for Updates")
    settle(app)
    assert any("rate limit" in s for s in app.icon.labels())
    assert not any("4 commits" in s for s in app.icon.labels())


def test_icon_sizes_states_and_launcher_formats():
    pillow = pytest.importorskip("PIL.Image")
    marks = set()
    for state in ("running", "external", "stopped", "starting", "stopping", "error"):
        small = tray_icon.image(state, 16)
        assert small.mode == "RGBA" and small.size == (16, 16)
        assert small.getpixel((0, 0))[3] < 20 and small.getpixel((8, 8))[3] == 255
        marks.add(small.tobytes())
    assert len(marks) == 6
    assert tray_icon.image().getpixel((32, 6)) == (79, 207, 224, 255)
    large = tray_icon.image("running", 1024)
    for fmt in ("ICO", "ICNS"):
        stream = io.BytesIO()
        large.save(stream, format=fmt)
        with pillow.open(stream) as icon:
            assert icon.format == fmt
