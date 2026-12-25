"""Is a newer qwen-proxy on GitHub? It only reports, and shows the pip command; it never updates itself.

Public API: CHECK_EVERY, TIMEOUT, Installed, installed, parse_repo, update_command, python_here, UpdateState, UPDATES.

What is installed: the package version, and the commit it came from: pip's ``direct_url.json`` (``vcs_info.commit_id``)
for a ``git+https`` install, else the git HEAD of the folder for an editable install or a source checkout. That is
compared with the newest commit on ``main`` of ``QWEN_PROXY_UPDATE_REPO`` through GitHub's API, unauthenticated
(``/repos/{repo}/commits/main`` and ``/compare/{installed}...{latest_sha}``). Checked once at start (in the background) and
every :data:`CHECK_EVERY` s; a 403/429 (GitHub's rate limit) or any failure keeps the last answer and is logged at
DEBUG. ``QWEN_PROXY_UPDATE_CHECK=off`` makes no request at all.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from . import __version__
from .clocks import age_clock

__all__ = ["CHECK_EVERY", "TIMEOUT", "Installed", "installed", "parse_repo", "update_command", "python_here",
           "UpdateState", "UPDATES"]

log = logging.getLogger(__name__)

CHECK_EVERY = 12 * 3600.0
TIMEOUT = 5.0
API = "https://api.github.com"
DIST = "qwen-proxy"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{7,40}")

Fetch = Callable[[str], Awaitable[tuple[int, Any]]]


def parse_repo(value: str) -> str:
    """``owner/name`` from ``https://github.com/owner/name`` (``.git`` and a trailing ``/`` allowed) or ``owner/name``.

    Raises ValueError for anything else.
    """
    text = (value or "").strip()
    if text.lower().startswith(("https://", "http://")):
        parts = urlsplit(text)
        if (parts.hostname or "").lower() != "github.com" or parts.query or parts.fragment or parts.username:
            raise ValueError("must be a https://github.com/OWNER/NAME URL or OWNER/NAME")
        text = parts.path
    text = text.strip("/")
    text = text[:-4] if text.endswith(".git") else text
    pieces = text.split("/")
    if len(pieces) != 2 or not all(_NAME.fullmatch(p) and p not in (".", "..") for p in pieces):
        raise ValueError("must be a https://github.com/OWNER/NAME URL or OWNER/NAME")
    return "/".join(pieces)


def python_here() -> str:
    """The Python that runs this, to paste into PowerShell on Windows, else into the shell. For the terminal only: the
    path can name the person."""
    path = sys.executable or "python"
    if sys.platform != "win32":
        return shlex.quote(path)
    if re.fullmatch(r"[\w.:\\-]+", path):  # as it is, it works in cmd too
        return path
    return "& '" + re.sub("(['\u2018-\u201b])", r"\1\1", path) + "'"  # PowerShell takes the curly ones for quotes too


def update_command(repo: str, python: str = "python") -> str:
    return f'{python} -m pip install --force-reinstall --no-deps "qwen-proxy[mcp] @ git+https://github.com/{repo}.git"'


# ---------------------------------------------------------------------------
# What is installed


@dataclass(frozen=True)
class Installed:
    """``kind``: ``git`` (pip from a git URL), ``editable``, ``source`` (run from a checkout), ``package`` (no commit
    known) or ``unknown``."""

    version: str
    commit: str | None
    kind: str
    where: str | None = None

    def as_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["short"] = self.commit[:7] if self.commit else None
        return row


def _git_dir(folder: Path) -> Path | None:
    dot = folder / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():  # a worktree: "gitdir: <path>"
        text = dot.read_text(encoding="utf-8", errors="replace").strip()
        if text.startswith("gitdir:"):
            target = Path(text[7:].strip())
            target = target if target.is_absolute() else (folder / target)
            return target if target.is_dir() else None
    return None


def git_head(folder: Path) -> str | None:
    """The commit HEAD points at in the checkout ``folder`` (or a parent), read from the files; no git needed."""
    for candidate in (folder, *folder.parents):
        git = _git_dir(candidate)
        if git is None:
            continue
        try:
            head = (git / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
            if not head.startswith("ref:"):
                return head if _SHA.fullmatch(head) else None
            ref = head[4:].strip()
            common = git
            commondir = git / "commondir"
            if commondir.is_file():
                common = (git / commondir.read_text(encoding="utf-8").strip()).resolve()
            for base in (git, common):
                loose = base / ref
                if loose.is_file():
                    sha = loose.read_text(encoding="utf-8", errors="replace").strip()
                    return sha if _SHA.fullmatch(sha) else None
            packed = common / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                    sha, _, name = line.partition(" ")
                    if name.strip() == ref and _SHA.fullmatch(sha):
                        return sha
        except OSError:
            return None
        return None
    return None


def _file_url_path(url: str) -> Path | None:
    parts = urlsplit(url)
    if parts.scheme != "file":
        return None
    path = unquote(parts.path)
    if re.match(r"/[A-Za-z]:", path):  # file:///C:/x on Windows
        path = path[1:]
    return Path(path)


def installed(*, package_dir: Path | None = None, dist: Any = None) -> Installed:
    """What runs now. ``package_dir`` (the ``qwen_proxy`` folder) and ``dist`` exist for tests."""
    package_dir = package_dir or Path(__file__).resolve().parent
    if dist is None:
        try:
            dist = metadata.distribution(DIST)
        except metadata.PackageNotFoundError:
            dist = None
    version = (dist.version if dist is not None else None) or __version__
    info: Any = None
    if dist is not None:
        try:
            text = dist.read_text("direct_url.json")
            info = json.loads(text) if text else None
        except (OSError, ValueError):
            info = None
    if isinstance(info, dict):
        vcs = info.get("vcs_info") if isinstance(info.get("vcs_info"), dict) else {}
        commit = vcs.get("commit_id")
        if isinstance(commit, str) and _SHA.fullmatch(commit):
            return Installed(version, commit, "git", str(info.get("url") or "") or None)
        folder = _file_url_path(str(info.get("url") or ""))
        if folder is not None:
            dir_info = info.get("dir_info") if isinstance(info.get("dir_info"), dict) else {}
            kind = "editable" if dir_info.get("editable") else "source"
            return Installed(version, git_head(folder), kind, str(folder))
    # Not installed with pip's record of where from: running from a checkout, or a plain package.
    head = git_head(package_dir)
    if head is not None:
        return Installed(version, head, "source", str(package_dir))
    return Installed(version, None, "package" if dist is not None else "unknown", None)


# ---------------------------------------------------------------------------
# GitHub


async def _github_get(url: str) -> tuple[int, Any]:
    import aiohttp

    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"qwen-proxy/{__version__}",
               "X-GitHub-Api-Version": "2022-11-28"}
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=TIMEOUT),
                               allow_redirects=True) as response:
            text = await response.text(errors="replace")
            try:
                return response.status, json.loads(text)
            except ValueError:
                return response.status, None


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


class _Quiet(Exception):
    """GitHub said no (rate limit, not found): kept as the last error, logged at DEBUG."""


class UpdateState:
    """The last check, in memory. ``fetch(url) -> (status, json)`` is replaced in tests."""

    def __init__(self, *, fetch: Fetch | None = None, clock: Callable[[], float] = age_clock,
                 wall: Callable[[], float] = time.time, find: Callable[[], Installed] = installed) -> None:
        self._fetch = fetch or _github_get
        self._clock = clock
        self._wall = wall
        self._find = find
        self._locks: dict[int, asyncio.Lock] = {}
        self.clear()

    def clear(self) -> None:
        self.installed: Installed | None = None
        self.latest: dict[str, Any] | None = None
        self.behind: int | None = None
        self.ahead: int | None = None
        self.checked_at: float | None = None    # wall time
        self.checked_mono: float | None = None
        self.error: str | None = None
        self.requests = 0
        self.announced = False

    def _lock(self) -> asyncio.Lock:
        key = id(asyncio.get_running_loop())
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks = {key: lock}
        return lock

    def stale_for(self, seconds: float) -> bool:
        """True when the last check is ``seconds`` old or more, or there was none."""
        return self.checked_mono is None or self._clock() - self.checked_mono >= seconds

    def _installed(self) -> Installed:
        if self.installed is None:
            self.installed = self._find()
        return self.installed

    async def check(self, settings: Any = None, *, force: bool = False) -> dict[str, Any]:
        """Ask GitHub unless the last check is younger than :data:`CHECK_EVERY` (``force``: ask now). Never raises."""
        settings = settings or _settings()
        if not getattr(settings, "update_check", True):
            return self.status(settings)
        async with self._lock():
            if force or self.stale_for(CHECK_EVERY):
                await self._check(settings)
        return self.status(settings)

    async def _check(self, settings: Any) -> None:
        self.checked_mono = self._clock()
        self.checked_at = self._wall()
        try:
            try:
                repo = parse_repo(settings.update_repo)
            except ValueError as exc:
                raise _Quiet(f"invalid QWEN_PROXY_UPDATE_REPO: {exc}") from None
            mine = self._installed()
            status, body = await self._get(f"{API}/repos/{repo}/commits/main")
            if status != 200 or not isinstance(body, dict):
                raise _Quiet(_github_said(status, body))
            sha = body.get("sha")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise _Quiet("GitHub returned an invalid commit SHA for main")
            commit = body.get("commit") if isinstance(body.get("commit"), dict) else {}
            who = commit.get("committer") if isinstance(commit.get("committer"), dict) else {}
            message = commit.get("message") if isinstance(commit.get("message"), str) else ""
            self.latest = {"sha": sha, "short": sha[:7], "date": who.get("date"),
                           "message": message.strip().splitlines()[0] if message.strip() else ""}
            self.behind = self.ahead = None
            if mine.commit and sha.startswith(mine.commit):
                self.behind, self.ahead = 0, 0
            elif mine.commit:
                # main can move between requests; compare the commit we just reported.
                status, body = await self._get(f"{API}/repos/{repo}/compare/{mine.commit}...{sha}")
                if status == 200 and isinstance(body, dict) and isinstance(body.get("ahead_by"), int):
                    # The checked commit's lead is how far behind this copy is.
                    self.behind, self.ahead = body["ahead_by"], body.get("behind_by")
                else:
                    raise _Quiet(_github_said(status, body, compare=True))
            self.error = None
        except _Quiet as exc:
            self.error = str(exc)
            log.debug("update check: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # offline, DNS, timeout: report, never fail the caller
            self.error = f"could not reach GitHub: {type(exc).__name__}{f': {exc}' if str(exc) else ''}"
            log.debug("update check failed: %s", self.error)

    async def _get(self, url: str) -> tuple[int, Any]:
        self.requests += 1
        return await asyncio.wait_for(self._fetch(url), TIMEOUT + 1)

    def status(self, settings: Any = None) -> dict[str, Any]:
        """``/health.update``, ``GET /ui/api/update``, ``qwen-proxy update``."""
        settings = settings or _settings()
        try:
            repo = parse_repo(settings.update_repo)
        except ValueError:
            repo = "get2work/qwen-proxy"
        enabled = bool(getattr(settings, "update_check", True))
        return {
            "enabled": enabled,
            "repo": f"https://github.com/{repo}",
            "installed": self._installed().as_dict(),
            "latest": dict(self.latest) if self.latest else None,
            "behind": self.behind,
            "ahead": self.ahead,
            "checked_at": _iso(self.checked_at),
            "error": self.error if enabled else None,
            "command": update_command(repo),
        }

    def summary(self) -> str:
        """One line for people: up to date, N commits behind, or why it is not known."""
        if self.behind:
            latest = self.latest or {}
            return (f"update available: {self.behind} commit{'s' if self.behind != 1 else ''} behind "
                    f"(latest {latest.get('short')} {latest.get('date') or ''}: {latest.get('message') or ''})").strip()
        if self.behind == 0:
            return "up to date with main"
        if self.error:
            return f"update check: {self.error}"
        if self.latest and not self._installed().commit:
            return (f"latest on main: {self.latest['short']} ({self.latest.get('date') or 'no date'}); the installed "
                    "commit is unknown")
        return "update check: not done yet"

    async def watch(self) -> None:
        """At start, then every :data:`CHECK_EVERY` s: check; the first time it is behind, one INFO line."""
        self._installed()  # now: an update can replace the files while this still runs the old code
        while True:
            settings = _settings()
            if settings.update_check:
                await self.check(settings, force=True)
                if self.behind and not self.announced:
                    self.announced = True
                    log.info("qwen-proxy %s; to update: %s", self.summary(), update_command(parse_repo(settings.update_repo)))
            await asyncio.sleep(CHECK_EVERY)


def _github_said(status: int, body: Any, *, compare: bool = False) -> str:
    message = body.get("message") if isinstance(body, dict) and isinstance(body.get("message"), str) else ""
    if status in (403, 429):
        return "GitHub's rate limit for unauthenticated requests was reached; trying again later"
    if status == 404 and compare:
        return "GitHub does not know the installed commit (a local commit?); cannot count how far behind it is"
    return f"GitHub answered HTTP {status}" + (f": {message[:200]}" if message else "")


def _settings() -> Any:
    from .settings import get_settings

    return get_settings()


UPDATES = UpdateState()
