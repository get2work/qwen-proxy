"""Run real, withdrawn Tk widgets with synthetic tray snapshots and no desktop actions."""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import replace
from importlib.util import find_spec
from unittest.mock import Mock, call, create_autospec

import pytest

from qwen_proxy import tray, windows_window
from qwen_proxy.tray_process import ProxyStatus

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk")
_URL = "http://127.0.0.1:8134"
_SHA = "abcdef01" * 5
_PATHS = (("Dashboard", "/ui"), ("API base", "/v1"), ("Models", "/v1/models"), ("Chat", "/v1/chat/completions"),
          ("MCP", "/mcp"), ("Verification", "/ui#verify"))
_LOCAL = tuple((key, _URL + path) for key, path in _PATHS)
_REMOTE = tuple(("WireGuard " + key, "http://10.77.0.5:8134" + path) for key, path in _PATHS)
_RUNNING = ProxyStatus("running", "Running on port 8134", _URL + "/ui", _URL, "10.77.0.5/24")


class Controller:
    view = tray._View(_RUNNING, version="1.2.3 · 7071170", links=_LOCAL + _REMOTE)
    busy = ""
    closing = False
    enabled, notice, message = tray._Tray.enabled, tray._Tray.notice, tray._Tray.message


@pytest.fixture
def ui(monkeypatch):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setattr(windows_window, "_dpi_aware", Mock())
    if not find_spec("PIL"):
        monkeypatch.setattr(windows_window.WindowsWindow, "_logo",
                            lambda self: tk.PhotoImage(master=self.root, width=36, height=36))
    # Count WM_DELETE_WINDOW even though the real Tk root stays withdrawn throughout.
    monkeypatch.setattr(tk.Tk, "withdraw", create_autospec(tk.Tk.withdraw, side_effect=tk.Tk.withdraw))
    app = Controller()
    app.submit = Mock()
    window = windows_window.WindowsWindow(app)
    root = window.root
    for method in ("deiconify", "lift", "focus_force", "clipboard_clear", "clipboard_append"):
        monkeypatch.setattr(root, method, Mock())
    monkeypatch.setattr(tk.Toplevel, "deiconify", Mock())
    monkeypatch.setattr(tk.Toplevel, "grab_set", Mock())
    monkeypatch.setattr(tk.Toplevel, "focus_force", Mock())
    monkeypatch.setattr(root, "report_callback_exception", Mock())
    try:
        window.pump()
        yield window
    finally:
        window.destroy()
        root.report_callback_exception.assert_not_called()


def enabled(button):
    return button.instate(["!disabled"])


def confirm(ui):
    ui.buttons["install"].invoke()
    assert ui.dialog is not None
    ui.dialog.grab_set.assert_called()
    controls = {str(widget["text"]): widget for widget in ui.dialog.winfo_children()}
    text = " ".join(controls)
    assert _SHA in text and "interrupt" in text and "relaunch" in text and "start the proxy" in text
    return controls


def test_network_buttons_and_hidden_copy(ui):
    root, app = ui.root, ui.controller
    assert root.state() == "withdrawn"
    assert ui.state["text"] == "Running · Port 8134"
    assert ui.version["text"] == "Version 1.2.3 · 7071170"
    local, wireguard = ui.network.winfo_children()
    for radio, links, prefix in ((local, _LOCAL, ""), (wireguard, _REMOTE, "WireGuard ")):
        radio.invoke()
        assert ui.links == links
        assert set(ui.link_buttons) == {"copy:" + name for name, _ in links} | {
            "open:" + prefix + name for name in ("Dashboard", "Models", "Verification")}
        for key, url in links:
            ui.link_buttons["copy:" + key].invoke()
            root.clipboard_append.assert_called_with(url)
            assert key in ui.feedback["text"]
        ui.link_buttons["open:" + prefix + "Verification"].invoke()
    assert app.submit.call_args_list == [call("open:Verification"), call("open:WireGuard Verification")]
    root.withdraw.reset_mock()
    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
    ui.pump()
    root.withdraw.assert_called_once_with(root)
    assert not ui.destroyed and root.clipboard_clear.call_count == len(app.view.links)
    assert app.submit.call_count == 2
    ui.show()
    for method in (root.deiconify, root.lift, root.focus_force):
        method.assert_called_once_with()
    app.view = replace(app.view, links=_LOCAL)
    ui.refresh()
    assert ui.links == _LOCAL and not ui.remote.get() and not ui.network.grid_info()
    root.clipboard_append.side_effect = ui.tk.TclError("PRIVATE")
    ui.link_buttons["copy:MCP"].invoke()
    assert ui.feedback["text"] == "Copy failed"


def test_stale_links_and_layout_refresh(ui):
    root, app = ui.root, ui.controller
    app.view = tray._View()
    app.busy = "auto"
    ui.link_buttons["open:Models"].invoke()
    ui.refresh()
    assert "Looking up" in ui.empty["text"] and not ui.link_buttons
    height = root.minsize()[1]
    app.busy = ""
    app.view = Controller.view
    ui.refresh()
    assert root.minsize()[1] > height and root.minsize()[1] >= root.winfo_reqheight()
    entries = [item for item in ui.addresses.winfo_children() if isinstance(item, ui.tk.Entry)]
    assert [entry.get() for entry in entries] == [url for _, url in _LOCAL]
    assert all(entry["state"] == "readonly" for entry in entries)
    app.view = replace(app.view, links=())
    ui.link_buttons["copy:Models"].invoke()
    ui.link_buttons["open:Models"].invoke()
    app.submit.assert_not_called()
    root.clipboard_append.assert_not_called()


