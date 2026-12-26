"""The app's last error is available without a dashboard. No native UI, server or tray worker."""

from unittest.mock import MagicMock

from qwen_proxy.mac_window import MacWindow
from qwen_proxy.windows_window import WindowsWindow


_LAST = "2026-09-10 12:30: Startup failed (ValueError)."


def _window():
    ui = MagicMock(destroyed=False, links=(), dialog=None)
    ui.controller.busy = ""
    ui.controller.message.return_value = "Port busy."
    view = ui.controller.view
    view.state, view.links, view.crash = "error", (), _LAST
    return ui


def test_mac_error_with_no_server():
    ui = _window()
    MacWindow.refresh(ui)
    ui.message.setStringValue_.assert_called_with("Port busy.")
    ui.crash.setStringValue_.assert_called_with("Last app error: " + _LAST)
    ui.crash.setHidden_.assert_called_with(False)
    ui.controller.view.crash = ""
    MacWindow.refresh(ui)
    ui.crash.setHidden_.assert_called_with(True)


def test_windows_error_with_no_server():
    ui = _window()
    WindowsWindow.refresh(ui)
    assert ui.message.configure.call_args.kwargs["text"] == "Port busy."
    ui.crash.configure.assert_called_with(text="Last app error: " + _LAST)
    ui.crash.grid.assert_called_once_with()
    ui.controller.view.crash = ""
    WindowsWindow.refresh(ui)
    ui.crash.grid_remove.assert_called_once_with()
