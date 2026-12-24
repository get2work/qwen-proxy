"""Qwen Projects routing and registry (spec §6).

A request's project comes from, highest first: the ``X-Qwen-Project`` header, a
``model@project`` suffix (both need QWEN_PROJECT_HEADER), a ``project directory:``
line in the system prompt (QWEN_PROJECT_FROM_PROMPT), then QWEN_PROJECT_ID /
QWEN_PROJECT. :class:`ProjectRegistry` turns a reference into a Qwen project id,
creating the project when allowed. It runs before any stream starts, so a
refusal is an HTTP 400.

Public API: ProjectRef, ProjectDetails, project_from_request, configured_names, check_project_name, ProjectRegistry,
PROJECTS.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from .errors import (
    AuthError,
    ProjectError,
    ProjectLimitReached,
    ProjectNotFound,
    ProjectRoutingDisabled,
    QwenError,
)

if TYPE_CHECKING:
    from .contracts import Message, Transport
    from .settings import Settings

__all__ = [
    "RECHECK_SECONDS",
    "MAX_NAME_LENGTH",
    "DEFAULT_PROJECT_LIMIT",
    "ProjectRef",
    "ProjectDetails",
    "project_from_request",
    "project_dir_key",
    "configured_names",
    "check_project_name",
    "ProjectRegistry",
    "PROJECTS",
]

log = logging.getLogger(__name__)

RECHECK_SECONDS = 60.0
DETAILS_SECONDS = 600.0
MAX_NAME_LENGTH = 150
DEFAULT_PROJECT_LIMIT = 10
PROJECT_ICON = "icon=icon-line-folder-01&style=text-primary"

ProjectSource = Literal["header", "suffix", "prompt", "default"]

_PROMPT_DIR = re.compile(r"""\bproject directory:[ \t]*(`[^`]*`|"[^"]*"|'[^']*'|\S+)""", re.IGNORECASE)
_TRAILING = ".,;)]}>\"'`"


@dataclass(frozen=True)
class ProjectRef:
    """Which project a request wants. ``id`` is a pinned id (never created); ``creatable`` allows creating ``name``."""

    name: str | None
    id: str | None
    source: ProjectSource
    creatable: bool


def project_dir_key(path: str) -> str:
    """Directory compare key: forward slashes, no trailing slash, case-folded."""
    return path.replace("\\", "/").rstrip("/").casefold()


def _default_ref(settings: Settings) -> ProjectRef | None:
    if settings.project_id:
        return ProjectRef(settings.project or None, settings.project_id, "default", False)
    if settings.project:
        return ProjectRef(settings.project, None, "default", True)
    return None


def _allowed(name: str, settings: Settings) -> bool:
    folded = name.casefold()
    return any(folded == a.casefold() for a in settings.projects_allowed)


def _named_ref(name: str, source: ProjectSource, creatable: bool, settings: Settings) -> ProjectRef:
    if settings.project and name == settings.project:
        default = _default_ref(settings)
        assert default is not None
        return default
    return ProjectRef(name, None, source, creatable)


def _message_text(message: Message) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "input_text")
        )
    return ""


def _prompt_directory(messages: list[Message]) -> str | None:
    for message in messages:
        if message.get("role") not in ("system", "developer"):
            continue
        match = _PROMPT_DIR.search(_message_text(message))
        if match:
            raw = match.group(1)
            if raw[:1] in "`\"'" and raw[-1:] == raw[:1] and len(raw) >= 2:
                raw = raw[1:-1]
            path = raw.strip().rstrip(_TRAILING).strip()
            if path:
                return path
    return None


def _prompt_ref(messages: list[Message], settings: Settings) -> ProjectRef | None:
    directory = _prompt_directory(messages)
    if directory is None:
        return None
    key = project_dir_key(directory)
    for mapped_dir, name in settings.project_map.items():
        if project_dir_key(mapped_dir) == key and name:
            return _named_ref(name, "prompt", True, settings)
    base = directory.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if not base or base.endswith(":"):
        return None
    return _named_ref(base, "prompt", _allowed(base, settings), settings)


def configured_names(settings: Settings) -> list[str]:
    """The project names the settings know: QWEN_PROJECTS_ALLOWED, the QWEN_PROJECT_MAP names, QWEN_PROJECT.
    A name :func:`check_project_name` refuses is left out."""
    names = [*settings.projects_allowed, *settings.project_map.values(), settings.project or ""]
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip() and _usable(n.strip())))


def _usable(name: str) -> bool:
    try:
        check_project_name(name)
    except ValueError:
        return False
    return True


