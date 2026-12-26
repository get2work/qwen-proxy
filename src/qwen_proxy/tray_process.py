"""One tray per user. Only the server started here belongs to the tray."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import BinaryIO

from . import restarting, settings, tray_desktop
from .tray_worker import setting_key
from .wireguard import interface

_START_TIMEOUT = 30.0
_STOP_TIMEOUT = 15.0
_KILL_TIMEOUT = 2.0
_HEALTH_TIMEOUT = 1.5
_CHECK_INTERVAL = 3.0
_LINE_BYTES = 1 << 20

# tray._line cuts a message at 72 characters.
_TERMINAL = "Run qwen-proxy serve in a terminal."
_FALLBACK = "Server failed to start. " + _TERMINAL
_FAILURES = {  # The worker's error: its fields, our sentence, and whether it can clear by itself.
    "port": (("port",), "Port {port} is in use. Quit the other app or change QWEN_PORT.", True),
    "wireguard_port": (("port",), "Port {port} is in use on the WireGuard address. Change QWEN_PORT.", True),
    "tunnel": (("address",), "WireGuard address {address} is not available. Connect the tunnel.", True),
    "permission": (("port",), "Permission denied for port {port}. Choose another QWEN_PORT.", False),
    "setting": (("key",), "{key} is invalid. Fix it, then choose Start.", False),
    "package": (("name",), "Python package {name} is missing. Reinstall Qwen Proxy.", False),
    "crash": (("type",), "Startup failed ({type}). " + _TERMINAL, False),
    "crash_logged": (("type",), "Startup failed ({type}). See ~/.qwen-proxy/tray-error.log", False),
}


@contextmanager
def single_instance() -> Iterator[bool]:
    """Never unlink the lock file: another tray may already have it open."""
    root = settings.config_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root / "tray.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


@dataclass(frozen=True)
class ProxyStatus:
    state: str
    message: str
    url: str | None = None
    origin: str | None = None
    wireguard: str = ""
    retry: bool = False  # The failure can clear by itself.


class _StartFailed(Exception):
    """A failure the worker reported: args are our sentence for it, ``retry`` and the restarting.Failure."""


_STOPPED = ProxyStatus("stopped", "Stopped")


def _command() -> list[str]:
    # Resolving a symlink here would leave the venv on macOS.
    python = sys.executable
    if sys.platform == "win32":
        python = str(Path(python).with_name("pythonw.exe"))
    return [python, "-I", "-u", "-m", "qwen_proxy.tray_worker"]


def _executable(command: list[str], env: dict[str, str]) -> str | None:
    # Like multiprocessing on Windows, own Python itself. Killing a venv redirector just after
    # it creates the child can leave that child outside its job, still holding both pipes.
    if sys.platform != "win32" or sys.prefix == sys.base_prefix or not command:
        return None
    if command[0] == sys.executable:
        python = sys._base_executable
    elif command[0] == _command()[0]:
        python = str(Path(sys._base_executable).with_name("pythonw.exe"))
    else:
        return None
    env["__PYVENV_LAUNCHER__"] = command[0]
    return python


def _origin(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _available(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


async def _health(origin: str) -> ProxyStatus | None:
    import aiohttp

    try:
        timeout = aiohttp.ClientTimeout(total=_HEALTH_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False, auto_decompress=False,
                                         headers={"Accept-Encoding": "identity"},
                                         cookie_jar=aiohttp.DummyCookieJar()) as http:
            async with http.get(origin + "/health", allow_redirects=False) as response:
                if response.status != 200:
                    return None
                body = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    body.extend(chunk)
                    if len(body) > 65536:
                        return None
            reply = json.loads(body)
            if not isinstance(reply, dict) or reply.get("service") != "qwen-proxy":
                return None

            # An external serve can override the saved UI setting. Only check the headers.
            url = None
            with suppress(aiohttp.ClientError, asyncio.TimeoutError, OSError):
                async with http.get(origin + "/ui", allow_redirects=False) as response:
                    if response.status == 200:
                        url = origin + "/ui"
            return ProxyStatus("external", "Running outside the tray", url, origin)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RecursionError):
        return None


class _External:
    def __init__(self, host: str, port: int, status: ProxyStatus) -> None:
        self.host = host
        self.port = port
        self.status = status
        self.done = threading.Event()
        self._lock = threading.Lock()

    def check(self) -> bool:
        # Start can recheck while the watcher is polling. Never publish an older result last.
        with self._lock:
            if self.done.is_set():
                return False
            try:
                status = asyncio.run(_health(_origin(self.host, self.port)))
            except Exception:
                status = None
            if status is None:
                if _available(self.host, self.port):
                    self.done.set()
                    return False
                status = ProxyStatus("unconfirmed", f"Port {self.port} is busy. Retrying the external proxy check.")
            self.status = status
            return True

    def watch(self) -> None:
        while not self.done.wait(_CHECK_INTERVAL):
            if not self.check():
                return


@dataclass(frozen=True)
class _Attempt:
    """One start(), so that a late cancel() cannot reach the next."""

    cancelled: threading.Event = field(default_factory=threading.Event)
    result: queue.Queue[bytes] = field(default_factory=queue.Queue)


@dataclass(frozen=True)
class _Asked:
    """A restart that the dashboard of ``proc`` asks for."""

    proc: subprocess.Popen[bytes]
    waiting: restarting.Waiting
    at: float


def _read_ready(pipe: BinaryIO, result: queue.Queue[bytes], hear: Callable[[bytes], None]) -> None:
    # The reader owns the pipe: closing it from the waiting thread can itself block on readline.
    with pipe:
        try:
            result.put(pipe.readline(1025))
            while line := pipe.readline(_LINE_BYTES):
                hear(line)
        except OSError:
            result.put(b"")


def _port(value: object, expected: int) -> bool:
    return type(value) is int and 1 <= value <= 65535 and expected in (0, value)


def _field(name: str, value: object, expected: int) -> bool:
    if name == "port":
        return _port(value, expected)
    if not isinstance(value, str):
        return False
    if name == "address":
        return interface(value + "/32") is not None
    if name == "key":
        return value in settings.SPECS_BY_KEY
    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value) is not None


def _ready(pipe: BinaryIO, expected: int, result: queue.Queue[bytes],
           hear: Callable[[bytes], None]) -> tuple[int, bool, str]:
    try:
        threading.Thread(target=_read_ready, args=(pipe, result, hear), daemon=True).start()
    except Exception:
        pipe.close()  # No reader to take ownership.
        raise
    line = result.get(timeout=_START_TIMEOUT)
    if not line:
        raise EOFError
    if len(line) > 1024 or not line.endswith(b"\n"):
        raise ValueError
    # Require each field exactly once. Never accept URLs or diagnostics from the worker.
    pairs = json.loads(line, object_pairs_hook=tuple)
    if not isinstance(pairs, tuple):
        raise ValueError
    reply = dict(pairs)
    if len(pairs) != len(reply):
        raise ValueError
    if "error" in reply:
        kind = reply.pop("error")
        names, sentence, retry = _FAILURES[kind]
        if reply.keys() != set(names) or not all(_field(name, reply[name], expected) for name in names):
            raise ValueError
        raise _StartFailed(sentence.format(**reply), retry, restarting.failure(kind, **reply))
    if reply.keys() != {"port", "ui", "wireguard"}:
        raise ValueError
    port, ui, wireguard = reply["port"], reply["ui"], reply["wireguard"]
    if not _port(port, expected) or type(ui) is not bool or not isinstance(wireguard, str):
        raise ValueError
    interface(wireguard)
    return port, ui, wireguard


def _shutdown(proc: subprocess.Popen[bytes], cancelled: threading.Event | None = None) -> bool:
    assert proc.stdin is not None
    with suppress(OSError):
        proc.stdin.close()  # EOF requests a graceful shutdown, even during startup.
    patience = _STOP_TIMEOUT
    if cancelled is not None:  # cancel() can arrive during this wait too.
        deadline = time.monotonic() + _STOP_TIMEOUT
        while proc.poll() is None and time.monotonic() < deadline and not cancelled.wait(0.05):
            pass
        patience = _KILL_TIMEOUT if cancelled.is_set() else 0
    for action, timeout in ((None, patience), (proc.terminate, _KILL_TIMEOUT), (proc.kill, _KILL_TIMEOUT)):
        if action is not None and proc.poll() is None:
            with suppress(OSError):
                action()
        try:
            proc.wait(timeout=timeout)
            return True
        except (subprocess.TimeoutExpired, OSError):
            pass
    return proc.poll() is not None


class ProxyProcess:
    """Synchronous controller. One background worker serializes all calls, including status, except cancel, asked and answer."""

    def __init__(self, *, command: Sequence[str] | None = None) -> None:
        self._command = list(command) if command is not None else _command()
        self._proc: subprocess.Popen[bytes] | None = None
        self._external: _External | None = None
        self._status = _STOPPED
        self._closed = False
        self._lock = threading.Lock()  # Only for _attempt, and the status that ends it.
        self._attempt: _Attempt | None = None
        self._asked: _Asked | None = None
        self._desktop: deque[tray_desktop.Question] = deque(maxlen=1)
        self._waiting: restarting.Waiting = {}  # Of a restart the dashboard asked for, until the server is up.
        self._failure = restarting.Failure()
        self._tried: restarting.Saved | None = None  # What config.env held for this start...
        self._worked: restarting.Saved | None = None  # ...and for the last one that worked. None: nothing did yet.
        self._undone: list[tuple[restarting.PutBack, ProxyStatus]] = []  # By this start, and what it had failed with.
        self.notice = ""  # What the last start put back.

    def status(self) -> ProxyStatus:
        if self._external is not None:
            if not self._external.done.is_set():
                return self._external.status
            self._external = None
            self._status = _STOPPED
        if self._proc is not None and self._proc.poll() is not None:
            assert self._proc.stdin is not None
            with suppress(OSError):
                self._proc.stdin.close()
            self._proc = None
            self._status = ProxyStatus("error", "Server exited unexpectedly")
        return self._status

    def start(self) -> None:
        if self._closed:
            return
        self._undone, self.notice = [], ""
        attempt = _Attempt()
        with self._lock:
            self._attempt = attempt
        try:
            self._start(attempt)
            while not attempt.cancelled.is_set() and self._put_back():
                attempt = replace(attempt, result=queue.Queue())  # A late line of the last child must not count.
                with self._lock:
                    self._attempt = attempt
                self._start(attempt)
            self._hand_back(attempt.cancelled.is_set())
        finally:
            with self._lock:
                self._attempt = None
                if attempt.cancelled.is_set() and self._status.state in ("starting", "error"):
                    self._status = _STOPPED

    def cancel(self) -> None:
        """End a start() in progress on another thread, without waiting for it. Otherwise do nothing."""
        with self._lock:
            if self._attempt is not None:
                self._attempt.cancelled.set()
                self._attempt.result.put(b"")  # Wake _ready.

    def _put_back(self) -> bool:
        """After a start: undo the new settings it may have failed on. True: start again."""
        state = self.status().state
        if state == "running":
            self._waiting = {}
        waiting = self._waiting
        # Another proxy is no failure when the user starts: his dashboard is there.
        if not waiting and state == "error" and self._worked is not None and self._tried is not None:
            waiting = restarting.changed(self._worked.values, self._tried.values, self._failure)
        done = {key for undone, _ in self._undone for key in undone.keys}
        waiting = {key: pair for key, pair in waiting.items() if key not in done}
        if not waiting or state not in ("error", "external"):
            return False
        try:
            undone = restarting.put_back(waiting, self._failure, self._worked)
        except (OSError, ValueError):
            return False
        if undone is None:
            return False
        self._undone.append((undone, self._status))
        if self._external is not None:  # On the port that was refused.
            self._external.done.set()
            self._external = None
        return True

    def _hand_back(self, cancelled: bool) -> None:
        """A start that fails without the new settings too does not show that they were the cause: undo the put-back. One that
        was ``cancelled`` shows nothing."""
        failed, then = self.status().state != "running" and not cancelled, self._failure
        for entry in reversed(self._undone[:] if failed else []):
            undone, status = entry
            if not restarting.explained(undone, then):
                with suppress(OSError, ValueError):
                    restarting.hand_back(undone)
                    self._undone.remove(entry)
                    if self._status.state == "error":  # The failure with what config.env holds again.
                        self._status = status
            then = undone.failed
        keys = [key for undone, _ in self._undone for key in undone.keys]
        if keys:
            what = keys[0] if len(keys) == 1 else f"{len(keys)} settings"
            self.notice = f"{what} put back. {self._undone[-1][0].failed.why}"

    def asked(self) -> float | None:
        """For how many seconds the dashboard of the running server has waited for a restart; None: it does not."""
        asked = self._asked
        return None if asked is None or asked.proc is not self._proc else time.monotonic() - asked.at

    def answer(self, word: str) -> None:
        """Answer it, before the restart is queued."""
        asked, self._asked = self._asked, None
        if asked is None:
            return
        if word == restarting.RESTARTING:
            self._waiting = asked.waiting
        assert asked.proc.stdin is not None
        with suppress(OSError, ValueError):  # It is ending.
            asked.proc.stdin.write(restarting.reply(word))
            asked.proc.stdin.flush()

    def take_desktop(self) -> tray_desktop.Question | None:
        """On the GUI thread. A command belongs only to the server that sent it."""
        if self._desktop:
            question = self._desktop.popleft()
            if question.proc is self._proc:
                return question
        return None

    def _hear(self, proc: subprocess.Popen[bytes], line: bytes) -> None:
        waiting = restarting.request(line)
        if waiting is not None:
            self._asked = _Asked(proc, waiting, time.monotonic())
        elif proc is self._proc and (question := tray_desktop.question(proc, line)):
            self._desktop.append(question)

    def _start(self, attempt: _Attempt) -> None:
        self._failure = restarting.Failure()
        self.status()
        if self._proc is not None:
            return
        if self._external is not None:
            if self._external.check():
                return
            self._external = None

        self._status = ProxyStatus("starting", "Starting")
        try:
            self._tried = restarting.saved()
        except (OSError, ValueError):
            self._tried = None
        try:
            config = settings.load_settings()
        except Exception as exc:
            key = setting_key(exc)
            if key:
                self._failure = restarting.failure("setting", key=key)
            message = (_FAILURES["setting"][1].format(key=key) if key else
                       f"Cannot read server settings ({type(exc).__name__}). Check config.env.")
            self._status = ProxyStatus("error", message)
            return
        try:
            host = "127.0.0.1" if config.host.lower() == "localhost" else config.host
            address = ipaddress.ip_address(host)
            if not address.is_loopback or "%" in host:
                raise ValueError
            host = str(address)
        except ValueError:
            self._failure = restarting.failure("setting", key="QWEN_HOST")
            self._status = ProxyStatus("error", "Set QWEN_HOST to a loopback IP")
            return
        port = config.port
        if type(port) is not int or not 0 <= port <= 65535:
            self._failure = restarting.failure("setting", key="QWEN_PORT")
            self._status = ProxyStatus("error", "Set QWEN_PORT to 0–65535")
            return
        if port and not _available(host, port):
            status = None
            with suppress(Exception):
                status = asyncio.run(_health(_origin(host, port)))
            self._failure = restarting.failure("port" if status is None else "external", port=port)
            if status is None:
                self._status = ProxyStatus("error", f"Port {port} is unavailable. Check QWEN_PORT.", retry=True)
                return
            external = _External(host, port, status)
            threading.Thread(target=external.watch, daemon=True).start()
            self._external = external
            return

        if address := self._cut_off(config.wireguard):
            self._failure = restarting.failure("tunnel", address=address)
            self._status = ProxyStatus("error", _FAILURES["tunnel"][1].format(address=address), retry=True)
            return

        if attempt.cancelled.is_set():
            return
        message, retry = _FALLBACK, False
        try:
            # Pin the preflight address. In particular, the CLI mustn't search nearby ports.
            env = dict(os.environ, QWEN_HOST=host, QWEN_PORT=str(port))
            # An older worker ignores its arguments. Without its source, a pinned value counts as set in the environment,
            # which is right for a port that the system picks and a host that is not written as here.
            pinned = [f"{key}={config.source_of(key)}" for key, same in
                      (("QWEN_HOST", host == config.host), ("QWEN_PORT", port != 0)) if same]
            self._proc = subprocess.Popen(
                [*self._command, "--app", "--desktop", *pinned], executable=_executable(self._command, env),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                start_new_session=os.name == "posix", env=env,
            )
            assert self._proc.stdout is not None
            actual, ui, wireguard = _ready(self._proc.stdout, port, attempt.result, partial(self._hear, self._proc))
        except _StartFailed as exc:
            message, retry, self._failure = exc.args
        except queue.Empty:
            message, retry = "Server startup timed out. Choose Start to try again.", True
            self._failure = restarting.failure("timeout")
        except EOFError:
            self._failure = restarting.failure("exit")
            if not attempt.cancelled.is_set():
                with suppress(subprocess.TimeoutExpired, OSError):  # Read the code before stopping can cause one.
                    message = f"Server exited with code {self._proc.wait(timeout=_KILL_TIMEOUT)}. {_TERMINAL}"
        except Exception as exc:
            if self._proc is None:
                self._failure = restarting.failure("launch")
                message = f"Cannot launch Python ({type(exc).__name__}). Reinstall Qwen Proxy."
        else:
            origin = _origin(host, actual)
            url = origin + "/ui" if ui else None
            with self._lock:
                if not attempt.cancelled.is_set():
                    self._attempt = None  # From here on, cancel() must leave the server alone.
                    self._worked = self._tried
                    self._status = ProxyStatus("running", f"Running on port {actual}", url, origin, wireguard)
                    return
        finally:
            if self._status.state != "running":
                self._stop(attempt.cancelled)
        if self._proc is None:
            self._status = ProxyStatus("error", message, retry=retry)

    def _cut_off(self, wireguard: str) -> str | None:
        """The new WireGuard address, if this computer does not have it but still has the one the last server had. The server
        would wait for it, and the phone that knows the old one would get no page."""
        key = "QWEN_PROXY_WIREGUARD"
        before = self._waiting[key][0] if key in self._waiting else self._worked.values.get(key) if self._worked else None
        try:
            old, new = interface(before or ""), interface(wireguard)
        except ValueError:
            return None
        if old is None or new is None or old.ip == new.ip or not _available(str(old.ip), 0) or _available(str(new.ip), 0):
            return None
        return str(new.ip)

    def stop(self) -> None:
        self._waiting = {}  # The user takes over.
        self._stop()

    def _stop(self, cancelled: threading.Event | None = None) -> None:
        if self._external is not None:
            return
        if self._proc is not None:
            self._status = ProxyStatus("stopping", "Stopping")
            if not _shutdown(self._proc, cancelled):
                self._status = ProxyStatus("stop_failed", "Server did not stop")
                return  # Keep the handle; a later start must not launch a second copy.
            self._proc = None
        self._status = _STOPPED

    def restart(self) -> None:
        if self.asked() is not None:  # This is the restart it asks for. The pipe closes with the stop.
            self.answer(restarting.RESTARTING)
        self._stop()
        self.start()

    def close(self) -> None:
        self._closed = True
        if self._external is not None:
            self._external.done.set()
            self._external = None
        self.stop()
