"""The added Qwen accounts: ``~/.qwen-proxy/accounts.json`` and which Qwen login each one is.

Public API: DEFAULT, BROWSER, CODE, BrowserAccount, CodeAccount, Group, Accounts, accounts_path, account_dir, made_for,
is_account_id, new_id, load, load_groups, unreadable, BUSY_WAITS, save, changing, configured, known_login, verified, mark_unverified, check_login,
note_default_login, logins_version, same_as.

The file has two lists, ``browser`` and ``code``, and never a token, password or email. Today's login is the
``default`` account: it is not in the file, and keeps the identity it always had (None, or its API key's hash).
Every added account has a generated id that never changes; its label is for people. A third list, ``groups``, says which
accounts a project may use, in which order: what a project sends stays inside its group.

An added account is one Qwen login for good. The first login seen for it is kept as a fingerprint in
``accounts/<id>/login.json``; another login, or one that another account has, is refused (:func:`check_login`).

The file can be edited by hand, so a path in it is never proof of whose files are there: :func:`load` refuses paths that
reach another account's files, and only :func:`made_for` says what may be deleted.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, fields, replace
from difflib import get_close_matches
from pathlib import Path
from typing import Any, ClassVar

from .errors import AccountDisabled, AccountsUnreadable, ConfigError, SameLogin, TransportError, UnknownAccount, WrongLogin
from .settings import config_dir, get_settings

__all__ = [
    "DEFAULT", "BROWSER", "CODE", "BrowserAccount", "CodeAccount", "Group", "Accounts", "accounts_path", "account_dir",
    "made_for", "is_account_id", "new_id", "load", "load_groups", "unreadable", "BUSY_WAITS", "save", "changing", "configured", "known_login", "verified", "confirmed_login",
    "mark_unverified", "check_login", "note_default_login", "logins_version", "same_as",
]

log = logging.getLogger(__name__)

DEFAULT = "default"
BROWSER = "browser"
CODE = "code"
_VERSION = 1
_ID = re.compile(r"(browser|code)-[0-9a-f]{12}")
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,38}[A-Za-z0-9._-])?")  # an HTTP header value; no @: not an email
# Files of our own in the config folder that a path must not name.
_OURS = frozenset({"accounts.json", "accounts.json.lock", "chats.json", "chats.json.lock", "code_credentials.json.lock", "config.env",
                   "mcp.json", "relogin_state.json", "sends.db", "sends.db-journal", "sends.db.lock"})
_OWN_FILES = ("login.json", "relogin_state.json")  # in each account's folder
_LOCK_WAIT = 10.0
_LOGINS_WAIT = 2.0  # it is held for a few file reads


@dataclass(frozen=True)
class BrowserAccount:
    """A chat.qwen.ai login in a Chrome of its own. ``profile`` is relative to the config folder, unless
    ``custom_path``: the person chose the folder."""

    id: str
    label: str
    profile: str
    port: int
    enabled: bool = True
    custom_path: bool = False

    kind: ClassVar[str] = BROWSER

    @property
    def path(self) -> Path:
        return config_dir() / self.profile


@dataclass(frozen=True)
class CodeAccount:
    """A Qwen Code login. ``browser`` is the id of the browser account with the same Qwen login, whose weekly limit
    and projects it then uses."""

    id: str
    label: str
    credentials: str
    browser: str | None = None
    enabled: bool = True
    custom_path: bool = False

    kind: ClassVar[str] = CODE

    @property
    def path(self) -> Path:
        return config_dir() / self.credentials


Account = BrowserAccount | CodeAccount


@dataclass(frozen=True)
class Group:
    """Accounts that may stand in for each other, by id (``default``: the default account of that list), the first to be
    used first, and the projects that use them. ``other_projects``: also every project that is in no group, and requests
    without one."""

    name: str
    browser: tuple[str, ...] = ()
    code: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    other_projects: bool = False

    def without(self, account_id: str, kind: str | None = None) -> Group:
        """The group when ``account_id`` left it (``kind``: only that list)."""
        return replace(self, **{name: tuple(i for i in getattr(self, name) if i != account_id)
                                for name in (BROWSER, CODE) if kind in (None, name)})


@dataclass(frozen=True)
class Accounts:
    browser: tuple[BrowserAccount, ...] = ()
    code: tuple[CodeAccount, ...] = ()
    groups: tuple[Group, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict, repr=False)
    """Fields of the file this version does not know: written back as they are, never shown."""

    def group(self, name: str) -> Group | None:
        wanted = name.strip().casefold()
        return next((g for g in self.groups if g.name.casefold() == wanted), None)

    def group_of(self, project: str | None) -> Group | None:
        """The group that lists ``project`` (any case)."""
        wanted = (project or "").casefold()
        return next((g for g in self.groups if wanted and wanted in [p.casefold() for p in g.projects]), None)

    @property
    def rest(self) -> Group | None:
        """The group for every other project."""
        return next((g for g in self.groups if g.other_projects), None)

    def __iter__(self) -> Iterator[Account]:
        yield from self.browser
        yield from self.code

    def __bool__(self) -> bool:
        return bool(self.browser or self.code)

    def find(self, name: str) -> Account | None:
        """The account with this id or label (any case); disabled ones too."""
        wanted = name.strip().casefold()
        return next((a for a in self if wanted in (a.id, a.label.casefold())), None)

    def enabled(self, name: str) -> Account:
        """:meth:`find` for a request: UnknownAccount or AccountDisabled instead of an account it cannot use."""
        account = self.find(name)
        if account is None:
            raise UnknownAccount(f"no account {name.strip()[:60]!r}; `qwen-proxy accounts list` shows them")
        if not account.enabled:
            raise AccountDisabled(f"account {account.label} is disabled; switch it on on the dashboard's Accounts page, or with "
                                  f"`qwen-proxy accounts enable {account.id}`")
        return account


def outside(group: Group, owners: Iterable[str | None], key: str | None = None) -> int:
    """How many of these chats (their recorded accounts) are not on a browser account of ``group``. The default account's are
    recorded under None or, with ``key``, that identity of QWEN_API_KEY; chats of a caller's own key belong to nobody here."""
    ids = (DEFAULT if owner in (None, key) else owner for owner in owners)
    return sum(i not in group.browser for i in ids if i == DEFAULT or is_account_id(i))


