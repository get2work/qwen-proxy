"""Local macOS and Windows update, called only by the tray's serialized worker. The UI owns confirmation and relaunch."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from . import __version__, settings, tray_process, updates

__all__ = ["candidate", "install"]

_REPO = "get2work/qwen-proxy"
_URL = "https://github.com/" + _REPO
_SHA = re.compile(r"[0-9a-f]{40}")
_CONFIRM_SECONDS = 300


@dataclass(frozen=True)
class _Offer:
    sha: str
    installed: updates.Installed
    python: str
    checked: float


_pending: _Offer | None = None


def _windows_site(root: Path, python: Path) -> Path | None:
    # A console launch can keep pip's qwen-proxy.exe locked. Only accept the Shell link's command.
    scripts = root / "Scripts"
    site = root / "Lib" / "site-packages"
    if (python != scripts / "pythonw.exe" or not sys.flags.isolated
            or sys.orig_argv[1:] != ["-I", "-m", "qwen_proxy.tray"]
            or not re.fullmatch("[A-Za-z]:", root.drive) or root.resolve() != root
            or not os.access(scripts, os.W_OK)):
        return None
    records = list(site.glob("qwen_proxy-*.dist-info"))
    if len(records) != 1:
        return None
    for path in (python, root / "pyvenv.cfg", site / "pip" / "__main__.py", site / "qwen_proxy" / "tray_update.py",
                 records[0] / "METADATA", records[0] / "direct_url.json"):
        if not path.is_file() or path.resolve() != path:
            return None
    console = scripts / "qwen-proxy.exe"
    if os.path.lexists(console):
        if not console.is_file() or console.resolve() != console:
            return None
        # Another console may still be using the same venv. Don't change the file.
        with console.open("r+b"):
            pass
    return site


def _local() -> updates.Installed | None:
    if sys.platform not in ("darwin", "win32") or sys.prefix != sys.exec_prefix:
        return None
    root = Path(sys.prefix)
    python = Path(sys.executable)
    if (not root.is_absolute() or root.resolve() == Path(sys.base_prefix).resolve()
            or not python.is_file() or not os.access(python, os.X_OK)):
        return None
    if sys.platform == "win32":
        site = _windows_site(root, python)
        if site is None:
            return None
    else:
        # A venv's bin/python is normally a symlink to the base Python. Never resolve it for launch.
        if python.parent != root / "bin" or not re.fullmatch(r"python(?:3(?:\.\d+)?)?", python.name):
            return None
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        if getattr(sys, "abiflags", "").endswith("t"):
            version += "t"
        site = root.resolve() / "lib" / version / "site-packages"
    cfg = root / "pyvenv.cfg"
    if cfg.is_symlink():
        return None
    fields = [line.lower().partition("=") for line in cfg.read_text(encoding="utf-8").splitlines()]
    if [v.strip() for k, _, v in fields if k.strip() == "include-system-site-packages"] != ["false"]:
        return None

    dist = metadata.distribution(updates.DIST)
    if (Path(dist.locate_file("")).resolve() != site or not os.access(site, os.W_OK)
            or Path(__file__).resolve() != site / "qwen_proxy" / "tray_update.py"
            or not (site / "pip" / "__main__.py").is_file() or dist.version != __version__):
        return None
    # installed() also accepts other VCSes and short IDs for display, not for installation.
    info = json.loads(dist.read_text("direct_url.json") or "null")
    if (not isinstance(info, dict) or set(info) != {"url", "vcs_info"} or info["url"] not in (_URL, _URL + ".git")
            or not isinstance(info["vcs_info"], dict) or info["vcs_info"].get("vcs") != "git"):
        return None
    mine = updates.installed(dist=dist)
    if (mine.kind != "git" or not _SHA.fullmatch(mine.commit or "") or mine.where != info["url"]
            or mine.commit != info["vcs_info"].get("commit_id")):
        return None
    return mine


def _offer(config: settings.Settings) -> _Offer | None:
    state = updates.UPDATES
    status = state.status(config)
    # status() formats the repo from the supplied settings, not necessarily the repo last checked.
    if (config.update_check is not True or config.update_repo not in (_REPO, _URL, _URL + ".git")
            or status["enabled"] is not True or status["repo"] != _URL or status["error"] is not None
            or not status["checked_at"] or state.checked_mono is None or state.checked_at is None
            or state.stale_for(_CONFIRM_SECONDS) or not 0 <= time.time() - state.checked_at < _CONFIRM_SECONDS
            or type(status["behind"]) is not int or status["behind"] <= 0
            or type(status["ahead"]) is not int or status["ahead"] != 0):
        return None
    sha = (status["latest"] or {}).get("sha")
    if type(sha) is not str or not _SHA.fullmatch(sha):
        return None
    mine = _local()
    if mine is None or mine.as_dict() != status["installed"] or mine.commit == sha:
        return None
    if sys.platform == "win32" and _windows_git_dir() is None:
        return None
    return _Offer(sha, mine, sys.executable, state.checked_mono)


async def _tray_get(url: str):
    # The general update reporter follows redirects. An install offer must not.
    import aiohttp

    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"qwen-proxy/{__version__}",
               "X-GitHub-Api-Version": "2022-11-28"}
    async with aiohttp.ClientSession(trust_env=False, headers=headers) as session:
        async with session.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=updates.TIMEOUT)) as reply:
            return reply.status, await reply.json() if reply.status == 200 else None


def candidate() -> str | None:
    """Force one settings-aware check, even on check-only installs. Replace any previous offer."""
    global _pending
    _pending = None
    try:
        config = settings.load_settings()
        state = updates.UPDATES
        last = state.checked_mono
        fetch = state._fetch
        try:
            if fetch is updates._github_get:
                state._fetch = _tray_get
            asyncio.run(state.check(settings=config, force=True))
        finally:
            state._fetch = fetch
        if state.error:
            # Preserve fixed advice, never exception text or a message supplied by the remote.
            if state.error not in (updates._github_said(429, None), updates._github_said(404, None, compare=True)):
                state.error = "Could not check GitHub. Try again later."
            return None
        if state.checked_mono != last:
            _pending = _offer(config)
    except Exception:
        return None
    return _pending.sha if _pending else None


# Use a new interpreter: this worker still has the old modules loaded, and versions can be identical.
_VERIFY = """
import json, sys
from importlib import metadata, util
from pathlib import Path
import pip, qwen_proxy
from qwen_proxy import cli, tray, tray_worker
from qwen_proxy.server import app
from PIL import Image

