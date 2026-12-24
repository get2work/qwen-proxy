"""Alert sound and Chrome focus while a captcha waits (spec §2.8).

Public API: set_sound, set_focus, sound_enabled, focus_enabled, focus_chrome, bring_forward, beep.

Everything here is best-effort: a failed beep or focus never fails a request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

from . import chrome_process
from .front_window import FRONT
from .settings import get_settings

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["set_sound", "set_focus", "sound_enabled", "focus_enabled", "focus_chrome", "bring_forward", "beep"]

log = logging.getLogger(__name__)

_FOCUS_OS_TIMEOUT = 5.0
_MAC_SOUND = ("/usr/bin/afplay", "/System/Library/Sounds/Glass.aiff")
_MAC_SOUND_SECONDS = 10.0  # it plays for under 2; one that hangs is ended at the next beep
_player: tuple[subprocess.Popen, float] | None = None  # the last sound, and when it began
_raising = threading.Lock()  # held by worker threads only

# Process-wide overrides from --no-captcha-sound / --no-captcha-focus; None = use settings.
_sound: bool | None = None
_focus: bool | None = None


def set_sound(enabled: bool | None) -> None:
    """Force the captcha beep on/off for this process; None returns to the setting."""
    global _sound
    _sound = enabled


def set_focus(enabled: bool | None) -> None:
    """Force bringing Chrome to the front on/off for this process; None returns to the setting."""
    global _focus
    _focus = enabled


def sound_enabled() -> bool:
    """The override if set, else ``QWEN_PROXY_CAPTCHA_SOUND`` (read now)."""
    return _sound if _sound is not None else bool(get_settings().captcha_sound)


def focus_enabled() -> bool:
    """The override if set, else ``QWEN_PROXY_CAPTCHA_FOCUS`` (read now)."""
    return _focus if _focus is not None else bool(get_settings().captcha_focus)


def beep() -> None:
    """One alert sound: MessageBeep on Windows, a system sound on a Mac without a terminal (the tray), else BEL on stderr."""
    try:
        if sys.platform == "win32":
            import winsound

            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        elif sys.platform == "darwin" and not sys.stderr.isatty():
            _play_on_mac()
        else:
            sys.stderr.write("\a")
            sys.stderr.flush()
    except Exception:
        log.debug("beep failed", exc_info=True)


def _play_on_mac() -> None:
    """Starts the sound and does not wait. One at a time: several accounts can alert at once."""
    global _player
    if _player is not None and _player[0].poll() is None:
        if time.monotonic() - _player[1] < _MAC_SOUND_SECONDS:
            return
        _player[0].kill()
    _player = (subprocess.Popen(_MAC_SOUND, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
               time.monotonic())


async def focus_chrome(page: CDPPage, *, asked: bool = False) -> None:
    """:func:`bring_forward` for an account that needs the person, or for a click (``asked``). While another account's window
    has the person, it comes in its turn (``front_window``)."""
    if FRONT.claim(page, asked=asked):
        await bring_forward(page, asked=asked)


async def bring_forward(page: CDPPage, *, asked: bool = False) -> bool | None:
    """Restore a minimised Chrome window, bring the tab forward, then ask the OS to focus it. False when the OS is known not to
    have done it. Unless ``asked``, it stops when another window took the front meanwhile: None."""
    try:
        info = await page.send("Browser.getWindowForTarget", timeout=5)
        if not (asked or FRONT.holds(page)):
            return None
        window_id = info.get("windowId")
        if window_id is not None and (info.get("bounds") or {}).get("windowState") == "minimized":
            await page.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}}, timeout=5)
    except Exception:
        log.debug("window restore failed", exc_info=True)
    with contextlib.suppress(Exception):
        await page.send("Page.bringToFront", timeout=5)
    title = ""
    with contextlib.suppress(Exception):
        title = str(await page.evaluate("document.title", await_promise=False, timeout=5) or "")
    try:
        raised = await asyncio.wait_for(asyncio.to_thread(_focus_in_order, title, page, asked), _FOCUS_OS_TIMEOUT)
    except Exception:
        log.debug("OS focus failed", exc_info=True)
        return False
    if raised:
        FRONT.came(page)
    return raised


def _focus_in_order(title: str, page: CDPPage, asked: bool) -> bool | None:
    """One window after the other: the one somebody clicked for must end up on top of one that was just being raised."""
    mine = _raising.acquire(timeout=_FOCUS_OS_TIMEOUT)
    try:
        return _focus_os_window(title, page) is not False if asked or FRONT.holds(page) else None
    finally:
        if mine:
            _raising.release()


def _focus_os_window(title: str, page: CDPPage) -> bool:
    """Raise the Chrome ``page`` is in. When it is not known which that is, none: it could be another account's."""
    until = time.monotonic() + _FOCUS_OS_TIMEOUT
    pid = chrome_process.process_of(page, until)
    if pid is None:
        log.debug("OS focus skipped: the browser's process is not known")
        return False
    if sys.platform == "win32":
        return _focus_windows(title, pid)
    if sys.platform == "darwin" and not chrome_process.raise_on_mac(pid, until):
        log.debug("macOS did not bring Chrome to the front")
        return False
    return True


def _focus_windows(title: str, pid: int) -> bool:
    """Find the top-level window of the Chrome ``pid`` showing ``title``, else any of its, and force it to the foreground.

    Windows refuses SetForegroundWindow from a background process, so we borrow
    the foreground thread's input queue and tap ALT first; the taskbar flash is
    the fallback the user still sees when that is refused.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    found: list[int] = []  # the ones with the title first

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value != "Chrome_WidgetWin_1" or not user32.IsWindowVisible(hwnd):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        text = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, text, 512)
        if text.value.startswith(title) and text.value:
            found.insert(0, hwnd)
            return False
        if text.value:
            found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    if not found:
        return False
    hwnd = found[0]
    SW_RESTORE, VK_MENU, KEYUP = 9, 0x12, 0x0002
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    own_thread = kernel32.GetCurrentThreadId()
    attached = fg_thread and fg_thread != own_thread and user32.AttachThreadInput(own_thread, fg_thread, True)
    try:
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_MENU, 0, KEYUP, 0)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(own_thread, fg_thread, False)

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC
    info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 3, 0)
    user32.FlashWindowEx(ctypes.byref(info))
    return True
