"""Real Windows Shell links in scratch only; never resolve a user known folder."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwen_proxy import tray_icon, tray_windows as win

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Shell links")


@pytest.fixture
def sandbox(monkeypatch):
    scratch = Path(__file__).resolve().parents[1] / "_scratch" / "tray_windows"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp) / "A&B, O'Brien $x! [测试] 50%"
        folders = {
            win._PROGRAMS: root / "Programs",
            win._STARTUP: root / "Redirected Startup",
            win._LOCAL_APP_DATA: root / "App Data",
            win._SYSTEM: root / "System",
        }
        monkeypatch.setattr(win, "_folder", folders.__getitem__)
        folders[win._SYSTEM].mkdir(parents=True)
        target = root / "venv & tools" / "Scripts" / "pythonw.exe"
        target.parent.mkdir(parents=True)
        target.touch()  # Never executed.
        monkeypatch.setattr(win, "sys", SimpleNamespace(executable=str(target.with_name("python.exe"))))

        def image(state, size):
            assert (state, size) == ("running", 1024)

            def save(stream, *, format):
                assert format == "ICO"
                stream.write(b"test icon")

            return SimpleNamespace(save=save)

        monkeypatch.setattr(tray_icon, "image", image)
        yield SimpleNamespace(target=target, cwd=folders[win._SYSTEM], local=folders[win._LOCAL_APP_DATA],
                              program=folders[win._PROGRAMS] / "Qwen Proxy.lnk",
                              startup=folders[win._STARTUP] / "Qwen Proxy.lnk")


def test_install_and_toggle(sandbox):
    s = sandbox
    assert not win.login_enabled()
    assert win.install() == s.program
    assert not s.startup.parent.exists()
    assert not win.login_enabled()
    link = win._read(s.program)
    assert link.target == s.target
    assert link.arguments == "-I -m qwen_proxy.tray"
    assert link.cwd == s.cwd
    assert link.icon.is_relative_to(s.local) and link.icon.suffix == ".ico"
    assert link.icon.read_bytes() == b"test icon"
    assert list(s.program.parent.iterdir()) == [s.program]
    original = s.program.read_bytes()
    win.set_login(True)
    assert win.login_enabled()
    assert win._read(s.startup) == link
    startup = s.startup.read_bytes()
    assert win.install() == s.program
    win.set_login(True)
    assert s.startup.read_bytes() == startup
    assert list(s.startup.parent.iterdir()) == [s.startup]
    win.set_login(False)
    win.set_login(False)
    assert not win.login_enabled() and not s.startup.exists()
    assert s.program.read_bytes() == original and link.icon.exists()


def test_uninstall_without_interpreter_or_pillow(sandbox, monkeypatch, isolated_home):
    s = sandbox
    win.set_login(True)
    assert not s.program.exists()
    icon = win._read(win.install()).icon
    config = isolated_home / ".qwen-proxy" / "config.env"
    config.parent.mkdir(exist_ok=True)
    config.write_bytes(b"keep")
    other = icon.with_name("tray-other.ico")
    other.write_bytes(b"other")
    s.target.unlink()
    monkeypatch.setattr(tray_icon, "image", None)
    assert win.uninstall() == s.program
    assert win.uninstall() == s.program
    assert not any(path.exists() for path in (s.program, s.startup, icon))
    assert config.read_bytes() == b"keep" and other.read_bytes() == b"other"


@pytest.mark.parametrize("kind", ["file", "description", "arguments", "target"])
def test_foreign_files_survive(sandbox, kind):
    s = sandbox
    originals = {}
    for path in (s.program, s.startup):
        path.parent.mkdir()
        if kind == "file":
            path.write_bytes(b"not even a shortcut")
        else:
            fields = {"target": s.target, "cwd": s.cwd, "icon": s.target}
            fields[kind] = s.cwd if kind == "target" else "Other app"
            win._Shortcut(**fields).save(path)
        originals[path] = path.read_bytes()
    assert not win.login_enabled()
    with pytest.raises(FileExistsError):
        win.install()
    with pytest.raises(FileExistsError):
        win.set_login(True)
    win.set_login(False)
    win.uninstall()
    for path, original in originals.items():
        assert path.read_bytes() == original


def test_replaced_icon_not_overwritten_or_deleted(sandbox):
    icon = win._read(win.install()).icon
    icon.write_bytes(b"my replacement")
    with pytest.raises(FileExistsError):
        win.install()
    win.uninstall()
    assert icon.read_bytes() == b"my replacement"


def test_missing_pythonw_does_not_fall_back_to_console(sandbox):
    sandbox.target.unlink()
    with pytest.raises(FileNotFoundError, match="pythonw.exe"):
        win.install()
    with pytest.raises(FileNotFoundError, match="pythonw.exe"):
        win.set_login(True)
    assert not sandbox.program.exists() and not sandbox.startup.exists()


@pytest.mark.parametrize("startup", ["enabled", "disabled", "foreign"])
def test_reinstall_retargets_owned_shortcuts(sandbox, monkeypatch, startup):
    s = sandbox
    win.install()
    win.set_login(True)
    if startup != "enabled":
        win.set_login(False)
    if startup == "foreign":
        win._Shortcut(s.target, s.cwd, s.target, description="Other app").save(s.startup)
        original = s.startup.read_bytes()

    target = s.target.parent.parent / "new venv" / "pythonw.exe"
    target.parent.mkdir()
    target.touch()
    monkeypatch.setattr(win.sys, "executable", str(target.with_name("python.exe")))
    launcher = win._read(win.install())
    s.target.unlink()
    assert launcher.target == target
    assert win.login_enabled() == (startup == "enabled")
    if startup == "enabled":
        assert win._read(s.startup) == launcher
    elif startup == "foreign":
        assert s.startup.read_bytes() == original
    else:
        assert not s.startup.exists()


def test_icon_folder_junction_is_not_followed(sandbox):
    import _winapi

    folder = win._read(win.install()).icon.parent
    other = folder.with_name("other")
    folder.rename(other)
    _winapi.CreateJunction(str(other), str(folder))
    try:
        win.uninstall()
        assert list(other.iterdir())
        with pytest.raises(FileExistsError):
            win.install()
    finally:
        folder.rmdir()
