"""Native Qwen Proxy menu bar / notification area. main() runs on the main thread."""

from __future__ import annotations

import asyncio
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__, tray_desktop, tray_diagnostics, tray_install, tray_process, tray_show
from .restarting import RESTARTING
from .tray_icon import image

__all__ = ["main"]

_NAME = "Qwen Proxy"
_POLL = 2.0
_LINK_RETRY = 30.0
_START_RETRY = 5.0
_START_RETRY_FOR = 120.0
_ASK_SECONDS = 8.0  # restarting.ANSWER_SECONDS is longer.
_PROGRESS = {
    "start": "Starting…", "stop": "Stopping…", "restart": "Restarting…", "quit": "Quitting…",
    "open": "Opening dashboard…", "check": "Checking for updates…", "login": "Changing login setting…",
    "install": "Installing update… Keep Qwen Proxy open until it relaunches.",
}


def _plain(text: str) -> str:
    return " ".join(text.replace("\0", "").split())


def _line(text: str) -> str:
    text = _plain(text)
    return text if len(text) <= 72 else text[:71] + "…"


def _check() -> str:
    from .settings import load_settings
    from .updates import UPDATES

    return _check_message(asyncio.run(UPDATES.check(settings=load_settings(), force=True)))


def _check_message(result: dict) -> str:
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


def _offer() -> tuple[str, str | None]:
    from .settings import load_settings
    from .tray_update import candidate
    from .updates import UPDATES

    sha = candidate()
    result = UPDATES.status(settings=load_settings())
    message = _check_message(result)
    if not result["enabled"] or result["error"] or not result["behind"]:
        return message, None
    # The foreground CLI can keep qwen-proxy.exe locked across pip's reinstall.
    if sys.platform == "win32" and Path(sys.executable).name.lower() != "pythonw.exe":
        return "Update available. Quit, then open Qwen Proxy from the Start menu.", None
    if not sha or sha != (result["latest"] or {}).get("sha"):
        return message + ". Update this installation manually.", None
    return message, sha


def _current(target: str) -> bool:
    from .tray_update import _CONFIRM_SECONDS
    from .updates import UPDATES

    return (not UPDATES.error and (UPDATES.latest or {}).get("sha") == target
            and not UPDATES.stale_for(_CONFIRM_SECONDS))


def _version() -> str:
    from .updates import installed

    try:
        current = installed()
        return current.version + (f" · {current.commit[:7]}" if current.commit else "")
    except Exception:
        return __version__


@dataclass(frozen=True)
class _View:
    snapshot: tray_process.ProxyStatus = tray_process.ProxyStatus("starting", "")
    login: bool | None = None
    notice: str = ""
    version: str = __version__
    links: tuple[tuple[str, str], ...] = ()
    target: str | None = None
    retrying: bool = False
    crash: str = ""

    @property
    def state(self) -> str:
        return self.snapshot.state

    @property
    def url(self) -> str | None:
        return self.snapshot.url

    @property
    def message(self) -> str:
        return self.snapshot.message

    def browser_url(self, action: str) -> str | None:
        if action == "open":
            return self.url
        label = action.removeprefix("open:")
        if label.removeprefix("WireGuard ") in ("Dashboard", "Models", "Verification"):
            return dict(self.links).get(label)
        return None

    def allows(self, action: str) -> bool:
        if action == "start":
            return self.state in ("stopped", "error")
        if action == "stop":
            return self.state in ("running", "stop_failed") or self.retrying
        if action == "restart":
            return self.state == "running"
        if action == "open" or action.startswith("open:"):
            return self.state in ("running", "external") and bool(self.browser_url(action))
        if action == "install":
            return self.state in ("running", "stopped") and bool(self.target)
        if action == "login":
            return self.login is not None
        return action in ("check", "quit")

    def description(self, busy: str) -> str:
        if busy == "install":
            return "Installing update…"
        if busy in ("start", "stop", "restart", "quit"):
            return _PROGRESS[busy]
        state = "Running externally" if self.state == "external" else self.state.replace("_", " ").capitalize()
        port = urlsplit(self.url).port if self.url else None
        if not port and self.state == "running" and self.message.startswith("Running on port "):
            state = _line(self.message)
        if self.retrying:
            state += " · Retrying…"
        return state + (f" · Port {port}" if port else "")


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
    if view.retrying and action == "start" and now.state in ("running", "external"):
        return ""  # An automatic retry got there first.
    retry = (action == "start" and now.state in ("stopped", "error")
             or action == "stop" and view.retrying and now.state in ("running", "error", "stopped"))
    changed = (now.state, now.url) != (view.state, view.url)
    if not view.allows(action) or (not retry and changed) or (action.startswith("open:") and now != view.snapshot):
        return "Proxy status changed. Try again."
    if action == "open" or action.startswith("open:"):
        if not webbrowser.open(view.browser_url(action)):
            name = "the dashboard" if action == "open" else action[5:]
            return f"Could not open {name} in your browser"
    elif action == "start":
        process.start()
        return getattr(process, "notice", "")
    elif action == "restart":
        process.restart()
        return getattr(process, "notice", "")
    elif action == "stop":
        process.stop()
    return ""


