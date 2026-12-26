"""Opt-in local MLX-VLM helper. The proxy never imports MLX or installs into its own Python."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
import time
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import BinaryIO

from . import mlx_worker, settings

_WEEK = 7 * 24 * 3600
_WORKER = Path(mlx_worker.__file__).resolve()


def _environment() -> dict[str, str]:
    # Don't pass proxy credentials, pip mirrors/config or an inherited Python environment.
    keep = ("HOME", "PATH", "TMPDIR", "LANG", "XDG_CACHE_HOME", "HF_HOME", "HF_HUB_CACHE", "HF_HUB_OFFLINE")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env.update(PIP_CONFIG_FILE=os.devnull, HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
               HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_PROGRESS_BARS="1")
    return env


def _folder() -> Path:
    return settings.config_file_path().absolute().parent / "mlx-vlm"


def _active(root: Path, slot: str) -> Path | None:
    if slot not in ("a", "b") or (root / slot).is_symlink() or not (root / f"{slot}.managed").is_file():
        return None
    python = root / slot / "bin/python"
    return python if python.is_file() else None


def installed() -> bool:
    """Whether the next start can use the current environment without an installation."""
    root = _folder()
    with suppress(OSError, UnicodeError):
        current = root / "current"
        if not root.is_symlink() and current.is_file():
            return _active(root, current.read_text(encoding="ascii")) is not None
    return False


def downloaded(model: str) -> int:
    """The bytes of ``model`` in Hugging Face's cache, unfinished files too: where the worker's ``load`` puts them."""
    env = _environment()
    home = env.get("HF_HOME") or os.path.join(env.get("XDG_CACHE_HOME") or Path.home() / ".cache", "huggingface")
    blobs = Path(env.get("HF_HUB_CACHE") or os.path.join(home, "hub")) / f"models--{model.replace('/', '--')}" / "blobs"
    total = 0
    with suppress(OSError):
        for entry in os.scandir(blobs):
            with suppress(OSError):  # renamed when it is complete
                total += entry.stat().st_size
    return total


async def _read(proc: Process) -> object:
    assert proc.stdout is not None
    line = await proc.stdout.readline()
    if not line.endswith(b"\n"):
        raise ValueError
    return json.loads(line)


class ManagedMLX:
    """One model, one serialized request at a time. The caller supplies the timeouts."""

    def __init__(self, model: str, auto_update: bool) -> None:
        self.version: str | None = None
        self.step: tuple[str, float] | None = None  # environment, packages or model, and since when
        self.auto_update = auto_update
        self._model = model
        self._lock = asyncio.Lock()
        self._closed = False
        self._proc: Process | None = None
        self._lease: BinaryIO | None = None

    async def _spawn(self, root: Path, *args: str, pipes: bool = False) -> Process:
        if self._closed:
            raise RuntimeError
        io = PIPE if pipes else DEVNULL
        task = asyncio.create_task(asyncio.create_subprocess_exec(
            *args, cwd=root, env=_environment(), stdin=io, stdout=io, stderr=DEVNULL,
            start_new_session=True, limit=65536,
        ))
        # Cancellation can land after fork but before asyncio gives us the process handle.
        try:
            self._proc = await asyncio.shield(task)
        except asyncio.CancelledError:
            # A second cancellation (shutdown during a timeout) mustn't cancel the spawn either.
            while not task.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.wait({task})
            with suppress(Exception):
                self._proc = task.result()
            raise
        if self._closed:
            raise RuntimeError
        return self._proc

    def _kill(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with suppress(ProcessLookupError):
                # venv starts ensurepip in a grandchild.
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()

    async def _stop(self) -> None:
        self.version = None
        if self._proc is not None:
            self._kill()
            await self._proc.communicate()
            self._proc = None

    async def _setup(self, root: Path, *args: str) -> None:
        proc = await self._spawn(root, *args)
        if await proc.wait():
            raise RuntimeError
        self._proc = None

    async def _warm(self, root: Path, python: Path) -> str:
        self.step = "model", time.time()
        proc = await self._spawn(root, str(python), "-I", str(_WORKER), self._model, pipes=True)
        reply = await _read(proc)
        version = reply.get("ready") if isinstance(reply, dict) else None
        if (not isinstance(version, str) or len(version) > 40
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:\.post[0-9]+)?", version)):
            raise ValueError
        return version

    async def _install(self, root: Path, candidate: Path, *, upgrade: bool) -> str:
        python = candidate / "bin/python"
        self.step = "environment", time.time()
        await self._setup(root, sys.executable, "-I", "-m", "venv", "--clear", str(candidate))
        self.step = "packages", time.time()
        flags = ("--upgrade",) if upgrade else ()
        await self._setup(
            root, str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
            "--no-input", "--require-virtualenv", "install", "--index-url", "https://pypi.org/simple",
            "--only-binary=:all:", *flags, "mlx-vlm",
        )
        return await self._warm(root, python)

    async def _start(self, upgrade_deadline: float | None) -> str:
        self.step = None
        root = _folder()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink():
            raise RuntimeError
        # Don't clear a slot from under another proxy using the same config directory.
        self._lease = (root / "lock").open("ab")
        if os.name == "posix":
            import fcntl

            fcntl.flock(self._lease, fcntl.LOCK_EX | fcntl.LOCK_NB)

        current, checked = root / "current", root / "checked"
        slot = current.read_text(encoding="ascii") if current.exists() else ""
        active = _active(root, slot)
        if active and (not self.auto_update or (checked.exists() and time.time() - checked.stat().st_mtime < _WEEK)):
            return await self._warm(root, active)

        # Venv scripts embed absolute paths. Switch a pointer only after a real warmup, never move the venv.
        candidate = root / ("b" if slot == "a" else "a")
        try:
            checked.touch()  # failed upgrade attempts count too
            owned = root / f"{candidate.name}.managed"
            if candidate.is_symlink() or (candidate.exists() and not owned.is_file()):
                raise RuntimeError
            if Path(sys.prefix).resolve().is_relative_to(candidate.resolve()):
                raise RuntimeError
            owned.touch()
            timeout = None
            if active is not None and upgrade_deadline is not None:
                timeout = upgrade_deadline - asyncio.get_running_loop().time()
            version = await asyncio.wait_for(self._install(root, candidate, upgrade=active is not None), timeout)
            pending = root / "current.tmp"
            pending.write_text(candidate.name, encoding="ascii")
            pending.replace(current)
            return version
        except Exception:
            if active is None or self._closed:
                raise
            await self._stop()
            return await self._warm(root, active)

    @asynccontextmanager
    async def _operation(self, failure: str) -> AsyncIterator[None]:
        async with self._lock:
            if self._closed:
                raise RuntimeError("Managed MLX is closed")
            try:
                yield
            except (Exception, asyncio.CancelledError) as exc:
                # A late answer must never be handed to the next caller.
                await self._cleanup()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise RuntimeError(failure) from None

    async def start(self, *, upgrade_deadline: float | None = None) -> None:
        if not mlx_worker.supported():
            raise RuntimeError("Managed MLX requires Apple Silicon macOS")
        if self._model not in mlx_worker.MODELS:
            raise RuntimeError("Unsupported managed MLX model")
        async with self._operation("Managed MLX setup or model warmup failed"):
            if self._proc is not None:
                if self._proc.returncode is None:
                    return
                await self._cleanup()
            self.version = await self._start(upgrade_deadline)

    async def complete(self, prompt: str) -> str:
        async with self._operation("Managed MLX generation failed"):
            proc = self._proc
            if proc is None or proc.stdin is None:
                raise RuntimeError
            proc.stdin.write(json.dumps(prompt).encode("ascii") + b"\n")
            await proc.stdin.drain()
            reply = await _read(proc)
            if not isinstance(reply, str) or len(reply) > mlx_worker.MAX_REPLY:
                raise ValueError
            return reply

    async def _cleanup(self) -> None:
        try:
            await self._stop()
        finally:
            if self._lease is not None:
                self._lease.close()
                self._lease = None

    async def close(self) -> None:
        self._closed = True
        self._kill()
        async with self._lock:
            await self._cleanup()
