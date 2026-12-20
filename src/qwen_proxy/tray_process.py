"""One tray per user. Only the server started here belongs to the tray."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import queue
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import settings
from .wireguard import interface

_START_TIMEOUT = 30.0
_STOP_TIMEOUT = 15.0
_KILL_TIMEOUT = 2.0
_HEALTH_TIMEOUT = 1.5
_CHECK_INTERVAL = 3.0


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


_STOPPED = ProxyStatus("stopped", "Stopped")


def _command() -> list[str]:
    # Resolving a symlink here would leave the venv on macOS.
    python = sys.executable
    if sys.platform == "win32":
        python = str(Path(python).with_name("pythonw.exe"))
    return [python, "-I", "-u", "-m", "qwen_proxy.tray_worker"]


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


def _read_ready(pipe: BinaryIO, result: queue.Queue[bytes]) -> None:
    # The reader owns the pipe: closing it from the waiting thread can itself block on readline.
    with pipe:
        try:
            result.put(pipe.readline(1025))
        except OSError:
            result.put(b"")


def _ready(pipe: BinaryIO, expected: int) -> tuple[int, bool, str]:
    result: queue.Queue[bytes] = queue.Queue()
    threading.Thread(target=_read_ready, args=(pipe, result), daemon=True).start()
    line = result.get(timeout=_START_TIMEOUT)
    if len(line) > 1024 or not line.endswith(b"\n"):
        raise ValueError
    # Require each field exactly once. Never accept URLs or diagnostics from the worker.
    pairs = json.loads(line, object_pairs_hook=tuple)
    if not isinstance(pairs, tuple) or len(pairs) != 3:
        raise ValueError
    reply = dict(pairs)
    if reply.keys() != {"port", "ui", "wireguard"}:
        raise ValueError
    port, ui, wireguard = reply["port"], reply["ui"], reply["wireguard"]
    if type(port) is not int or not 1 <= port <= 65535 or (expected and expected != port):
        raise ValueError
    if type(ui) is not bool or not isinstance(wireguard, str):
        raise ValueError
    interface(wireguard)
    return port, ui, wireguard


def _shutdown(proc: subprocess.Popen[bytes]) -> bool:
    assert proc.stdin is not None
    with suppress(OSError):
        proc.stdin.close()  # EOF requests a graceful shutdown, even during startup.
    for action, timeout in ((None, _STOP_TIMEOUT), (proc.terminate, _KILL_TIMEOUT), (proc.kill, _KILL_TIMEOUT)):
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
    """Synchronous controller. One background worker serializes all calls, including status."""

    def __init__(self, *, command: Sequence[str] | None = None) -> None:
        self._command = list(command) if command is not None else _command()
        self._proc: subprocess.Popen[bytes] | None = None
        self._external: _External | None = None
        self._status = _STOPPED
        self._closed = False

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
        self.status()
        if self._proc is not None:
            return
        if self._external is not None:
            if self._external.check():
                return
            self._external = None

        self._status = ProxyStatus("starting", "Starting")
        try:
            config = settings.load_settings()
        except Exception:
            self._status = ProxyStatus("error", "Cannot read server settings")
            return
        try:
            host = "127.0.0.1" if config.host.lower() == "localhost" else config.host
            address = ipaddress.ip_address(host)
            if not address.is_loopback or "%" in host:
                raise ValueError
            host = str(address)
        except ValueError:
            self._status = ProxyStatus("error", "Set QWEN_HOST to a loopback IP")
            return
        port = config.port
        if type(port) is not int or not 0 <= port <= 65535:
            self._status = ProxyStatus("error", "Set QWEN_PORT to 0–65535")
            return
        if port and not _available(host, port):
            status = asyncio.run(_health(_origin(host, port)))
            if status is None:
                self._status = ProxyStatus("error", f"Port {port} is unavailable. Check QWEN_PORT.")
                return
            external = _External(host, port, status)
            threading.Thread(target=external.watch, daemon=True).start()
            self._external = external
            return

        try:
            # Pin the preflight address. In particular, the CLI mustn't search nearby ports.
            env = dict(os.environ, QWEN_HOST=host, QWEN_PORT=str(port))
            self._proc = subprocess.Popen(
                self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                start_new_session=os.name == "posix", env=env,
            )
            assert self._proc.stdout is not None
            actual, ui, wireguard = _ready(self._proc.stdout, port)
        except queue.Empty:
            message = "Server startup timed out"
        except Exception:
            if self._proc is None:
                message = "Cannot launch the proxy. Check the Python installation."
            else:
                message = "Server failed to start. Check settings, port and any WireGuard tunnel."
        else:
            origin = _origin(host, actual)
            url = origin + "/ui" if ui else None
            self._status = ProxyStatus("running", f"Running on port {actual}", url, origin, wireguard)
            return
        self.stop()
        if self._proc is None:
            self._status = ProxyStatus("error", message)

    def stop(self) -> None:
        if self._external is not None:
            return
        if self._proc is not None:
            self._status = ProxyStatus("stopping", "Stopping")
            if not _shutdown(self._proc):
                self._status = ProxyStatus("stop_failed", "Server did not stop")
                return  # Keep the handle; a later start must not launch a second copy.
            self._proc = None
        self._status = _STOPPED

    def restart(self) -> None:
        self.stop()
        self.start()

    def close(self) -> None:
        self._closed = True
        if self._external is not None:
            self._external.done.set()
            self._external = None
        self.stop()
