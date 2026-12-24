"""Changes of accounts.json that the command line and the dashboard both make: groups, labels, on and off.

Public API: Missing, Refused, change, account_named, edited, with_account, group_named, with_group, without_group, lists_of,
notes.

:func:`change` holds the file's lock around reading, the edit and saving, so it blocks: on the server it runs in a thread. The
rules themselves are ``accounts.save``'s. A running server reads the file again at the next request, so nothing here needs a
restart.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

from . import accounts
from .accounts import BROWSER, CODE, DEFAULT, Account, Accounts, Group
from .errors import ConfigError

__all__ = [
    "Missing", "Refused", "change", "account_named", "edited", "with_account", "group_named", "with_group", "without_group",
    "lists_of", "notes",
]

_NAMED = 3  # projects a note names one by one


class Missing(ConfigError):
    """There is no account or group of that name."""


class Refused(ConfigError):
    """What the file would hold breaks a rule (``accounts._check``)."""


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
        what = (f"{_chats(count)} of {project} {'is' if one else 'are'} "
                f"{'on accounts outside the group' if group else 'not on the default account'} and {'stays' if one else 'stay'} there")
        found.append(f"{what}; the project's next turns start new chats {'in the group' if group else 'on the default account'}, with "
                     "the history the client sends")
    more = sorted(left.items())[_NAMED:]
    if more:
        found.append(f"the same goes for {_chats(sum(count for _, (count, _) in more))} of {len(more)} more "
                     f"project{'' if len(more) == 1 else 's'}")
    return found


def _chats(count: int) -> str:
    return f"{count} recorded chat{'' if count == 1 else 's'}"
