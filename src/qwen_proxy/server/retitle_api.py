"""Preview new titles for selected chats, then apply only those the person confirmed.

Public API: add_routes. The saved title source is all we have to work with: never fetch a chat to find a title.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Request

from .. import accounts, chats
from ..account_runtime import not_for_this_caller
from ..apikey import default_login
from ..chat_log import CHATS, ChatRecord, HistoryError, chat_title, needs_title
from ..context_blocks import skip_patterns, split_text
from ..contracts import ChatBackend, is_chat_uuid
from ..errors import AccountError, InvalidRequest, LoginUnchecked, QwenError, UpstreamRejected, WrongLogin
from ..settings import get_settings
from . import chat_accounts
from .chat_accounts import Owner

__all__ = ["add_routes"]

log = logging.getLogger("qwen_proxy.server")
_KEY = secrets.token_bytes(32)
Change = dict[str, str]


def _proof(owner: Owner, record: ChatRecord, title: str) -> str:
    # A page may keep a preview across a change of login, a new turn or even a restart. Don't expose the login or source.
    settings = get_settings()
    config = vars(owner.config) if owner.config else None
    row = dict(vars(record), created=float(record.created), last_used=float(record.last_used))
    data = json.dumps([owner.id, config, row, settings.chat_title, settings.title_skip, title], sort_keys=True)
    return hmac.digest(_KEY, data.encode(), "sha256").hex()


def _proposal(owner: Owner, record: ChatRecord | None, login: str | None) -> Change | str:
    if record is None or record.account != owner.account:
        return "changed"
    chat_id = record.id
    if not is_chat_uuid(chat_id):
        return "invalid_id"
    if not record.owner:
        return "owner_unknown"
    if login and login != record.owner:
        return "wrong_login"
    if CHATS.is_running(chat_id):
        return "running"
    if record.title is not None and not isinstance(record.title, str):
        return "changed"
    if not needs_title(record):
        return "already_titled"
    source = record.title_source
    if not isinstance(source, str):
        return "no_source"
    settings = get_settings()
    if settings.title_skip:  # the saved sentence predates any new skip rules
        source = split_text(source, skip_patterns(settings.title_skip)).request
    try:
        title = chat_title(settings.chat_title, source=source, project=record.project, model=record.model, now=record.created)
    except (OverflowError, OSError, TypeError, ValueError):  # a damaged record, e.g. a date out of range
        return "changed"
    if not title:
        return "titles_off"
    if title == record.title:
        return "unchanged"
    return {"id": chat_id, "before": record.title or "", "title": title, "proof": _proof(owner, record, title)}


async def _check_account(owner: Owner, login: str) -> None:
    if owner.config is None:
        settings = get_settings()
        if default_login(settings)[0] != owner.account or (owner.account is None and not settings.browser):
            raise WrongLogin("the default login changed")
    else:
        confirmed = await asyncio.to_thread(accounts.confirmed_login, owner.id)
        if chat_accounts._load().enabled(owner.id) != owner.config:
            raise WrongLogin("the account changed")
        if not confirmed:
            raise LoginUnchecked("the account's login has not been confirmed")
        if confirmed != login:
            raise WrongLogin("the account's login changed")


class _Skip(Exception):
    """The chat changed during a wait. No rename was sent."""


async def _rename(owner: Owner, login: str, change: Change, transport: Any, token: str | None) -> ChatRecord:
    chat_id = change["id"]
    before = None

    async def check() -> None:
        nonlocal before
        await CHATS.records_apart()
        await _check_account(owner, login)
        if CHATS.is_running(chat_id):
            raise _Skip("running")
        record = CHATS.get(chat_id)
        if record is None or _proposal(owner, record, login) != change:
            raise _Skip("changed")
        before = replace(record)

    await chats.rename_chat(transport, chat_id, change["title"], token=token, before_send=check)
    assert before is not None
    return before


def _confirmed(body: dict[str, Any]) -> dict[str, Change]:
    from .dashboard import _id_list

    if body.get("confirm") is not True:
        raise InvalidRequest("confirm must be true to set the titles shown")
    changes = body.get("changes")
    fields = {"id", "before", "title", "proof"}
    if not isinstance(changes, list) or not all(isinstance(c, dict) and set(c) == fields and
                                                all(isinstance(v, str) for v in c.values()) for c in changes):
        raise InvalidRequest("changes must be a list of the proposed titles")
    ids = _id_list({"ids": [c["id"] for c in changes]})
    return dict(zip(ids, changes))


def add_routes(router: APIRouter, writes: list[Any], get_backend: Callable[[], Awaitable[ChatBackend]],
               current_backend: Callable[[], ChatBackend | None]) -> None:
    from .app import _trusted_caller
    from .dashboard import _body, _id_list

    active: set[str] = set()

    async def selected(request: Request, *, apply: bool) -> dict[str, Any]:
        if not _trusted_caller(request):
            raise not_for_this_caller()
        body = await _body(request)
        asked = body.get("account")
        if not isinstance(asked, str):
            raise InvalidRequest("account must be the id of one account")
        if set(body) != ({"account", "changes", "confirm"} if apply else {"account", "ids"}):
            raise InvalidRequest("choose the chats to preview, then confirm the proposed changes")
        confirmed = _confirmed(body) if apply else {}
        ids = list(confirmed) if apply else _id_list(body)
        owner = await chat_accounts.named(asked, await CHATS.records_apart())
        if owner is None:
            raise InvalidRequest("unknown account")
        skipped, failed, renamed, changes = [], [], [], []
        result = {"account": asked, "skipped": skipped, "stopped": None}
        result.update({"renamed": renamed, "failed": failed} if apply else {"changes": changes})

        def stop(reason: str, message: str | None = None) -> dict[str, Any]:
            result["stopped"] = {"reason": reason, "message": message}
            done = set(renamed) | {item["id"] for item in skipped + failed}
            skipped.extend({"id": i, "reason": "stopped"} for i in ids if i not in done)
            return result

        reason = await chat_accounts.why_not(owner, current_backend, listing=not apply)
        if reason:
            return stop(reason)
        known = await chat_accounts.known(owner, current_backend)
        for chat_id in ids:
            proposal = "running" if chat_id in active else _proposal(owner, CHATS.get(chat_id), known)
            if isinstance(proposal, str):
                skipped.append({"id": chat_id, "reason": proposal})
            elif apply and proposal != confirmed[chat_id]:
                skipped.append({"id": chat_id, "reason": "changed"})
            else:
                changes.append(proposal)
        if not apply or not changes:
            return result

        logins = {CHATS.get(c["id"]).owner for c in changes}
        if len(logins) != 1:
            return stop("wrong_login")
        login = logins.pop()
        assert login
        active.update(c["id"] for c in changes)
        try:
            transport, key = await chat_accounts._login(owner, get_backend)
            async with chats.original_login(transport, login, key) as token:
                for n, change in enumerate(changes):
                    chat_id = change["id"]
                    await chats._pause(n)
                    try:
                        before = await _rename(owner, login, change, transport, token)
                    except _Skip as exc:
                        skipped.append({"id": chat_id, "reason": str(exc)})
                    except (AccountError, HistoryError):
                        raise  # the pre-send checks stopped the rename
                    except QwenError as exc:
                        why = "refused" if isinstance(exc, UpstreamRejected) else "unconfirmed"
                        failed.append({"id": chat_id, "reason": why})
                        if isinstance(exc, chats._STOPS):
                            raise
                    except Exception as exc:
                        # A lost answer needn't mean the rename didn't take. Never retry it here.
                        log.warning("dashboard: rename not confirmed (%s)", type(exc).__name__)
                        failed.append({"id": chat_id, "reason": "unconfirmed"})
                        return stop("error", "The rename could not be confirmed. Check it on chat.qwen.ai.")
                    else:
                        renamed.append(chat_id)
                        await CHATS.records_apart()
                        CHATS.set_title(chat_id, change["title"], before=before)
        except QwenError as exc:
            return stop(chat_accounts.reason_of(exc))
        except OSError:
            return stop("error", "Could not check the local chat list. Refresh it before trying again.")
        finally:
            active.difference_update(c["id"] for c in changes)
            if renamed:
                try:
                    await CHATS.save_apart()
                except OSError:
                    stop("error", "Qwen confirmed the listed renames, but the local chat list could not be saved.")
            log.info("dashboard: renamed %d chat(s), failed %d, skipped %d", len(renamed), len(failed), len(skipped))
        return result

    @router.post("/ui/api/chats/retitle/preview", dependencies=writes)
    async def preview(request: Request) -> dict[str, Any]:
        return await selected(request, apply=False)

    @router.post("/ui/api/chats/retitle", dependencies=writes)
    async def retitle(request: Request) -> dict[str, Any]:
        return await selected(request, apply=True)
