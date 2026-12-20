"""Finder launcher and opt-in, one-shot login agent for the current macOS user."""

from __future__ import annotations

import hashlib
import io
import os
import plistlib
import shlex
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from . import __version__

__all__ = ["install", "uninstall", "login_enabled", "set_login"]

_NAME = "Qwen Proxy"
_ID = "io.github.get2work.qwen-proxy.tray"
_EXEC = "qwen-proxy"
_ICON = "QwenProxy.icns"
_MARKER = ".qwen-proxy-launcher"
_FILES = ("Info.plist", f"MacOS/{_EXEC}", f"Resources/{_ICON}")


def _app() -> Path:
    return Path.home() / "Applications" / f"{_NAME}.app"


def _agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{_ID}.plist"


def _mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


def _parents_safe(path: Path) -> bool:
    parent = Path.home()
    if not stat.S_ISDIR(_mode(parent)):
        return False
    for part in path.parent.relative_to(parent).parts:
        parent /= part
        mode = _mode(parent)
        if mode and not stat.S_ISDIR(mode):
            return False
    return True


def _marker(contents: Path) -> bytes:
    # Bind ownership to the files we wrote, not the app name or the current venv.
    hashes = [hashlib.sha256((contents / name).read_bytes()).hexdigest() for name in _FILES]
    return ("qwen-proxy v1\n" + "\n".join(hashes) + "\n").encode("ascii")


def _managed(app: Path) -> bool:
    contents = app / "Contents"
    tree = {
        app: {"Contents"},
        contents: {"Info.plist", "MacOS", "Resources", _MARKER},
        contents / "MacOS": {_EXEC},
        contents / "Resources": {_ICON},
    }
    for folder, names in tree.items():
        if not stat.S_ISDIR(_mode(folder)) or {p.name for p in folder.iterdir()} != names:
            return False
    if not all(stat.S_ISREG(_mode(contents / name)) for name in (*_FILES, _MARKER)):
        return False
    return (contents / _MARKER).read_bytes() == _marker(contents)


def _check_app(app: Path) -> bool:
    if _parents_safe(app):
        if not _mode(app):
            return False
        if _managed(app):
            return True
    raise RuntimeError(f"Refusing to change an unmanaged or modified launcher: {app}")


def _remove(app: Path) -> None:
    contents = app / "Contents"
    for name in (*_FILES, _MARKER):
        (contents / name).unlink()
    for folder in (contents / "MacOS", contents / "Resources", contents, app):
        folder.rmdir()


def _icon() -> bytes:
    from .tray_icon import image

    data = io.BytesIO()
    try:
        image("running", 1024).save(data, format="ICNS")
    except (ImportError, KeyError) as exc:
        raise RuntimeError('ICNS support requires Pillow. Install "qwen-proxy[tray]" in this environment.') from exc
    return data.getvalue()


def install() -> Path:
    """Install or retarget the app, without starting it or changing the login choice."""
    app = _app()
    icon = _icon()
    _check_app(app)
    info = plistlib.dumps({
        "CFBundleName": _NAME, "CFBundleDisplayName": _NAME, "CFBundleIdentifier": _ID,
        "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleVersion": "1", "CFBundleShortVersionString": __version__.split(".dev")[0],
        "CFBundleExecutable": _EXEC, "CFBundleIconFile": _ICON, "LSUIElement": True,
    })
    # Resolving a venv's python symlink would launch the base interpreter instead.
    script = f"#!/bin/sh\ncd / || exit 1\nexec {shlex.quote(sys.executable)} -I -m qwen_proxy.tray\n"
    app.parent.mkdir(mode=0o700, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=app.parent, prefix=".qwen-proxy-"))
    staged, previous = tmp / app.name, tmp / "previous"
    try:
        contents = staged / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        (contents / "Info.plist").write_bytes(info)
        (contents / "Resources" / _ICON).write_bytes(icon)
        launcher = contents / "MacOS" / _EXEC
        launcher.write_bytes(script.encode("utf-8"))
        launcher.chmod(0o755)
        (contents / _MARKER).write_bytes(_marker(contents))
        updating = _check_app(app)
        if updating:
            app.rename(previous)
        try:
            staged.rename(app)
        except OSError:
            if updating:
                previous.rename(app)
            raise
        if updating and _managed(previous):
            _remove(previous)
    finally:
        # Never recursively delete the old bundle, even if rollback itself failed.
        if staged.exists():
            shutil.rmtree(staged)
        if not _mode(previous):
            tmp.rmdir()
    return app


def _login_plist() -> bytes:
    return plistlib.dumps({
        "Label": _ID, "ProgramArguments": ["/usr/bin/open", "-g", str(_app())],
        "RunAtLoad": True, "LimitLoadToSessionType": "Aqua",
    })


def login_enabled() -> bool:
    agent = _agent()
    return _parents_safe(agent) and stat.S_ISREG(_mode(agent)) and agent.read_bytes() == _login_plist()


def set_login(enabled: bool) -> None:
    """Change the next login only; never load a job in the current session."""
    agent = _agent()
    if login_enabled():
        if not enabled:
            agent.unlink()
        return
    if not enabled:
        return
    if not _check_app(_app()):
        raise RuntimeError("Install the Qwen Proxy launcher before enabling Launch at Login.")
    if not _parents_safe(agent) or _mode(agent):
        raise RuntimeError(f"Refusing to replace an existing file or follow a link: {agent}")
    agent.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=agent.parent) as tmp:
        tmp.write(_login_plist())
        tmp.flush()
        os.link(tmp.name, agent)  # publish the complete plist without replacing an existing file


def uninstall() -> Path:
    app = _app()
    set_login(False)
    if _check_app(app):
        _remove(app)
    return app
