"""Drive the Windows timer and shared worker without Tk, Explorer, a proxy or a real installer."""

from __future__ import annotations

import ctypes
import io
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qwen_proxy import settings, tray, tray_links, tray_process, tray_update, updates
from test_tray_menu import Icon, desktop, pump

SHA = "abc12345" * 5


@pytest.fixture
def win(monkeypatch, desktop, tmp_path):
    python = tmp_path / "My venv" / "Scripts" / "pythonw.exe"
    platform = SimpleNamespace(platform="win32", stderr=sys.stderr, executable=str(python))
    monkeypatch.setattr(tray, "sys", platform)
    user32 = Mock()
    user32.SetTimer.return_value = 37
    user32.GetGUIThreadInfo.return_value = True
    user32.PeekMessageW.return_value = False
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: user32, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *a: lambda f: f, raising=False)
    child = Mock(CREATE_NO_WINDOW=0x08000000, DEVNULL=-3)
    monkeypatch.setattr(tray, "subprocess", child)
    events = []

    @contextmanager
    def lock():
        yield True
        events.append("unlock")

    def main_thread(name):
        assert threading.current_thread() is threading.main_thread()
        events.append(name)

    window = Mock(spec=["show", "refresh", "pump", "destroy", "relaunch_failed", "controller"])
    for name in ("show", "refresh", "pump", "destroy", "relaunch_failed"):
        getattr(window, name).side_effect = lambda key=name: main_thread(key)

    def make(controller):
        main_thread("create")
        window.controller = controller
        return window

    def links(snapshot):
        desktop.record("links")
        return (("Models", "http://127.0.0.1:8134/v1/models"),)

    def check():
        desktop.record("check")
        return SHA

    state = Mock(error=None, latest={"sha": SHA})
    state.stale_for.return_value = False
    state.status.return_value = dict(enabled=True, error=None, behind=1, latest=state.latest)
    monkeypatch.setattr(updates, "UPDATES", state)
    monkeypatch.setattr(updates, "installed", lambda: updates.Installed("1.2.3", SHA, "git"))
    monkeypatch.setattr(tray_update, "candidate", check)
    monkeypatch.setattr(tray_update, "install", Mock(side_effect=AssertionError("unexpected install")))
    monkeypatch.setattr(tray_process, "single_instance", lock)
    monkeypatch.setattr(tray_links, "links_for", links)
    monkeypatch.setitem(sys.modules, "qwen_proxy.windows_window", SimpleNamespace(WindowsWindow=make))

    def run(icon, setup):
        helper = threading.Thread(target=setup, args=(icon,))
        helper.start()
        helper.join()
        assert not icon.visible and not window.show.called
        callback = user32.SetTimer.call_args.args[-1]
        ui.loop(icon, callback)
        events.append("loop ended")

    monkeypatch.setattr(Icon, "run", run, raising=False)
    ui = SimpleNamespace(window=window, events=events, user32=user32, child=child, python=python)
    yield ui
    assert desktop.threads == {window.controller.worker}
    assert not window.controller.worker.is_alive()
    assert user32.KillTimer.call_args.args[-1].value == 37
    window.destroy.assert_called_once_with()


def test_menu_window_and_timer(win, desktop):
    window = win.window
    user32 = win.user32

    def loop(icon, tick):
        app = window.controller
        assert user32.SetTimer.call_args.args[2] <= 50
        user32.GetGUIThreadInfo.side_effect = lambda tid, info: setattr(info._obj, "flags", 0x10) or True
        tick()
        assert not icon.visible and not window.pump.called
        user32.GetGUIThreadInfo.side_effect = lambda tid, info: setattr(info._obj, "flags", 0) or True
        pump(tick, lambda: not app.busy)
        assert app.view.version == "1.2.3 · abc1234" and "Models" in dict(app.view.links)
        assert window.pump.called and icon.visible
        window.show.assert_called_once_with()
        assert icon["Show Window"].default
        icon.click("Show Window")
        assert window.show.call_count == 2
        old = window.pump.call_count

        def nested_timer():
            window.pump.side_effect = None
            tick()

        # Tcl update can dispatch another WM_TIMER before returning.
        window.pump.side_effect = nested_timer
        tick()
        assert window.pump.call_count == old + 1
        user32.PeekMessageW.return_value = True
        tick()
        assert window.pump.call_count == old + 1
        user32.PeekMessageW.return_value = False

        icon.update_menu = Mock(wraps=icon.update_menu)
        app.results.put(("", app.view))
        tick()
        icon.update_menu.assert_not_called()
        icon.click("Restart")
        icon.update_menu.assert_called_once_with()  # pystray already rebuilds after a menu callback.
        pump(tick, lambda: not app.busy)
        desktop.snapshot = tray_process.ProxyStatus("unconfirmed", "Port is busy")
        pump(tick, lambda: app.view.state == "unconfirmed")
        assert icon.icon == "error" and "Port is busy" in icon.labels()
        assert not icon["Start"].enabled and not icon["Stop"].enabled
        icon.click("Quit Qwen Proxy")
        pump(tick, lambda: icon.stopped)
        pumps = window.pump.call_count
        tick()  # WM_STOP is posted, not synchronous. Leave WM_QUIT for GetMessage.
        assert window.pump.call_count == pumps

    win.loop = loop
    assert tray.main() == 0
    assert desktop.calls == ["start", "links", "restart", "links", "close"]
    win.child.Popen.assert_not_called()


