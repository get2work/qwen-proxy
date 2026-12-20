"""Native Qwen Proxy menu bar / notification area. main() runs on the main thread."""

from __future__ import annotations

import asyncio
import queue
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import tray_install, tray_process
from .tray_icon import image

__all__ = ["main"]

_NAME = "Qwen Proxy"
_POLL = 2.0
_PROGRESS = {
    "start": "Starting…", "stop": "Stopping…", "restart": "Restarting…", "quit": "Quitting…",
    "open": "Opening dashboard…", "check": "Checking for updates…", "login": "Changing login setting…",
}


def _line(text: str) -> str:
    text = " ".join(text.replace("\0", "").split())
    return text if len(text) <= 72 else text[:71] + "…"


def _check() -> str:
    from .settings import load_settings
    from .updates import UPDATES

    result = asyncio.run(UPDATES.check(settings=load_settings(), force=True))
    if not result["enabled"]:
        return "Update checks are disabled in Settings"
    if result["error"]:  # behind can still refer to the last successful check.
        return "Update check failed: " + result["error"]
    behind = result["behind"]
    if behind is None:
        return "Cannot compare updates: installed commit unknown"
    if behind:
        return f"Update available: {behind} commit{'s' if behind != 1 else ''} behind"
    return "Qwen Proxy is up to date"


@dataclass(frozen=True)
class _View:
    state: str = "starting"
    url: str | None = None
    message: str = ""
    login: bool | None = None
    notice: str = ""

    def allows(self, action: str) -> bool:
        if action == "start":
            return self.state in ("stopped", "error")
        if action == "stop":
            return self.state in ("running", "stop_failed")
        if action == "restart":
            return self.state == "running"
        if action == "open":
            return self.state in ("running", "external") and bool(self.url)
        if action == "login":
            return self.login is not None
        return action in ("check", "quit")

    def title(self, busy: str) -> str:
        if busy in ("start", "stop", "restart", "quit"):
            return f"{_NAME} · {_PROGRESS[busy]}"
        state = "Running externally" if self.state == "external" else self.state.replace("_", " ").capitalize()
        port = urlsplit(self.url).port if self.url else None
        if not port and self.state == "running" and self.message.startswith("Running on port "):
            state = _line(self.message)
        return f"{_NAME} · {state}" + (f" · Port {port}" if port else "")


def _perform(process: Any, action: str, view: _View) -> str:
    if action == "check":
        return _check()
    if action == "login":
        tray_install.set_login(not view.login)
        return "Launch at Login turned " + ("off" if view.login else "on")
    if action == "auto":
        process.start()
        return ""
    # A menu can have been open through a crash, or a change of server.
    now = process.status()
    retry = action == "start" and now.state in ("stopped", "error")
    if not view.allows(action) or (not retry and (now.state, now.url) != (view.state, view.url)):
        return "Proxy status changed. Try again."
    if action == "open":
        if not webbrowser.open(now.url):
            return "Could not open the dashboard in your browser"
    elif action == "start":
        process.start()
    elif action == "restart":
        process.restart()
    elif action == "stop":
        process.stop()
    return ""


def _worker(commands: queue.Queue, results: queue.Queue) -> None:
    process = None
    login = None
    notice = ""
    while True:
        try:
            action, view = commands.get(timeout=_POLL)
        except queue.Empty:
            action, view = "", None
        if action in ("quit", "shutdown"):
            try:
                if process is not None:
                    process.close()  # ProxyProcess owns only its own child.
                    # A failed shutdown can retain the child and report via status, not raise.
                    if action == "quit" and process.status().state in ("error", "stop_failed"):
                        raise RuntimeError("try Quit again")
            except Exception as exc:
                if action == "shutdown":
                    return
                notice = f"Could not quit: {exc}"
            else:
                results.put((action, None))
                return
        elif action:
            try:
                if process is None and action in ("auto", "start"):
                    process = tray_process.ProxyProcess()
                notice = _perform(process, action, view)
            except Exception as exc:
                name = {"auto": "Start", "login": "Launch at Login", "check": "Update check"}.get(action)
                notice = f"{name or action.capitalize()} failed: {str(exc) or type(exc).__name__}"

        login_error = ""
        if login is None or action == "login":
            try:
                login = tray_install.login_enabled()
            except Exception as exc:
                login = None
                login_error = f"Cannot read Launch at Login: {exc}"
                if action == "login":
                    notice = ""
        state, url, message = "error", None, ""
        if process is not None:
            try:
                snapshot = process.status()
                state, url, message = snapshot.state, snapshot.url, snapshot.message
            except Exception as exc:
                message = f"Cannot read proxy status: {exc}"
        results.put((action, _View(state, url, message, login, notice or login_error)))