def _check_name(name: str) -> None:
    if len(name) > MAX_NAME_LENGTH:
        raise ProjectError(f"project name is longer than {MAX_NAME_LENGTH} characters")


def check_project_name(name: str) -> str:
    """``name`` when it can go into the settings (QWEN_PROJECTS_ALLOWED, QWEN_PROJECT_MAP, QWEN_PROJECT) and into a
    model id or a URL path (``model@name``, the dashboard's ``/projects/{name}``).

    Raises ValueError: empty, too long, with spaces around it, with ``=`` ``;`` ``,`` ``@`` (the settings' and model
    ids' separators), ``/`` ``\\`` ``..`` ``?`` ``#`` ``%`` (path and URL characters) or a control character.
    """
    if not name.strip():
        raise ValueError("give a project name")
    if name != name.strip():
        raise ValueError("a project name cannot start or end with a space")
    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"a project name has at most {MAX_NAME_LENGTH} characters")
    bad = sorted({c for c in name if c in "=;,@/\\?#%"})
    if bad:
        raise ValueError(f"a project name cannot contain {' '.join(bad)}")
    if ".." in name:
        raise ValueError("a project name cannot contain ..")
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in name):
        raise ValueError("a project name cannot contain control characters")
    return name


def project_from_request(
    *,
    header: str | None,
    suffix: str | None,
    messages: list[Message],
    settings: Settings,
) -> ProjectRef | None:
    """Pick the request's project reference (no network). None means no project.

    ``suffix`` is the part after ``@`` in the model id: None when there was no
    ``@``, ``""`` for a bare ``@`` (a 400). Without QWEN_PROJECT_HEADER the header
    is ignored and a suffix is refused (``project_routing_disabled``).
    """
    header = header.strip() if header else None
    if header and settings.project_header:
        _check_name(header)
        return _named_ref(header, "header", _allowed(header, settings), settings)
    if suffix is not None:
        if not settings.project_header:
            raise ProjectRoutingDisabled("model@project needs QWEN_PROJECT_HEADER=1")
        name = suffix.strip()
        if not name:
            raise ProjectError("no project name after '@' in the model id")
        _check_name(name)
        return _named_ref(name, "suffix", _allowed(name, settings), settings)
    if settings.project_from_prompt:
        ref = _prompt_ref(messages, settings)
        if ref is not None:
            return ref
    return _default_ref(settings)


def _code(answer: dict[str, Any]) -> str | None:
    data = answer.get("data")
    if isinstance(data, dict) and isinstance(data.get("code"), str):
        return data["code"]
    return None


def _failure(answer: dict[str, Any], what: str) -> QwenError:
    code = _code(answer)
    if (code and code.lower() == "unauthorized") or answer.get("status") == 401:
        return AuthError(f"Qwen login expired while trying to {what}", status=401)
    detail = code or answer.get("status") or str(answer.get("raw", ""))[:200]
    return QwenError(f"could not {what}: {detail}", status=answer.get("status"), details=answer)