def accounts_path() -> Path:
    return config_dir() / "accounts.json"


def account_dir(account_id: str) -> Path:
    """The proxy's own files of one account: its login, its state and, unless chosen otherwise, its profile."""
    return config_dir() / "accounts" / account_id


def made_for(account: Account) -> Path | None:
    """The profile folder or credentials file the proxy itself made for ``account``: the only one it may delete. None
    when the account uses another path, or a link leads somewhere else."""
    name = "browser-profile" if account.kind == BROWSER else "credentials.json"
    own = account_dir(account.id) / name
    real = os.path.normcase(config_dir().resolve() / "accounts" / account.id / name).casefold()
    return own if not account.custom_path and _same(account.path) == _same(own) == real else None


def is_account_id(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def new_id(kind: str) -> str:
    return f"{kind}-{secrets.token_hex(6)}"


# ---------------------------------------------------------------------------
# Validation


def _same(path: Path) -> str:
    """One spelling per file: links resolved, and any case, as macOS and Windows find a file by any."""
    try:
        return os.path.normcase(path.resolve()).casefold()
    except (OSError, RuntimeError) as exc:  # a link that leads to itself
        raise ConfigError(f"{path}: cannot be resolved ({type(exc).__name__})") from None


def _within(inner: str, outer: str) -> bool:
    return inner == outer or inner.startswith(outer.rstrip(os.sep) + os.sep)


def _entry(kind: type[Account], raw: Any, where: str) -> Account:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: must be an object")
    known = {f.name: f for f in fields(kind)}
    unknown = sorted(set(raw) - set(known))
    if unknown:
        # The name only: the value may be a secret someone put here.
        raise ConfigError(f"{where}: unknown field {str(unknown[0])[:40]!r}")
    values: dict[str, Any] = {}
    for name in known:
        if name not in raw:
            if name in ("enabled", "custom_path", "browser"):
                continue
            raise ConfigError(f"{where}: {name} is missing")
        value = raw[name]
        expected = bool if name in ("enabled", "custom_path") else int if name == "port" else str
        if type(value) is not expected and not (name == "browser" and value is None):
            words = {bool: "true or false", int: "a number", str: "text"}
            raise ConfigError(f"{where}: {name} must be {words[expected]}")
        values[name] = value
    return kind(**values)


def _check_place(account: Account, where: str) -> None:
    """The account's path must not reach the folder of another account, a removed one's included, or its own records."""
    name = "profile" if account.kind == BROWSER else "credentials"
    root, own, path = _same(config_dir() / "accounts"), _same(account_dir(account.id)), _same(account.path)
    if own != root + os.sep + account.id:
        raise ConfigError(f"{where}: {account_dir(account.id)} is a link to another place")
    if _within(root, path):
        raise ConfigError(f"{where}: {name} {account.path} holds the files of every account")
    if _within(path, root) and not _within(path, own):
        raise ConfigError(f"{where}: {name} {account.path} is in another account's folder")
    if path == own or path in [_same(account_dir(account.id) / file) for file in _OWN_FILES]:
        raise ConfigError(f"{where}: {name} {account.path} is where qwen-proxy keeps its own files of this account")


def _check_path(account: Account, where: str) -> None:
    given = account.profile if account.kind == BROWSER else account.credentials
    name = "profile" if account.kind == BROWSER else "credentials"
    if not given.strip() or any(ord(c) < 32 for c in given):
        raise ConfigError(f"{where}: {name} is not a path")
    path, home = Path(given), config_dir().resolve()
    if account.custom_path:
        if not path.is_absolute():
            raise ConfigError(f"{where}: a chosen {name} path must be a full path")
        return
    inside = account.path.resolve()
    if path.is_absolute() or not inside.is_relative_to(home) or inside == home:
        raise ConfigError(f"{where}: {name} {given!r} is outside {home}; add the account with "
                          f"`qwen-proxy accounts add {account.kind} LABEL --{name} PATH` to use a folder of your own")


def _taken_paths() -> dict[str, str]:
    """Paths no added account may use, and whose they are."""
    from .cdp import profile_path
    from .code.auth import credentials_path

    taken = {_same(config_dir() / name): "a file of qwen-proxy" for name in _OURS}
    # Sharing a login file would race the rotating refresh token.
    taken[_same(credentials_path())] = "the default Qwen Code login"
    taken[_same(Path.home() / ".qwen" / "subscription_credentials.json")] = "Qwen Code's own login"
    with contextlib.suppress(TransportError):  # a bad QWEN_BROWSER_PROFILE: its own error comes when it is used
        taken[_same(profile_path(get_settings().browser_profile))] = "the default account's profile"
    return taken


def _check(accounts: Accounts) -> None:
    """ConfigError unless every account is usable and nothing is shared between two of them."""
    from .cdp import DEFAULT_PORT

    ids: set[str] = set()
    labels: dict[str, str] = {}
    ports: dict[int, str] = {}
    paths = _taken_paths() if accounts else {}
    for account in accounts:
        where = f"{account.kind} account {account.label[:40]!r}"
        if not is_account_id(account.id) or not account.id.startswith(account.kind + "-"):
            raise ConfigError(f"{where}: bad id {account.id[:40]!r}")
        if account.id in ids:
            raise ConfigError(f"{where}: id {account.id} is used twice")
        ids.add(account.id)
        folded = account.label.casefold()
        if not _LABEL.fullmatch(account.label) or folded == DEFAULT or is_account_id(folded):
            raise ConfigError(f"{where}: a label has 1-40 letters, digits, spaces, '.', '_' or '-', starts with a "
                              f"letter or digit, and is not {DEFAULT!r} or shaped like an id")
        if folded in labels:
            raise ConfigError(f"{where}: {labels[folded]} already has this label")
        labels[folded] = where
        _check_path(account, where)
        _check_place(account, where)
        path = _same(account.path)
        if path in paths:
            raise ConfigError(f"{where}: {account.path} is {paths[path]}")
        for other, whose in paths.items():
            if _within(path, other) or _within(other, path):
                raise ConfigError(f"{where}: {account.path} overlaps {other}, which is {whose}")
        paths[path] = f"already used by {account.label}"
        if account.kind == BROWSER:
            if account.port == DEFAULT_PORT:
                raise ConfigError(f"{where}: port {DEFAULT_PORT} is the default account's Chrome")
            if not 1024 <= account.port <= 65535:
                raise ConfigError(f"{where}: port must be from 1024 to 65535")
            if account.port in ports:
                raise ConfigError(f"{where}: port {account.port} is already used by {ports[account.port]}")
            ports[account.port] = account.label
    for account in accounts.code:
        if account.browser is not None and not any(b.id == account.browser for b in accounts.browser):
            raise ConfigError(f"code account {account.label!r}: no browser account {account.browser[:40]!r}")
    _check_groups(accounts)


def _check_groups(accounts: Accounts) -> None:
    """ConfigError unless each account and each project is in one group at most: that is what keeps them apart."""
    from .projects import check_project_name

    names: set[str] = set()
    owners: dict[tuple[str, str], str] = {}
    projects: dict[str, str] = {}
    rest: str | None = None
    for group in accounts.groups:
        where, folded = f"group {group.name[:40]!r}", group.name.casefold()
        if not _LABEL.fullmatch(group.name) or folded == DEFAULT or is_account_id(folded):
            raise ConfigError(f"{where}: a name has 1-40 letters, digits, spaces, '.', '_' or '-', starts with a letter or "
                              f"digit, and is not {DEFAULT!r} or shaped like an id")
        if folded in names:
            raise ConfigError(f"{where}: two groups have this name")
        names.add(folded)
        for kind in (BROWSER, CODE):
            for account_id in getattr(group, kind):
                known = {a.id: a.label for a in getattr(accounts, kind)} | {DEFAULT: DEFAULT}
                if account_id not in known:
                    raise ConfigError(f"{where}: no {kind} account {account_id[:40]!r}")
                if (kind, account_id) in owners:
                    raise ConfigError(f"{where}: {kind} account {known[account_id]} is already in group "
                                      f"{owners[kind, account_id]}; an account is in one group at most")
                owners[kind, account_id] = group.name
        for project in group.projects:
            try:
                check_project_name(project)
            except ValueError as exc:
                raise ConfigError(f"{where}: {exc}") from None
            if project.casefold() in projects:
                raise ConfigError(f"{where}: project {project} is already in group {projects[project.casefold()]}")
            projects[project.casefold()] = group.name
        if group.other_projects:
            if rest is not None:
                raise ConfigError(f"{where}: group {rest} already takes the other projects")
            rest = group.name
    # One login, or used as one: the default Qwen Code login has the default account's weekly limit and projects.
    for code, browser in [(DEFAULT, DEFAULT), *((c.id, c.browser) for c in accounts.code if c.browser is not None)]:
        mine, theirs = owners.get((CODE, code)), owners.get((BROWSER, browser))
        if mine is not None and theirs is not None and mine != theirs:
            label = next((c.label for c in accounts.code if c.id == code), "the default account")
            raise ConfigError(f"Qwen Code account {label} is in group {mine} and its browser account in group {theirs}: they "
                              "are one Qwen login and belong in one group")


# ---------------------------------------------------------------------------
# The file

_cache: tuple[tuple[str, int, int], Accounts] | None = None
_had_groups: str | None = None  # the path of the file as this process last read it, when it had groups
_was_there: str | None = None  # the path of a file that this process has seen
_warned: str | None = None


BUSY_WAITS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.3)


