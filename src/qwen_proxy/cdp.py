"""Minimal Chrome DevTools Protocol client and Chrome launch (spec §2.7).

Public API: probe, has_window, chrome_candidates, find_browser, profile_path, launch_chrome, close_browser, BrowserMissing,
BrowserExited, CDPPage (also DEFAULT_PORT, BROWSER_NAMES).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath
from typing import Any

import aiohttp

from .errors import ConnectionLost, TransportError, UpstreamTimeout
from .settings import config_dir

__all__ = [
    "DEFAULT_PORT", "BROWSER_NAMES", "probe", "has_window", "chrome_candidates", "find_browser", "profile_path",
    "launch_chrome", "close_browser", "BrowserMissing", "BrowserExited", "CDPPage",
]

log = logging.getLogger(__name__)

DEFAULT_PORT = 9222
_HOST = "127.0.0.1"
_LAUNCH_WAIT = 20.0
_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=5)
_SAVE_WAIT = 5.0  # for Chrome to save its profile and go; with _KILL_WAIT under app.SHUTDOWN_SECONDS
_KILL_WAIT = 0.5
_CLOSE_WAIT = 10.0  # for a browser that was asked to quit

BROWSER_NAMES = ("chrome", "chromium", "edge", "brave")
"""Short names for QWEN_PROXY_BROWSER_PATH, in auto-detection order."""

# Per browser: Windows tails under Program Files / Local AppData, the macOS app binary, PATH names.
_LOCATIONS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "chrome": (r"Google\Chrome\Application\chrome.exe", "Google Chrome.app/Contents/MacOS/Google Chrome",
               ("google-chrome", "google-chrome-stable", "chrome")),
    "chromium": (r"Chromium\Application\chrome.exe", "Chromium.app/Contents/MacOS/Chromium",
                 ("chromium", "chromium-browser")),
    "edge": (r"Microsoft\Edge\Application\msedge.exe", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
             ("microsoft-edge", "microsoft-edge-stable", "msedge")),
    "brave": (r"BraveSoftware\Brave-Browser\Application\brave.exe", "Brave Browser.app/Contents/MacOS/Brave Browser",
              ("brave-browser", "brave")),
}
_NOT_CHROMIUM = ("firefox", "safari", "librewolf", "waterfox", "iexplore")


class BrowserMissing(TransportError):
    """There is no Chromium-based browser, or the chosen one cannot be used."""


class BrowserExited(TransportError):
    """The browser ended at once, mostly because another one has its profile open."""


def _base(port: int) -> str:
    return f"http://{_HOST}:{port}"


async def probe(port: int = DEFAULT_PORT) -> dict | None:
    """``/json/version`` of a Chrome listening on ``port``, or None when nothing answers."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
            async with session.get(f"{_base(port)}/json/version") as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return None


def has_window(info: Mapping[str, Any]) -> bool:
    """Whether the browser of a :func:`probe` answer can show a person anything."""
    return "headless" not in f"{info.get('Browser', '')} {info.get('User-Agent', '')}".lower()


def _is_file(path: Path) -> bool:
    return path.is_file()


def _which(name: str) -> str | None:
    return shutil.which(name)


