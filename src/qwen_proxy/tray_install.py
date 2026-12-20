"""Per-user launcher and Launch at Login. Removal needs no GUI packages."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import ModuleType

__all__ = ["install", "uninstall", "login_enabled", "set_login"]


def _backend() -> ModuleType:
    if sys.platform == "darwin":
        from . import tray_mac

        return tray_mac
    if sys.platform == "win32":
        from . import tray_windows

        return tray_windows
    raise RuntimeError("The Qwen Proxy tray launcher is supported only on macOS and Windows.")


def _check_launcher() -> None:
    python = Path(sys.executable)
    modules = ["qwen_proxy.tray", "pystray", "PIL.Image"]
    if sys.platform == "win32":
        python = python.with_name("pythonw.exe")
    else:
        modules.append("AppKit")
    # Match the launcher's isolated path without importing pystray (it starts a GUI backend).
    probe = (
        "import sys; from importlib.util import find_spec; "
        "sys.exit(any(find_spec(name) is None for name in sys.argv[1:]))"
    )
    try:
        subprocess.run([python, "-I", "-B", "-c", probe, *modules], check=True, timeout=10,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(
            f"Cannot verify {', '.join(modules)} with {python} -I. "
            'Install "qwen-proxy[tray]" in a per-user virtual environment, not with --user.'
        ) from exc


def install() -> Path:
    backend = _backend()
    _check_launcher()
    return backend.install()


def uninstall() -> Path:
    return _backend().uninstall()


def login_enabled() -> bool:
    return _backend().login_enabled()


def set_login(enabled: bool) -> None:
    _backend().set_login(enabled)