class _GroupsUnknown(ConfigError):
    """The file cannot be used, and nobody can say that it has no groups: no request may be sent to the default account
    because of that. Everything is this unless :func:`_parse` found an orderly file without groups."""


class _Busy(_GroupsUnknown):
    """The file could not be opened: on Windows that lasts a moment while another process replaces it."""


def load() -> Accounts:
    """The accounts, read again whenever the file changed (no file = none). ConfigError on a file that cannot be
    used as a whole: a part of it could send a request to the wrong account. A file that is just being replaced is tried
    again for :data:`BUSY_WAITS`, but not on the event loop: a request does that itself (``AccountsUnreadable.busy``)."""
    for pause in BUSY_WAITS:
        try:
            return _load()
        except _Busy:
            if _on_a_loop():
                raise
        time.sleep(pause)
    return _load()


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def unreadable(what: str, exc: ConfigError) -> AccountsUnreadable:
    error = AccountsUnreadable(f"{what}: {exc}")
    error.busy = isinstance(exc, _Busy)
    return error


def _load() -> Accounts:
    global _cache, _had_groups, _was_there
    path = accounts_path()
    try:
        stat = path.stat()
        _was_there = str(path)
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        cached = _cache  # check_login runs in threads
        if cached is not None and cached[0] == key:
            return cached[1]
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        if _had_groups == str(path):
            raise _GroupsUnknown(f"{path}: is gone, and it had account groups; put it back, or restart qwen-proxy to go on "
                                 "without groups") from None
        return Accounts()
    except (OSError, UnicodeDecodeError) as exc:
        kind = _Busy if isinstance(exc, PermissionError) else _GroupsUnknown
        raise kind(f"{path}: cannot be read ({type(exc).__name__})") from None
    if not text.strip():
        raise _GroupsUnknown(f"{path}: is empty; delete it to go on without added accounts")
    try:
        accounts = _parse(json.loads(text, object_pairs_hook=_once))
    except ConfigError as exc:
        raise type(exc)(f"{path}: {exc}") from None
    except (ValueError, RecursionError) as exc:
        raise _GroupsUnknown(f"{path}: invalid JSON ({exc})") from None
    _cache = key, accounts
    _had_groups = str(path) if accounts.groups else None
    return accounts


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON keeps the last of two fields with one name: the first, a group or its projects, would be gone unseen."""
    found = dict(pairs)
    if len(found) != len(pairs):
        names = [name for name, _ in pairs]
        raise _GroupsUnknown(f"the field {next(n for n in names if names.count(n) > 1)[:40]!r} is there twice")
    return found


def load_groups() -> Accounts:
    """:func:`load` for a request that names no account. A file that cannot be used counts as no accounts, as in
    :func:`configured`, only when it surely has no groups; else AccountsUnreadable: the default account may be outside
    the group of the request's project."""
    try:
        return load()
    except _GroupsUnknown as exc:
        raise unreadable("the account groups cannot be used", exc) from None
    except ConfigError:
        return Accounts()


