from __future__ import annotations

import os
import subprocess
import venv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import qwen_proxy
from qwen_proxy import cli, tray_install


@pytest.mark.parametrize("platform, module", [("darwin", "tray_mac"), ("win32", "tray_windows")])
def test_facade(monkeypatch, tmp_path, platform, module):
    target = tmp_path / "launcher"
    backend = Mock()
    backend.install.return_value = backend.uninstall.return_value = target
    backend.login_enabled.return_value = True
    monkeypatch.setattr(qwen_proxy, module, backend, raising=False)
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform=platform, executable=str(tmp_path / "python")))
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert tray_install.install() == target
    assert ("AppKit" in run.call_args.args[0]) == (platform == "darwin")
    assert tray_install.login_enabled() is True
    tray_install.set_login(True)
    tray_install.set_login(False)
    assert tray_install.uninstall() == target
    run.assert_called_once()
    assert backend.mock_calls == [call.install(), call.login_enabled(), call.set_login(True),
                                  call.set_login(False), call.uninstall()]


def test_optional_dependencies_checked_before_install_only(monkeypatch, isolated_home: Path, capsys):
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform="darwin", executable="python"))
    run = Mock(side_effect=subprocess.CalledProcessError(1, "python"))
    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["tray", "install"]) == 1
    assert "[tray]" in capsys.readouterr().err
    assert not tray_install.login_enabled()
    assert tray_install.uninstall() == isolated_home / "Applications/Qwen Proxy.app"
    assert not (isolated_home / "Applications").exists()
    assert not (isolated_home / "Library").exists()
    run.assert_called_once()


@pytest.mark.parametrize("platform, missing", [
    ("darwin", None), ("darwin", "qwen_proxy/tray.py"), ("darwin", "pystray.py"),
    ("darwin", "PIL/Image.py"), ("darwin", "AppKit.py"), ("win32", None),
])
def test_launcher_sees_only_its_venv(monkeypatch, tmp_path, platform, missing):
    root = tmp_path / "tray venv"
    venv.create(root, symlinks=os.name != "nt", with_pip=False)
    python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if platform == "win32" and not python.with_name("pythonw.exe").is_file():
        pytest.skip("no windowless Python in the test venv")
    packages = next(root.rglob("site-packages"))
    caller = tmp_path / "caller"
    modules = ["qwen_proxy/tray.py", "pystray.py", "PIL/Image.py"]
    if platform == "darwin":
        modules.append("AppKit.py")
    for folder in (caller, packages):
        for name in modules:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.parent != folder:
                (path.parent / "__init__.py").touch()
            if folder == caller or name != missing:
                path.write_text("raise AssertionError('the probe must not import this module')")
    monkeypatch.syspath_prepend(str(caller))
    monkeypatch.setenv("PYTHONPATH", str(caller))
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform=platform, executable=str(python)))
    backend = Mock()
    monkeypatch.setattr(qwen_proxy, "tray_mac" if platform == "darwin" else "tray_windows", backend, raising=False)
    if missing is None:
        assert tray_install.install() == backend.install.return_value
        backend.install.assert_called_once_with()
    else:
        with pytest.raises(RuntimeError, match=r"\[tray\]") as error:
            tray_install.install()
        assert "-I" in str(error.value) and "--user" in str(error.value)
        backend.install.assert_not_called()


@pytest.mark.parametrize("failure", [OSError(), subprocess.TimeoutExpired("pythonw", 10)])
def test_failed_windows_probe_never_installs(monkeypatch, tmp_path, failure):
    python = tmp_path / "Scripts/python.exe"
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform="win32", executable=str(python)))
    backend = Mock()
    monkeypatch.setattr(qwen_proxy, "tray_windows", backend, raising=False)
    run = Mock(side_effect=failure)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError, match=r"\[tray\]"):
        tray_install.install()
    backend.install.assert_not_called()
    run.assert_called_once()
    command = run.call_args.args[0]
    assert Path(command[0]) == python.with_name("pythonw.exe")
    assert "-I" in command and "AppKit" not in command
    assert run.call_args.kwargs["timeout"] > 0


def test_unsupported_platform(monkeypatch):
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform="linux"))
    for action in (tray_install.install, tray_install.uninstall, tray_install.login_enabled,
                   lambda: tray_install.set_login(True)):
        with pytest.raises(RuntimeError, match="macOS and Windows"):
            action()
