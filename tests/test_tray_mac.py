from __future__ import annotations

import os
import plistlib
import shlex
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from qwen_proxy import tray_icon, tray_install, tray_mac

_PYTHON = "/Users/O'Brien & Co/$work/\"my venv\"/bin/python"


@pytest.fixture(autouse=True)
def mac(monkeypatch, isolated_home):
    home = isolated_home / "O'Brien & Co"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(tray_install, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(tray_install, "_check_launcher", lambda: None)
    monkeypatch.setattr(tray_mac, "sys", SimpleNamespace(executable=_PYTHON))
    assert Path.home() == home
    return home


@pytest.fixture
def artwork(monkeypatch):
    def image(state, size):
        assert (state, size) == ("running", 1024)

        def save(fp, format):
            assert format == "ICNS"
            fp.write(b"icns-test")

        return SimpleNamespace(save=save)

    monkeypatch.setattr(tray_icon, "image", image)


def check_launcher(app, python):
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert info["CFBundlePackageType"] == "APPL"
    assert info["CFBundleName"] == "Qwen Proxy"
    assert info["CFBundleIdentifier"] and info["CFBundleVersion"]
    assert info["LSUIElement"] is True
    script = contents / "MacOS" / info["CFBundleExecutable"]
    if os.name == "posix":
        assert os.access(script, os.X_OK)
    shebang, cwd, command = script.read_bytes().decode().splitlines()
    assert shebang == "#!/bin/sh" and cwd == "cd / || exit 1"
    assert shlex.split(command) == ["exec", python, "-I", "-m", "qwen_proxy.tray"]
    icon = contents / "Resources" / info["CFBundleIconFile"]
    assert icon.suffix == ".icns" and icon.read_bytes().startswith(b"icns")
    return icon


def test_cli_installs_and_removes_launcher_only(mac, artwork):
    from qwen_proxy import cli

    assert cli.main(["tray", "install"]) == 0
    app = mac / "Applications/Qwen Proxy.app"
    check_launcher(app, _PYTHON)
    assert not (mac / "Library").exists()
    assert cli.main(["tray", "uninstall"]) == 0
    assert not app.exists()


def test_real_icns_if_pillow_available():
    image = pytest.importorskip("PIL.Image")
    icon = check_launcher(tray_install.install(), _PYTHON)
    with image.open(icon) as icns:
        assert icns.format == "ICNS" and icns.size == (1024, 1024)


def test_install_and_opt_in_across_venv_move(mac, artwork, monkeypatch):
    agent_dir = mac / "Library/LaunchAgents"
    app = mac / "Applications/Qwen Proxy.app"
    assert not tray_install.login_enabled()
    with pytest.raises(RuntimeError, match="Install"):
        tray_install.set_login(True)
    assert tray_install.install() == tray_install.install() == app
    check_launcher(app, _PYTHON)
    assert not tray_install.login_enabled() and not agent_dir.exists()

    tray_install.set_login(True)
    tray_install.set_login(True)
    assert tray_install.login_enabled()
    agent, = agent_dir.iterdir()
    data = agent.read_bytes()
    plist = plistlib.loads(data)
    assert agent.name == plist["Label"] + ".plist"
    assert plist["ProgramArguments"] == ["/usr/bin/open", "-g", str(app)]
    assert plist["RunAtLoad"] is True and not plist.get("KeepAlive")
    assert plist["LimitLoadToSessionType"] == "Aqua"

    moved = "/Users/another venv/bin/python"
    monkeypatch.setattr(tray_mac.sys, "executable", moved)
    assert tray_install.install() == app
    check_launcher(app, moved)
    assert tray_install.login_enabled() and agent.read_bytes() == data
    tray_install.set_login(False)
    tray_install.set_login(False)
    assert not agent.exists() and not tray_install.login_enabled() and app.exists()
    tray_install.set_login(True)
    other = agent_dir / "other.plist"
    other.write_bytes(b"unrelated")
    monkeypatch.setattr(tray_install, "_check_launcher", lambda: pytest.fail("unexpected launcher check"))
    monkeypatch.setattr(tray_icon, "image", lambda *a: pytest.fail("unexpected artwork load"))
    assert tray_install.uninstall() == tray_install.uninstall() == app
    assert not agent.exists() and not app.exists() and other.read_bytes() == b"unrelated"


def test_broken_pillow_before_writing(mac, monkeypatch):
    def broken(*args):
        raise ImportError

    monkeypatch.setattr(tray_icon, "image", broken)
    with pytest.raises(RuntimeError, match=r"\[tray\]"):
        tray_install.install()
    assert not (mac / "Applications").exists()


@pytest.mark.parametrize("name", ["my file", "Contents/Info.plist", "Contents/.qwen-proxy-launcher"])
def test_foreign_or_modified_app_is_not_ours(artwork, name):
    app = tray_install.install()
    foreign = app / name
    foreign.write_bytes(b"keep")
    for action in (tray_install.install, lambda: tray_install.set_login(True), tray_install.uninstall):
        with pytest.raises(RuntimeError, match="unmanaged"):
            action()
    assert foreign.read_bytes() == b"keep" and not tray_install.login_enabled()


def test_recheck_ownership_after_rendering(artwork, monkeypatch):
    app = tray_install.install()
    foreign = app / "new file"

    def render():
        foreign.write_bytes(b"keep")
        return b"icns-new"

    monkeypatch.setattr(tray_mac, "_icon", render)
    with pytest.raises(RuntimeError, match="unmanaged"):
        tray_install.install()
    assert foreign.read_bytes() == b"keep"


def test_failed_update_preserves_previous_install(artwork, monkeypatch):
    app = tray_install.install()
    rename = Path.rename

    def fail_publish(path, target):
        if path.name == app.name and target == app:
            raise PermissionError
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_publish)
    monkeypatch.setattr(tray_mac.sys, "executable", "/another/bin/python")
    with pytest.raises(PermissionError):
        tray_install.install()
    check_launcher(app, _PYTHON)


