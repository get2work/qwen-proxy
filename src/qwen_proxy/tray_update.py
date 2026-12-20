"""Local macOS update, called only by the tray's serialized worker. The UI owns confirmation and relaunch."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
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


def _local() -> updates.Installed | None:
    if sys.platform != "darwin" or sys.prefix != sys.exec_prefix:
        return None
    root = Path(sys.prefix)
    python = Path(sys.executable)
    # A venv's bin/python is normally a symlink to the base Python. Never resolve it for launch.
    if (not root.is_absolute() or root.resolve() == Path(sys.base_prefix).resolve()
            or python.parent != root / "bin" or not re.fullmatch(r"python(?:3(?:\.\d+)?)?", python.name)
            or not python.is_file() or not os.access(python, os.X_OK)):
        return None
    cfg = root / "pyvenv.cfg"
    if cfg.is_symlink():
        return None
    fields = [line.lower().partition("=") for line in cfg.read_text(encoding="utf-8").splitlines()]
    if [v.strip() for k, _, v in fields if k.strip() == "include-system-site-packages"] != ["false"]:
        return None

    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    if getattr(sys, "abiflags", "").endswith("t"):
        version += "t"
    site = root.resolve() / "lib" / version / "site-packages"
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
    return _Offer(sha, mine, sys.executable, state.checked_mono)


def candidate() -> str | None:
    """Force one settings-aware check, even on check-only installs. Replace any previous offer."""
    global _pending
    _pending = None
    try:
        config = settings.load_settings()
        last = updates.UPDATES.checked_mono
        asyncio.run(updates.UPDATES.check(settings=config, force=True))
        if updates.UPDATES.checked_mono != last:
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
        and util.find_spec('pystray') and util.find_spec('AppKit')):
    sys.exit(1)
"""


class _StillBusy(Exception):
    """A timed-out installer may still be changing files. Don't start a server."""


def _run(args: list[str], timeout: int) -> None:
    # Neither inherited credentials/config nor Git's URL rewrites belong in this public install.
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/empty", "PIP_CONFIG_FILE": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_ALLOW_PROTOCOL": "https"}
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
    _run(["-B", "-c", _VERIFY, sys.prefix, sha, _URL, old_version], 20)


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
    """Consume the user's confirmed offer once. Success leaves the server stopped for execv."""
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