class _Tray:
    """All menu state belongs to the GUI thread. The worker exchanges snapshots only."""

    def __init__(self, pystray: Any):
        self.view = _View()
        self.busy = "auto"
        self.closing = False
        self.last = ("", 0.0)
        self.commands = queue.Queue()
        self.results = queue.Queue()
        self.worker = threading.Thread(target=_worker, args=(self.commands, self.results), name="tray-proxy")
        self.ready = threading.Event()
        self.failure = None
        self.mark = "starting"
        self.icon = pystray.Icon(_NAME, image(self.mark), self.title(), self.menu(pystray))

    def title(self) -> str:
        return self.view.title(self.busy)

    def message(self) -> str:
        if self.busy in ("start", "stop", "restart", "quit"):
            return ""
        if self.view.state == "stop_failed" and not self.closing:
            return "Try Stop again."
        if self.view.state == "external" and not self.view.url:
            return "Dashboard unavailable"
        if self.view.state == "running" and not self.view.url:
            return "Dashboard disabled in Settings"
        text = _line(self.view.message)
        if text == self.view.state.capitalize() or text in ("Running outside the tray", ""):
            return ""
        return "" if text.startswith("Running on port ") else text

    def notice(self) -> str:
        if self.busy:
            return _PROGRESS[self.busy] if self.busy in ("open", "login", "check") else ""
        return _line(self.view.notice)

    def enabled(self, action: str) -> bool:
        if action == "quit":
            return self.busy != "quit"
        return not self.closing and not self.busy and self.view.allows(action)

    def submit(self, action: str) -> None:
        now = time.monotonic()
        previous, when = self.last
        retry = action == "quit" or (action == "stop" and self.view.state == "stop_failed")
        if not self.enabled(action) or (previous == action and not retry and now - when < 0.5):
            return
        self.last = action, now
        self.closing = action == "quit"
        self.busy = action
        self.commands.put((action, self.view))

    def menu(self, pystray: Any):
        item, menu = pystray.MenuItem, pystray.Menu

        def button(label, action, **kwargs):
            return item(label, lambda: self.submit(action), enabled=lambda _: self.enabled(action), **kwargs)

        return menu(
            item(lambda _: self.title(), None, enabled=False),
            item(lambda _: self.message(), None, enabled=False, visible=lambda _: bool(self.message())),
            item(lambda _: self.notice(), None, enabled=False, visible=lambda _: bool(self.notice())),
            menu.SEPARATOR,
            button("Open Dashboard", "open"),
            menu.SEPARATOR,
            button("Start", "start"),
            button("Stop", "stop"),
            button("Restart", "restart"),
            menu.SEPARATOR,
            button("Check for Updates", "check"),
            button("Launch at Login", "login", checked=lambda _: self.view.login),
            menu.SEPARATOR,
            button("Quit Qwen Proxy", "quit"),
        )

    def tick(self) -> None:
        if not self.ready.is_set():
            return
        try:
            if not self.icon.visible:
                self.icon.visible = True
                self.commands.put(("auto", self.view))
                self.worker.start()
            while not self.results.empty():
                action, view = self.results.get_nowait()
                if view is None:
                    self.icon.stop()
                    return
                if self.busy and action != self.busy:
                    continue
                if not self.busy and view == self.view:
                    continue
                self.busy, self.view = "", view
                self.icon.update_menu()
            self.icon.title = self.title()
            mark = {"start": "starting", "restart": "starting", "quit": "stopping", "stop": "stopping"}.get(
                self.busy, self.view.state)
            if mark == "stop_failed":
                mark = "error"
            if mark != self.mark:
                self.icon.icon = image(mark)
                self.mark = mark
        except Exception as exc:
            # Never let Python exceptions escape a native timer callback.
            self.failure = exc
            self.icon.stop()

    def run(self) -> None:
        try:
            with _timer(self.tick):
                # pystray calls setup on a helper thread, even on macOS.
                self.icon.run(setup=lambda _: self.ready.set())
            if self.failure:
                raise self.failure
        finally:
            if self.worker.is_alive():
                self.commands.put(("shutdown", None))
                self.worker.join()


@contextmanager
def _timer(tick):
    """Drain worker results on the native loop, not while a menu is being tracked."""
    if sys.platform == "darwin":
        from Foundation import NSTimer

        timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(0.2, True, lambda _: tick())
        try:
            yield
        finally:
            timer.invalidate()
    else:
        import ctypes
        from ctypes import wintypes

        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("windows", wintypes.HWND * 6), ("caret", wintypes.RECT)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        info = GuiThreadInfo(ctypes.sizeof(GuiThreadInfo))
        menu_mode = 0x04 | 0x10  # GUI_INMENUMODE | GUI_POPUPMENUMODE

        @ctypes.WINFUNCTYPE(None, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, wintypes.DWORD)
        def pump(*_):
            # pystray destroys the old HMENU on every update.
            if user32.GetGUIThreadInfo(threading.get_native_id(), ctypes.byref(info)) and info.flags & menu_mode:
                return
            tick()

        user32.SetTimer.restype = ctypes.c_size_t
        token = user32.SetTimer(None, 0, 200, pump)
        if not token:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            user32.KillTimer(None, ctypes.c_size_t(token))


def _error(message: str) -> int:
    if sys.stderr is not None:  # pythonw.exe may have no standard streams.
        print(f"Qwen Proxy: {message}", file=sys.stderr)
    return 1


def main() -> int:
    """Start the optional tray app and keep the single-instance lock until cleanup."""
    if sys.platform not in ("darwin", "win32"):
        return _error("the [tray] extra supports macOS and Windows only")
    if threading.current_thread() is not threading.main_thread():
        return _error("start the tray on the main thread")
    try:
        with tray_process.single_instance() as acquired:
            if not acquired:
                return 0
            import pystray

            if sys.platform == "darwin":
                import AppKit

                app = AppKit.NSApplication.sharedApplication()
                app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
            _Tray(pystray).run()
    except ImportError as exc:
        return _error(f'install the [tray] extra with pystray and Pillow ("qwen-proxy[tray]"): {exc}')
    except Exception as exc:
        return _error(f"could not run the tray: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
