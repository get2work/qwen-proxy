"""Which process an account's Chrome is, and bringing exactly that one to the front on macOS.

Public API: process_of, raise_on_mac.

With several accounts there are several Chromes with one name, and often one window title: only the process tells them apart.
The system's tools get their values as arguments, never inside a script's text. All of it is best-effort and blocking.
"""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["process_of", "raise_on_mac"]

log = logging.getLogger(__name__)

_HOST = "127.0.0.1"
# Full paths: an app started from the Finder has a short PATH.
_LSOF, _OSASCRIPT = "/usr/sbin/lsof", "/usr/bin/osascript"

# Needs no permission. macOS may still refuse, silently: hence the look at what is in front afterwards.
# 2 is "ignoring other apps", which counts up to macOS 13. Not all windows (1): the one DevTools raised is on top.
_ACTIVATE = """ObjC.import("AppKit");
function run(argv) {
  const pid = Number(argv[0]);
  const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
  if (app.isNil()) return "gone";
  app.activateWithOptions(2);
  $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.5));
  return $.NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier == pid ? "front" : "refused";
}"""
# Asks the person once whether qwen-proxy may control System Events.
_SYSTEM_EVENTS = """on run argv
  set chromeId to (item 1 of argv) as integer
  tell application "System Events" to set frontmost of (first process whose unix id is chromeId) to true
end run"""


def process_of(page: CDPPage, until: float) -> int | None:
    """The process id of the Chrome ``page`` is in: the one the proxy started, else the one that listens on the DevTools
    port. None when that cannot be told before ``until`` (``time.monotonic``)."""
    started = getattr(page, "process", None)
    if started is not None and started.poll() is None:
        return started.pid
    port = urlsplit(page.ws_url).port
    if port is None:
        return None
    if sys.platform == "win32":
        return _windows_listener(port)
    if sys.platform == "darwin":
        found = _run([_LSOF, "-nP", "-a", f"-iTCP@{_HOST}:{port}", "-sTCP:LISTEN", "-t"], until)
        ids = set((found or "").split())
        return int(ids.pop()) if len(ids) == 1 else None
    return None


def raise_on_mac(pid: int, until: float) -> bool:
    """Bring the process to the front; False when macOS refuses, asks for permission or takes longer than ``until``."""
    answer = _run([_OSASCRIPT, "-l", "JavaScript", "-e", _ACTIVATE, str(pid)], until)
    if answer in ("front", "gone"):
        return answer == "front"
    return _run([_OSASCRIPT, "-e", _SYSTEM_EVENTS, str(pid)], until) is not None


def _run(args: list[str], until: float) -> str | None:
    """What a system tool printed; None when it failed or did not end before ``until``."""
    left = until - time.monotonic()
    if left <= 0:
        return None
    try:
        done = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                              check=False, timeout=left)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("%s: %s", args[0], type(exc).__name__)
        return None
    if done.returncode:
        log.debug("%s ended with %d: %s", args[0], done.returncode, done.stderr.strip()[:200])
        return None
    return done.stdout.strip()


def _windows_listener(port: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    class Row(ctypes.Structure):
        _fields_ = [(name, wintypes.DWORD) for name in ("state", "address", "port", "remote", "remote_port", "pid")]

    LISTENERS_WITH_PID, TOO_SMALL = 3, 122
    read = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    table, size = ctypes.create_string_buffer(4), wintypes.DWORD(4)
    for _ in range(5):  # the table can grow between two calls
        failed = read(table, ctypes.byref(size), False, socket.AF_INET, LISTENERS_WITH_PID, 0)
        if not failed:
            break
        if failed != TOO_SMALL:
            return None
        table = ctypes.create_string_buffer(size.value)
    else:
        return None
    rows = (Row * wintypes.DWORD.from_buffer(table).value).from_buffer(table, 4)
    here = int.from_bytes(socket.inet_aton(_HOST), sys.byteorder)
    return next((row.pid for row in rows if row.address == here and socket.ntohs(row.port & 0xFFFF) == port), None)