def test_failed_tk_pump_stops_once_and_cleans_up(win, desktop):
    tray.sys.stderr = io.StringIO()

    def loop(icon, tick):
        pump(tick, lambda: not win.window.controller.busy)
        win.window.pump.side_effect = RuntimeError("Tk update failed")
        tick()
        assert icon.stopped
        calls = win.window.pump.call_count
        tick()
        assert win.window.pump.call_count == calls

    win.loop = loop
    assert tray.main() == 1
    assert "Tk update failed" in tray.sys.stderr.getvalue()
    desktop.alert.assert_called_once()
    text = " ".join(desktop.alert.call_args.args)
    assert "RuntimeError" in text and "Tk update failed" not in text
    assert desktop.calls[-2:] == ["close", "stop"]
    win.child.Popen.assert_not_called()


def test_foreground_cli_keeps_updates_check_only(win):
    tray.sys.executable = str(win.python.with_name("python.exe"))

    def loop(icon, tick):
        app = win.window.controller
        pump(tick, lambda: not app.busy)
        icon.click("Check for Updates")
        pump(tick, lambda: not app.busy)
        assert "Start menu" in app.view.notice and not app.view.target
        app.submit("install", confirmed=app.view)
        assert not app.busy

    win.loop = loop
    assert tray.main() == 0
    tray_update.install.assert_not_called()
    win.child.Popen.assert_not_called()


@pytest.mark.parametrize("fails", [False, True])
def test_open_again_while_quitting_relaunches_after_unlock(win, desktop, monkeypatch, fails):
    gate = threading.Event()
    close = desktop.close
    monkeypatch.setattr(desktop, "close", lambda: gate.wait(3) and close())

    def launch(*args, **kwargs):
        assert win.events[-2:] == ["loop ended", "unlock"] and desktop.calls == ["start", "links", "close", "stop"]
        if fails:
            raise OSError("pythonw missing")

    def loop(icon, tick):
        app = win.window.controller
        pump(tick, lambda: not app.busy)
        icon.click("Quit Qwen Proxy")
        (settings.config_dir() / f"tray-show-{time.time_ns()}-0badcafe").touch()
        pump(tick, lambda: win.window.show.call_count == 2)
        gate.set()
        pump(tick, lambda: icon.stopped)

    win.loop = loop
    settings.config_dir().mkdir(parents=True, exist_ok=True)
    win.child.Popen.side_effect = launch
    assert tray.main() == int(fails)
    win.child.Popen.assert_called_once()
    win.window.relaunch_failed.assert_not_called()  # Its text is about an update.
    assert desktop.alert.call_count == int(fails)


@pytest.mark.parametrize("fails, window", [(False, True), (True, True), (True, False)])
def test_relaunch_after_worker_and_lock(win, desktop, monkeypatch, fails, window):
    def install(process, sha):
        assert process is desktop and sha == SHA
        process.record("install")
        process.stop()

    def launch(*args, **kwargs):
        assert win.events[-2:] == ["loop ended", "unlock"]
        assert not win.window.controller.worker.is_alive()
        assert desktop.calls[-3:] == ["install", "stop", "close"]
        win.events.append("launch")
        if fails:
            raise OSError("pythonw missing")

    def loop(icon, tick):
        app = win.window.controller
        pump(tick, lambda: not app.busy)
        app.submit("check")
        pump(tick, lambda: not app.busy)
        assert app.view.target == SHA
        app.submit("install")
        assert not app.busy
        app.submit("install", confirmed=app.view)
        assert app.busy == "install" and not icon["Quit Qwen Proxy"].enabled
        icon.click("Quit Qwen Proxy")
        pump(tick, lambda: icon.stopped)
        if not window:
            app.window = None

    win.loop = loop
    monkeypatch.setattr(tray_update, "install", install)
    win.child.Popen.side_effect = launch
    assert tray.main() == int(fails)
    win.child.Popen.assert_called_once()
    args, options = win.child.Popen.call_args
    assert args[0] == [str(win.python), "-I", "-m", "qwen_proxy.tray"]
    assert options["creationflags"] & win.child.CREATE_NO_WINDOW
    assert win.events[win.events.index("launch") + 1:] == (["relaunch_failed"] if fails and window else []) + ["destroy"]
    if window:
        desktop.alert.assert_not_called()  # relaunch_failed() is the dialog.
    else:
        desktop.alert.assert_called_once()
        text = " ".join(desktop.alert.call_args.args)
        assert "Update installed" in text and "could not relaunch" in text and "Open Qwen Proxy again" in text