_FIELDS = ("version", BROWSER, CODE, "groups")


def _meant(name: str, value: Any) -> str | None:
    """The known field an unknown one looks like: by its name, or groups by what they hold."""
    plain = re.sub(r"[^a-z]", "", name.casefold())
    if "group" in plain or '"projects":' in json.dumps(value) or '"other_projects":' in json.dumps(value):
        return "groups"
    return next(iter(get_close_matches(plain, _FIELDS, 1, 0.7)), None)


def _parse(doc: Any) -> Accounts:
    if not isinstance(doc, dict) or doc.get("version") != _VERSION:
        raise _GroupsUnknown(f'needs an object with "version": {_VERSION}')
    extra = {name: doc[name] for name in doc if name not in _FIELDS}
    for name, value in extra.items():
        if (meant := _meant(name, value)) is not None:
            raise _GroupsUnknown(f"unknown field {name[:40]!r}; did you mean {meant!r}?")
    if doc.get("groups", []) != []:
        try:
            return _accounts(doc, extra)
        except ConfigError as exc:
            raise _GroupsUnknown(str(exc)) from None
    return _accounts(doc, extra)


def _accounts(doc: dict[str, Any], extra: dict[str, Any]) -> Accounts:
    lists: dict[str, tuple[Any, ...]] = {}
    for name, kind in ((BROWSER, BrowserAccount), (CODE, CodeAccount)):
        raw = doc.get(name, [])
        if not isinstance(raw, list):
            raise ConfigError(f"{name!r} must be a list")
        lists[name] = tuple(_entry(kind, item, f"{name} account {i}") for i, item in enumerate(raw, 1))
    raw = doc.get("groups", [])
    if not isinstance(raw, list):
        raise ConfigError("'groups' must be a list")
    accounts = Accounts(**lists, groups=tuple(_group(item, f"group {i}") for i, item in enumerate(raw, 1)), extra=extra)
    _check(accounts)
    return accounts