def test_foreign_login_is_not_ours(mac, artwork):
    app = tray_install.install()
    tray_install.set_login(True)
    agent, = (mac / "Library/LaunchAgents").iterdir()
    plist = plistlib.loads(agent.read_bytes())
    plist["ProgramArguments"][-1] = "/Applications/Other.app"
    agent.write_bytes(plistlib.dumps(plist))
    assert not tray_install.login_enabled()
    with pytest.raises(RuntimeError, match="Refusing"):
        tray_install.set_login(True)
    tray_install.set_login(False)
    assert tray_install.uninstall() == app and not app.exists()
    assert plistlib.loads(agent.read_bytes()) == plist


def link(path, monkeypatch):
    target = path.rename(path.with_name("other"))
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Without Windows Developer Mode, simulate only the symlink's lstat result.
        target.rename(path)
        lstat = Path.lstat
        monkeypatch.setattr(Path, "lstat", lambda p: SimpleNamespace(st_mode=stat.S_IFLNK) if p == path else lstat(p))


@pytest.mark.parametrize("name", ["Applications", "Applications/Qwen Proxy.app", "Applications/Qwen Proxy.app/Contents/MacOS"])
def test_linked_app_is_not_ours(mac, artwork, name, monkeypatch):
    tray_install.install()
    path = mac / name
    link(path, monkeypatch)
    with pytest.raises(RuntimeError, match="unmanaged"):
        tray_install.install()
    with pytest.raises(RuntimeError, match="unmanaged"):
        tray_install.uninstall()
    assert list(path.iterdir())


@pytest.mark.parametrize("parent", [True, False])
def test_linked_agent_is_not_ours(mac, artwork, parent, monkeypatch):
    tray_install.install()
    tray_install.set_login(True)
    agent, = (mac / "Library/LaunchAgents").iterdir()
    path = agent.parent if parent else agent
    data = agent.read_bytes()
    link(path, monkeypatch)
    assert not tray_install.login_enabled()
    with pytest.raises(RuntimeError, match="Refusing"):
        tray_install.set_login(True)
    tray_install.uninstall()
    assert agent.read_bytes() == data
