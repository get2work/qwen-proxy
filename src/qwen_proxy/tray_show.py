"""Opening the app again asks the running tray for its window, through a file in the config folder.

Also the dialogs for a launch that cannot continue. They need no tray, window or optional package.
"""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from . import settings, tray_process

__all__ = ["Requests", "ask", "crashed", "failed", "missing_package", "not_responding"]

_NAME = re.compile(r"tray-show-(\d+)-[0-9a-f]+")
_TIMEOUT = 6.0
_CHECK = 0.2
_INSTALL = ('python -m pip install --force-reinstall '
            '"qwen-proxy[mcp,tray] @ git+https://github.com/get2work/qwen-proxy.git"')
# Arguments, not interpolation: the text must never become script.
_ALERT = ("on run argv", "display alert (item 1 of argv) message (item 2 of argv) as critical", "end run")


def _pid_file() -> Path:
    return settings.config_dir() / "tray.pid"


class Requests:
    """The running tray's side. Deleting a request is the answer to it."""

    def __init__(self, started: int) -> None:
        # started: time.time_ns() from before taking the lock. Anyone who found it taken by us asks later.
        for path in self._pending():
            if int(_NAME.fullmatch(path.name)[1]) < started:
                with suppress(OSError):
                    path.unlink()
        self._next = 0.0
        with suppress(OSError):
            _pid_file().write_text(str(os.getpid()), encoding="ascii")

    @staticmethod
    def _pending() -> list[Path]:
        try:
            return [path for path in settings.config_dir().iterdir() if _NAME.fullmatch(path.name)]
        except OSError:
            return []

    def take(self) -> bool:
        now = time.monotonic()
        if now < self._next:  # The Windows tray ticks every 25 ms.
            return False
        self._next = now + _CHECK
        taken = False
        for path in self._pending():
            with suppress(OSError):  # Withdrawn, or briefly open in a virus scanner.
                path.unlink()
                taken = True
        return taken


def ask(timeout: float = _TIMEOUT) -> bool | None:
    """True once the running tray answers, False if it does not, None if it exited instead."""
    if sys.platform == "win32":
        # Only the process the user just opened may hand over the foreground.
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
    path = settings.config_dir() / f"tray-show-{time.time_ns()}-{uuid4().hex}"
    path.touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + timeout
    while path.exists():
        with tray_process.single_instance() as exited:
            pass
        if exited or time.monotonic() >= deadline:
            try:
                path.unlink()
            except FileNotFoundError:  # Answered just now.
                return True
            except OSError:
                pass
            return None if exited else False
        time.sleep(0.1)
    return True


def _terminal() -> bool:
    """Whether the user started this in a terminal, even with stderr redirected."""
    if sys.platform == "win32":
        # isatty() is true for NUL, which is what the relaunch after an update gets.
        return bool(ctypes.windll.kernel32.GetConsoleCP())
    try:
        os.close(os.open("/dev/tty", os.O_RDONLY))  # Finder gives the app a stderr, but no terminal.
    except OSError:
        return False
    return True


def _alert(title: str, text: str) -> None:
    if sys.platform != "darwin":
        ctypes.windll.user32.MessageBoxW(None, f"{title}\n\n{text}", "Qwen Proxy", 0x30 | 0x10000)
        return
    try:
        import AppKit

        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        app.activateIgnoringOtherApps_(True)
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
    except Exception:  # PyObjC itself can be what is missing.
        script = [part for line in _ALERT for part in ("-e", line)]
        subprocess.run(["/usr/bin/osascript", *script, title, text], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        alert.runModal()


def failed(title: str, text: str) -> None:
    """Show why the app is about to exit, unless a terminal already does."""
    with suppress(Exception):
        if not _terminal():
            _alert(title, text)


def missing_package(exc: ImportError) -> tuple[str, str]:
    package = f": {exc.name.partition('.')[0]}" if exc.name else ""
    return ("Qwen Proxy could not start.",
            f"A required package is missing or damaged{package}.\n\nTo repair it, open a terminal, activate the "
            f"virtual environment you installed Qwen Proxy in and run:\n\n{_INSTALL}\n\nThen open Qwen Proxy again.")


def crashed(exc: Exception) -> tuple[str, str]:
    # Not its text, which can contain private values.
    return ("Qwen Proxy had to close.",
            f"Unexpected error: {type(exc).__name__}.\n\nOpen Qwen Proxy again. If this keeps happening, open a "
            "terminal, activate the virtual environment you installed it in and run this command to see the details:"
            "\n\nqwen-proxy tray")


def not_responding() -> None:
    """Say how to quit the running tray. Never kill it: it can be in the middle of an update."""
    title = "Qwen Proxy is not responding."
    try:
        pid = int(_pid_file().read_text(encoding="ascii"))
    except (OSError, ValueError):  # A version without this file.
        pid = 0
    if sys.platform == "darwin":
        command = f"kill {pid}" if pid else "pkill -f qwen.proxy.tray"
        _alert(title, "It is already running but did not answer. To quit it, open Terminal and run:\n\n"
                      f"{command}\n\nThen open Qwen Proxy again.")
    else:
        process = f"pythonw.exe (PID {pid})" if pid else "pythonw.exe"
        _alert(title, "It is already running but did not answer. To quit it, open Task Manager, choose Details, "
                      f"select {process} and choose End task.\n\nThen open Qwen Proxy again.")
