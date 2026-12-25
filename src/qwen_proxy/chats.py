"""Qwen chat management endpoints: rename, delete one, delete a batch.

Public API: chat_path, rename_chat, rename_chats, RenameReport, delete_chats, DeleteReport, BATCH_LIMIT.

Paths are from chat.qwen.ai FE 0.3.65 (``updateChatById``, ``deleteChatById``,
``batchDeleteChatsByIds``). ``DELETE /api/v2/chats/`` deletes every chat of the
account; :func:`chat_path` accepts only a plain chat id (``contracts.CHAT_ID``), and
both transports refuse that request outright (``contracts.refuse_delete_all``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .contracts import check_chat_id
from .errors import AuthError, CaptchaRequired, QwenError, UpstreamRejected, WafBlocked
from .sse import raise_for_answer

if TYPE_CHECKING:
    from .contracts import JsonDict, Transport

__all__ = ["BATCH_LIMIT", "DeleteReport", "RenameReport", "chat_path", "rename_chat", "rename_chats", "delete_chats"]

log = logging.getLogger(__name__)

BATCH_LIMIT = 200  # what the web app's batch manager sends at most
BATCH_DELETE_PATH = "/api/v2/chats/batch_delete"
PAUSE = 1.0  # seconds between single-chat requests, so a fallback is not a burst (tests set 0)
# Errors that would fail every following call too: stop instead of trying each chat.
_FATAL = (AuthError, CaptchaRequired, WafBlocked)


def chat_path(chat_id: str) -> str:
    """``/api/v2/chats/{id}``; anything but a plain chat id is refused (it could address all chats)."""
    return f"/api/v2/chats/{check_chat_id(chat_id)}"


def _code(answer: JsonDict) -> str:
    data = answer.get("data")
    return str(data.get("code") or "") if isinstance(data, dict) else ""


def _ok(answer: JsonDict) -> bool:
    # The web app's own success test for deletes: success && data !== false && data.status !== false.
    data = answer.get("data")
    if answer.get("success") is not True or data is False:
        return False
    return not (isinstance(data, dict) and data.get("status") is False)


def _gone(answer: JsonDict) -> bool:
    return answer.get("status") == 404 or _code(answer).lower() == "not_found"


def _why(answer: JsonDict) -> str:
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    text = data.get("details") or data.get("message") or _code(answer) or answer.get("raw") or answer
    status = answer.get("status")
    return (f"HTTP {status}: " if status else "") + str(text)[:200]


def _raise_fatal(answer: JsonDict, what: str) -> None:
    if answer.get("status") == 401 or _code(answer).lower() in ("unauthorized", "unauthenticated", "token_expired"):
        raise AuthError(f"{what}: Qwen refused the login ({_why(answer)})", status=401, details=answer)


async def rename_chat(transport: Transport, chat_id: str, title: str, *, token: str | None) -> None:
    """``POST /api/v2/chats/{id}`` with ``{"title": ...}``. Raises on refusal, also on ``data.status: false``
    (success is ``{success: true, data: {status: true}}``)."""
    answer = await transport.fetch_json(chat_path(chat_id), {"title": title}, method="POST", token=token)
    raise_for_answer(answer, f"renaming chat {chat_id}")
    data = answer.get("data")
    if data is False or (isinstance(data, dict) and data.get("status") is False):
        raise UpstreamRejected(f"renaming chat {chat_id}: Qwen answered {str(answer)[:200]}", status=answer.get("status"))


@dataclass
class RenameReport:
    renamed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None                           # why the rest was not tried (login, captcha, WAF)


async def rename_chats(transport: Transport, titles: dict[str, str], *, token: str | None) -> RenameReport:
    """Rename each chat of ``titles`` (id -> title), :data:`PAUSE` seconds apart. A refused login, a captcha or a
    WAF block stops the run (``report.stopped``); what was done until then is kept."""
    report = RenameReport()
    for chat_id in titles:
        chat_path(chat_id)  # refuse a bad id before anything is sent
    try:
        for n, (chat_id, title) in enumerate(titles.items()):
            await _pause(n)
            try:
                await rename_chat(transport, chat_id, title, token=token)
            except _FATAL:
                raise
            except QwenError as exc:
                report.failed[chat_id] = exc.message
                continue
            report.renamed.append(chat_id)
    except _FATAL as exc:
        report.stopped = exc.message
    return report


@dataclass
class DeleteReport:
    deleted: list[str] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)       # Qwen no longer had them (Not_Found)
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None                           # why the rest was not tried (login, captcha, WAF)
    kept: list[str] = field(default_factory=list)       # used since, so not deleted

    @property
    def removed(self) -> list[str]:
        """Ids that no longer exist on Qwen: deleted now or already gone."""
        return [*self.deleted, *self.gone]


class _Used(Exception):
    """``ids`` were used since they were chosen: the request that would have deleted them was not sent."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__(ids)
        self.ids = ids


