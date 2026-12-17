"""Alert sound and Chrome focus while a captcha waits (spec §2.8).

Public API: set_sound, set_focus, sound_enabled, focus_enabled, focus_chrome, beep.

Everything here is best-effort: a failed beep or focus never fails a request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import sys
from typing import TYPE_CHECKING

from .settings import get_settings

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["set_sound", "set_focus", "sound_enabled", "focus_enabled", "focus_chrome", "beep"]

log = logging.getLogger(__name__)

_FOCUS_OS_TIMEOUT = 5.0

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
    """One alert sound: MessageBeep on Windows, BEL on stderr elsewhere."""
    try:
        if sys.platform == "win32":
            import winsound

            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        else:
            sys.stderr.write("\a")
            sys.stderr.flush()
    except Exception:
        log.debug("beep failed", exc_info=True)


async def focus_chrome(page: CDPPage) -> None:
    """Restore a minimised Chrome window, bring the tab forward, then ask the OS to focus it."""
    try:
        info = await page.send("Browser.getWindowForTarget", timeout=5)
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
        await asyncio.wait_for(asyncio.to_thread(_focus_os_window, title), _FOCUS_OS_TIMEOUT)
    except Exception:
        log.debug("OS focus failed", exc_info=True)


def _focus_os_window(title: str) -> None:
    if sys.platform == "win32":
        _focus_windows(title)
    elif sys.platform == "darwin":
        subprocess.run(
            ["osascript", "-e", 'tell application "Google Chrome" to activate'],
            check=False, timeout=_FOCUS_OS_TIMEOUT, capture_output=True,
        )


def _focus_windows(title: str) -> None:
    """Find the Chrome top-level window showing ``title`` and force it to the foreground.

    Windows refuses SetForegroundWindow from a background process, so we borrow
    the foreground thread's input queue and tap ALT first; the taskbar flash is
    the fallback the user still sees when that is refused.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value != "Chrome_WidgetWin_1" or not user32.IsWindowVisible(hwnd):
            return True
        text = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, text, 512)
        if text.value and (not title or text.value.startswith(title)):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(visit, 0)
    if not found:
        return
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
