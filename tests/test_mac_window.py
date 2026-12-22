"""Exercise native callbacks through the tray worker, without a desktop, proxy or updater subprocess."""

from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from qwen_proxy import mac_window, tray, tray_links, tray_process, tray_update, updates
from test_tray_menu import EXTERNAL, RUNNING, STOPPED, URL, Icon, desktop, failed, pump, settle

SHA = "abcdef01" * 5
LOCAL = updates.Installed("1.2.3", "a" * 40, "git")


class Object:
    @classmethod
    def alloc(cls):
        assert threading.current_thread() is threading.main_thread()
        return cls()

    def init(self):
        return self


def control(*args):
    assert threading.current_thread() is threading.main_thread()
    target, selector = args[-2:]
    assert selector == b"pressed:"
    widget = Mock()
    widget.setIdentifier_.side_effect = lambda key: setattr(widget.identifier, "return_value", key)
    widget.setSelectedSegment_.side_effect = lambda index: setattr(widget.selectedSegment, "return_value", index)
    widget.click = lambda: target.pressed_(widget)
    return widget


@pytest.fixture
def kit(monkeypatch, desktop):
    native = MagicMock()
    native.NSAlertSecondButtonReturn = 1001
    native.NSButton.buttonWithTitle_target_action_.side_effect = control
    native.NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_.side_effect = control
    native.NSTextField.labelWithString_.side_effect = lambda text: Mock(
        intrinsicContentSize=lambda: SimpleNamespace(width=80))
    native.NSTextField.wrappingLabelWithString_.side_effect = lambda text: Mock()
    native.NSStackView.stackViewWithViews_.side_effect = lambda views: Mock(
        fittingSize=lambda: SimpleNamespace(height=360))
    timer = Mock()
    monkeypatch.setitem(sys.modules, "AppKit", native)
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSTimer=timer, NSObject=Object))
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(
        IBAction=lambda f: f, namedSelector=lambda name, signature: lambda f: f))
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr, executable="/venv/bin/python"))
    monkeypatch.setattr(tray, "os", Mock())
    monkeypatch.setattr(updates, "installed", lambda: LOCAL)
    monkeypatch.setattr(tray_update, "sys", tray.sys)
    monkeypatch.setattr(tray_update, "_pending", None)
    monkeypatch.setattr(tray_update, "_local", lambda: LOCAL)
    monkeypatch.setattr(tray_update, "_run", Mock(side_effect=AssertionError("no subprocess")))
    monkeypatch.setattr(tray_update, "install", Mock(side_effect=RuntimeError("Check Git and pip.")))

    async def mcp(origin):
        desktop.record(("links", origin))
        return True

    async def fetch(url):
        desktop.record("fetch")
        return 200, {"sha": SHA, "ahead_by": 1, "behind_by": 0}

    monkeypatch.setattr(tray_links, "_has_mcp", mcp)
    monkeypatch.setattr(updates, "UPDATES", updates.UpdateState(fetch=fetch, find=lambda: LOCAL))
    mac_window._target_class.cache_clear()
    yield native
    mac_window._target_class.cache_clear()
    tray_update._run.assert_not_called()


@pytest.fixture
def app(kit, desktop):
    controller = tray._Tray(sys.modules["pystray"], mac_window.MacWindow)
    controller.ready.set()
    settle(controller)
    yield controller
    if controller.worker.is_alive():
        controller.commands.put(("shutdown", None))
        controller.worker.join(3)
    assert not controller.worker.is_alive()
    assert desktop.threads == {controller.worker}
    tray.os.execv.assert_not_called()


def enabled(button):
    return button.setEnabled_.call_args.args[0]


def text(label):
    return label.setStringValue_.call_args.args[0]


def confirm(ui):
    ui.buttons["install"].click()
    window, done = ui.sheet.beginSheetModalForWindow_completionHandler_.call_args.args
    assert window is ui.window
    details = ui.sheet.setInformativeText_.call_args.args[0]
    assert SHA in details and "interrupt" in details and "start the proxy" in details
    return done


def test_window_links_copy_and_ownership(app, desktop, kit, no_real_tabs):
    ui = app.window
    ui.window.setReleasedWhenClosed_.assert_called_once_with(False)
    ui.window.makeKeyAndOrderFront_.assert_called_once_with(None)
    assert "Running" in text(ui.state) and "8134" in text(ui.state)
    assert text(ui.version) == "Version 1.2.3 · aaaaaaa"
    assert set(ui.link_buttons) == {"copy:" + name for name in ("Dashboard", "API base", "Models", "Chat", "MCP",
                                                                 "Verification")} | {
        "open:Dashboard", "open:Models", "open:Verification"}
    board = kit.NSPasteboard.generalPasteboard()
    ui.link_buttons["copy:MCP"].click()
    board.setString_forType_.assert_called_once_with(URL[:-3] + "/mcp", kit.NSPasteboardTypeString)
    app.submit("open:MCP")
    ui.link_buttons["open:Verification"].click()
    settle(app)
    assert no_real_tabs == [URL + "#verify"]
    assert desktop.calls == ["start", ("links", URL[:-3])]
    ui.window.close()
    desktop.snapshot = EXTERNAL
    pump(app.tick, lambda: "externally" in text(ui.state))
    app.icon.click("Show Window")
    assert ui.window.makeKeyAndOrderFront_.call_count == 2
    assert not app.icon.stopped
    ui.buttons["check"].click()
    settle(app)
    for action in ("start", "stop", "restart", "install"):
        assert not enabled(ui.buttons[action])
        ui.buttons[action].click()
    assert ui.sheet is None and "external" in text(ui.notice)
    ui.buttons["quit"].click()
    pump(app.tick, lambda: app.icon.stopped)
    assert desktop.snapshot == EXTERNAL and "stop" not in desktop.calls