def test_server_controls_and_busy(ui):
    app = ui.controller
    ui.buttons["start"].invoke()
    ui.buttons["stop"].invoke()
    ui.buttons["restart"].invoke()
    ui.buttons["check"].invoke()
    ui.buttons["install"].invoke()
    assert not ui.dialog and app.submit.call_args_list == [call("stop"), call("restart"), call("check")]
    app.busy = "restart"
    before = dict(ui.link_buttons)
    ui.refresh()
    assert "Restarting" in ui.state["text"] and before == ui.link_buttons
    for button in (*ui.network.winfo_children(), *ui.link_buttons.values()):
        assert not enabled(button)
        button.invoke()
    assert not ui.root.clipboard_append.called and app.submit.call_count == 3
    app.busy = ""
    app.view = tray._View(ProxyStatus("error", "Server exited unexpectedly"))
    ui.refresh()
    assert not ui.links and "No connections" in ui.empty["text"]
    assert "exited unexpectedly" in ui.message["text"]
    ui.buttons["start"].invoke()
    app.view = tray._View(ProxyStatus("external", "Running outside the tray"), links=_LOCAL[1:3], target=_SHA)
    ui.refresh()
    assert "externally" in ui.state["text"] and "external" in ui.notice["text"]
    assert "unavailable" in ui.message["text"]
    for key in ("start", "stop", "restart", "install"):
        assert not enabled(ui.buttons[key])
    ui.buttons["quit"].invoke()
    assert app.submit.call_args_list[3:] == [call("start"), call("quit")]


@pytest.mark.parametrize("reason", [
    "Port 8134 is still held by the previous server, or by another program. Set QWEN_PORT to a free port or wait. "
    r"Details: C:\Users\someone\.qwen-proxy\logs\tray-server.log",
    "Cannot write C:\\" + "W" * 180,  # One word, wider than the window.
])
def test_full_failure_reason_wraps_and_retry_can_be_stopped(ui, reason):
    root, app = ui.root, ui.controller
    app.view = tray._View(ProxyStatus("error", "Cannot read server settings"))
    ui.refresh()
    width, height = root.winfo_reqwidth(), root.winfo_reqheight()
    app.view = tray._View(ProxyStatus("error", reason), retrying=True)
    ui.refresh()
    assert ui.message["text"] == reason and "Retrying" in ui.state["text"]
    assert root.winfo_reqheight() > height and root.minsize()[1] >= root.winfo_reqheight()
    assert root.winfo_reqwidth() <= max(width, ui.px(620))
    assert enabled(ui.buttons["stop"]) and enabled(ui.buttons["start"]) and not enabled(ui.buttons["restart"])
    app.view = tray._View(ProxyStatus("error", "Cannot read server settings"))
    ui.refresh()
    assert root.winfo_reqheight() == height and not enabled(ui.buttons["stop"])


def test_show_comes_forward_from_the_background(ui, monkeypatch):
    # Windows denies focus to a background process, but not a change of z-order.
    attributes = Mock()
    monkeypatch.setattr(ui.root, "attributes", attributes)
    ui.show()
    assert attributes.call_args_list == [call("-topmost", True), call("-topmost", False)]


def test_confirm_cancel_changed_snapshot_and_install(ui):
    app = ui.controller
    app.view = replace(app.view, target=_SHA, notice="Update available")
    ui.refresh()
    cancel = confirm(ui)["Cancel"]
    assert str(cancel["default"]) == "active"
    cancel.invoke()
    assert ui.dialog is None
    confirm(ui)
    ui.dialog.tk.call(ui.dialog.protocol("WM_DELETE_WINDOW"))
    assert ui.dialog is None
    confirm(ui)
    app.view = replace(app.view, target=None, notice="Update expired")
    ui.refresh()
    assert ui.dialog is None and "expired" in ui.notice["text"] and not enabled(ui.buttons["install"])
    app.view = tray._View(ProxyStatus("stopped", "Stopped"), target=_SHA)
    ui.refresh()
    stale = confirm(ui)
    app.view = replace(app.view)  # Equal values, different snapshot.
    stale["Install Update"].invoke()
    app.submit.assert_not_called()
    confirm(ui)["Install Update"].invoke()
    assert ui.dialog is None
    app.submit.assert_called_once_with("install", confirmed=app.view)
    assert app.submit.call_args.kwargs["confirmed"] is app.view
    app.busy = "install"
    ui.refresh()
    assert "Installing" in ui.notice["text"] and all(not enabled(b) for b in ui.buttons.values())
    app.busy = ""
    failure = "Update failed: Install failed. Check Git, pip and connectivity. Check the installation before restarting."
    app.view = replace(app.view, notice=failure, target=None)
    ui.refresh()
    assert ui.notice["text"] == failure and not enabled(ui.buttons["install"])


def test_pump_reentry_thread_and_teardown(ui, monkeypatch):
    root = ui.root
    ui.refresh = Mock(wraps=ui.refresh)
    root.update = Mock(wraps=root.update)
    root.after(0, ui.pump)
    ui.pump()
    root.update.assert_called_once_with()
    ui.refresh.assert_not_called()
    failures = []

    def worker():
        for operation in (ui.show, ui.pump, ui.destroy):
            try:
                operation()
            except RuntimeError as exc:
                failures.append(str(exc))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(2)
    assert not thread.is_alive() and len(failures) == 3
    root.destroy = Mock(wraps=root.destroy)
    ui.destroy()
    ui.destroy()
    ui.pump()
    root.update.assert_called_once_with()
    root.destroy.assert_called_once_with()
    alert = Mock()
    monkeypatch.setattr(ctypes.windll.user32, "MessageBoxW", alert)
    ui.relaunch_failed()
    assert "Open Qwen Proxy again" in alert.call_args.args[1]