def _install(process: Any, view: _View, target: str | None) -> None:
    from .tray_update import install

    if not view.allows("install") or not target or view.target != target or not _current(target):
        raise RuntimeError("The update changed. Check for updates again.")
    if process.status() != view.snapshot:
        raise RuntimeError("Proxy status changed. Check for updates again.")
    install(process, target)
    process.close()


def _worker(commands: queue.Queue, results: queue.Queue, windowed: bool = False, created=lambda process: None) -> None:
    version = _version() if windowed else __version__
    links = ()
    linked = target = None
    retry_links_at = None
    retry_at = give_up_at = None
    process = None
    login = None
    desktop = tray_desktop.Desktop()
    crash = notice = ""
    while True:
        wait = _POLL if retry_at is None else min(_POLL, max(0.0, retry_at - time.monotonic()))
        try:
            action, view = commands.get(timeout=wait)
        except queue.Empty:
            action, view = "", None
            if retry_at is not None and time.monotonic() >= retry_at:
                action = "retry"
        if action in ("start", "stop", "restart", "install", "quit", "shutdown"):
            retry_at = give_up_at = None
        page = isinstance(view, tray_desktop.Question)
        if action in ("check", "install"):
            if page:
                target = None
            else:
                desktop.revoke()
        if action == "login" and not page:
            desktop.revision = None
        if page:
            try:
                if desktop.run(process, view):
                    results.put(("install", None))
                    return
                if action in ("check", "install"):
                    notice = desktop.message
                if action != "install":
                    login = desktop.login
            except Exception:
                view.answer(error="failed")
        elif action in ("quit", "shutdown"):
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
        elif windowed and action == "install":
            try:
                _install(process, view, target)
            except RuntimeError as exc:
                notice = f"Update failed: {exc}"
            except Exception:
                notice = "Update failed. Check for updates again or reinstall Qwen Proxy manually."
            else:
                results.put((action, None))
                return
            target = None
        elif action and action != "show":
            try:
                if process is None and action in ("auto", "start"):
                    process = tray_process.ProxyProcess()
                    created(process)
                if windowed and action == "check":
                    target = None  # A failed check must revoke even a previously valid offer.
                    notice, target = _offer()
                elif action == "retry":
                    process.start()
                    notice = getattr(process, "notice", "") or notice
                else:
                    notice = _perform(process, action, view)
            except Exception as exc:
                name = {"auto": "Start", "login": "Launch at Login", "check": "Update check"}.get(action)
                notice = f"{name or action.capitalize()} failed: {str(exc) or type(exc).__name__}"

        login_error = ""
        if not page and (login is None or action == "login"):
            try:
                login = tray_install.login_enabled()
            except Exception as exc:
                login = None
                login_error = f"Cannot read Launch at Login: {exc}"
                if action == "login":
                    notice = ""
        snapshot = tray_process.ProxyStatus("error", "")
        if process is not None:
            try:
                snapshot = process.status()
            except Exception as exc:
                snapshot = tray_process.ProxyStatus("error", f"Cannot read proxy status: {exc}")
        now = time.monotonic()
        if action in ("auto", "start", "restart"):
            give_up_at = now + _START_RETRY_FOR
        if snapshot.state != "error" or not getattr(snapshot, "retry", False):
            retry_at = give_up_at = None
        elif give_up_at is not None and now >= give_up_at:
            retry_at = give_up_at = None
            notice = "Stopped retrying. Choose Start to try again."
        elif action in ("auto", "start", "restart", "retry"):
            retry_at = now + _START_RETRY
        if windowed and (snapshot != linked or action in ("start", "stop", "restart", "install")):
            links = ()
            linked = snapshot
            retry_links_at = time.monotonic() if snapshot.state in ("running", "external") else None
        if retry_links_at is not None and time.monotonic() >= retry_links_at:
            try:
                from .tray_links import links_for

                links = links_for(snapshot)
            except Exception:
                pass  # Keep the other links for this snapshot.
            # A timeout looks like disabled MCP. Retry slowly until confirmed.
            retry_links_at = None if "MCP" in dict(links) else time.monotonic() + _LINK_RETRY
        if target and not _current(target):
            target = None
            notice = "Update offer expired or changed. Check for updates again."
        if snapshot.state == "error" and (action or not crash):
            last = tray_diagnostics.latest()
            crash = f"{last['at']} · {last['message']}" if last else ""
        elif snapshot.state != "error":
            crash = ""
        results.put((action, _View(snapshot, login, notice or login_error, version, links, target,
                                   retry_at is not None, crash)))