prefix, sha, url, old_version = sys.argv[1:]
dist = metadata.distribution('qwen-proxy')
site = Path(dist.locate_file('')).resolve()
info = json.loads(dist.read_text('direct_url.json'))
if not (sys.prefix == prefix != sys.base_prefix and site.is_relative_to(Path(prefix).resolve())
        and Path(pip.__file__).resolve() == site / 'pip' / '__init__.py'
        and Path(qwen_proxy.__file__).resolve() == site / 'qwen_proxy' / '__init__.py'
        and set(info) == {'url', 'vcs_info'} and info['url'] in (url, url + '.git')
        and info['vcs_info']['vcs'] == 'git' and info['vcs_info']['commit_id'] == sha
        and dist.version and dist.version == qwen_proxy.__version__ and (not old_version or dist.version == old_version)
        and util.find_spec('pystray')):
    sys.exit(1)
"""
_VERIFY_WINDOWS = """
import sysconfig, tkinter, uvicorn
from tkinter import ttk
from PIL import ImageTk
from qwen_proxy.windows_window import WindowsWindow
root = Path(prefix)
if not (sys.platform == 'win32' and sys.exec_prefix == prefix and sys.flags.isolated
        and Path(sys.executable) == root / 'Scripts' / 'pythonw.exe'
        and site == root / 'Lib' / 'site-packages'
        and Path(sysconfig.get_path('purelib')).resolve() == site
        and Path(sysconfig.get_path('platlib')).resolve() == site
        and Path(sysconfig.get_path('scripts')).resolve() == root / 'Scripts'):
    sys.exit(1)
"""


class _StillBusy(Exception):
    """A timed-out installer may still be changing files. Don't start a server."""


def _windows_git_dir() -> Path | None:
    from .tray_windows import _folder, _LOCAL_APP_DATA

    # Never search the tray's inherited PATH, even when deciding whether to offer an install.
    programs = _folder("905e63b6-c1bf-494e-b29c-65b732d3d21a")  # FOLDERID_ProgramFiles
    for base in (programs, _folder(_LOCAL_APP_DATA) / "Programs"):
        git = base / "Git" / "cmd"
        if (git / "git.exe").is_file():
            return git
    return None