def test_reopen_event_shows_window_and_restarts_failed_server(app, desktop, kit):
    ui = app.window
    delegate = kit.NSApplication.sharedApplication().setDelegate_.call_args.args[0]
    assert delegate is ui.target  # NSApplication does not retain it.
    desktop.snapshot = failed("Server exited unexpectedly", False)
    pump(app.tick, lambda: app.view.state == "error")
    assert delegate.applicationShouldHandleReopen_hasVisibleWindows_(None, False) is False
    pump(app.tick, lambda: app.view.state == "running")
    assert ui.window.makeKeyAndOrderFront_.call_count == 2
    assert [call for call in desktop.calls if isinstance(call, str)] == ["start", "start"]


def test_full_failure_reason_and_retry(app, desktop, monkeypatch):
    ui = app.window
    reason = ("Port 8134 is still held by the previous server, or by another program. Set QWEN_PORT to a free port. "
              "Details: /Users/someone/.qwen-proxy/logs/tray-server.log")
    monkeypatch.setattr(desktop, "start", lambda: setattr(desktop, "snapshot", failed(reason, True)))
    ui.buttons["stop"].click()
    settle(app)
    ui.buttons["start"].click()
    settle(app)
    assert text(ui.message) == reason and "Retrying" in text(ui.state)
    assert enabled(ui.buttons["stop"]) and enabled(ui.buttons["start"])
    label = app.icon.labels()[1]
    assert len(label) == 72 and reason.startswith(label[:-1])
    ui.buttons["stop"].click()
    settle(app)
    assert "Stopped" in text(ui.state) and not text(ui.message)