class _Tray:
    """All menu state belongs to the GUI thread. The worker exchanges snapshots only."""

    def __init__(self, pystray: Any, window_factory=None, requests: tray_show.Requests | None = None):
        self.view = _View()
        self.requests = requests
        self.asked = False
        self.reopening = False
        self.stopped = False  # by the user, whatever became of the server since
        self.busy = "auto"
        self.closing = False
        self.last = ("", 0.0)
        self.commands = queue.Queue()
        self.results = queue.Queue()
        self.relaunch = False
        self.window_warning = ""
        self.window = window_factory(self) if window_factory else None
        self.process = None  # The worker's. Only cancel(), asked() and answer() may be called from here.
        self.worker = threading.Thread(
            target=_worker, name="tray-proxy",
            args=(self.commands, self.results, self.window is not None,
                  lambda process: setattr(self, "process", process)))
        self.ready = threading.Event()
        self.failure = None
        self.mark = "starting"
        self.icon = pystray.Icon(_NAME, image(self.mark), self.title(), self.menu(pystray))

    def title(self) -> str:
        return f"{_NAME} · {self.view.description(self.busy)}"

    def message(self) -> str:
        if self.busy in ("start", "stop", "restart", "quit"):
            return ""
        if self.view.state == "stop_failed" and not self.closing:
            return "Try Stop again."
        if self.view.state == "external" and not self.view.url:
            return "Dashboard unavailable"
        if self.view.state == "running" and not self.view.url:
            return "Dashboard disabled in Settings"
        text = _plain(self.view.message)
        if text == self.view.state.capitalize() or text in ("Running outside the tray", ""):
            return ""
        return "" if text.startswith("Running on port ") else text

    def notice(self) -> str:
        if self.busy:
            if self.busy.startswith("open:"):
                return "Opening link…"
            return _PROGRESS[self.busy] if self.busy in ("open", "login", "check", "install") else ""
        return _line(self.view.notice)

    def enabled(self, action: str) -> bool:
        if action == "quit":
            return self.busy not in ("quit", "install")
        return not self.closing and not self.busy and self.view.allows(action)

    def submit(self, action: str, *, confirmed: _View | None = None, from_menu: bool = False) -> None:
        if action == "install" and (not self.window or confirmed is not self.view):
            return
        now = time.monotonic()
        previous, when = self.last
        retry = action == "quit" or (action == "stop" and self.view.state == "stop_failed")
        if not self.enabled(action) or (previous == action and not retry and now - when < 0.5):
            return
        self.last = action, now
        self.closing = action == "quit"
        self.reopening = False
        if action in ("start", "stop", "restart"):
            self.stopped = action == "stop"
        self.busy = action
        if self.view.retrying and action == "start":
            self._cancel_start()  # Before queueing: later could hit the start asked for here.
        self.commands.put((action, self.view))
        if self.view.retrying and action == "stop":
            self._cancel_start()
        if self.window:
            self.window.refresh()
            # pystray rebuilds the menu itself after a menu action.
            if not from_menu:
                self.icon.update_menu()

    def _cancel_start(self) -> None:
        """A hung start holds the worker, and every action behind it, for up to 30 seconds."""
        cancel = getattr(self.process, "cancel", None)
        if cancel:
            with suppress(Exception):  # Then the worker finishes at its own pace.
                cancel()

    def _answer_dashboard(self) -> None:
        """A restart that the dashboard asks for is the one of the button here. One under way answers the server that it stops; a
        server that is only just up waits for a restart of its own."""
        waited = getattr(self.process, "asked", lambda: None)()
        if waited is None:
            if not self.busy and not self.closing and self.view.state == "running":
                question = getattr(self.process, "take_desktop", lambda: None)()
                if question and question.fresh():
                    # The usual busy state also protects Quit and the relaunch during installation.
                    self.busy = question.action
                    self.commands.put((self.busy, question))
                    if self.window:
                        self.window.refresh()
                    self.icon.update_menu()
            return
        if self.busy == "install":
            self.process.answer("update")
        elif self.closing or self.busy == "stop":
            self.process.answer("stopping")
        elif waited >= _ASK_SECONDS:  # The dashboard gives up, too. A native menu can hold us that long.
            self.process.answer("busy")
        elif self.enabled("restart"):
            self.process.answer(RESTARTING)  # Before the worker can close the pipe.
            self.last = ("", 0.0)  # The debounce is for double clicks.
            self.submit("restart")

    def reopen(self) -> None:
        """The user opened the app again. The next tick answers."""
        self.asked = True

    def _reopen(self) -> None:
        self.asked = False
        if self.window:
            self.window.show()
        else:
            self.icon.notify(f"{_NAME} is running in the notification area.", _NAME)
        if self.busy == "quit":
            self.reopening = True
        elif not self.closing:
            self.commands.put(("show", self.view))  # The last snapshot can predate a crash.

    def menu(self, pystray: Any):
        item, menu = pystray.MenuItem, pystray.Menu

        def button(label, action, **kwargs):
            return item(label, lambda: self.submit(action, from_menu=True),
                        enabled=lambda _: self.enabled(action), **kwargs)

        window = []
        if self.window:
            window.append(item("Show Window", lambda: self.window.show(), default=sys.platform == "win32"))
        elif self.window_warning:
            window.append(item(self.window_warning, None, enabled=False))
        return menu(
            item(lambda _: self.title(), None, enabled=False),
            item(lambda _: _line(self.message()), None, enabled=False, visible=lambda _: bool(self.message())),
            item(lambda _: self.notice(), None, enabled=False, visible=lambda _: bool(self.notice())),
            menu.SEPARATOR,
            *window,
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
                if self.window:
                    self.window.show()
            if self.asked or (self.requests and self.requests.take()):
                self._reopen()
            if self.busy == "quit":
                self._cancel_start()  # Every tick: a restart may not have reached its start yet.
            if not self.worker.is_alive() and self.results.empty():
                raise RuntimeError("the tray worker stopped")  # Quit would wait for it forever.
            while not self.results.empty():
                action, view = self.results.get_nowait()
                if view is None:
                    self.relaunch = action == self.busy == "install" or self.reopening
                    self.ready.clear()  # Don't let another Tk update consume pystray's posted stop.
                    self.icon.stop()
                    return
                if self.busy and action != self.busy:
                    continue
                failed = action == "show" and view.state == "error" and not self.stopped
                if not self.busy and view == self.view and not failed:
                    continue
                self.busy, self.view = "", view
                if failed:
                    self.submit("start")
                self.icon.update_menu()
                if self.window:
                    self.window.refresh()
            self._answer_dashboard()
            self.icon.title = self.title()
            mark = {"start": "starting", "restart": "starting", "quit": "stopping", "stop": "stopping",
                    "install": "stopping"}.get(self.busy, self.view.state)
            if mark in ("stop_failed", "unconfirmed"):
                mark = "error"
            if mark != self.mark:
                self.icon.icon = image(mark)
                self.mark = mark
            if self.window and sys.platform == "win32":
                self.window.pump()
        except Exception as exc:
            # Never let Python exceptions escape a native timer callback.
            self.failure = exc
            self.ready.clear()
            self.icon.stop()

    def run(self) -> None:
        try:
            with _timer(self.tick, windowed=self.window is not None):
                # pystray calls setup on a helper thread, even on macOS.
                self.icon.run(setup=lambda _: self.ready.set())
            if self.failure:
                raise self.failure
        finally:
            self.ready.clear()
            if self.worker.is_alive():
                self.commands.put(("shutdown", None))
                self._cancel_start()
                self.worker.join()


@contextmanager
def _timer(tick, *, windowed=False):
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

        msg = wintypes.MSG()
        active = False

        @ctypes.WINFUNCTYPE(None, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, wintypes.DWORD)
        def pump(*_):
            nonlocal active
            if active:  # Tcl's update and modal dialogs can dispatch WM_TIMER recursively.
                return
            active = True
            try:
                # pystray destroys the old HMENU on every update.
                if user32.GetGUIThreadInfo(threading.get_native_id(), ctypes.byref(info)) and info.flags & menu_mode:
                    return
                # Leave WM_QUIT for pystray's GetMessage, not Tk's nested event loop.
                if windowed and user32.PeekMessageW(ctypes.byref(msg), None, 0x12, 0x12, 0):
                    return
                tick()
            finally:
                active = False

        user32.SetTimer.restype = ctypes.c_size_t
        token = user32.SetTimer(None, 0, 25 if windowed else 200, pump)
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

    windows_window = None
    started = time.time_ns()

    def create_windows_window(controller):
        nonlocal windows_window
        try:
            from .windows_window import WindowsWindow

            windows_window = WindowsWindow(controller)
        except Exception as exc:
            controller.window_warning = "Tray only. Add Tcl/Tk in the Python installer to enable the window."
            if sys.stderr is not None:
                print(f"{_NAME}: {controller.window_warning} ({exc})", file=sys.stderr)
        return windows_window

    def close_windows_window():
        nonlocal windows_window
        window, windows_window = windows_window, None
        if window is not None:
            with suppress(Exception):
                window.destroy()

    def failed(message, title, text):
        close_windows_window()  # Nothing drives it any more, and the dialog waits for the user.
        code = _error(message)
        tray_show.failed(title, text)
        return code

    try:
        with tray_process.single_instance() as acquired:
            if not acquired:
                answered = tray_show.ask()
                if answered is None:
                    return main()
                if not answered:
                    tray_show.not_responding()
                    return _error("already running but not responding")
                return 0
            requests = tray_show.Requests(started)
            import pystray

            if sys.platform == "darwin":
                import AppKit

                from .mac_window import MacWindow

                app = AppKit.NSApplication.sharedApplication()
                app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
                window_factory = MacWindow
            else:
                window_factory = create_windows_window
            controller = _Tray(pystray, window_factory, requests)
            controller.run()
        if controller.relaunch:
            try:
                if sys.platform == "darwin":
                    os.execv(sys.executable, [sys.executable, "-I", "-m", "qwen_proxy.tray"])
                else:
                    python = str(Path(sys.executable).with_name("pythonw.exe"))
                    subprocess.Popen([python, "-I", "-m", "qwen_proxy.tray"], creationflags=subprocess.CREATE_NO_WINDOW,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                if controller.reopening:
                    return failed("could not open again after quitting. Open Qwen Proxy again.",
                                  "Qwen Proxy has quit but could not open again.",
                                  "Open Qwen Proxy again to start the server.")
                message = "update installed, but relaunch failed. Open Qwen Proxy again."
                if not controller.window:
                    return failed(message, "Update installed, but Qwen Proxy could not relaunch.",
                                  "Open Qwen Proxy again to start the server.")
                controller.window.relaunch_failed()
                return _error(message)
    except ImportError as exc:
        return failed(f'install the [tray] extra with pystray and Pillow ("qwen-proxy[tray]"): {exc}',
                      *tray_show.missing_package(exc))
    except Exception as exc:
        return failed(f"could not run the tray: {exc}", *tray_show.crashed(exc))
    finally:
        close_windows_window()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