def _group(raw: Any, where: str) -> Group:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: must be an object")
    unknown = sorted(set(raw) - {f.name for f in fields(Group)})
    if unknown:
        raise ConfigError(f"{where}: unknown field {str(unknown[0])[:40]!r}")
    if not isinstance(raw.get("name"), str):
        raise ConfigError(f"{where}: name is missing" if "name" not in raw else f"{where}: name must be text")
    if not isinstance(raw.get("other_projects", False), bool):
        raise ConfigError(f"{where}: other_projects must be true or false")
    values: dict[str, Any] = {name: raw[name] for name in ("name", "other_projects") if name in raw}
    for name in (BROWSER, CODE, "projects"):
        items = raw.get(name, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ConfigError(f"{where}: {name} must be a list of texts")
        values[name] = tuple(items)
    return Group(**values)


def save(accounts: Accounts) -> None:
    """Write the file (atomic, readable by its owner only), after the same checks as :func:`load`."""
    from .settings_store import _write_atomic

    global _cache
    _check(accounts)
    doc = {"version": _VERSION, **{
        name: [{f.name: getattr(a, f.name) for f in fields(a)} for a in getattr(accounts, name)] for name in (BROWSER, CODE)
    }}
    if accounts.groups:  # an older qwen-proxy refuses a file with this field
        doc["groups"] = [{f.name: getattr(g, f.name) for f in fields(g)} for g in accounts.groups]
    doc |= accounts.extra
    _write_atomic(accounts_path(), json.dumps(doc, indent=2) + "\n")
    _cache = None


@contextlib.contextmanager
def _locked(path: Path, wait: float, busy: str) -> Iterator[None]:
    """An OS lock (``code.auth``), which the system drops when its holder dies. The lock file stays."""
    from .code.auth import _try_lock, _unlock

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise ConfigError(f"{path}: cannot be locked ({type(exc).__name__})") from None
    try:
        deadline = time.monotonic() + wait
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise ConfigError(busy)
            time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def changing() -> Iterator[None]:
    """Hold this around :func:`load`, the change and :func:`save`, and never while a person is waited for: without it
    two commands at once lose one change. ConfigError when another process keeps it for :data:`_LOCK_WAIT`."""
    global _cache
    path = accounts_path()
    with _locked(path.with_name(path.name + ".lock"), _LOCK_WAIT,
                 f"another `qwen-proxy accounts` command is changing {path}; nothing was changed, try again"):
        _cache = None
        yield


def ever() -> bool:
    """Whether there is an accounts.json or was one while this process runs: what it logged may name an account."""
    path = accounts_path()
    return _was_there == str(path) or path.exists()


def configured() -> bool:
    """Whether any account was added. A file that cannot be used counts as none here (logged once per problem): it
    must not stop the default account."""
    global _warned
    try:
        found = bool(load())
    except ConfigError as exc:
        if isinstance(exc, _Busy) and _cache is not None:
            return bool(_cache[1])  # as it was a moment ago
        if str(exc) != _warned:
            _warned = str(exc)
            log.error("the added accounts are off: %s", exc)
        return False
    _warned = None
    return found


# ---------------------------------------------------------------------------
# Which Qwen login an account is

_logins = 0


def logins_version() -> int:
    """Changes whenever this process learns which login an account is, so an earlier check is made again."""
    return _logins


def _fingerprint(account_id: str, email: str) -> str:
    return hashlib.sha256(f"{account_id}\0{email.strip().lower()}".encode()).hexdigest()


def same_as(email: str) -> str | None:
    """The label of the added browser account whose login ``email`` is: the default account is not refused for that."""
    for account in load().browser:
        with contextlib.suppress(ConfigError):
            if known_login(account.id) == _fingerprint(account.id, email):
                return account.label
    return None


def _login_file(account_id: str) -> Path:
    return account_dir(account_id) / "login.json"


def _logins_locked() -> contextlib.AbstractContextManager[None]:
    """For reading and writing login.json files together: the server and the command line both do. It waits with
    time.sleep, so the server takes it in a thread."""
    return _locked(config_dir() / "accounts" / "logins.lock", _LOGINS_WAIT,
                   "another qwen-proxy is checking a login; try again")


def _login_record(account_id: str) -> tuple[str | None, bool]:
    """``(fingerprint, unverified)``. ConfigError when the file is damaged: taking the next login that comes for the
    account's own would undo the check."""
    path = _login_file(account_id)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        login, unverified = record["login"], record.get("unverified") is True
    except FileNotFoundError:
        return None, False
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ConfigError(f"{path}: cannot be read ({type(exc).__name__})") from None
    if not (isinstance(login, str) and login) and not (login is None and unverified):
        raise ConfigError(f"{path}: holds no login")
    return login, unverified


def known_login(account_id: str) -> str | None:
    """The fingerprint of the account's Qwen login, or None before it was first seen. ConfigError on a damaged file."""
    return _login_record(account_id)[0]


def verified(account_id: str) -> bool:
    """Whether the login the account has now was compared with the others (:func:`check_login`)."""
    return confirmed_login(account_id) is not None


def confirmed_login(account_id: str) -> str | None:
    """The fingerprint only when verified, in one read even if another process is signing in."""
    try:
        login, unverified = _login_record(account_id)
    except ConfigError:
        return None
    return None if unverified else login


def mark_unverified(account_id: str) -> None:
    """A new login goes into the account's credentials: :func:`check_login` has yet to see whose. What the account's
    login was is kept. ConfigError when that is damaged or cannot be written."""
    with _logins_locked():
        login, unverified = _login_record(account_id)
        if unverified:
            return
        try:
            _keep_login(account_id, login, unverified=True)
        except OSError as exc:
            raise ConfigError(f"{_login_file(account_id)}: cannot be written ({type(exc).__name__})") from None


def _keep_login(account_id: str, login: str | None, *, unverified: bool = False) -> None:
    from .settings_store import _write_atomic

    global _logins
    folder = account_dir(account_id)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_atomic(_login_file(account_id), json.dumps({"login": login} | ({"unverified": True} if unverified else {})) + "\n")
    _logins += 1


def note_default_login(email: str) -> int:
    """The default account may change its login at any time; it is only remembered, for the others' checks. Returns the
    :func:`logins_version` this left."""
    login = _fingerprint(DEFAULT, email)
    try:
        with _logins_locked():
            with contextlib.suppress(ConfigError):
                if known_login(DEFAULT) == login:
                    return _logins
            _keep_login(DEFAULT, login)
            return _logins
    except (OSError, ConfigError) as exc:
        log.warning("could not remember which login the default account has: %s",
                    exc if isinstance(exc, ConfigError) else type(exc).__name__)
        return _logins


def check_login(account: Account, email: str) -> int:
    """``email`` is signed in where ``account`` works: WrongLogin unless it is this account's login and no other's, and
    the same as the account linked to it, whichever of the two was seen first. The first login seen becomes the
    account's. No message names a login. Returns the :func:`logins_version` it was checked against: one read later may
    count a login this check did not see."""
    try:
        with _logins_locked():
            _check_login(account, email)
            return _logins
    except ConfigError as exc:
        raise AccountsUnreadable(f"account {account.label}: its login cannot be checked: {exc}") from None


def _check_login(account: Account, email: str) -> None:
    try:
        mine, unverified = _login_record(account.id)
    except ConfigError as exc:
        raise WrongLogin(f"account {account.label}: {exc}; its login cannot be checked") from None
    if mine is not None and mine != _fingerprint(account.id, email):
        raise WrongLogin(f"account {account.label} is signed in with a different Qwen login than before. Sign in with "
                         f"its own again (on the dashboard's Accounts page, or `qwen-proxy accounts login {account.id}`), or add another "
                         "account for this one")
    try:
        known = load()
    except ConfigError as exc:
        raise AccountsUnreadable(f"account {account.label}: its login cannot be compared with the others': {exc}") from None
    others = [a.id for a in known if a.kind == account.kind and a.id != account.id]
    # A browser's default login is known once it was seen; the default Qwen Code login never tells who it is.
    for other in [DEFAULT, *others] if account.kind == BROWSER else others:
        try:
            taken = known_login(other)
        except ConfigError as exc:
            log.warning("account %s cannot be compared with %s: %s", account.label, other, exc)
            continue
        if taken == _fingerprint(other, email):
            named = known.find(other)
            whose = named.label if named else "the default account"
            raise SameLogin(f"account {account.label} is signed in with the same Qwen login as {whose}; every account needs a "
                            "login of its own", other=whose)
    if account.kind == CODE and account.browser is not None:
        try:
            linked = known_login(account.browser)
        except ConfigError as exc:  # it would use that account's weekly limit and projects
            raise WrongLogin(f"account {account.label} cannot be compared with its linked browser account: {exc}") from None
        if linked is not None and linked != _fingerprint(account.browser, email):
            raise WrongLogin(f"account {account.label} is signed in with a different Qwen login than its linked "
                             "browser account; remove the one with the wrong login and add it again",
                             other=next((b.label for b in known.browser if b.id == account.browser), None))
    for code in known.code if account.kind == BROWSER else ():
        if code.browser != account.id:
            continue
        try:
            linked = known_login(code.id)
        except ConfigError as exc:  # that account is refused itself
            log.warning("account %s cannot be compared with %s: %s", account.label, code.label, exc)
            continue
        if linked is not None and linked != _fingerprint(code.id, email):
            raise WrongLogin(f"account {account.label} is signed in with a different Qwen login than the linked Qwen "
                             f"Code account {code.label}; remove the one with the wrong login and add it again", other=code.label)
    if mine is None or unverified:
        try:
            _keep_login(account.id, _fingerprint(account.id, email))
        except OSError as exc:
            raise AccountsUnreadable(f"account {account.label}: cannot remember its login ({type(exc).__name__})") from None