def test_missing_mcp_retries_on_worker_until_confirmed(app, desktop, monkeypatch):
    now = 0.0
    probes = []

    async def mcp(origin):
        desktop.record(("links", origin))
        probes.append(now)
        if now == 60:
            raise OSError("probe failed")
        return now >= 90

    def poll(at):
        nonlocal now
        now = at
        app.submit("login")  # Wait for a worker round trip via the fake login toggle.
        settle(app)

    monkeypatch.setattr(tray, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(tray_links, "_has_mcp", mcp)
    desktop.snapshot = replace(RUNNING, wireguard="10.77.0.5/24")
    pump(app.tick, lambda: app.view.snapshot == desktop.snapshot)
    links = app.view.links
    models = app.window.link_buttons["copy:Models"]
    assert "MCP" not in dict(links) and "WireGuard MCP" not in dict(links)
    for at in (29, 30, 59, 60, 89):
        poll(at)
        assert app.view.links == links and app.window.link_buttons["copy:Models"] is models
    assert probes == [0, 30, 60]

    now = 90
    pump(app.tick, lambda: "copy:MCP" in app.window.link_buttons)
    assert dict(app.view.links)["WireGuard MCP"] == "http://10.77.0.5:8134/mcp"
    poll(150)
    assert probes == [0, 30, 60, 90]


def test_wireguard_switch_and_server_actions(app, desktop, no_real_tabs):
    ui = app.window
    desktop.snapshot = tray_process.ProxyStatus("running", RUNNING.message, URL, URL[:-3], "10.77.0.5/24")
    pump(app.tick, lambda: app.view.snapshot == desktop.snapshot)
    ui.network.setSelectedSegment_(1)
    ui.network.click()
    assert "copy:WireGuard MCP" in ui.link_buttons and "open:WireGuard MCP" not in ui.link_buttons
    ui.link_buttons["open:WireGuard Models"].click()
    settle(app)
    assert no_real_tabs == ["http://10.77.0.5:8134/v1/models"]
    ui.buttons["stop"].click()
    assert not enabled(ui.buttons["restart"])
    settle(app)
    assert desktop.snapshot == STOPPED and not ui.links
    ui.buttons["start"].click()
    settle(app)
    ui.buttons["restart"].click()
    settle(app)
    assert ui.network.selectedSegment() == 0 and enabled(ui.buttons["stop"])
    assert [c for c in desktop.calls if isinstance(c, str)] == ["start", "stop", "start", "restart"]


def test_cancel_stale_confirmation_and_failed_check(app, monkeypatch):
    ui = app.window
    assert updates.UPDATES.requests == 0 and not enabled(ui.buttons["install"])
    app.icon.click("Check for Updates")
    settle(app)
    assert updates.UPDATES.requests == 2 and enabled(ui.buttons["install"])
    app.submit("install")  # no confirmation
    assert not app.busy
    confirm(ui)(1000)
    assert ui.sheet is None and not app.busy
    done = confirm(ui)
    app.icon.click("Stop")
    settle(app)
    done(1001)
    assert not app.busy

    async def denied(url):
        return 429, {}

    monkeypatch.setattr(updates.UPDATES, "_fetch", denied)
    ui.buttons["check"].click()
    settle(app)
    assert "rate limit" in text(ui.notice) and app.view.target is None
    assert not enabled(ui.buttons["install"])
    ui.buttons["install"].click()
    assert ui.sheet is None
    tray_update.install.assert_not_called()


@pytest.mark.parametrize("change", ["expiry", "new_sha"])
def test_changed_offer_drains_while_sheet_is_open(app, change):
    ui = app.window
    ui.buttons["check"].click()
    settle(app)
    done = confirm(ui)
    if change == "expiry":
        updates.UPDATES.checked_mono -= 301
    else:
        updates.UPDATES.latest = {"sha": SHA[:7] + "0" * 33}
    pump(app.tick, lambda: not enabled(ui.buttons["install"]))
    done(1001)
    assert "Check for updates again" in text(ui.notice) and not app.busy
    tray_update.install.assert_not_called()


def test_check_only_installation(app, monkeypatch):
    monkeypatch.setattr(tray_update, "_local", lambda: None)
    app.window.buttons["check"].click()
    settle(app)
    assert updates.UPDATES.requests == 2
    assert "manually" in text(app.window.notice)
    assert not enabled(app.window.buttons["install"])


def test_failed_install_requires_new_check(app, desktop):
    ui = app.window
    ui.buttons["stop"].click()
    settle(app)
    ui.buttons["check"].click()
    settle(app)
    confirm(ui)(1001)
    settle(app)
    tray_update.install.assert_called_once_with(desktop, SHA)
    assert "Check Git and pip" in text(ui.notice)
    assert not enabled(ui.buttons["install"]) and enabled(ui.buttons["start"])
    assert not app.icon.stopped and not app.relaunch and desktop.snapshot == STOPPED


@pytest.mark.parametrize("changed", [EXTERNAL, replace(RUNNING, wireguard="10.77.0.5/24")])
def test_server_changes_before_worker_can_install(app, desktop, changed):
    ui = app.window
    ui.buttons["check"].click()
    settle(app)
    done = confirm(ui)
    desktop.snapshot = changed
    done(1001)
    settle(app)
    tray_update.install.assert_not_called()
    assert "status changed" in text(ui.notice) and not app.relaunch


@pytest.mark.parametrize("exec_fails", [False, True])
def test_success_runs_exclusively_and_execs_only_after_cleanup(kit, monkeypatch, desktop, exec_fails):
    events = []
    started = threading.Event()
    resume = threading.Event()
    windows = []

    @contextmanager
    def lock():
        yield True
        events.append("unlocked")

    def install(process, sha):
        assert process is desktop and sha == SHA
        process.record("install")
        started.set()
        assert resume.wait(3)
        process.stop()

    def run(icon, setup):
        setup(icon)
        timer = sys.modules["Foundation"].NSTimer
        callback = timer.scheduledTimerWithTimeInterval_repeats_block_.call_args.args[-1]
        ui, = windows
        pump(lambda: callback(None), lambda: enabled(ui.buttons["check"]))
        ui.buttons["check"].click()
        pump(lambda: callback(None), lambda: enabled(ui.buttons["install"]))
        confirm(ui)(1001)
        try:
            assert started.wait(1) and "Installing" in text(ui.notice)
            for button in ui.buttons.values():
                assert not enabled(button)
                button.click()
            for label in ("Check for Updates", "Quit Qwen Proxy", "Stop", "Launch at Login"):
                assert not icon[label].enabled
                icon.click(label)
            assert ui.controller.commands.empty() and not icon.stopped
        finally:
            resume.set()
        pump(lambda: callback(None), lambda: icon.stopped)
        events.append("loop ended")

    def execute(*args):
        assert not windows[0].controller.worker.is_alive()
        assert desktop.calls[-3:] == ["install", "stop", "close"]
        events.append("exec")
        if exec_fails:
            raise OSError

    original = mac_window.MacWindow

    def create(controller):
        windows.append(original(controller))
        return windows[-1]

    monkeypatch.setattr(mac_window, "MacWindow", create)
    monkeypatch.setattr(tray_process, "single_instance", lock)
    monkeypatch.setattr(tray_update, "install", install)
    monkeypatch.setattr(Icon, "run", run, raising=False)
    tray.os.execv.side_effect = execute
    assert tray.main() == int(exec_fails)
    assert kit.NSAlert.alloc().init().runModal.call_count == int(exec_fails)
    desktop.alert.assert_not_called()
    assert events == ["loop ended", "unlocked", "exec"]
    assert desktop.threads == {windows[0].controller.worker}
    tray.os.execv.assert_called_once_with("/venv/bin/python", ["/venv/bin/python", "-I", "-m", "qwen_proxy.tray"])