def _windows_env(work: str) -> dict[str, str]:
    from .tray_windows import _folder, _SYSTEM

    system = _folder(_SYSTEM)
    paths = [system, system.parent]
    git = _windows_git_dir()
    if git is not None:
        paths.append(git)
    return {
        "SystemRoot": str(system.parent), "WINDIR": str(system.parent), "PATH": os.pathsep.join(map(str, paths)),
        "PATHEXT": ".EXE", "NoDefaultCurrentDirectoryInExePath": "1",
        "HOME": work, "USERPROFILE": work, "APPDATA": work, "LOCALAPPDATA": work, "TEMP": work, "TMP": work,
        "GIT_CEILING_DIRECTORIES": sys.prefix, "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_1": "http.sslBackend", "GIT_CONFIG_VALUE_1": "schannel",
    }


def _suspended(argv: list[str], cwd: str, env: dict[str, str]):
    import _winapi
    import msvcrt

    # The venv redirector can launch the real interpreter before Popen returns. Keep its
    # primary thread suspended until assigned to our job, inheriting only the NUL handle.
    with open(os.devnull, "r+b") as sink:
        handle = msvcrt.get_osfhandle(sink.fileno())
        os.set_handle_inheritable(handle, True)
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESTDHANDLES,
                                         hStdInput=handle, hStdOutput=handle, hStdError=handle,
                                         lpAttributeList={"handle_list": [handle]})
        flags = subprocess.CREATE_NO_WINDOW | 0x00000004  # CREATE_SUSPENDED
        return _winapi.CreateProcess(argv[0], subprocess.list2cmdline(argv), None, None, True, flags, env, cwd, startup)


