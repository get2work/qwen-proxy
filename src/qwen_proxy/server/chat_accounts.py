"""Whose chats the dashboard lists and deletes.

Public API: Owner, owners, named, known, why_not, delete, remove, reason_of.

A chat is deleted only with the login confirmed when it was made (``ChatRecord.owner``), which the account's transport checks
before each request. No Chrome is started for that: an account whose Chrome does not run, or whose sign-in is not confirmed, keeps
its chats, and the answer says why in one word that the page has a sentence for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .. import accounts, cdp
from ..account_runtime import DEFAULT_WEB, RUNTIMES
from ..accounts import DEFAULT, Accounts, BrowserAccount
from ..apikey import default_login
from ..chat_log import ChatRecord
from ..chats import DeleteReport, OwnerUnknown, Unused, delete_recorded
from ..contracts import ChatBackend
from ..errors import (
    AccountDisabled,
    AccountsUnreadable,
    AuthError,
    CaptchaRequired,
    ChromeNotRunning,
    ConfigError,
    LoginUnchecked,
    QwenError,
    RateLimited,
    UnknownAccount,
    WafBlocked,
    WrongLogin,
)
from ..settings import get_settings
from .accounts_api import _plain
from .shared import once_readable

__all__ = ["Owner", "owners", "named", "known", "why_not", "delete", "remove", "reason_of"]

# The first that fits.
_REASONS: tuple[tuple[type[QwenError], str], ...] = (
    (ChromeNotRunning, "closed"), (AccountDisabled, "off"), (UnknownAccount, "removed"), (WrongLogin, "wrong_login"),
    (LoginUnchecked, "unchecked"), (AccountsUnreadable, "unreadable"), (AuthError, "signed_out"), (CaptchaRequired, "captcha"), (WafBlocked, "captcha"),
    (RateLimited, "limit"), (OwnerUnknown, "owner_unknown"),
)


@dataclass(frozen=True)
class Owner:
    """An account that made chats. ``account``: what their records name. ``config`` None: the default account, or with
    ``removed`` one that is not in accounts.json any more."""

    id: str
    label: str | None
    account: str | None
    config: BrowserAccount | None = None
    removed: bool = False


def _default() -> Owner:
    return Owner(DEFAULT, DEFAULT, default_login(get_settings())[0])


def _load() -> Accounts:
    try:
        return accounts.load()
    except ConfigError as exc:
        error = accounts.unreadable("", exc)
        error.message = _plain(exc)  # it can name a path or an address
        raise error from None


async def owners(records: Iterable[ChatRecord], *, trusted: bool) -> tuple[list[Owner], str | None]:
    """The default account, the added ones, then the removed ones that still have chats here. ``trusted`` False: only the
    default one. With an accounts.json that cannot be read nobody knows which were removed: the default one and what is wrong."""
    if not trusted:
        return [_default()], None
    try:
        known = await once_readable(_load)
    except AccountsUnreadable as exc:
        return [_default()], exc.message
    found = [_default(), *(Owner(a.id, a.label, a.id, a) for a in known.browser)]
    ids = {a.id for a in known.browser}
    gone = dict.fromkeys(r.account for r in records if accounts.is_account_id(r.account) and r.account not in ids)
    return [*found, *(Owner(str(i), None, i, removed=True) for i in gone)], None


async def named(account_id: str, records: Iterable[ChatRecord]) -> Owner | None:
    if account_id == DEFAULT:
        return _default()
    found, error = await owners(records, trusted=True)
    if error is not None:
        raise AccountsUnreadable(f"the added accounts cannot be used: {error}")
    return next((owner for owner in found if owner.id == account_id), None)


async def _runs(transport: Any) -> bool:
    running = getattr(transport, "running", None)  # only a Chrome can be off
    return running is None or await running()


async def why_not(owner: Owner, current_backend: Callable[[], ChatBackend | None], *, listing: bool = True) -> str | None:
    """Why the chats of ``owner`` cannot be deleted now, as far as it is known without asking Qwen."""
    if owner.removed:
        return "removed"
    web: Any = DEFAULT_WEB
    if owner.config is None:
        settings, backend = get_settings(), current_backend()
        if not settings.browser and owner.account is None:
            return "no_login"
        up = backend is None or await _runs(backend.transport)
    else:
        web = RUNTIMES._web.get(owner.id)
        if web is not None and web.leaving:
            return "removed"
        if not owner.config.enabled:
            return "off"
        up = (await _runs(web.client().transport) if web is not None and web.started
              else await cdp.probe(owner.config.port) is not None)
    if not up:
        return "closed"
    if owner.config is None and owner.account is not None:
        return None  # QWEN_API_KEY, whoever is signed in in the tab
    signed_in = web.switches.logged_in if web is not None else None
    if signed_in is False or (web is not None and web.signing_in and signed_in is not True):
        return "signed_out"
    if listing and web is not None and web.switches.login_problem:
        return "unchecked"
    if owner.config is not None and not await asyncio.to_thread(accounts.verified, owner.id):
        return "unchecked"
    return None


async def known(owner: Owner, current_backend: Callable[[], ChatBackend | None]) -> str | None:
    """What this Chrome already confirmed, for the list only. Don't use the default login file: it may be from another run."""
    if owner.config is None:
        if owner.account is not None:
            return None
        backend = current_backend()
    else:
        web = RUNTIMES._web.get(owner.id)
        backend = web.client() if web and web.started and not web.leaving else None
    read = getattr(backend.transport, "known_owner", None) if backend else None
    if read and (login := await read()):
        return login
    return await asyncio.to_thread(accounts.confirmed_login, owner.id) if owner.config is not None else None