def chrome_candidates(
    name: str | None = None, *, platform: str | None = None, environ: Mapping[str, str] | None = None,
) -> list[Path]:
    """Chromium-based executables that exist on this machine, best first; ``name`` limits it to one browser."""
    platform = platform or sys.platform
    env = os.environ if environ is None else environ
    browsers = [name] if name else list(BROWSER_NAMES)
    paths: list[Path] = []
    if platform == "win32":
        roots = [env.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        paths = [Path(root) / _LOCATIONS[b][0] for b in browsers for root in roots if root]
    elif platform == "darwin":
        apps = [Path("/Applications") / _LOCATIONS[b][1] for b in browsers]
        paths = apps + [Path.home() / "Applications" / _LOCATIONS[b][1] for b in browsers]
    paths += [Path(hit) for b in browsers for hit in (_which(n) for n in _LOCATIONS[b][2]) if hit]
    found: list[Path] = []
    for path in paths:
        if _is_file(path) and path not in found:
            found.append(path)
    return found


def _detected() -> str:
    found = chrome_candidates()
    return ", ".join(str(p) for p in found) if found else "none"


def find_browser(choice: str | os.PathLike[str] | None) -> Path:
    """The executable to launch: auto-detected when ``choice`` is empty, else that name or path only.

    ``choice`` is a short name from :data:`BROWSER_NAMES` or a path (a bare program
    name is looked up on PATH). Raises TransportError naming the choice and what
    was detected.
    """
    text = str(choice).strip() if choice is not None else ""
    if not text:
        candidates = chrome_candidates()
        if not candidates:
            raise BrowserMissing(
                "no Chrome, Chromium, Edge or Brave found; set QWEN_PROXY_BROWSER_PATH to a Chromium-based browser"
            )
        return candidates[0]
    stem = PurePath(text.replace("\\", "/")).name.lower()
    if any(bad in stem for bad in _NOT_CHROMIUM):
        raise BrowserMissing(
            f"QWEN_PROXY_BROWSER_PATH={text}: not a Chromium-based browser; qwen-proxy drives the browser over "
            f"the Chrome DevTools Protocol, which Firefox and Safari do not offer. Use one of {', '.join(BROWSER_NAMES)}"
            " or a path to a Chromium-based executable"
        )
    if text.lower() in BROWSER_NAMES:
        found = chrome_candidates(text.lower())
        if found:
            return found[0]
        raise BrowserMissing(f"QWEN_PROXY_BROWSER_PATH={text}: {text} was not found; detected: {_detected()}")
    path = Path(os.path.expanduser(text))
    if _is_file(path):
        return path
    hit = _which(text) if os.sep not in text and "/" not in text else None
    if hit:
        return Path(hit)
    raise BrowserMissing(f"QWEN_PROXY_BROWSER_PATH={text}: no such executable; detected: {_detected()}")


def _chrome_args(executable: Path, port: int, profile: Path, headless: bool) -> list[str]:
    args = [
        str(executable),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--disable-background-networking",
        # The Qwen tab must keep running when hidden or covered: baxia's collectors run on timers.
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
        "--disable-backgrounding-occluded-windows",
    ]
    if headless:
        args.append("--headless=new")
    args.append("about:blank")
    return args


def profile_path(profile: Path) -> Path:
    """Anchor relative profiles to the proxy directory, not the caller's working directory."""
    try:
        path = profile.expanduser()
        if path.is_absolute():
            return path
        if path.anchor:  # Windows drive-relative or rooted without a drive
            raise TransportError(f"QWEN_BROWSER_PROFILE={path}: use a full path or a relative folder name")
        return config_dir() / path
    except (OSError, RuntimeError) as exc:
        raise TransportError(f"cannot resolve QWEN_BROWSER_PROFILE={profile}: {exc}") from exc


def _prepare_profile(profile: Path) -> None:
    try:
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not os.access(profile, os.R_OK | os.W_OK | os.X_OK):
            raise TransportError(f"QWEN_BROWSER_PROFILE={profile}: check read, write and search permissions")
    except (FileExistsError, NotADirectoryError) as exc:
        raise TransportError(f"QWEN_BROWSER_PROFILE={profile}: the profile or a parent is not a directory") from exc
    except (OSError, ValueError) as exc:
        raise TransportError(f"cannot prepare QWEN_BROWSER_PROFILE={profile}: {exc}") from exc


async def launch_chrome(
    *, port: int, profile: Path, headless: bool, executable: str | os.PathLike[str] | None,
    own_session: bool = False,
) -> subprocess.Popen:
    """Start a Chromium-based browser with remote debugging on ``port`` and wait until it answers.

    ``own_session``: on a Mac or Linux a Ctrl+C in the terminal does not end the browser too.
    ``executable`` is resolved with :func:`find_browser` (None = auto-detect).
    Raises TransportError for browser, profile or startup failures. On timeout, or
    when the caller is cancelled, terminate only the process we started.
    """
    executable = find_browser(executable)
    profile = profile_path(profile)
    _prepare_profile(profile)
    log.info("launching %s", executable)
    try:
        proc = subprocess.Popen(
            _chrome_args(executable, port, profile, headless),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=own_session,
        )
    except OSError as exc:
        raise TransportError(f"cannot start {executable}: {exc}") from exc
    deadline = time.monotonic() + _LAUNCH_WAIT
    while time.monotonic() < deadline:
        try:
            if await probe(port) is not None:
                return proc
            if (code := proc.poll()) is not None:
                break
            await asyncio.sleep(0.25)
        except BaseException:  # the caller left: nobody else knows of this process
            await asyncio.to_thread(_terminate, proc)
            raise
    else:
        code = proc.poll()  # it may have exited during the last sleep
    if code is not None:
        raise BrowserExited(
            f"Chrome exited with code {code} before DevTools opened on port {port}. "
            f"Another process may be using the dedicated profile {profile}. "
            "If so, close that process and try again."
        )
    _terminate(proc)
    raise TransportError(f"Chrome did not open DevTools on port {port} within {_LAUNCH_WAIT:.0f} s")


def _terminate(proc: subprocess.Popen) -> None:
    """End a browser that the proxy started: asked first, so that it can save its profile, then for good. On Windows asking
    already ends it."""
    with contextlib.suppress(Exception):
        proc.terminate()
        try:
            proc.wait(timeout=_SAVE_WAIT)
        except subprocess.TimeoutExpired:
            log.warning("the browser the proxy started did not close within %g s; ending it", _SAVE_WAIT)
            proc.kill()
            proc.wait(timeout=_KILL_WAIT)


async def close_browser(port: int, profile: Path) -> bool:
    """End the browser that has ``profile`` open on ``port``, whoever started it, as its own Quit does. True when none answers
    there afterwards. One with another profile, or that does not say which it has, is left alone."""
    info = await probe(port)
    if info is None:
        return True
    try:
        browser = await CDPPage.connect(str(info["webSocketDebuggerUrl"]))
        try:
            running = str((await browser.send("SystemInfo.getInfo", timeout=5)).get("commandLine") or "")
            if not _has_profile(running, profile):
                return False
            with contextlib.suppress(ConnectionLost, UpstreamTimeout):  # it can be gone before it answers
                await browser.send("Browser.close", timeout=5)
        finally:
            await browser.close()
    except (KeyError, TransportError, UpstreamTimeout):
        return False
    deadline = time.monotonic() + _CLOSE_WAIT
    while await probe(port) is not None:
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.2)
    return True


