"""Removing an added account while the server runs (``DELETE /ui/api/accounts/{id}``).

Public API: remove.

The rules are the command line's (``account_changes.removed``). What a command cannot do, the server does first: nothing new begins
on the account, its sign-in is no longer waited for, and its Chrome is ended, so that its profile can be deleted. Until
accounts.json is saved everything can still fail, and then the account goes on as before. After that it is gone, and nothing raises
any more: what could not be deleted is said.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .. import account_changes, accounts, cdp
from ..account_runtime import RUNTIMES, CodeRuntime, WebAccount
from ..accounts import BROWSER, Account, Accounts
from ..errors import AccountConflict, QwenError
from ..signin import SIGNINS
from . import eventlog
from .shared import STARTS

__all__ = ["remove"]

log = logging.getLogger(__name__)


async def remove(account_id: str, *, delete: bool, forget_chats: bool) -> tuple[Accounts, Accounts, list[str]]:
    """The accounts before and after, and what to tell the person. ``delete``: also the Chrome profile, or the Qwen Code login,
    which is revoked. An AccountConflict or a ConfigError when it cannot be removed now: then it is as it was, but its Chrome may
    be closed."""
    known = await asyncio.to_thread(accounts.load)
    account = next((a for a in known if a.id == account_id), None)
    if account is None:
        raise account_changes.Missing(f"no account {account_id!r} (qwen-proxy accounts list)")
    if delete and await asyncio.to_thread(account_changes.keep_reason, account):
        what = "Chrome profile is a folder" if account.kind == BROWSER else "login is in a file"
        raise AccountConflict(f"nothing was removed: its {what} that qwen-proxy did not make, so it is not deleted. Remove the account "
                              "without deleting that, and delete it yourself")
    if account.kind == BROWSER:
        return await _browser(account, delete, forget_chats)
    return await _code(RUNTIMES._code_of(account, known), delete)


async def _take_out(account: Account, delete: bool) -> tuple[Accounts, Accounts]:
    def edit(known: Accounts) -> Accounts:
        now = account_changes.account_named(known, account.id)
        if now.path != account.path:  # what is deleted is what was looked at
            raise AccountConflict("nothing was removed: accounts.json was changed at the same time. Try again")
        return account_changes.removed(known, now, delete=delete)

    return await asyncio.to_thread(account_changes.change, edit)


async def _gone(account: Account, changed: tuple[Accounts, Accounts]) -> list[str]:
    """What every account leaves behind."""
    said = [f"group {group.name} is gone too, as only the default account is left" for group in changed[0].groups
            if changed[1].group(group.name) is None]
    if not await asyncio.to_thread(account_changes.forget_login, account):
        said.append("the note about whose login it was could not be deleted from this computer")
    return said


def _idle(runtime: WebAccount | CodeRuntime) -> None:
    busy = eventlog.REQUESTS.answering(runtime.id)
    if isinstance(runtime, WebAccount):
        if runtime.captcha.pending and (busy or runtime.turns.active):
            raise AccountConflict(f"a request waits for you at a captcha of {runtime.label}. Solve it, or stop the program that asks, and "
                                  "try again")
        busy = busy or bool(runtime.turns.active)
    if busy:
        raise AccountConflict(f"{runtime.label} is answering a request right now. Wait until it is done, or stop the program that asks, "
                              "and try again")


async def _browser(account: Any, delete: bool, forget_chats: bool) -> tuple[Accounts, Accounts, list[str]]:
    from ..chat_log import CHATS

    web = RUNTIMES.web(account)
    if web.leaving:
        raise AccountConflict(f"{web.label} is being removed already")
    web.leaving = True  # before the look: a request that comes now is refused
    try:
        _idle(web)
        await SIGNINS.cancel(account.id)
        await STARTS.stop(account.id)
        await web.close()
        closed = await cdp.close_browser(account.port, account.path)  # one that a command or an earlier server started
        if delete and not closed:
            raise AccountConflict("nothing was removed: its Chrome is still open, so its profile cannot be deleted. Quit that Chrome and "
                                  "try again")
        changed = await _take_out(account, delete)
    except BaseException:
        web.leaving = False
        raise
    RUNTIMES.drop(account.id)
    SIGNINS.forget(account.id)
    said = [f"Qwen Code account {code.label} is no longer linked to a browser account" for code in changed[0].code
            if code.browser == account.id]
    if not closed:
        said.append("its Chrome is still open; quit it yourself")
    if not delete:
        said.append("its Chrome profile stays on this computer, still signed in")
    elif await asyncio.to_thread(account_changes.delete_profile, account) is not None:
        said.append("some files of its Chrome profile could not be deleted")
    else:
        said.append("its Chrome profile was deleted" + (", and with it the sign-in on this computer" if web.profile == account.path else ""))
    if web.profile != account.path:  # a hand edit while it ran
        said.append("the Chrome profile it used before accounts.json named this one stays on this computer, still signed in")
    try:
        chats = [record.id for record in await CHATS.records_apart() if record.account == account.id]
    except OSError:
        chats = []
        said.append("the list of chats could not be read; this account's chats were not forgotten")
    if chats:
        one, count = len(chats) == 1, account_changes.chats_said(len(chats))
        if forget_chats:
            said.append(f"{count} {'was' if one else 'were'} dropped from the list here, and {'is' if one else 'are'} still on chat.qwen.ai")
            try:
                await CHATS.remove_apart(chats)
            except OSError as exc:  # it stays to be written: with the next change of the list, and at the shutdown
                log.warning("the list of chats could not be written (%s)", type(exc).__name__)
                said.append("the file of that list could not be written yet, so they can be back after a restart; it is tried again with "
                            "the next chat and when qwen-proxy stops")
        else:
            said.append(f"{count} {'stays' if one else 'stay'} in the list here, and on chat.qwen.ai")
    return *changed, said + await _gone(account, changed)


async def _code(runtime: CodeRuntime, delete: bool) -> tuple[Accounts, Accounts, list[str]]:
    account, auth = runtime.config, runtime.route.auth
    _idle(runtime)
    await SIGNINS.cancel(account.id)
    changed = await _take_out(account, delete)
    SIGNINS.forget(account.id)
    said = []
    if delete:
        said += await _log_out(account, auth)
    elif auth.load() is not None:
        said.append("its Qwen Code login stays on this computer and is still valid")
    RUNTIMES.drop(account.id)
    try:
        await runtime.close()
    except Exception as exc:
        log.warning("closing account %s failed: %s", runtime.label, type(exc).__name__)
    return *changed, said + await _gone(account, changed)


async def _log_out(account: Account, auth: Any) -> list[str]:
    ended: bool | None
    try:
        ended = await auth.logout()  # False: there was no login
    except (QwenError, OSError) as exc:
        log.warning("the Qwen Code login of a removed account could not be ended (%s)", type(exc).__name__)
        ended = None
    try:
        left = await asyncio.to_thread(account.path.exists)
    except OSError:
        left = True
    if left:
        return [{True: "its Qwen Code login was ended at Qwen, but its file on this computer could not be deleted",
                 False: "its login file could not be deleted",
                 None: "its Qwen Code login could not be ended and deleted: it may still be valid, and its file is on this computer"}[ended]]
    return {True: ["its Qwen Code login was ended and deleted"], False: [],
            None: ["its Qwen Code login was deleted here, but Qwen could not be told to end it"]}[ended]