def _project_list(answer: dict[str, Any]) -> list[dict[str, Any]]:
    data = answer.get("data")
    if isinstance(data, dict):
        data = data.get("data", data.get("projects"))
    return [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []


def _listing(files: Any) -> tuple[tuple[str, int], ...] | None:
    if not isinstance(files, list):
        return None
    found = [(f.get("name"), f.get("size")) if isinstance(f, dict) else (None, None) for f in files]
    known = all(isinstance(name, str) and name and isinstance(size, int) for name, size in found)
    return tuple(sorted(found)) if known else None


@dataclass(frozen=True)
class ProjectDetails:
    """What a project adds to its chats: the instruction text and how many files it has. ``listing``: each file's name and
    size; None when Qwen did not list them, or one without a name or a size."""

    instruction: str
    files: int
    listing: tuple[tuple[str, int], ...] | None = ()


@dataclass
class _Cached:
    id: str
    checked: float


class ProjectRegistry:
    """Resolves :class:`ProjectRef` to project ids, per login, with a 60 s re-check.

    Entries are keyed by ``(account, "name:<name>" | "id:<id>")``. A cached id older
    than ``recheck`` seconds is confirmed with ``GET /projects/{id}``, because Qwen
    silently accepts chats in a deleted project; only ``Not_Found`` drops it. The
    re-check runs in the background (one at a time per entry) while the request goes
    on with the cached id, so a deleted project is resolved again on the NEXT request. A
    name that was not found and may not be created is cached negatively for the
    same time. One lock per event loop, shared by all names, keeps concurrent
    first requests from creating the project twice.
    """

    def __init__(self, *, recheck: float = RECHECK_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self.recheck = recheck
        self._clock = clock
        self._ids: dict[tuple[str | None, str], _Cached] = {}
        self._missing: dict[tuple[str | None, str], float] = {}
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
        self._inspected: set[str] = set()
        self._warning: str | None = None
        self._last: dict[str, Any] | None = None
        self._default_id: str | None = None
        self._names: dict[str, str] = {}
        self._known: dict[str, dict[str, Any]] = {}
        self._details: dict[str, tuple[ProjectDetails, float]] = {}
        self._rechecks: dict[tuple[str | None, str], asyncio.Future[None]] = {}

    def name_of(self, project_id: str | None) -> str | None:
        """The name of a project id this registry resolved, or None."""
        return self._names.get(project_id) if project_id else None

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = self._locks[loop] = asyncio.Lock()
        return lock

    def clear(self) -> None:
        """Forget every cached id and negative entry (tests, settings changes)."""
        self._ids.clear()
        self._missing.clear()
        self._inspected.clear()
        self._names.clear()
        self._known.clear()
        self._details.clear()
        self._rechecks.clear()  # a re-check still running finds its entry gone and changes nothing
        self._warning = self._last = self._default_id = None

    async def close(self) -> None:
        """Stop the background re-checks of this event loop (shutdown)."""
        loop = asyncio.get_running_loop()
        tasks = [t for t in self._rechecks.values() if t.get_loop() is loop and not t.done()]
        self._rechecks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def ensure(self, ref: ProjectRef | None, transport: Transport, *, token: str | None, account: str | None,
                     instruction: str = "") -> str | None:
        """The project id for ``ref`` (None for no project), creating the project (with ``instruction``) when allowed.

        Raises ProjectError (400) for header/suffix/default refs. A prompt-derived
        ref falls back to the default project on any ProjectError.
        """
        return (await self.find(ref, transport, token=token, account=account, instruction=instruction, create=True))[1]

    async def find(self, ref: ProjectRef | None, transport: Transport, *, token: str | None, account: str | None,
                   instruction: str = "", create: bool = False) -> tuple[ProjectRef | None, str | None]:
        """:meth:`ensure`, with the ref that was used in the end. Without ``create`` a project that would be created
        has the id None."""
        if ref is None:
            return None, None
        try:
            return ref, await self._found(ref, transport, token, account, instruction, create)
        except ProjectError as exc:
            if ref.source != "prompt":
                raise
            level = logging.INFO if isinstance(exc, ProjectNotFound) else logging.WARNING
            log.log(level, "project %r from the system prompt: %s; using the default project", ref.name, exc.message)
            from .settings import get_settings

            default = _default_ref(get_settings())
            if default is None:
                return None, None
            return default, await self._found(default, transport, token, account, instruction, create)

    async def _found(self, ref: ProjectRef, transport: Transport, token: str | None, account: str | None, instruction: str,
                     create: bool) -> str | None:
        if create or not ref.creatable:
            return await self._resolve(ref, transport, token, account, instruction)
        try:
            return await self._resolve(replace(ref, creatable=False), transport, token, account)
        except ProjectNotFound:
            return None

    async def _resolve(self, ref: ProjectRef, transport: Transport, token: str | None, account: str | None,
                       instruction: str = "") -> str | None:
        if ref.id:
            key = (account, "id:" + ref.id)
        elif ref.name:
            _check_name(ref.name)
            key = (account, "name:" + ref.name)
        else:
            return None
        project_id = await self._lookup(ref, key, transport, token, instruction)
        if ref.name:
            self._names[project_id] = ref.name
        if ref.source == "default":
            self._default_id = project_id
        self._last = {"name": ref.name, "id": project_id, "source": ref.source}
        self._known[project_id] = {"name": self._names.get(project_id) or ref.name, "id": project_id,
                                   "source": ref.source, "last_used": time.time()}
        log.info("Qwen project %s (%s) from %s", ref.name or ref.id, project_id, ref.source)
        return project_id

    def _raise_if_missing(self, ref: ProjectRef, key: tuple[str | None, str]) -> None:
        if ref.creatable or ref.id:
            return
        since = self._missing.get(key)
        if since is None:
            return
        if self._clock() - since < self.recheck:
            raise ProjectNotFound(f"project {ref.name!r} not found and not in QWEN_PROJECTS_ALLOWED")
        del self._missing[key]

    async def _lookup(self, ref: ProjectRef, key: tuple[str | None, str], transport: Transport, token: str | None,
                      instruction: str) -> str:
        cached = self._ids.get(key)
        if cached is None:
            self._raise_if_missing(ref, key)
            async with self._lock():
                cached = self._ids.get(key)
                if cached is None:
                    self._raise_if_missing(ref, key)
                    project_id = await self._find_or_create(ref, key, transport, token, instruction)
                    self._ids[key] = _Cached(project_id, self._clock())
                    return project_id
        if self._clock() - cached.checked >= self.recheck:
            self._recheck_later(ref, key, cached, transport, token)
        return cached.id

    def _recheck_later(self, ref: ProjectRef, key: tuple[str | None, str], cached: _Cached, transport: Transport,
                       token: str | None) -> None:
        running = self._rechecks.get(key)
        if running is not None and not running.done() and running.get_loop() is asyncio.get_running_loop():
            return
        # An empty context: the request that started it may be over, and its timing and record are not this task's.
        task = self._rechecks[key] = contextvars.Context().run(
            asyncio.ensure_future, self._recheck(ref, key, cached, transport, token))
        task.add_done_callback(lambda done: self._rechecks.pop(key, None) if self._rechecks.get(key) is done else None)

    async def _recheck(self, ref: ProjectRef, key: tuple[str | None, str], cached: _Cached, transport: Transport,
                       token: str | None) -> None:
        what = ref.name or ref.id
        try:
            exists = await self._still_exists(cached.id, transport, token)
        except Exception as exc:  # the id stays; the next request past the interval asks again
            log.warning("could not re-check Qwen project %s (%s): %s", what, cached.id,
                        getattr(exc, "message", None) or type(exc).__name__)
            return
        if self._ids.get(key) is not cached:
            return  # cleared or resolved again meanwhile
        if exists:
            cached.checked = self._clock()
            return
        log.warning("Qwen project %s (%s) was deleted; the next request resolves it again", what, cached.id)
        del self._ids[key]

    async def _still_exists(self, project_id: str, transport: Transport, token: str | None) -> bool:
        answer = await transport.fetch_json(f"/api/v2/projects/{project_id}", method="GET", token=token)
        # Anything but an explicit Not_Found (a blip, an expired login) keeps the id.
        return not (answer.get("success") is False and _code(answer) == "Not_Found")

    async def _find_or_create(self, ref: ProjectRef, key: tuple[str | None, str], transport: Transport, token: str | None,
                              instruction: str) -> str:
        if ref.id:
            answer = await transport.fetch_json(f"/api/v2/projects/{ref.id}", method="GET", token=token)
            if answer.get("success") is False:
                if _code(answer) == "Not_Found":
                    raise ProjectNotFound(f"project id {ref.id!r} (QWEN_PROJECT_ID) does not exist")
                raise _failure(answer, "check the Qwen project")
            data = answer.get("data")
            await self._inspect(data if isinstance(data, dict) else {"id": ref.id}, transport, token)
            return ref.id
        assert ref.name is not None
        projects = await self._list(transport, token)
        found = next((p for p in projects if p.get("name") == ref.name and p.get("id")), None)
        if found:
            await self._inspect(found, transport, token)
            return str(found["id"])
        if not ref.creatable:
            self._missing[key] = self._clock()
            raise ProjectNotFound(f"project {ref.name!r} not found and not in QWEN_PROJECTS_ALLOWED")
        limit = await self._limit(transport, token)
        if len(projects) >= limit:
            raise ProjectLimitReached(
                f"cannot create project {ref.name!r}: the account already has {len(projects)} of {limit} projects"
            )
        return await self._create(ref.name, transport, token, instruction)

    async def _list(self, transport: Transport, token: str | None) -> list[dict[str, Any]]:
        answer = await transport.fetch_json("/api/v2/projects/", method="GET", token=token)
        if answer.get("success") is False:
            raise _failure(answer, "list Qwen projects")
        return _project_list(answer)

    async def _limit(self, transport: Transport, token: str | None) -> int:
        answer = await transport.fetch_json("/api/v2/configs/", method="GET", token=token)
        try:
            value = answer["data"]["features"]["limits"]["project"]["project_max_count"]
            return int(value)
        except (KeyError, TypeError, ValueError):
            return DEFAULT_PROJECT_LIMIT

    async def _create(self, name: str, transport: Transport, token: str | None, instruction: str) -> str:
        body = {
            "name": name,
            "icon": PROJECT_ICON,
            "custom_instruction": instruction,
            "memory_span": "project_only",
            "files": [],
        }
        answer = await transport.fetch_json("/api/v2/projects/", body, method="POST", token=token)
        if answer.get("success") is False:
            raise _failure(answer, f"create Qwen project {name!r}")
        data = answer.get("data")
        project_id = data.get("id") if isinstance(data, dict) else None
        if not project_id:
            again = next((p for p in await self._list(transport, token) if p.get("name") == name and p.get("id")), None)
            project_id = again.get("id") if again else None
        if not project_id:
            raise ProjectError(f"Qwen created project {name!r} but returned no id")
        log.info("created Qwen project %r (%s)", name, project_id)
        self._inspected.add(str(project_id))
        return str(project_id)

    async def _inspect(self, project: dict[str, Any], transport: Transport, token: str | None) -> None:
        """Warn once per project that carries an instruction or files: Qwen applies them to every chat."""
        project_id = str(project.get("id", ""))
        if project_id and project.get("name"):
            self._names.setdefault(project_id, str(project["name"]))
        if not project_id or project_id in self._inspected:
            return
        self._inspected.add(project_id)
        reasons = []
        if str(project.get("custom_instruction") or "").strip():
            reasons.append("an instruction")
        answer = await transport.fetch_json(f"/api/v2/projects/{project_id}/files", method="GET", token=token)
        data = answer.get("data") if answer.get("success") is not False else None
        files = data.get("files") if isinstance(data, dict) else data
        if isinstance(files, list) and files:
            reasons.append(f"{len(files)} file(s)")
        if reasons:
            self._warning = (
                f"Qwen project {project.get('name') or project_id!r} has {' and '.join(reasons)}; "
                "Qwen applies them to every chat in it"
            )
            log.warning(self._warning)

    async def details(self, project_id: str, transport: Transport, *, token: str | None,
                      max_age: float = DETAILS_SECONDS) -> ProjectDetails:
        """The project's instruction and file count, for routes that must carry them themselves (Qwen Code).

        Cached ``max_age`` seconds; when a later read fails the last answer is kept.
        """
        cached = self._details.get(project_id)
        if cached is not None and self._clock() - cached[1] < max_age:
            return cached[0]
        try:
            answer = await transport.fetch_json(f"/api/v2/projects/{project_id}", method="GET", token=token)
            if answer.get("success") is False:
                raise _failure(answer, "read the Qwen project")
            data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
            listing = await transport.fetch_json(f"/api/v2/projects/{project_id}/files", method="GET", token=token)
            files = listing.get("data") if listing.get("success") is not False else None
            files = files.get("files") if isinstance(files, dict) else files
        except QwenError as exc:
            if cached is None:
                raise
            log.info("could not read Qwen project %s again (%s); using what was read before", project_id, exc.message)
            return cached[0]
        details = ProjectDetails(str(data.get("custom_instruction") or ""), len(files) if isinstance(files, list) else 0,
                                 _listing(files))
        self._details[project_id] = (details, self._clock())
        return details

    async def set_instruction(self, project_id: str, instruction: str, transport: Transport, *, token: str | None) -> None:
        """Give a project its instruction, as the site's own dialog does (FE 0.3.65: ``PUT /projects/{id}``)."""
        answer = await transport.fetch_json(f"/api/v2/projects/{project_id}", {"custom_instruction": instruction},
                                            method="PUT", token=token)
        data = answer.get("data")
        if answer.get("success") is False or not (isinstance(data, dict) and data.get("status")):
            raise _failure(answer, "set the instruction of the Qwen project")
        self._details.pop(project_id, None)

    def last_details(self, name: str) -> ProjectDetails | None:
        """What was read last of project ``name``, however old; nothing is asked."""
        cached = self._details.get(self.id_of(name) or "")
        return cached[0] if cached is not None else None

    def forget_default(self) -> None:
        """The default project setting changed: ``/health`` must not show the old default's id."""
        self._default_id = None

    def id_of(self, name: str) -> str | None:
        """The id this registry resolved for project ``name``, or None."""
        return next((pid for pid, known in self._names.items() if known == name), None)

    def known(self) -> list[dict[str, Any]]:
        """The projects requests used since the start, most recent first: ``{name, id, source, last_used}``."""
        return sorted((dict(p) for p in self._known.values()), key=lambda p: p["last_used"], reverse=True)

    def health(self) -> dict:
        """``/health.project``: ``{name, id, warning, last}``."""
        from .settings import get_settings

        settings = get_settings()
        return {
            "name": settings.project,
            "id": settings.project_id or self._default_id,
            "warning": self._warning,
            "last": dict(self._last) if self._last else None,
        }


PROJECTS = ProjectRegistry()
