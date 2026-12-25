"""Changes of accounts.json that the command line and the dashboard both make: accounts, groups, labels, on and off.

Public API: Missing, Refused, NotOurs, change, account_named, edited, with_account, add_browser, add_code, taking_over, removed,
forget_login, delete_profile, foreign_file, keep_reason, port_free, group_named, with_group, without_group, lists_of, notes, chats_said.

:func:`change` holds the file's lock around reading, the edit and saving, so it blocks: on the server it runs in a thread. The
rules themselves are ``accounts.save``'s. A running server reads the file again at the next request, so nothing here needs a
restart.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import accounts
from .accounts import BROWSER, CODE, DEFAULT, Account, Accounts, BrowserAccount, CodeAccount, Group
from .errors import ConfigError

__all__ = [
    "Missing", "Refused", "NotOurs", "change", "account_named", "edited", "with_account", "add_browser", "add_code", "taking_over",
    "removed", "forget_login", "delete_profile", "foreign_file", "keep_reason", "port_free", "group_named", "with_group",
    "without_group", "lists_of", "notes", "chats_said",
]

_NAMED = 3  # projects a note names one by one
_FIRST_PORT, _PORTS = 9223, 100  # 9222 is the default account's Chrome
_DELETE_WAITS = (0.2, 0.5, 1.0, 2.0)  # a Chrome that just ended can hold its files a moment longer
_MAIN = "main"  # the group made for the first account that takes over


class Missing(ConfigError):
    """There is no account or group of that name."""


class Refused(ConfigError):
    """What the file would hold breaks a rule (``accounts._check``)."""


class NotOurs(ConfigError):
    """A file or folder that qwen-proxy did not make is in the way: it is never overwritten or deleted."""


def change(edit: Callable[[Accounts], Accounts]) -> tuple[Accounts, Accounts]:
    """Save what ``edit`` makes of the accounts; returns them as they were and as they are. A ConfigError, and nothing
    changed, when the file is locked or cannot be used, or ``edit`` or the rules refuse."""
    with accounts.changing():
        before = accounts.load()
        after = edit(before)
        try:
            accounts.save(after)
        except ConfigError as exc:
            raise Refused(str(exc)) from None
    return before, after


def account_named(known: Accounts, name: str) -> Account:
    account = known.find(name)
    if account is None:
        raise Missing(f"no account {name!r} (qwen-proxy accounts list)")
    return account


def with_account(known: Accounts, account_id: str, changed: Account | None) -> Accounts:
    """``known`` with one account replaced, or left out (None), of its group too."""
    def swap(items: tuple) -> tuple:
        return tuple(changed if a.id == account_id else a for a in items if changed is not None or a.id != account_id)

    groups = known.groups if changed is not None else tuple(g.without(account_id) for g in known.groups)
    return replace(known, browser=swap(known.browser), code=swap(known.code), groups=groups)


def edited(known: Accounts, account_id: str, **fields: Any) -> Accounts:
    """``known`` with other ``fields`` (label, enabled) of the account with this id."""
    account = next((a for a in known if a.id == account_id), None)
    if account is None:
        raise Missing(f"no account {account_id!r} (qwen-proxy accounts list)")
    return with_account(known, account_id, replace(account, **fields))


# ---------------------------------------------------------------------------
# Adding and removing an account


def port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
    except OSError:
        return False
    return True


def _own_port(known: Accounts) -> int:
    from .settings import get_settings

    taken = {b.port for b in known.browser} | {get_settings().port}
    for port in range(_FIRST_PORT, _FIRST_PORT + _PORTS):
        if port not in taken and port_free("127.0.0.1", port):
            return port
    raise ConfigError(f"ports {_FIRST_PORT}-{_FIRST_PORT + _PORTS - 1} are all in use; pass --port")


def _chosen_path(given: str) -> str:
    return str(Path(given).expanduser().absolute())


def _add(make: Callable[[Accounts], Account], take_over: bool) -> tuple[Accounts, Accounts, Account]:
    made: list[Account] = []

    def edit(known: Accounts) -> Accounts:
        account = make(known)
        made.append(account)
        accounts.account_dir(account.id).mkdir(mode=0o700, parents=True, exist_ok=True)  # before the save: it can fail
        known = replace(known, **{account.kind: (*getattr(known, account.kind), account)})
        return taking_over(known, account.id) if take_over else known

    try:
        before, after = change(edit)
    except (ConfigError, OSError):
        for account in made:
            with contextlib.suppress(OSError):
                accounts.account_dir(account.id).rmdir()
        raise
    return before, after, made[0]


def add_browser(label: str, *, profile: str | None = None, port: int | None = None,
                take_over: bool = False) -> tuple[Accounts, Accounts, Account]:
    """A new browser account; the accounts before and after, and it. ``profile``: a folder of the person's own instead of a new
    one, ``port``: its DevTools port instead of a free one, ``take_over``: :func:`taking_over`."""
    account_id = accounts.new_id(BROWSER)
    return _add(lambda known: BrowserAccount(
        account_id, label, _chosen_path(profile) if profile else f"accounts/{account_id}/browser-profile",
        port if port is not None else _own_port(known), custom_path=bool(profile)), take_over)


def add_code(label: str, *, credentials: str | None = None, link: str | None = None,
             take_over: bool = False) -> tuple[Accounts, Accounts, Account]:
    """:func:`add_browser` for a Qwen Code account. ``link``: id or label of the browser account with the same Qwen login."""
    account_id = accounts.new_id(CODE)

    def make(known: Accounts) -> CodeAccount:
        linked = known.find(link) if link else None
        if link and (linked is None or linked.kind != BROWSER):
            raise Missing(f"no browser account {link!r} (qwen-proxy accounts list)")
        account = CodeAccount(account_id, label, _chosen_path(credentials) if credentials else f"accounts/{account_id}/credentials.json",
                              linked.id if linked else None, custom_path=bool(credentials))
        if problem := foreign_file(account):
            raise NotOurs(problem)
        return account

    return _add(make, take_over)


def taking_over(known: Accounts, account_id: str) -> Accounts:
    """``known`` with the account as the last one of the group whose turns it is to take over: that of the account with the same
    Qwen login, else the default account's, else the one for other projects. Without any of them a new group is made, the default
    account first, for every project that is in none. Nothing changes for an account that is in a group."""
    account = next((a for a in known if a.id == account_id), None)
    if account is None:
        raise Missing(f"no account {account_id!r} (qwen-proxy accounts list)")
    kind, other = account.kind, CODE if account.kind == BROWSER else BROWSER
    if any(account_id in getattr(g, kind) for g in known.groups):
        return known
    same = {account.browser} if account.kind == CODE else {c.id for c in known.code if c.browser == account_id}
    group = (next((g for g in known.groups if same & set(getattr(g, other))), None)
             or next((g for g in known.groups if DEFAULT in (*g.browser, *g.code)), None) or known.rest)
    if group is not None:
        return with_group(known, replace(group, **{kind: (*getattr(group, kind), account_id)}))
    name = next(n for n in (_MAIN, *(f"{_MAIN} {i}" for i in range(2, 1000))) if known.group(n) is None)
    # Both default logins: a group without one of them refuses the requests that need it.
    new = Group(name, (DEFAULT,), (DEFAULT,), other_projects=True)
    return with_group(known, replace(new, **{kind: (DEFAULT, account_id)}))


def removed(known: Accounts, account: Account, *, delete: bool = False) -> Accounts:
    """``known`` without the account, in its group and as the link of a Qwen Code account too. ``delete``: its profile or login
    is to be deleted afterwards, which is refused (NotOurs) when the proxy did not make it. With the last added account the groups
    go too, when every one of them would do what the default account does without a group."""
    if delete and (problem := keep_reason(account)):
        raise NotOurs(f"nothing was removed: {problem}")
    left = with_account(known, account.id, None)
    if not left and not any(map(_matters_alone, left.groups)):
        return replace(left, groups=())
    return replace(left, code=tuple(replace(c, browser=None) if c.browser == account.id else c for c in left.code))


def _matters_alone(group: Group) -> bool:
    """Whether a group changes anything when only the default account is left. One without a default login refuses what needs it,
    which keeps a project off that account; one without a project is there for requests that name it."""
    return DEFAULT not in group.browser or DEFAULT not in group.code or not (group.projects or group.other_projects)


def forget_login(account: Account) -> bool:
    """Drop what is only about an account that is gone: whose login it was, and its log-in attempts. False when that is left."""
    done = True
    for name in ("login.json", "relogin_state.json"):
        try:
            (accounts.account_dir(account.id) / name).unlink(missing_ok=True)
        except OSError:
            done = False
    return done


def delete_profile(account: Account) -> Path | None:
    """Delete the profile folder made for a removed account. Returns it when something of it is left. Blocks for a few seconds
    at most."""
    try:
        own = accounts.made_for(account)  # looked at again right before it goes
    except ConfigError:
        own = None
    if own is None:
        return account.path
    for wait in (*_DELETE_WAITS, None):
        shutil.rmtree(own, ignore_errors=True)
        with contextlib.suppress(OSError):
            if not own.exists():
                return None
        if wait is not None:
            time.sleep(wait)
    return own


def foreign_file(account: Account) -> str | None:
    """What keeps a login out of the Qwen Code account's credentials file: it would overwrite a file that is not one of the
    proxy's, or make one at a path nobody chose (a relative one that is not the account's own is a hand edit)."""
    if accounts.made_for(account) is not None:
        return None
    if not account.path.exists():
        if account.custom_path:
            return None
        return (f"{account.path} is not where qwen-proxy keeps the login of {account.label}, and there is no login. Set its "
                f"credentials in {accounts.accounts_path()} to \"accounts/{account.id}/credentials.json\", or add the account "
                "again with --credentials PATH for a file of your own")
    try:
        record = json.loads(account.path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if isinstance(record, dict) and {"auth_base", "client_id", "tokens"} <= set(record):
        return None
    return f"{account.path} exists and is not a Qwen Code login of qwen-proxy; logging in would overwrite it"


def keep_reason(account: Account) -> str | None:
    """Why the account's profile folder or credentials file must never be deleted by the proxy."""
    what = "folder" if account.kind == BROWSER else "file"
    if account.custom_path:
        return f"{account.path} is a {what} of your own; delete it yourself"
    if accounts.made_for(account) is None:
        return f"{account.path} is not the {what} qwen-proxy made for this account; delete it yourself"
    return None


