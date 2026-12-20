"""CLI routing only: no real desktop, launchers or optional dependencies."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qwen_proxy import cli


def test_help_and_bad_action_need_no_desktop(monkeypatch, capsys):
    for module in ("qwen_proxy.tray", "qwen_proxy.tray_install", "pystray", "PIL"):
        monkeypatch.setitem(sys.modules, module, None)
    assert cli.main(["--help"]) == 0
    assert "tray" in capsys.readouterr().out
    assert cli.main(["tray", "--help"]) == 0
    help_text = capsys.readouterr().out
    for word in ("foreground", "[tray]", "install", "uninstall", "login"):
        assert word in help_text
    assert cli.main(["tray", "start"]) == 2


@pytest.fixture
def desktop(monkeypatch):
    launcher = Path("Fake Applications") / "Qwen Proxy.app"
    fake = SimpleNamespace(main=Mock(return_value=7), install=Mock(return_value=launcher),
                           uninstall=Mock(return_value=launcher))
    monkeypatch.setitem(sys.modules, "qwen_proxy.tray", fake)
    monkeypatch.setitem(sys.modules, "qwen_proxy.tray_install", fake)
    return fake


def test_foreground_returns_controller_status(desktop):
    assert cli.main(["tray"]) == 7
    desktop.main.assert_called_once_with()
    desktop.install.assert_not_called()
    desktop.uninstall.assert_not_called()


@pytest.mark.parametrize("action, other, hint", [("install", "uninstall", "Open"), ("uninstall", "install", "Quit")])
def test_launcher_only(desktop, capsys, action, other, hint):
    assert cli.main(["tray", action]) == 0
    command = getattr(desktop, action)
    command.assert_called_once_with()
    getattr(desktop, other).assert_not_called()
    desktop.main.assert_not_called()
    output = capsys.readouterr()
    assert not output.err and str(command.return_value) in output.out and hint in output.out


@pytest.mark.parametrize("action, error", [("install", RuntimeError("install [tray]")),
                                            ("uninstall", OSError("permission denied")),
                                            ("main", RuntimeError("unsupported platform"))])
def test_desktop_error_is_actionable(desktop, capsys, action, error):
    getattr(desktop, action).side_effect = error
    assert cli.main(["tray"] if action == "main" else ["tray", action]) == 1
    output = capsys.readouterr()
    assert not output.out and output.err == f"error: {error}\n"