def _has_profile(command_line: str, profile: Path) -> bool:
    """Chrome on Windows says ``--user-data-dir="C:\\with space"``, elsewhere it quotes nothing: a longer path must not match."""
    path = re.escape(str(profile))
    return re.search(rf'--user-data-dir=(?:"{path}"|{path}(?="|\s+--|\s*$))', command_line, re.IGNORECASE) is not None


class CDPPage:
    """One DevTools websocket session on a page target.

    Commands are matched to replies by id, so any number may be in flight at
    once. Events go to callbacks registered with :meth:`on_event`. When the
    socket dies every pending command fails with ConnectionLost and ``closed``
    becomes True.
    """

    def __init__(self, ws_url: str, *, target_id: str | None = None, url: str = "", created: bool = False) -> None:
        self.ws_url = ws_url
        self.target_id = target_id
        self.url = url
        self.created = created
        self.account: Any = None  # the added account (account_runtime.WebAccount) whose tab this is; None = default
        self.process: subprocess.Popen | None = None  # its Chrome, when the proxy started that
        self.closed = True
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._handlers: dict[str, list[Callable[[dict], Any]]] = {}
        self._tasks: set[asyncio.Task] = set()

    @classmethod
    async def attach(cls, port: int = DEFAULT_PORT, *, url_contains: str = "chat.qwen.ai") -> CDPPage:
        """Connect to a page whose URL contains ``url_contains``, or to a new blank tab."""
        try:
            async with aiohttp.ClientSession(timeout=_HTTP_TIMEOUT) as session:
                async with session.get(f"{_base(port)}/json/list") as resp:
                    targets = await resp.json(content_type=None)
                for target in targets if isinstance(targets, list) else []:
                    if target.get("type") == "page" and url_contains in target.get("url", "") \
                            and target.get("webSocketDebuggerUrl"):
                        return await cls.connect(target["webSocketDebuggerUrl"], _target=target)
                async with session.put(f"{_base(port)}/json/new?about:blank") as resp:
                    target = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            raise TransportError(f"cannot reach Chrome DevTools on port {port}: {exc}") from exc
        if not isinstance(target, dict) or not target.get("webSocketDebuggerUrl"):
            raise TransportError("Chrome did not open a new tab")
        return await cls.connect(target["webSocketDebuggerUrl"], _target=target, _created=True)

    @classmethod
    async def connect(cls, ws_url: str, *, _target: dict | None = None, _created: bool = False) -> CDPPage:
        """Open a session on ``ws_url`` (a second session on the same tab is allowed)."""
        target = _target or {}
        page = cls(ws_url, target_id=target.get("id"), url=target.get("url", ""), created=_created)
        page._session = aiohttp.ClientSession()
        try:
            # max_msg_size=0: evaluate results (whole SSE bodies) can be large.
            page._ws = await page._session.ws_connect(ws_url, max_msg_size=0, autoping=True)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            await page._session.close()
            raise ConnectionLost(f"cannot open DevTools session {ws_url}: {exc}") from exc
        page.closed = False
        page._reader = asyncio.ensure_future(page._read())
        return page

    async def _read(self) -> None:
        reason = "DevTools socket closed"
        try:
            assert self._ws is not None
            async for msg in self._ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    reason = f"unexpected DevTools frame {msg.type!r}"
                    break
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if "id" in data:
                    fut = self._pending.pop(data["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(data)
                elif "method" in data:
                    self._dispatch(data["method"], data.get("params") or {})
        except (aiohttp.ClientError, ConnectionError, OSError) as exc:
            reason = f"DevTools socket failed: {exc}"
        except asyncio.CancelledError:
            reason = "DevTools session closed"
        finally:
            self._mark_closed(reason)

    def _dispatch(self, method: str, params: dict) -> None:
        for callback in list(self._handlers.get(method, ())):
            try:
                result = callback(params)
            except Exception:
                log.exception("CDP event handler for %s failed", method)
                continue
            if asyncio.iscoroutine(result):
                task = asyncio.ensure_future(result)
                self._tasks.add(task)
                task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.warning("CDP event handler failed: %s", task.exception())

    def _mark_closed(self, reason: str) -> None:
        self.closed = True
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(ConnectionLost(reason))

    async def send(self, method: str, params: dict | None = None, *, timeout: float = 30) -> dict:
        """Send one command and return its ``result``. Raises ConnectionLost, TransportError, UpstreamTimeout."""
        if self.closed or self._ws is None:
            raise ConnectionLost("DevTools session is closed")
        msg_id = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        try:
            await self._ws.send_str(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        except (aiohttp.ClientError, ConnectionError, OSError, RuntimeError) as exc:
            self._pending.pop(msg_id, None)
            self._mark_closed(f"DevTools send failed: {exc}")
            raise ConnectionLost(f"DevTools send failed: {exc}") from exc
        try:
            reply = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise UpstreamTimeout(f"{method}: no DevTools reply within {timeout:g} s") from None
        finally:
            self._pending.pop(msg_id, None)
        if "error" in reply:
            err = reply["error"] or {}
            raise TransportError(f"{method}: {err.get('message', err)}", details=err)
        return reply.get("result") or {}

    async def evaluate(self, expression: str, *, await_promise: bool = True, timeout: float = 60) -> Any:
        """Run JS in the page and return its value (by value). A thrown JS error raises TransportError."""
        result = await self.send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "userGesture": True,
        }, timeout=timeout)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text") or "JS error"
            raise TransportError(f"page script failed: {text}", details=details)
        return (result.get("result") or {}).get("value")

    def on_event(self, method: str, callback: Callable[[dict], Any]) -> Callable[[], None]:
        """Call ``callback(params)`` for each ``method`` event (coroutines are scheduled). Returns an unsubscribe."""
        self._handlers.setdefault(method, []).append(callback)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._handlers.get(method, []).remove(callback)

        return unsubscribe

    async def close(self) -> None:
        """Close the session (not the tab). Idempotent."""
        self._mark_closed("DevTools session closed")
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()
            with contextlib.suppress(BaseException):
                await self._reader
        for task in list(self._tasks):
            task.cancel()
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None