# Which of these chats may still be deleted; None: all that were asked for.
Unused = Callable[[list[str]], list[str]] | None


def _look(ids: list[str], unused: Unused) -> dict[str, Any]:
    """``before_send`` for a request that deletes ``ids``."""
    if unused is None:
        return {}

    def look() -> None:
        left = set(unused(ids))
        if used := [chat_id for chat_id in ids if chat_id not in left]:
            raise _Used(used)

    return {"before_send": look}


async def _delete_one(transport: Transport, chat_id: str, token: str | None, report: DeleteReport, unused: Unused) -> None:
    try:
        answer = await transport.fetch_json(chat_path(chat_id), method="DELETE", token=token, **_look([chat_id], unused))
    except _Used:
        report.kept.append(chat_id)
        return
    except _FATAL:
        raise
    except QwenError as exc:
        report.failed[chat_id] = exc.message
        return
    if _ok(answer):
        report.deleted.append(chat_id)
    elif _gone(answer):
        report.gone.append(chat_id)
    else:
        _raise_fatal(answer, f"deleting chat {chat_id}")
        report.failed[chat_id] = _why(answer)


async def delete_chats(transport: Transport, chat_ids: list[str], *, token: str | None, unused: Unused = None) -> DeleteReport:
    """Delete ``chat_ids`` with ``batch_delete`` in chunks of :data:`BATCH_LIMIT`.

    A batch that fails with Not_Found is sent once more without the chats that are
    gone (see :func:`_skip_gone`). A chunk whose batch still fails is deleted one
    chat at a time, :data:`PAUSE` seconds apart. A refused login, a captcha or
    a WAF block stops the run (``report.stopped``); what was done until then is kept.

    All this can take minutes. ``unused`` is asked right before each request that deletes, also when it goes out
    again after a captcha; the chats it leaves out stay (``report.kept``).
    """
    report = DeleteReport()
    for chat_id in chat_ids:
        chat_path(chat_id)  # refuse a bad id before anything is sent
    try:
        await _delete_all(transport, chat_ids, token, report, unused)
    except _FATAL as exc:
        report.stopped = exc.message
    return report


async def _pause(n: int) -> None:
    if n and PAUSE > 0:
        await asyncio.sleep(PAUSE)


async def _batch(transport: Transport, ids: list[str], token: str | None, report: DeleteReport, unused: Unused,
                 ) -> tuple[list[str], JsonDict | None, Any]:
    """One ``batch_delete``: (the ids it was sent with, answer, why); the answer is None when the call itself failed.
    Without the chats used since; when that leaves none, nothing is sent and the ids are empty."""
    while ids:
        try:
            answer = await transport.fetch_json(BATCH_DELETE_PATH, {"ids": ids}, method="POST", token=token,
                                                **_look(ids, unused))
        except _Used as exc:
            report.kept.extend(exc.ids)
            ids = [chat_id for chat_id in ids if chat_id not in exc.ids]
            continue
        except _FATAL:
            raise
        except QwenError as exc:
            return ids, None, exc.message
        if not _ok(answer):
            _raise_fatal(answer, "deleting chats")
        return ids, answer, _why(answer)
    return [], None, ""


async def _skip_gone(transport: Transport, ids: list[str], token: str | None, report: DeleteReport) -> list[str]:
    """``ids`` from the first one Qwen still has; the gone ones before it go to ``report.gone``.

    ``batch_delete`` is not atomic: it deletes the ids before the first one that is already
    gone, then answers Not_Found. So the leading ids are gone now (deleted by that batch or
    before it), and the first one that still exists is where a retry starts.
    """
    for n, chat_id in enumerate(ids):
        await _pause(n)
        try:
            answer = await transport.fetch_json(chat_path(chat_id), method="GET", token=token)
        except _FATAL:
            raise
        except QwenError:
            return ids[n:]
        if not _gone(answer):
            _raise_fatal(answer, f"checking chat {chat_id}")
            return ids[n:]
        report.gone.append(chat_id)
    return []


async def _delete_all(transport: Transport, chat_ids: list[str], token: str | None, report: DeleteReport,
                      unused: Unused) -> None:
    for start in range(0, len(chat_ids), BATCH_LIMIT):
        chunk, answer, why = await _batch(transport, chat_ids[start:start + BATCH_LIMIT], token, report, unused)
        if answer is not None and not _ok(answer) and _gone(answer):
            chunk = await _skip_gone(transport, chunk, token, report)
            chunk, answer, why = await _batch(transport, chunk, token, report, unused)  # once only; then one by one
        if not chunk:
            continue
        if answer is not None and _ok(answer):
            report.deleted.extend(chunk)
            continue
        log.warning("batch delete of %d chat(s) failed (%s); deleting them one by one", len(chunk), why)
        for n, chat_id in enumerate(chunk):
            await _pause(n)
            await _delete_one(transport, chat_id, token, report, unused)