def _windows_run(argv: list[str], timeout: int, cwd: str, env: dict[str, str]) -> None:
    import _winapi
    import ctypes
    from ctypes import byref, c_size_t, c_ulong, c_ulonglong, c_void_p, sizeof

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("times", c_ulonglong * 2), ("flags", c_ulong), ("working_set", c_size_t * 2),
                    ("active", c_ulong), ("affinity", c_size_t), ("priority", c_ulong), ("scheduling", c_ulong),
                    ("io", c_ulonglong * 6), ("memory", c_size_t * 4)]

    class Accounting(ctypes.Structure):
        _fields_ = [("times", c_ulonglong * 4), ("faults", c_ulong), ("total", c_ulong),
                    ("active", c_ulong), ("terminated", c_ulong)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = c_void_p
    job = c_void_p(kernel.CreateJobObjectW(None, None))
    if not job:
        raise OSError
    try:
        limits = ExtendedLimits()
        limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, including on tray exit
        if not kernel.SetInformationJobObject(job, 9, byref(limits), sizeof(limits)):
            raise OSError
        proc, thread, _, _ = _suspended(argv, cwd, env)
        try:
            if not kernel.AssignProcessToJobObject(job, c_void_p(proc)):
                _winapi.TerminateProcess(proc, 1)  # Still suspended; no children.
                raise OSError
            if kernel.ResumeThread(c_void_p(thread)) != 1:
                raise OSError
            if _winapi.WaitForSingleObject(proc, timeout * 1000) != _winapi.WAIT_OBJECT_0:
                raise subprocess.TimeoutExpired(argv, timeout)
            if _winapi.GetExitCodeProcess(proc) != 0:
                raise RuntimeError
        finally:
            _winapi.CloseHandle(thread)
            _winapi.CloseHandle(proc)
            # Neither a dead parent nor a successful termination request proves that Git
            # and the build helpers have exited. Don't restore a server until the job is empty.
            if not kernel.TerminateJobObject(job, 1):
                raise _StillBusy
            counts = Accounting()
            deadline = time.monotonic() + 5
            while True:
                if not kernel.QueryInformationJobObject(job, 1, byref(counts), sizeof(counts), None):
                    raise _StillBusy
                if not counts.active:
                    break
                if time.monotonic() >= deadline:
                    raise _StillBusy
                time.sleep(0.05)
    finally:
        _winapi.CloseHandle(job.value)


def _run(args: list[str], timeout: int) -> None:
    # Neither inherited credentials/config nor Git's URL rewrites belong in this public install.
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/empty", "PIP_CONFIG_FILE": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_ALLOW_PROTOCOL": "https", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "http.followRedirects", "GIT_CONFIG_VALUE_0": "false"}
    if sys.platform == "win32":
        with tempfile.TemporaryDirectory(dir=sys.prefix, ignore_cleanup_errors=True) as work:
            # Settings searches each parent, including the user's profile, for .env.
            Path(work, ".env").touch()
            env.update(_windows_env(work))
            _windows_run([sys.executable, "-I", *args], timeout, work, env)
        return
    proc = subprocess.Popen([sys.executable, "-I", *args], cwd="/", env=env, shell=False, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if proc.wait(timeout=timeout) != 0:
            raise RuntimeError
    except subprocess.TimeoutExpired:
        # Include git and build helpers in the timeout.
        try:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            raise _StillBusy from None
        raise


def _verify(sha: str, old_version: str = "") -> None:
    extra = _VERIFY_WINDOWS if sys.platform == "win32" else "if not util.find_spec('AppKit'): sys.exit(1)"
    _run(["-B", "-c", _VERIFY + extra, sys.prefix, sha, _URL, old_version], 20)


def _port_available(config: settings.Settings) -> bool:
    # Match ProxyProcess.start without resolving hostnames or probing WireGuard.
    host, port = config.host, config.port
    if not isinstance(host, str) or "%" in host or type(port) is not int or not 0 <= port <= 65535:
        return False
    try:
        address = ipaddress.ip_address("127.0.0.1" if host.lower() == "localhost" else host)
    except ValueError:
        return False
    return address.is_loopback and (port == 0 or tray_process._available(str(address), port))


def _restore(process: tray_process.ProxyProcess, offer: _Offer) -> bool:
    try:
        if (process.status().state != "stopped" or sys.executable != offer.python
                or _local() != offer.installed):
            return False
        _verify(offer.installed.commit, offer.installed.version)
        process.start()
        return process.status().state == "running"
    except Exception:
        return False


def install(process: tray_process.ProxyProcess, sha: str) -> None:
    """Consume the user's confirmed offer once. Success leaves the server stopped for relaunch."""
    global _pending
    offer, _pending = _pending, None
    message = "Check for updates again before installing."
    restart = False
    try:
        if (offer is None or type(sha) is not str or sha != offer.sha
                or offer != _offer(settings.load_settings())):
            raise RuntimeError
        message = "Stop any external proxy and retry from the tray."
        snapshot = process.status()
        if snapshot.state not in ("running", "stopped"):
            raise RuntimeError
        message = "Check the tray virtual environment and its dependencies."
        _verify(offer.installed.commit, offer.installed.version)
        if sys.platform == "win32" and _windows_git_dir() is None:
            message = "Git is unavailable. Update this installation manually."
            raise RuntimeError
        message = "Proxy status changed. Check for updates again."
        if process.status() != snapshot:
            raise RuntimeError
        message = "Cannot confirm shutdown. Try Stop again."
        if snapshot.state == "running":
            restart = True
            process.stop()
        if process.status().state != "stopped":
            raise RuntimeError
        message = "Update changed. Check for updates again."
        config = settings.load_settings()
        if offer != _offer(config):
            raise RuntimeError
        # A missed external health check also reports stopped, even if the port is still occupied.
        message = "Check the proxy host and port. Stop any external proxy and retry."
        if not _port_available(config):
            restart = False
            raise RuntimeError
        message = "Install failed. Check Git, pip and connectivity."
        _run(["-m", "pip", "--isolated", "--require-virtualenv", "--no-input", "--disable-pip-version-check",
              "--no-cache-dir", "install", "--force-reinstall", "--no-deps",
              "qwen-proxy @ git+" + _URL + ".git@" + offer.sha], 300)
        message = "Cannot verify update. Reinstall qwen-proxy[tray] manually."
        _verify(offer.sha)
    except _StillBusy:
        raise RuntimeError("Update timed out. Check for running installers before retrying.") from None
    except Exception:
        if restart and not _restore(process, offer):
            message += " Check the installation before restarting."
        raise RuntimeError(message) from None