# ---------------------------------------------------------------------------
# Groups


def group_named(known: Accounts, name: str) -> Group:
    group = known.group(name)
    if group is None:
        raise Missing(f"no group {name!r} (qwen-proxy accounts group list)")
    return group


def with_group(known: Accounts, group: Group) -> Accounts:
    """``known`` with ``group`` in the place of the one of that name (any case; it keeps its spelling), else as a new one."""
    old = known.group(group.name)
    if old is None:
        return replace(known, groups=(*known.groups, group))
    return replace(known, groups=tuple(replace(group, name=old.name) if g is old else g for g in known.groups))


def without_group(known: Accounts, name: str) -> Accounts:
    gone = group_named(known, name)
    return replace(known, groups=tuple(g for g in known.groups if g is not gone))


def lists_of(known: Accounts, names: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """A group's two lists from ids and labels, in that order; ``default`` is both default logins."""
    lists: dict[str, list[str]] = {BROWSER: [], CODE: []}
    for name in names:
        if name.strip().casefold() == DEFAULT:
            for ids in lists.values():
                ids.append(DEFAULT)
        else:
            account = account_named(known, name)
            lists[account.kind].append(account.id)
    return {kind: tuple(dict.fromkeys(ids)) for kind, ids in lists.items()}


# ---------------------------------------------------------------------------
# What a change does that the new groups do not show


def notes(before: Accounts, after: Accounts, changed: Iterable[Group] = ()) -> list[str]:
    """Sentences for the person: what is odd about the ``changed`` groups, and which projects' chats stay behind."""
    found = []
    for group in changed:
        for code in after.code:
            if code.browser is not None and (code.id in group.code) != (code.browser in group.browser):
                browser = next(b.label for b in after.browser if b.id == code.browser)
                inside, missing = (code.label, browser) if code.id in group.code else (browser, code.label)
                found.append(f"the group lacks {missing}, the same Qwen login as {inside}")
        if not group.browser and (group.projects or group.other_projects):
            found.append("the group has no browser account, so requests that need the web chat are refused")
    return found + _left_behind(before, after)


def _group_for(known: Accounts, project: str) -> Group:
    return known.group_of(project) or known.rest or Group("", (DEFAULT,), (DEFAULT,))


def _left_behind(before: Accounts, after: Accounts) -> list[str]:
    """Chats stay on the account they are on: how many of them a project that now uses other accounts leaves there."""
    from .apikey import default_login
    from .chat_log import CHATS
    from .settings import get_settings

    owners: dict[str, list[str | None]] = {}
    names: dict[str, str] = {p.casefold(): p for known in (before, after) for g in known.groups for p in g.projects}
    for record in CHATS._ensure().values():  # as last read: records() reads the file, and this runs on the server's loop
        if record.project:
            owners.setdefault(record.project.casefold(), []).append(record.account)
            names.setdefault(record.project.casefold(), record.project)
    key = default_login(get_settings())[0]
    left: dict[str, tuple[int, str]] = {}
    for folded, chats in owners.items():
        old, new = _group_for(before, folded), _group_for(after, folded)
        if set(old.browser) != set(new.browser) and (count := accounts.outside(new, chats, key)):
            left[names[folded]] = count, new.name
    found = []
    for project, (count, group) in sorted(left.items())[:_NAMED]:
        one = count == 1
        what = (f"{chats_said(count)} of {project} {'is' if one else 'are'} "
                f"{'on accounts outside the group' if group else 'not on the default account'} and {'stays' if one else 'stay'} there")
        found.append(f"{what}; the project's next turns start new chats {'in the group' if group else 'on the default account'}, with "
                     "the history the client sends")
    more = sorted(left.items())[_NAMED:]
    if more:
        found.append(f"the same goes for {chats_said(sum(count for _, (count, _) in more))} of {len(more)} more "
                     f"project{'' if len(more) == 1 else 's'}")
    return found


def chats_said(count: int) -> str:
    return f"{count} recorded chat{'' if count == 1 else 's'}"