async def delete(owner: Owner, ids: list[str], unused: Unused, get_backend: Callable[[], Awaitable[ChatBackend]],
                 current_backend: Callable[[], ChatBackend | None]) -> tuple[DeleteReport, str | None]:
    """Delete ``ids``, all of them chats of ``owner``; what came of it, and why it stopped early."""
    if (reason := await why_not(owner, current_backend, listing=False)) is not None:
        return DeleteReport(stopped=reason), reason
    try:
        transport, key = await _login(owner, get_backend)
        report = await delete_recorded(transport, ids, owner.account, key, unused)
    except QwenError as exc:
        report = DeleteReport(stopped=exc.message, cause=exc)
    if report.cause is None:
        return report, None
    reason = reason_of(report.cause)
    # With QWEN_API_KEY there is nothing to sign in to: Qwen's own words say what is wrong with the key.
    return report, "error" if reason == "signed_out" and owner.config is None and owner.account is not None else reason


async def _login(owner: Owner, get_backend: Callable[[], Awaitable[ChatBackend]]) -> tuple[Any, str | None]:
    """The transport and optional API key to delete with. The actual send checks the login."""
    if owner.config is None:
        transport = (await get_backend()).transport
        account, key = default_login(get_settings())
        if account != owner.account:
            raise WrongLogin("the login of the default account was changed just now")
        return transport, key
    web = (await once_readable(lambda: RUNTIMES.choose(None, owner=owner.id))).web  # it can be gone or off by now
    assert web is not None
    web.unread = web.unread or not web.started  # the first request still reads what a first use reads
    return web.client().transport, None


async def remove(ids: list[str]) -> int:
    """Drop the records and stop automatic reuse in this server. Never start an account for this."""
    from ..chat_log import CHATS

    by_account: dict[str | None, set[str]] = {}
    for chat_id in ids:
        record = CHATS.get(chat_id)
        if record is not None:
            account = record.account if accounts.is_account_id(record.account) else None
            by_account.setdefault(account, set()).add(chat_id)
    for account, gone in by_account.items():
        web = DEFAULT_WEB if account is None else RUNTIMES._web.get(account)
        if web is not None:
            web.cache.forget(gone)
    return await CHATS.remove_apart(ids)


def reason_of(exc: QwenError) -> str:
    return next((reason for kind, reason in _REASONS if isinstance(exc, kind)), "error")
