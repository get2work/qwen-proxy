"""QwenClient: contracts.ChatBackend over a Transport (spec §2.4-2.6, §5).

Public API: QwenClient, make_transport, existing_backend, get_backend, close_backend.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import functools
import json
import logging
import mimetypes
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from . import accounts, fallback, timing as timings
from .account_runtime import DEFAULT_WEB, DefaultWeb, WebAccount
from .stall import StallWatch, guarded

from .contracts import (
    AUTHS_URL,
    ChatMode,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    JsonDict,
    MediaDoneEvent,
    MediaEvent,
    Message,
    ReasoningEvent,
    SpeechRequest,
    SpeechResult,
    StreamEvent,
    ToolCall,
    ToolCallsEvent,
    Transport,
    UploadedFile,
    UploadSource,
    UsageEvent,
    check_chat_id,
    completion_path,
    read_login,
)
from .errors import (
    AccountError,
    AuthError,
    ConversationTooLong,
    EmptyReply,
    InvalidRequest,
    ModelQuotaExhausted,
    ModelUnavailable,
    QuotaExhausted,
    QwenError,
    RateLimited,
    UploadQuotaExhausted,
    UpstreamRejected,
    UpstreamStalled,
    UpstreamTimeout,
)
from .keep import KeepFilter
from .payload import MEDIA_CHAT_TYPES, build_prompt, completion_payload, thinking_mode_of
from .refusals import decide_early, looks_like_refusal, parse_detect, parse_patterns
from .send_log import CALLER, SENDS, WEB, Send
from .settings import Settings, get_settings
from .sse import ChunkDecoder, SseDump, iter_sse_json, may_be_model_limit, model_limit_name, quota_error, raise_for_answer

logger = logging.getLogger(__name__)

MODELS_PATH = "/api/v2/models/"
TASK_STATUS_PATH = "/api/v1/tasks/status/"
# What chat.qwen.ai's Stop button posts (FE 0.3.65 stopCompletion; the page's lines in
# _scratch/stall_guard/stop_request_evidence.md): an aborted fetch alone leaves Qwen generating.
STOP_PATH = "/api/v2/chat/completions/stop"
STALL_CHAT_TYPES = ("t2t",)  # other chat types (search, research, media) can be silent for long by design
RATE_LIMIT_SENDS = 3
BRANCH_REJECTIONS = 3        # edit-style branches in a row rejected as bad requests switch branching off...
BRANCH_OFF_SECONDS = 600.0   # ...for this long, unless a branch is accepted meanwhile
LARGE_RESULT_CHARS = 30_000
LARGE_RESULT_PREVIEW = 2_000
_CUT_NOTE = 300  # at least the length of the note on a shortened text (_shorten)
_TASK_DONE = ("success", "succeeded", "finished", "finish", "completed")
_TASK_FAILED = ("failed", "failure", "error", "cancelled", "canceled")
_TASK_PENDING = ("running", "pending", "processing", "queued", "waiting")


class _Refused(Exception):
    """The reply was a refusal and nothing of it reached the caller: the attempt loop sends the turn again."""


@dataclasses.dataclass
class _TurnInfo:
    may_retry: bool = False         # a refusal can still go elsewhere: hold the answer, raise _Refused
    detect: str = "all"
    patterns: tuple[re.Pattern[str], ...] = ()
    refused: str | None = None      # "tool" or "text"
    output: bool = False            # content, tool calls or media reached the caller
    release: Callable[[], None] | None = None  # gives the concurrency slot back (before a video is polled)
    timing: timings.Timing = dataclasses.field(default_factory=timings.Timing)
    stall: float = 0.0              # QWEN_PROXY_STALL_TIMEOUT for this turn; 0 = never cut
    # For the record of sends (send_log): the model asked for, what the turn is for, whether its chat is new, and the send.
    asked: str | None = None
    kind: str = "turn"
    new_chat: bool | None = None
    send: Send | None = None
    decoder: ChunkDecoder | None = None


@dataclasses.dataclass
class RefusalStats:
    """``/health.refusals``: refusals seen (``tool``: the tool instructions rejected, ``text``: an ordinary
    refusal), re-sends after one, re-sends that got past it, and whether a re-send is an edit-style
    branch in the same chat (``undo_in_chat``). Branching is off for :data:`BRANCH_OFF_SECONDS` after
    :data:`BRANCH_REJECTIONS` branches in a row were rejected as bad requests (re-sends use a new chat
    meanwhile); a passing failure (a 5xx, ``internal_error``) does not count, and any accepted branch
    switches it back on."""

    seen: int = 0
    tool: int = 0
    text: int = 0
    retried: int = 0
    recovered: int = 0
    branch_rejected: int = 0        # bad-request rejections of a branch in a row
    branch_off_until: float = 0.0   # time.monotonic() when branching comes back; 0 = on

    @property
    def undo_in_chat(self) -> bool:
        if self.branch_off_until and time.monotonic() >= self.branch_off_until:
            self.branch_rejected, self.branch_off_until = 0, 0.0
            logger.info("Trying edit-style branches in the same chat again")
        return not self.branch_off_until

    def branch_accepted(self) -> None:
        self.branch_rejected, self.branch_off_until = 0, 0.0

    def branch_failed(self, exc: QwenError) -> None:
        if not fallback.is_client_rejection(exc):
            return
        self.branch_rejected += 1
        if self.branch_rejected >= BRANCH_REJECTIONS and not self.branch_off_until:
            self.branch_off_until = time.monotonic() + BRANCH_OFF_SECONDS
            logger.warning("Qwen rejected %d edit-style branches in a row (last: %s); re-sends use new chats for "
                           "the next %g minutes", self.branch_rejected, exc.message, BRANCH_OFF_SECONDS / 60)

    def health(self) -> dict[str, Any]:
        on = self.undo_in_chat
        return {"seen": self.seen, "tool": self.tool, "text": self.text, "retried": self.retried,
                "recovered": self.recovered, "undo_in_chat": on, "branch_rejected": self.branch_rejected,
                "undo_back_in": None if on else max(0, round(self.branch_off_until - time.monotonic()))}

    def clear(self) -> None:
        for item in dataclasses.fields(self):
            setattr(self, item.name, item.default)


REFUSALS = RefusalStats()


@functools.lru_cache(maxsize=8)
def _compiled(text: str) -> tuple[re.Pattern[str], ...]:
    try:
        return tuple(parse_patterns(text))
    except ValueError:  # logged at server start, where the setting was turned off
        return ()


def _detection(settings: Settings) -> tuple[str, tuple[re.Pattern[str], ...]]:
    try:
        mode = parse_detect(getattr(settings, "refusal_detect", "all"))
    except ValueError:
        mode = "off"
    return mode, _compiled(getattr(settings, "refusal_patterns", "") or "")


@dataclasses.dataclass
class _Target:
    """Where an attempt goes: the prepared turn, its chat and parent, and the user message's action."""

    request: ChatRequest
    chat_id: str | None
    parent: str | None
    action: str = "chat"
    created: bool = False  # this request created the chat

    def attempt(self, model: str) -> ChatRequest:
        return dataclasses.replace(self.request, model=model, conversation_id=self.chat_id, parent_id=self.parent,
                                   user_action=self.action)


@dataclasses.dataclass
class _Attachment:
    """One distinct attachment a client put in a turn (``_attach_parts``): an image URL or a decoded file part, and
    where it occurs as (message, part) indexes."""

    kind: str                      # "document", "text" or "image" (attachments.fit)
    item: Any
    name: str                      # how logs and the prompt name it
    places: list[tuple[int, int]]
    upload_name: str | None = None  # an image URL's upload name (_image_name)


class _FileText(dict):
    """The text part of a text file that Qwen took no upload for; ``newest``: of the newest user message."""

    def __init__(self, name: str, text: str, newest: bool) -> None:
        from .attachments import inline_text

        super().__init__(type="text", text=inline_text(name, text))
        self.name, self.whole, self.newest = name, text, newest


def _visible_text(request: ChatRequest) -> bool:
    # Internal TTS repeats and rollover summaries aren't answers for the caller.
    return (request.chat_type not in MEDIA_CHAT_TYPES and request.fallback
            and not (request.followup and request.history is None))


def _send_kind(request: ChatRequest) -> str:
    """What a turn is for (send_log): one of the two internal ones above, or a client's."""
    if request.kind is not None:
        return request.kind
    if not request.fallback:
        return "speech"
    return "summary" if request.followup and request.history is None else "turn"


def _media_kind(chat_type: str) -> Any:
    return "video" if chat_type == "t2v" else "image"


async def _aclose(stream: object) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        await close()


async def _teed(chunks: AsyncIterator[str], dump: SseDump | None) -> AsyncIterator[str]:
    async for chunk in chunks:
        if dump is not None:
            dump.write(chunk)
        yield chunk


class QwenClient:
    """The ChatBackend: one Qwen chat turn per :meth:`create_chat`, over any Transport. ``account``: whose limits,
    pacing, projects and captchas its turns count for (default: the proxy's own login)."""

    retry_delay: float = 2.0
    video_timeout: float = 600.0
    video_poll_interval: float = 10.0  # what chat.qwen.ai itself uses

    def __init__(self, transport: Transport, *, settings: Settings | None = None,
                 account: WebAccount | None = None) -> None:
        self._transport = transport
        self._settings = settings
        self.account: DefaultWeb | WebAccount = account or DEFAULT_WEB
        self._background: set[asyncio.Future[None]] = set()

    @property
    def transport(self) -> Transport:
        return self._transport

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    async def close(self) -> None:
        from .apikey import KEYS

        for task in list(self._background):
            task.cancel()
        # Their background re-checks and refreshes run on this transport.
        await self.account.projects.close()
        if self.account.id is None:  # API keys never use an added account's transport
            await KEYS.close()
        await self._transport.close()

    # -- chat --------------------------------------------------------------

    async def _chat_mode(self, token: str | None) -> ChatMode:
        if token:
            return "normal"
        return "normal" if await self._transport.logged_in(relogin=True) else "guest"

    async def create_chat(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Run one turn (:meth:`_send_turn`); the chat it continues, and one it makes, count as in use until it ends."""
        from .chat_log import CHATS

        with CHATS.running(request.conversation_id) as made:
            if request.conversation_id:  # standalone clients, without the server's account selection
                await CHATS.ready()
            events = self._send_turn(request, made)
            try:
                async for event in events:
                    yield event
            finally:
                await events.aclose()

    async def _send_turn(self, request: ChatRequest, created: Callable[[str], None]) -> AsyncIterator[StreamEvent]:
        """Run one turn: THE attempt loop (spec §2.6; README "Backup models and refusals").

        Errors before any output are raised. Until content, tool calls or media reach the caller, a
        failed or refused attempt is sent again as :func:`fallback.plan` allows: a 429 up to
        :data:`RATE_LIMIT_SENDS` times to the same model, then to the backup models; a refusal to the
        next backup, or to the same model (``QWEN_PROXY_REFUSAL_RETRIES``). A re-send into a chat that
        exists is an edit-style branch under the same parent (``QWEN_PROXY_REFUSAL_UNDO``, while
        :class:`RefusalStats` allows it). A turn that Qwen rejects in a chat that existed before the
        request, and a rejected branch, each move the turn once to a new chat with the whole history;
        ``request.on_leave`` names the chat left and why (``rejected``). A t2t turn that stalls before any
        output (:class:`UpstreamStalled`, QWEN_PROXY_STALL_TIMEOUT) moves the same way (``stalled``): to the next
        backup while one is left, else once to the same model; a second stall is raised. A model whose limit
        is remembered is skipped without a send. The client gets an error only when no model answered. At most ``fallback.MAX_SENDS`` sends go out per
        request (``request.sends``, shared with the server's 401 re-run); then the last error stands.
        Image, video and TTS turns never go to another model or chat. The turn holds a slot of its account's
        limiter (``concurrency.TURNS`` for the default account).
        """
        stop = request.sends.stopped.get(self.account.id or accounts.DEFAULT) if request.sends is not None else None
        if stop is not None:
            raise stop
        if self.account.id is not None:
            request = dataclasses.replace(request, account=self.account.id)  # never recorded as the default login's
        usage = self.account.usage
        own = self._own_login(request.token)  # a caller's own API key has limits of its own
        timing = timings.current()
        # A re-run (after a 401): the first run's attempt did not answer. Closed before the uploads below, which
        # count as upload time, not retry time.
        timing.failed()
        chat_mode = await self._chat_mode(request.token)
        if request.chat_type == "t2v" and chat_mode == "guest":
            raise AuthError("t2v disabled for guests: video generation needs a logged-in Qwen account")
        settings = self.settings
        plan = fallback.plan(request.model, settings=settings, chat_type=request.chat_type if request.fallback else "tts",
                             stats=fallback.FALLBACKS)
        detect, patterns = _detection(settings)
        budget = request.sends if request.sends is not None else fallback.SendBudget()
        target = _Target(await self._prepare(request), request.conversation_id, request.parent_id)
        if request.all_files and (over := self._over(self._fitted(target.request))) > 0:
            raise ConversationTooLong(f"the conversation is {over} characters too long for {request.model} on this account")
        # Moving to a new chat needs the whole history: a new-chat request has it, a cached follow-up carries it.
        can_leave = plan.text and (request.history is not None if request.followup else not request.conversation_id)
        whole = None if request.followup else target.request
        rate_sends = refusals = 0
        moved_turn = moved_branch = shown = reasoned = stalled = False
        note = bool(getattr(settings, "fallback_note", False))  # QWEN_PROXY_FALLBACK_NOTE: name the backup that answers
        # The requested model's own limit, and the backups found limited after it: the client hears of the first.
        requested_limit: ModelQuotaExhausted | None = None
        limited_backups: list[str] = []
        stall = float(getattr(settings, "stall_timeout", 0) or 0) if request.chat_type in STALL_CHAT_TYPES else 0.0
        untitled: dict[str, tuple[ChatRequest, str]] = {}  # chats this request made, not yet titled
        queued = timing.queued  # a re-run's first wait counts too
        slot = self.account.turns.slot()
        await slot.acquire()
        try:
            while True:
                timing.failed()
                model = plan.current
                known = usage.model_limit(model) if own else None  # Qwen said this model's limit is used up: it is not sent
                if known is None:
                    if not budget.take():
                        # Only a re-run (the server's after a 401) starts with nothing left.
                        failure = budget.last_error or QwenError(f"no sends left after {budget.limit} to Qwen")
                        logger.warning("Gave up after %d sends to Qwen for one request: %s", budget.limit,
                                       failure.message)
                        raise failure
                    # Every send, re-sends included, goes through the same pacing; a new chat with a random extra gap.
                    await slot.pace(new_chat=target.chat_id is None)
                    timing.queued = queued + slot.waited
                    _note_queued(timing.queued)
                    timing.attempt()
                info = _TurnInfo(detect=detect, patterns=patterns, release=slot.release, timing=timing, stall=stall,
                                 asked=plan.requested, kind=_send_kind(request))
                streamed = False
                undo: str | None = None
                error: QwenError | None = None
                limits = usage.chat_limited, usage.model_limits.get(_model_key(model))  # as this send begins
                if request.may_send is not None:
                    await request.may_send()
                if request.on_model is not None:
                    request.on_model(model)
                try:
                    if known is not None:
                        raise known
                    if target.chat_id is None:
                        from .chat_log import CREATOR

                        mark = CREATOR.set(None)
                        try:
                            target.chat_id = await self._transport.create_chat(
                                model=model, chat_type=request.chat_type, chat_mode=chat_mode, token=request.token,
                                project_id=request.project_id,
                            )
                            owner = CREATOR.get()
                        finally:
                            CREATOR.reset(mark)
                        target.created = True
                        created(target.chat_id)
                        made = target.attempt(model)
                        untitled[target.chat_id] = (made, await self._record_chat(made, target.chat_id, owner))
                    attempt = self._fitted(target.attempt(model))
                    undo = self._undo(target, can_leave)
                    # The last send allowed returns even a refusal: there is nothing to send it to.
                    info.may_retry = detect != "off" and undo is not None and plan.has_next("refusal") and budget.left > 0
                    streamed, info.new_chat = True, target.created
                    budget.posted += 1
                    # After _turn parses tools and decides retries, before chat reuse keys the visible reply.
                    keep = KeepFilter() if _visible_text(attempt) else None
                    turn = self._recorded(info, self._turn(attempt, chat_id=target.chat_id, prompt=build_prompt(attempt),
                                                           chat_mode=chat_mode, info=info))
                    try:
                        async for event in turn:
                            if note and plan.fell_back and isinstance(event, _ANSWER_EVENTS):
                                # Reasoning, never content: tool-call text and the reply stay byte for byte.
                                note = False
                                yield ReasoningEvent(_backup_note(plan, reasoned))
                            if isinstance(event, DoneEvent):
                                # Before the yield: a consumer may close this generator as soon as it has the DoneEvent.
                                self._turn_done(event)
                                self._title_once(untitled, event.conversation_id)
                                if own:
                                    usage.note_chat_ok(limits[0])
                                    usage.note_model_ok(model, limits[1])
                                if target.action == "edit":
                                    REFUSALS.branch_accepted()
                                if refusals and not info.refused:
                                    REFUSALS.recovered += 1
                            shown = True
                            reasoned = reasoned or isinstance(event, ReasoningEvent)
                            if keep is not None:
                                if isinstance(event, ContentEvent):
                                    text = keep.feed(event.text)
                                    if attempt.tools and attempt.emit_tool_calls:
                                        text += keep.finish()  # the entire text in one event
                                    if not text:
                                        continue
                                    event = ContentEvent(text)
                                elif isinstance(event, (UsageEvent, ToolCallsEvent, DoneEvent, ErrorEvent)):
                                    if tail := keep.finish():
                                        yield ContentEvent(tail)
                            yield event
                    finally:
                        # Closing this generator early must abort the upstream request now, not at GC.
                        await turn.aclose()
                    return
                except _Refused:
                    refusals += 1
                    reason: str | None = "refusal"
                    if target.action == "edit":
                        REFUSALS.branch_accepted()  # Qwen answered the branch, if only with another refusal
                except QwenError as exc:
                    error = budget.last_error = exc
                    if streamed and not (exc.posted and getattr(exc, "sent", True)):
                        budget.posted -= 1
                    if not streamed and known is None:
                        SENDS.limit(exc, account=self._owner(request.token), model=model)  # met by the chat's creation
                    rejected = streamed and fallback.is_rejection(exc)
                    if rejected and target.action == "edit":
                        REFUSALS.branch_failed(exc)
                    if isinstance(exc, QuotaExhausted):
                        if own:
                            usage.note_chat_limit(exc)  # the account's limit: never sent again, no backup model (reason_for)
                    elif isinstance(exc, ModelQuotaExhausted):
                        # One model's limit: never sent to it again now; a backup model may take it (reason_for).
                        exc.model = exc.model or _model_key(model)
                        if known is None and own:
                            usage.note_model_limit(exc)
                        if requested_limit is None and exc.model == _model_key(plan.requested):
                            requested_limit = exc
                        elif exc.model not in limited_backups and exc.model != _model_key(plan.requested):
                            limited_backups.append(exc.model)
                    elif not budget.left:
                        pass
                    elif isinstance(exc, UpstreamStalled) and not exc.output:
                        if can_leave and plan.has_next("upstream"):
                            pass  # a backup model takes it, in a new chat (below)
                        elif stalled or not can_leave:
                            logger.warning("%s; not sent to the web chat again (%s): Qwen Code takes the turn if "
                                           "QWEN_CODE_MODE allows it, else it fails", exc.message,
                                           "it stalled twice" if stalled else "it cannot move to a new chat")
                        else:
                            # A new chat: the stalled message stays in the old one, where Qwen may still be writing.
                            stalled = True
                            logger.warning("%s; sending the turn once more to %s in a new chat with the whole history",
                                           exc.message, model)
                            _note_switch(model, model, "stall")
                            if request.on_leave is not None:
                                request.on_leave(target.chat_id, "stalled")
                            if reasoned:
                                yield ReasoningEvent(f"\n\n[retrying {model}]\n\n")
                            whole = whole or await self._whole(request)
                            target = _Target(whole, None, None)
                            continue
                    elif isinstance(exc, RateLimited):
                        rate_sends += 1
                        # A sent video request may already be charged, so it is never sent again.
                        if rate_sends < RATE_LIMIT_SENDS and not (streamed and request.chat_type == "t2v"):
                            logger.warning("Qwen rate limit; sending again in %g s (%d/%d).", self.retry_delay,
                                           rate_sends + 1, RATE_LIMIT_SENDS)
                            await asyncio.sleep(self.retry_delay)
                            continue
                    elif rejected and can_leave and (
                        not moved_branch if target.action == "edit" else not (moved_turn or target.created)
                    ):
                        if target.action == "edit":
                            moved_branch = True
                            logger.warning("Qwen rejected the edit-style branch in chat %s (%s); sending the whole "
                                           "history to %s in a new chat", target.chat_id, exc.message, model)
                        else:
                            moved_turn = True
                            logger.warning("Qwen rejected the turn in chat %s (%s); sending the whole history to %s "
                                           "in a new chat", target.chat_id, exc.message, model)
                        if request.on_leave is not None:
                            request.on_leave(target.chat_id, "rejected")
                        whole = whole or await self._whole(request)
                        target = _Target(whole, None, None)
                        continue
                    if request.hold is not None and not shown and model == plan.requested and request.hold(exc):
                        raise
                    reason = fallback.reason_for(exc, output_started=info.output)
                    if not reason:
                        undo = None
                    elif known is not None:
                        undo = "again"  # nothing was sent: the next model goes where this one would have
                    elif isinstance(exc, UpstreamStalled):
                        undo = "new_chat" if can_leave else None  # Qwen may still be writing in that chat
                    else:
                        undo = self._undo(target, can_leave)
                next_model = plan.next(reason) if reason and undo and budget.left else None
                if next_model is not None and (smaller := await self._smaller(request, target, next_model, slot)) is not None:
                    whole, undo = smaller, "new_chat"
                if next_model is None:
                    failure = error or QwenError("the reply was a refusal and could not be sent again")
                    if requested_limit is not None and reason:
                        # The client asked for a model that is limited; a backup's own failure is told with it.
                        failure = _limited_too(requested_limit, limited_backups,
                                               None if isinstance(failure, ModelQuotaExhausted) else (model, failure))
                    if not budget.left:
                        logger.warning("Gave up after %d sends to Qwen for one request: %s", budget.limit,
                                       failure.message)
                    if isinstance(failure, ModelUnavailable):
                        failure = ModelUnavailable(await self._model_message(model, request.token, failure),
                                                   details=failure.details)
                    if shown:
                        yield ErrorEvent(failure)
                        return
                    raise failure
                rate_sends = 0
                if reason == "refusal":
                    REFUSALS.retried += 1
                why = "refused the request" if error is None else f"failed before output ({reason}: {error.message})"
                where = (f"as an edit in chat {target.chat_id}" if undo == "branch"
                         else f"in chat {target.chat_id}" if undo == "again" and target.chat_id else "in a new chat")
                logger.warning("%s %s; sending the turn to %s %s", model, why, next_model, where)
                _note_switch(model, next_model, reason)
                if undo == "new_chat" and isinstance(error, UpstreamStalled) and request.on_leave is not None:
                    request.on_leave(target.chat_id, "stalled")
                if reasoned:
                    yield ReasoningEvent(f"\n\n[{'retrying' if next_model == model else 'switched to'} {next_model}]\n\n")
                if undo == "branch":
                    target = _Target(target.request, target.chat_id, target.parent, "edit", target.created)
                elif undo == "new_chat":
                    whole = whole or await self._whole(request)
                    target = _Target(whole, None, None)
        finally:
            slot.release()
            for chat_id in list(untitled):
                # Left after a refusal, a rejection or a failure: it stays in the user's history, so it gets a title.
                self._title_once(untitled, chat_id)

    def _undo(self, target: _Target, can_leave: bool) -> str | None:
        """How a turn is sent again: ``again`` (no chat yet), ``branch`` (edit in the same chat), ``new_chat``, or None."""
        if target.chat_id is None:
            return "again"
        if getattr(self.settings, "refusal_undo", True) and REFUSALS.undo_in_chat:
            return "branch"
        return "new_chat" if can_leave else None

    async def _whole(self, request: ChatRequest) -> ChatRequest:
        """The turn as a new chat with the whole history (a follow-up's ``history``), prepared."""
        timings.current().failed()  # the attempt that did not answer ends here: the re-uploads are upload time
        return await self._prepare(dataclasses.replace(
            request, messages=list(request.history or request.messages), followup=False, conversation_id=None,
            parent_id=None, history=None,
        ))

    async def _smaller(self, request: ChatRequest, target: _Target, model: str, slot: Any) -> ChatRequest | None:
        """The turn, prepared for a new chat with a summary of its earlier part, when the backup ``model`` is sent less at
        most than the one asked for and the conversation is longer than that. None: it goes to ``model`` as it is."""
        if (request.smaller is None or self._prompt_cap(model) >= self._prompt_cap(request.model)
                or self._over(dataclasses.replace(target.request, model=model)) <= 0):
            return None
        timings.current().failed()  # the summary has a time of its own
        slot.release()  # its turns need one
        made = await request.smaller(model)
        await slot.acquire()
        if made is None:
            return None
        turn, goes = made
        try:
            turn = await self._prepare(turn)
        except QwenError as exc:
            logger.warning("The files of the conversation could not go to a new chat of %s (%s)", model, exc.message)
            return None
        goes()
        return turn

    async def _prepare(self, request: ChatRequest) -> ChatRequest:
        return await self._attach_parts(request)

    # -- the chat record and titles -------------------------------------------

    async def _record_chat(self, request: ChatRequest, chat_id: str, owner: str | None) -> str:
        """Record a chat this request created; returns its title source (``chat_log.title_source``)."""
        from .chat_log import CHATS, OWNER_WAIT, ChatRecord
        from .chats import key_owner
        from .contracts import is_chat_uuid

        _note_chat("new", chat_id)
        if request.token and is_chat_uuid(chat_id):
            try:
                owner = await asyncio.wait_for(key_owner(self._transport, request.token), OWNER_WAIT)
            except Exception:
                owner = None  # the turn goes on; only Forget will be available
        now = time.time()
        source = ""
        try:
            source = self._title_source(request)
            CHATS.add(ChatRecord(chat_id, request.account, request.project_id, self._project_name(request.project_id),
                                 None, request.model, now, now, source, owner))
        except Exception as exc:  # the record is bookkeeping; the turn goes on
            logger.warning("Could not record chat %s: %s", chat_id, exc)
        return source

    def _title_source(self, request: ChatRequest) -> str:
        from .chat_log import SOURCE_MAX, first_line, title_source
        from .context_blocks import skip_patterns

        if request.title_text:
            return (first_line(request.title_text) or "")[:SOURCE_MAX]
        return title_source(request.messages, skip_patterns(getattr(self.settings, "title_skip", "")))

    def _project_name(self, project_id: str | None) -> str | None:
        return self.account.projects.name_of(project_id)

    def _turn_done(self, done: DoneEvent) -> None:
        from .chat_log import CHATS

        try:
            CHATS.touch(done.conversation_id)
        except Exception as exc:
            logger.warning("Could not update the record of chat %s: %s", done.conversation_id, exc)

    def _title_once(self, untitled: dict[str, tuple[ChatRequest, str]], chat_id: str) -> None:
        """Rename a chat this request created, in the background, once: after its first turn, or when it is left."""
        from .chat_log import chat_title

        if chat_id not in untitled:
            return
        request, source = untitled.pop(chat_id)
        try:
            title = chat_title(getattr(self.settings, "chat_title", None), source=source,
                               project=self._project_name(request.project_id), model=request.model)
            if title:
                task = asyncio.ensure_future(self._set_title(chat_id, title, request.token))
                self._background.add(task)
                task.add_done_callback(self._background.discard)
        except Exception as exc:  # e.g. the loop is closing: the title is cosmetic
            logger.warning("Could not set the title of chat %s: %s", chat_id, exc)

    async def _set_title(self, chat_id: str, title: str, token: str | None) -> None:
        """Rename a new chat; runs in the background and never fails the request."""
        from .chat_log import CHATS
        from .chats import rename_chat

        try:
            await rename_chat(self._transport, chat_id, title, token=token)
        except Exception as exc:
            status = getattr(exc, "status", None)
            logger.warning("Could not set the title of chat %s (status %s): %s", chat_id,
                           status if status is not None else "none", getattr(exc, "message", None) or exc)
            return
        CHATS.set_title(chat_id, title)
        logger.debug("Titled chat %s: %s", chat_id, title)

    @staticmethod
    async def _recorded(info: _TurnInfo, turn: AsyncIterator[StreamEvent]) -> AsyncIterator[StreamEvent]:
        """The events of ``turn``, with how it ended in the record of sends."""

        def ended(how: str | BaseException) -> None:
            if info.send is None or info.decoder is None:
                return  # it was not sent
            decoder = info.decoder
            # The limit's own sentence can come as an answer: only what went on to the caller shows there was one.
            began = info.output if isinstance(how, (QuotaExhausted, ModelQuotaExhausted)) \
                else bool(decoder.events or decoder.function_calls or decoder.video_task)
            info.send.end(how, usage=decoder.reported, began=began)

        try:
            async for event in turn:
                if isinstance(event, ErrorEvent):
                    ended(event.error)
                elif isinstance(event, DoneEvent):
                    ended("refusal" if info.refused else "ok")
                yield event
        except BaseException as exc:  # a client that left is a CancelledError or a GeneratorExit
            ended("refusal" if isinstance(exc, _Refused) else exc)
            raise
        finally:
            await _aclose(turn)

    async def _turn(
        self, request: ChatRequest, *, chat_id: str, prompt: str, chat_mode: ChatMode, info: _TurnInfo | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """One send. Raises before output (content, tool calls, media), and :class:`_Refused` for a refusal
        while ``info.may_retry``; reasoning may already have been yielded then."""
        from .tools import looks_like_tool_refusal, split_tool_calls, tool_names

        info = info or _TurnInfo()
        payload = completion_payload(request, chat_id=chat_id, prompt=prompt, chat_mode=chat_mode)
        decoder = ChunkDecoder(media_kind=_media_kind(request.chat_type))
        hold_content = bool(request.tools) and request.emit_tool_calls
        offered = set(tool_names(request.tools or [])) if hold_content else set()
        settings = self.settings
        mlx = getattr(settings, "mlx_mode", "off") != "off" and _visible_text(request)
        review = getattr(settings, "mlx_review", "off") if mlx else "off"
        review_plain = review == "all" and not hold_content
        text_only = True  # Track partial native calls and truncation even with MLX off.
        held: list[str] = []
        # Reasoning is held too while a refusal could still be retried: nothing may reach the caller before that.
        held_reasoning: list[StreamEvent] = []
        reasoning: list[str] = []
        # Without tools, the opening of the answer is held until it is clearly not a refusal (REFUSAL_HOLD_CHARS at most).
        opening: list[ContentEvent] | None = [] if info.may_retry and info.detect == "all" and not hold_content else None
        # An answer that may turn out to be, as a whole, Qwen's per-model limit sentence is held until it cannot.
        limit_held: list[str] | None = None if hold_content else []
        folder = settings.dump_sse
        dump = SseDump(folder) if folder else None
        timing = info.timing
        timing.send(thinking_mode_of(payload["messages"][0]["feature_config"]))
        info.decoder = decoder
        info.send = timing.sending = SENDS.send(
            account=self._owner(request.token), route=WEB, model=request.model, asked=info.asked or request.model,
            kind=info.kind, after=timing.sending, chat_type=request.chat_type, new_chat=info.new_chat, chars=len(prompt))
        info.send.begin()
        watch = StallWatch(info.stall, decoder, timing, chat_id, self.account)
        raw = self._transport.stream(completion_path(chat_id), payload, token=request.token)
        try:
            chunks = _teed(guarded(raw, watch), dump)
            async for chunk in iter_sse_json(chunks, on_skip=decoder.mark_incomplete):
                events = decoder.feed(chunk)
                if text_only and (offered or review_plain) and _skip_assist(chunk):
                    text_only = False
                watch.fed()
                timing.chunk(events, decoder.function_calls or decoder.generating)
                for event in events:
                    if limit_held is not None and isinstance(event, ContentEvent):
                        limit_held.append(event.text)
                        if may_be_model_limit("".join(limit_held)):
                            continue
                        event, limit_held = ContentEvent("".join(limit_held)), None
                    if isinstance(event, ReasoningEvent):
                        reasoning.append(event.text)
                        if hold_content and info.may_retry:
                            held_reasoning.append(event)
                            continue
                    elif hold_content and isinstance(event, ContentEvent):
                        held.append(event.text)
                        continue
                    elif opening is not None:
                        if isinstance(event, ContentEvent):
                            opening.append(event)
                            verdict = decide_early("".join(e.text for e in opening), reasoning="".join(reasoning),
                                                   extra_patterns=info.patterns)
                            if verdict == "undecided":
                                continue
                            if verdict == "refusal":
                                self._refused(info, "text")
                        released, opening = opening, None
                        for item in released:
                            if review_plain:
                                held.append(item.text)
                            else:
                                info.output = True
                                yield item
                        if isinstance(event, ContentEvent):
                            continue
                    if review_plain and isinstance(event, ContentEvent):
                        held.append(event.text)
                        continue
                    if isinstance(event, (ContentEvent, MediaEvent, ToolCallsEvent)):
                        info.output = True
                    yield event
                if offered.intersection(decoder.function_results):
                    # Qwen tried to run our tool itself and failed; the rest is a retry or an apology.
                    break
        except (QwenError, asyncio.TimeoutError, TimeoutError) as exc:
            error = exc if isinstance(exc, QwenError) else UpstreamTimeout(str(exc) or "Qwen went silent")
            partial = review_plain and bool(held)
            if isinstance(error, UpstreamStalled):
                self._stop_later(chat_id, error.response_id, request.token)
                error.output = info.output or partial
                if info.output:
                    logger.warning("%s; ending the reply with an error: part of it already reached the client",
                                   error.message)
            if decoder.video_task:
                # The task exists and is paid for: a raise would make a caller resend it; poll it instead.
                logger.warning("The stream of video task %s (chat %s) failed after the task started (%s); polling it.",
                               decoder.video_task, chat_id, error.message)
            elif not info.output and not partial:
                if error is exc:
                    raise
                raise error from exc
            else:
                own = self._own_login(request.token)
                if isinstance(error, QuotaExhausted) and own:
                    self.account.usage.note_chat_limit(error)
                elif isinstance(error, ModelQuotaExhausted):
                    error.model = error.model or _model_key(request.model)
                    if own:
                        self.account.usage.note_model_limit(error)
                if partial:
                    # A partial answer would already have streamed without review. Never retry it.
                    info.output = True
                    yield ContentEvent("".join(held))
                yield ErrorEvent(error)
                return
        finally:
            timing.end()
            watch.close()
            await _aclose(raw)
            if dump is not None:
                dump.close()
        if limit_held:
            text = "".join(limit_held)
            _raise_model_limit(text, decoder)
            if opening is not None:
                opening.append(ContentEvent(text))
            elif review_plain:
                held.append(text)
            else:
                info.output = True
                yield ContentEvent(text)
        if opening:
            # The answer ended while its opening was still held.
            text = "".join(e.text for e in opening)
            if decide_early(text, reasoning="".join(reasoning), extra_patterns=info.patterns, final=True) == "refusal":
                self._refused(info, "text")
            if review_plain:
                held.append(text)
            else:
                for item in opening:
                    info.output = True
                    yield item
        native = _native_calls(decoder.function_calls, request.tools or []) if hold_content else []
        if not decoder.events and not native and not decoder.video_task:
            raise EmptyReply("Qwen sent an empty reply; check the browser window for a captcha")
        if decoder.video_task:
            if info.release is not None:
                info.release()  # polling is not a send: it does not count against QWEN_PROXY_MAX_CONCURRENT
            try:
                async for event in self._video_result(decoder.video_task, chat_id, request.token):
                    yield event
            except (QwenError, asyncio.TimeoutError, TimeoutError) as exc:
                # Never raised: a raise before output would make the caller resend, and pay again.
                error = exc if isinstance(exc, QwenError) else UpstreamTimeout(str(exc) or "task poll timed out")
                yield ErrorEvent(error)
                return
            finally:
                timing.end()  # polling for the video is part of its generation
        calls: list[ToolCall] = []
        answer = content = "".join(held)
        text_only = text_only and not (native or info.output or decoder.function_calls or decoder.function_results
                                       or decoder.generating)
        can_repair = text_only and decoder.answer_finished and bool(offered)
        if hold_content:
            if not native:
                _raise_model_limit(answer, decoder)
            calls, content = split_tool_calls(answer, request.tools or [], allow_missing_args_open=can_repair)
            if not native and not calls and info.detect != "off":
                thinking = "".join(reasoning)
                if looks_like_tool_refusal(content, thinking, sorted(offered)):
                    self._refused(info, "tool")
                elif info.detect == "all" and looks_like_refusal(content, reasoning=thinking, extra_patterns=info.patterns):
                    self._refused(info, "text")
        warning = None
        if mlx and text_only and content and not calls and not info.refused:
            # Leave the runtime time to record its own timeout before the caller's backstop.
            timeout = getattr(settings, "mlx_timeout", 4.0) + 0.1
            if can_repair and content == answer and request.tools and answer.lstrip().startswith("{"):
                # Never repair a fragment left by stripping native markup or a stray tag.
                from .mlx_repair import repair

                call = await repair(answer, request.tools, timeout=timeout)
                if call is not None:
                    calls, content = [call], ""
            if (review == "all" or (review == "suspicious" and offered)) and content.strip():
                warning = await _review_warning(content, review, bool(offered), timeout)
                if warning:
                    content = warning
        for event in held_reasoning:
            yield event
        if decoder.usage and not review_plain:
            yield UsageEvent(**decoder.usage)
        if content:
            info.output = True
            yield ContentEvent(content)
        if decoder.usage and review_plain:
            yield UsageEvent(**decoder.usage)
        if native or calls:
            info.output = True
            if native and calls:
                # Qwen can echo a native function_call in the answer text. Keep the native call and its id.
                native_keys = {_call_key(call) for call in native}
                calls = [call for call in calls if _call_key(call) not in native_keys]
            emitted = tuple(native + calls)
            timing.tool_calls = len(emitted)
            yield ToolCallsEvent(emitted)
        # A chat with Qwen's own failed tool run, or one where the model rejected the tools, is a poor base for a follow-up.
        reusable = decoder.reusable and not native and not info.refused and not warning
        yield DoneEvent(chat_id, decoder.response_id, reusable, model=request.model)

    def _stop_later(self, chat_id: str, response_id: str | None, token: str | None) -> None:
        """Tell Qwen to stop writing a stalled reply, in the background: it goes on after the fetch is aborted."""
        if not response_id:
            return
        # An empty context: the request's timing and record are not this task's (as projects._recheck_later).
        task = contextvars.Context().run(asyncio.ensure_future, self._stop(chat_id, response_id, token))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _stop(self, chat_id: str, response_id: str, token: str | None) -> None:
        path = f"{STOP_PATH}?chat_id={check_chat_id(chat_id)}"
        try:
            answer = await self._transport.fetch_json(path, {"chat_id": chat_id, "response_id": response_id},
                                                      token=token)
            raise_for_answer(answer, "stopping the stalled reply")
        except Exception as exc:  # best effort: the turn has moved on
            logger.info("Could not stop the stalled reply %s in chat %s: %s", response_id, chat_id,
                        getattr(exc, "message", None) or type(exc).__name__)
            return
        data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        logger.info("Stopped the stalled reply %s in chat %s%s", response_id, chat_id,
                    f" ({str(data['details'])[:100]})" if data.get("status") is False and data.get("details") else "")

    @staticmethod
    def _refused(info: _TurnInfo, kind: str) -> None:
        """Count a refusal; raise :class:`_Refused` when it may be sent again (nothing of it reached the caller)."""
        info.refused = kind
        REFUSALS.seen += 1
        setattr(REFUSALS, kind, getattr(REFUSALS, kind) + 1)
        if info.may_retry and not info.output:
            raise _Refused(kind)

    async def _video_result(self, task_id: str, chat_id: str, token: str | None) -> AsyncIterator[StreamEvent]:
        """Poll a video task until it has a URL. Errors name the task: Qwen charged for it already.

        Only a clear failure or a 401 ends the wait early. Anything else (running, an unknown
        status, an unreadable answer, a lost poll, success without a URL yet) is polled again
        until the timeout: giving up early loses a paid video.
        """
        timeout = float(getattr(self.settings, "video_timeout", None) or self.video_timeout)
        deadline = time.monotonic() + timeout
        where = f"video task {task_id} (chat {chat_id})"
        warned = False
        logger.info("Waiting for %s, up to %g s.", where, timeout)
        while True:
            try:
                answer = await self._transport.fetch_json(TASK_STATUS_PATH + task_id, method="GET", token=token)
            except AuthError:
                raise
            except QwenError as exc:
                answer = {"error": exc.message}
            data = _task_status(answer)
            status = str(data.get("task_status") or "").lower()
            url = _video_url(data) if status in _TASK_DONE else None
            if url:
                yield MediaEvent(url, "video")
                yield MediaDoneEvent("video")
                return
            if status in _TASK_FAILED:
                why = data.get("message") or data.get("error_code") or data.get("detail") or status
                raise QwenError(f"{where} failed: {why}")
            if not status and answer.get("status") == 401:
                raise AuthError(f"{where}: Qwen answered 401 while polling; the video may still finish", status=401)
            if status not in _TASK_PENDING and not warned:
                warned = True
                logger.warning("Polling %s gave no usable status (%.200s); polling on until the timeout.", where, answer)
            else:
                # "running" can carry a message, e.g. that the watermark is still being applied.
                logger.debug("Polling %s: %s %s", where, status or "?", data.get("message") or "")
            if time.monotonic() >= deadline:
                last = status or f"unreadable: {str(answer)[:200]}"
                raise UpstreamTimeout(
                    f"{where} still not ready after {timeout:g} s (last status {last}); it was paid for, so do not "
                    f"resend: poll GET {TASK_STATUS_PATH}{task_id} or open the chat on chat.qwen.ai"
                )
            await asyncio.sleep(self.video_poll_interval)

    async def _attach_parts(self, request: ChatRequest) -> ChatRequest:
        """Upload the turn's attachments and attach them as Qwen files, each once: tool results over
        :data:`LARGE_RESULT_CHARS` as before (``_offload_large_results``), then ``image_url`` parts (data: or http(s)
        URLs only) and file parts (``attachments.file_part``) in message order. Every part is checked before the first
        upload. The turn is ONE Qwen message however many messages it folds (a new chat with the whole history), so
        Qwen's per-message caps apply to the parts with the request's own ``files`` (``attachments.fit``); offloaded
        tool results neither count nor give way. Text over the caps is written into the prompt, and a PDF, Office
        file or image over them is named at its place instead, with one WARNING and ``timing.not_attached``.

        From the first upload Qwen refuses for a limit on, tool results stay whole in the prompt and text files are
        written into it (:meth:`_fitted` shortens them). Any other file fails the turn with that error when it belongs
        to the newest user message or the limit is a short one; under the daily limit (:class:`UploadQuotaExhausted`)
        an older one is named at its place, with one WARNING, or it would block its conversation for the day."""
        from .attachments import (MAX_DOCUMENTS, MAX_IMAGES, check_count, file_part, fit, forget, image_label,
                                  inline_text, left_out, missing)

        found: list[_Attachment] = []
        keys: dict[Any, _Attachment] = {}
        images = 0
        for i, message in enumerate(request.messages):
            content = message.get("content") if isinstance(message, dict) else None
            check_count(i, content)
            for j, part in enumerate(content if isinstance(content, list) else []):
                url = _image_part_url(part)
                if url is not None and not url.startswith(("data:", "https://", "http://")):
                    raise InvalidRequest("image_url must be a data: URL or an http(s) URL")
                item = url if url is not None else file_part(part, f"messages[{i}].content[{j}]")
                if item is None:
                    continue
                key = item if isinstance(item, str) else (item.filename, item.data)
                if key in keys:
                    keys[key].places.append((i, j))
                    continue
                if isinstance(item, str):
                    images += 1
                    name = _image_name(item, images)
                    found.append(_Attachment("image", item, name or image_label(item), [(i, j)], name))
                else:
                    found.append(_Attachment(item.kind, item, item.filename, [(i, j)]))
                keys[key] = found[-1]
        keys.clear()  # its keys hold the files' bytes, which go as each is uploaded
        own = request.files
        request, limit, inlined = await self._offload_large_results(request)
        if not found:
            return self._checked(request, limit, inlined)
        taken_images = sum(1 for f in own if f.get("file_class") == "vision")
        inline, left = fit([a.kind for a in found], documents=MAX_DOCUMENTS - (len(own) - taken_images),
                           images=MAX_IMAGES - taken_images)
        if left and request.all_files:
            raise AccountError(f"the conversation has more files than Qwen takes in one message ({len(left)} too many)")
        messages = [dict(m) if isinstance(m, dict) else m for m in request.messages]

        def write(attachment: _Attachment, part: JsonDict) -> None:
            for i, j in attachment.places:
                content = messages[i]["content"] = list(messages[i]["content"])
                forget(content[j])
                content[j] = part

        for n in sorted(inline | left):
            attachment = found[n]
            write(attachment, {"type": "text", "text": (
                inline_text(attachment.name, attachment.item.text()) if n in inline
                else left_out(attachment.name, attachment.kind))})
        if inline or left:
            logger.warning(
                "Qwen takes at most %d documents and %d images in one message, and this turn holds %d and %d: %s",
                MAX_DOCUMENTS, MAX_IMAGES, sum(a.kind != "image" for a in found) + len(own) - taken_images,
                sum(a.kind == "image" for a in found) + taken_images, "; ".join(
                    f"{what} {len(group)} ({', '.join(found[n].name for n in sorted(group))})"
                    for what, group in (("written into the prompt as text", inline),
                                        ("named in it but not attached", left)) if group))
            timings.current().not_attached += len(left)
        files = list(request.files)
        asking = _newest_user(messages)
        gone: list[str] = []
        for n in [n for n in range(len(found)) if n not in inline and n not in left]:
            attachment = found[n]
            if limit is None:
                try:
                    if isinstance(attachment.item, str):
                        source = UploadSource(url=attachment.item, filename=attachment.upload_name)
                        files.append(await self._timed_upload(source, request.token))
                    else:
                        logger.info("Uploading %s for the turn", attachment.item.describe())
                        files.append(await self._timed_upload(attachment.item.source(), request.token,
                                                              parse=attachment.kind != "image"))
                        for i, j in attachment.places:
                            forget(request.messages[i]["content"][j])
                except RateLimited as exc:
                    limit = exc
            if limit is not None:
                newest = any(i in asking for i, _ in attachment.places)
                if attachment.kind == "text":
                    write(attachment, _FileText(attachment.name, attachment.item.text(), newest))
                    inlined += 1
                elif newest or request.all_files or not isinstance(limit, UploadQuotaExhausted):
                    raise limit
                else:
                    write(attachment, {"type": "text", "text": missing(attachment.name, attachment.kind)})
                    gone.append(attachment.name)
            attachment.item = None  # its bytes can go
        if gone:
            logger.warning("Qwen's daily file-upload limit: %d file(s) of an earlier message are named in the prompt but "
                           "not attached (%s)", len(gone), ", ".join(gone))
            _note_upload_limit(limit, missing=len(gone))
        return self._checked(dataclasses.replace(request, messages=messages, files=files), limit, inlined)

    def _checked(self, request: ChatRequest, limit: RateLimited | None, inlined: int) -> ChatRequest:
        """The prepared turn, once ``limit`` put ``inlined`` files into its text. The limit's error only when a text file
        of the newest user message does not fit: it cannot be shortened without the client knowing. One no longer than a
        tool result that always goes inline may go over the size, or typed text over it would be refused for the file."""
        if not inlined:
            return request
        from .model_info import prompt_chars

        _note_upload_limit(limit, inlined=inlined)
        new = [part for part in _file_texts(request.messages) if part.newest]
        if sum(prompt_chars(part.whole) for part in new) <= LARGE_RESULT_CHARS:
            return request
        over = _shorten(request.messages, self._over(request))[1]
        if over <= 0:
            return request
        cap = self._prompt_cap(request.model)
        why = (f"{', '.join(f'{part.name} ({len(part.whole)} characters)' for part in new)} would have to go as text, and "
               f"the prompt is then about {cap + over} characters long (dense text counted double), over the {cap} that "
               f"{request.model} is sent at most")
        if isinstance(limit, UploadQuotaExhausted):
            raise UploadQuotaExhausted(f"{limit.message}. {why}", recovers_at=limit.recovers_at, said=limit.said)
        raise RateLimited(f"{limit.message}. {why}", status=limit.status)

    def _prompt_cap(self, model: str) -> int:
        """The most sent to ``model`` in one chat when text had to replace uploads."""
        from .model_info import prompt_cap

        return prompt_cap(model, self.account.live, self.settings)

    def _over(self, request: ChatRequest) -> int:
        """By how much the prompt, with what a reused chat holds already, is over the model's size."""
        from .model_info import prompt_chars

        size = prompt_chars(build_prompt(request))
        if request.followup and request.history:
            held = request.history[:_newest(request.history)]
            size += prompt_chars(build_prompt(dataclasses.replace(request, messages=held, history=None, followup=False,
                                                                  tools=None)))
        return size - self._prompt_cap(request.model)

    def _fitted(self, attempt: ChatRequest) -> ChatRequest:
        """``attempt`` with what an upload limit left in its text shortened to what its model is sent. A large tool
        result is whole here only for that reason; typed text over the size goes as it is, as it does with uploads."""
        if not any(map(_is_large_result, attempt.messages)) and not _file_texts(attempt.messages):
            return attempt
        messages, _, shortened, cut = _shorten(attempt.messages, self._over(attempt))
        if shortened:
            logger.info("Left %d characters of %d tool result(s) or text file(s) out of the prompt: they cannot be "
                        "uploaded and %s is not sent them all as text", cut, shortened, attempt.model)
            _note_upload_limit(None, shortened=shortened, left_out_chars=cut)
        return dataclasses.replace(attempt, messages=messages)

    async def _model_message(self, model: str, token: str | None, exc: ModelUnavailable) -> str:
        try:
            logged_in = await self.logged_in(token)
        except Exception:  # the hint is best-effort; the original error stands
            return exc.message
        if logged_in:
            return f"model {model!r} is not available to this Qwen account ({exc.message})"
        return (
            f"model {model!r} is not available to guests; log in to chat.qwen.ai "
            f"or pass a Qwen API key ({exc.message})"
        )

    async def _offload_large_results(self, request: ChatRequest) -> tuple[ChatRequest, RateLimited | None, int]:
        """Upload tool results over 30 000 chars as text files and keep a preview inline (spec §5). Once Qwen refuses
        one for a limit (returned, with how many it left) the rest stay as they are."""
        limit: RateLimited | None = None
        whole = 0
        if not any(_is_large_result(m) for m in request.messages):
            return request, limit, whole
        messages: list[Message] = []
        files: list[UploadedFile] = list(request.files)
        for n, message in enumerate(request.messages):
            if not _is_large_result(message):
                messages.append(message)
                continue
            content: str = message["content"]
            name = f"tool-result-{message.get('tool_call_id') or n}.txt"
            if limit is None:
                try:
                    files.append(await self._timed_upload(
                        UploadSource(data=content.encode("utf-8"), filename=name, content_type="text/plain"), request.token,
                    ))
                except RateLimited as exc:
                    if request.kind == "summary":  # one of a cut result would lack its end without a word
                        from .handoff import UploadRefused

                        raise UploadRefused(exc.message) from exc
                    limit = exc
            if limit is not None:
                messages.append(message)
                whole += 1
                continue
            messages.append(_previewed(message, name))
        return dataclasses.replace(request, messages=messages, files=files), limit, whole

    # -- other endpoints ---------------------------------------------------

    async def fetch_models(self, token: str | None = None) -> list[str]:
        """Live model ids; the raw items are kept in the account's ``live`` list (context windows, reuse caps)."""
        answer = await self._transport.fetch_json(MODELS_PATH, method="GET", token=token)
        raise_for_answer(answer, "listing models")
        data = answer.get("data")
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise QwenError(f"unexpected model list: {str(answer)[:300]}")
        self.account.live.remember(items)
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]

    async def logged_in(self, token: str | None = None) -> bool:
        """Raises when Qwen does not say: that is no reason to ask for another API key."""
        if not token:
            return await self._transport.logged_in()
        answer = await self._transport.fetch_json(AUTHS_URL, method="GET", token=token)
        login = read_login(answer, answer.get("status") if "raw" in answer else 200)
        if login.state == "unknown":
            raise QwenError(login.problem, status=login.status)
        return login.state == "in"

    async def upload(self, source: UploadSource, *, token: str | None = None) -> UploadedFile:
        """Upload one file. While Qwen's upload limit for the account is remembered (``usage.upload_limit``) it is
        raised without asking."""
        from .upload import upload

        usage, own, owner = self.account.usage, self._own_login(token), self._owner(token)
        before, known = usage.upload, usage.upload_limit() if own else None
        if known is not None:
            _note_upload_limit(known)
            raise known
        started, asked = SENDS.clock(), []
        try:
            uploaded = await upload(self._transport, source, token=token, asking=asked.append)
        except BaseException as exc:
            if asked:
                SENDS.upload(owner, started, asked[0], exc)
            if isinstance(exc, RateLimited):
                self._upload_refused(exc, token)
            raise
        SENDS.upload(owner, started, asked[0])
        if own:
            usage.note_upload_ok(before)
        return uploaded

    def _own_login(self, token: str | None) -> bool:
        """False for the token of an API key a caller brought: another Qwen login, with limits of its own."""
        from .apikey import KEYS, default_login

        if not token:
            return True
        _, key = default_login(self.settings)
        return bool(key) and KEYS.holds(key, token)

    def _owner(self, token: str | None) -> str:
        """Whose sends and uploads with ``token`` are, in the record of them (``send_log``)."""
        if self.account.id is not None:
            return self.account.id
        return accounts.DEFAULT if self._own_login(token) else CALLER

    def _upload_refused(self, exc: RateLimited, token: str | None) -> None:
        _note_upload_limit(exc)
        if not isinstance(exc, UploadQuotaExhausted):
            logger.warning("%s; not taken for the daily limit, so the next turn tries again", exc.message)
        elif self._own_login(token):
            self.account.usage.note_upload_limit(exc)

    async def _timed_upload(self, source: UploadSource, token: str | None, *, parse: bool = False) -> UploadedFile:
        """An upload for the turn's own messages, counted in the request's ``upload_ms`` and ``uploads``; ``parse``:
        a document Qwen parses before it is attached (``upload.parse_file``), its wait counted too."""
        from .upload import parse_file

        started = timings.clock()
        taken = 1
        try:
            try:
                uploaded = await self.upload(source, token=token)
            except RateLimited:
                taken = 0
                raise
            if parse:
                try:
                    await parse_file(self._transport, uploaded, token=token)
                except RateLimited as exc:
                    self._upload_refused(exc, token)
                    SENDS.limit(exc, account=self._owner(token))
                    raise
            return uploaded
        finally:
            timings.current().uploaded(started, taken)

    async def speech(self, request: SpeechRequest) -> SpeechResult:
        from .tts import speech

        return await speech(self, request, owner=self._owner(request.token))

    async def tts_config(self, token: str | None = None) -> JsonDict:
        from .tts import tts_config

        return await tts_config(self._transport, token)


def _skip_assist(chunk: JsonDict) -> bool:
    # Even incomplete native deltas (no name) or an explicit truncation rule out a text-only repair.
    for choice in chunk.get("choices") or []:
        if not isinstance(choice, dict) or choice.get("finish_reason") not in (None, "stop"):
            return True
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict) or delta.get("role") in ("function", "tool"):
            return True
        if delta.get("function_call") is not None or delta.get("tool_calls") is not None:
            return True
    return False


async def _review_warning(content: str, mode: str, tools: bool, timeout: float) -> str | None:
    try:
        from .mlx_review import review_answer

        return await asyncio.wait_for(review_answer(content, mode=mode, tools=tools), timeout)
    except Exception:  # an unavailable reviewer must not cost the caller the answer
        return None


def _call_key(call: ToolCall) -> tuple[str, str]:
    return call.name, json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)


def _native_calls(raw: list[list[str]], tools: list[Any]) -> list[ToolCall]:
    from .tools import native_tool_call

    calls, seen = [], set()
    for name, arguments in raw:
        call = native_tool_call(name, arguments, tools)
        if call is None:
            continue
        key = _call_key(call)
        if key not in seen:
            seen.add(key)
            calls.append(call)
    return calls


def _task_status(answer: JsonDict) -> JsonDict:
    """The status object of a task poll: Qwen answers it flat; a ``{"data": {...}}`` wrapper is accepted too."""
    if "task_status" in answer:
        return answer
    data = answer.get("data")
    return data if isinstance(data, dict) else {}


def _video_url(data: JsonDict) -> str | None:
    # chat.qwen.ai reads data.content on success; other shapes are searched as a fallback.
    content = data.get("content")
    if isinstance(content, str) and content.strip().startswith(("https://", "http://")):
        return content.strip()
    stack: list[Any] = [data]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str) and value.startswith("http") and ".mp4" in value.lower():
            return value
    return None


def _image_part_url(part: Any) -> str | None:
    """The URL of an OpenAI ``image_url`` (or Responses ``input_image``) content part."""
    if not isinstance(part, dict) or part.get("type") not in ("image_url", "input_image"):
        return None
    value = part.get("image_url")
    if isinstance(value, dict):
        value = value.get("url")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _image_name(url: str, n: int) -> str | None:
    """The name Qwen gets for the turn's ``n``-th ``image_url`` upload from a ``data:`` URL, which carries none:
    ``image-1.png``, the extension from its MIME type. None for an http(s) URL: upload._read takes its last path
    segment (``attachments.clean_name``). Not part of the chat-reuse key, which is the part as the client sent it."""
    from .attachments import IMAGE_TYPES

    if not url.startswith("data:"):
        return None
    mime = url[5:].partition(",")[0].split(";", 1)[0].strip().lower()
    extension = next((e for e, t in IMAGE_TYPES.items() if t == mime), None) or mimetypes.guess_extension(mime) or ""
    return f"image-{n}{extension}"


def _previewed(message: Message, name: str) -> Message:
    """A large tool result once it is uploaded as ``name``."""
    content: str = message["content"]
    return {
        **message,
        "content": f"{content[:LARGE_RESULT_PREVIEW]}\n…[{len(content)} chars; the full result is in the attached file {name}]",
    }


def new_chat_chars(request: ChatRequest) -> int:
    """``model_info.prompt_chars`` of the whole prompt ``request`` makes in a new chat (system text, tool definitions and
    ``preface`` included) once its files are uploaded: about what :meth:`QwenClient._over` measures of the prepared turn."""
    from .model_info import prompt_chars

    messages = [_previewed(m, "tool-result.txt") if _is_large_result(m) else m for m in request.messages]
    return prompt_chars(build_prompt(dataclasses.replace(request, messages=messages, followup=False, history=None)))


def _is_large_result(message: Message) -> bool:
    return (
        isinstance(message, dict)
        and message.get("role") in ("tool", "function")
        and isinstance(message.get("content"), str)
        and len(message["content"]) > LARGE_RESULT_CHARS
    )


def _newest(messages: list[Message]) -> int:
    """Where the messages after the last reply begin."""
    return next((n + 1 for n in range(len(messages) - 1, -1, -1)
                 if isinstance(messages[n], dict) and messages[n].get("role") == "assistant"), 0)


def _newest_user(messages: list[Message]) -> range:
    """The newest user message, with user messages directly before it: what the person asks now."""
    users = [isinstance(m, dict) and m.get("role") == "user" for m in messages]
    last = first = max((n for n, user in enumerate(users) if user), default=-1)
    while first > 0 and users[first - 1]:
        first -= 1
    return range(max(first, 0), last + 1)


def _file_texts(messages: list[Message]) -> list[_FileText]:
    return [part for m in messages if isinstance(m, dict) and isinstance(m.get("content"), list)
            for part in m["content"] if isinstance(part, _FileText)]


def _shorten(messages: list[Message], over: int) -> tuple[list[Message], int, int, int]:
    """``messages`` with their prompt ``over`` fewer ``model_info.prompt_chars`` long, or as near as it gets: large tool
    results and text files (:class:`_FileText`) lose their ends, each as much as needed but for
    :data:`LARGE_RESULT_PREVIEW`. First the results before the last reply, the oldest first, then older files, then the
    newest results; never a file of the newest user message or typed text. Also how much it is still over, how many were
    shortened and by how many characters."""
    from .attachments import inline_text
    from .model_info import prompt_chars

    out, shortened, cut, newest = list(messages), 0, 0, _newest(messages)
    places: list[tuple[int, int | None]] = [(n, None) for n, m in enumerate(out) if _is_large_result(m)]
    places += [(n, j) for n, m in enumerate(out) if isinstance(m, dict) and isinstance(m.get("content"), list)
               for j, part in enumerate(m["content"])
               if isinstance(part, _FileText) and not part.newest and len(part.whole) > LARGE_RESULT_PREVIEW + _CUT_NOTE]
    for n, j in sorted(places, key=lambda at: (at[0] >= newest, at[1] is not None, at[0], at[1] or 0)):
        if over <= 0:
            break
        part = None if j is None else out[n]["content"][j]
        whole: str = out[n]["content"] if part is None else part.whole
        size = prompt_chars(whole)
        # Dense text gives more than one per character; when the end is less dense than the rest, one is certain.
        for less in ((over + _CUT_NOTE) * len(whole) // size + 1, over + _CUT_NOTE):
            keep = max(LARGE_RESULT_PREVIEW, len(whole) - less)
            note = (f"\n…[qwen-proxy left out the last {len(whole) - keep} of this "
                    f"{'result' if part is None else 'file'}'s {len(whole)} characters: Qwen takes no more file uploads "
                    "for now, and the conversation is too long to send whole as text]")
            freed = size - prompt_chars(whole[:keep] + note)
            if freed >= over:
                break
        if part is None:
            out[n] = {**out[n], "content": whole[:keep] + note}
        else:
            content = list(out[n]["content"])
            content[j] = {"type": "text", "text": inline_text(part.name, whole[:keep]) + note}
            out[n] = {**out[n], "content": content}
        over, shortened, cut = over - freed, shortened + 1, cut + len(whole) - keep
    return out, over, shortened, cut


def _note_upload_limit(limit: RateLimited | None, **counts: int) -> None:
    from .errors import iso_time
    from .server.eventlog import note_upload_limit

    note_upload_limit(**({} if limit is None else {"daily": isinstance(limit, UploadQuotaExhausted),
                                                   "recovers_at": iso_time(getattr(limit, "recovers_at", None))}), **counts)


def _note_switch(from_model: str, to_model: str, reason: str) -> None:
    from .server.eventlog import note_switch  # the dashboard's request summary, when a server request runs this

    note_switch(from_model, to_model, reason)


def _note_chat(chat: str, chat_id: str) -> None:
    from .server.eventlog import note

    note(chat=chat, chat_id=chat_id)


def _raise_model_limit(answer: str, decoder: ChunkDecoder) -> None:
    """Raise when a whole answer is Qwen's per-model limit sentence: the backstop for a reply that came without the
    marker the decoder knows (``extra.update_member``). Not with usage or a tool call: a real answer has them."""
    if decoder.usage or decoder.function_calls or model_limit_name(answer) is None:
        return
    logger.debug("The whole answer is Qwen's per-model limit sentence, without its usual marker")
    raise quota_error(answer, None)


_ANSWER_EVENTS = (ContentEvent, ToolCallsEvent, MediaEvent, DoneEvent)  # the attempt that sends one is the answer


def _backup_note(plan: fallback.AttemptPlan, reasoned: bool) -> str:
    """QWEN_PROXY_FALLBACK_NOTE's line: which model answered instead of the requested one, and why it moved."""
    reasons = ", ".join(dict.fromkeys(s.reason for s in plan.switches if s.from_model != s.to_model))
    gap = "\n\n" if reasoned else ""
    return f"{gap}[{plan.current} answered instead of {plan.requested}: {reasons}]\n\n"


def _limited_too(requested: ModelQuotaExhausted, backups: list[str],
                 failed: tuple[str, QwenError] | None = None) -> ModelQuotaExhausted:
    """The requested model's limit, when no backup answered: it is the model the client asked for. ``backups`` were
    limited too; ``failed`` is the last backup's other failure."""
    if not backups and failed is None:
        return requested
    many = len(backups) > 1
    message = requested.message
    if backups:
        message += (f"; the backup model{'s' if many else ''} {', '.join(backups)} "
                    f"{'are' if many else 'is'} limited too")
    if failed is not None:
        message += f"; the backup model {failed[0]} failed too ({failed[1].message})"
    return ModelQuotaExhausted(message, model=requested.model, recovers_at=requested.recovers_at, said=requested.said,
                               details=requested.details)


def _model_key(model: str) -> str:
    from .usage import model_key

    return model_key(model)


def _note_queued(seconds: float) -> None:
    from .server.eventlog import note

    note(queued_ms=round(seconds * 1000))


# ---------------------------------------------------------------------------
# Process-wide backend


def make_transport(settings: Settings) -> Transport:
    """The browser transport by default; plain HTTP with ``QWEN_BROWSER=0``."""
    if settings.browser:
        from .browser import BrowserTransport

        return BrowserTransport(settings)
    from .http_transport import HttpTransport

    return HttpTransport(settings)


_backend: QwenClient | None = None


def existing_backend() -> QwenClient | None:
    """The process-wide client, without creating one."""
    return _backend


async def get_backend() -> QwenClient:
    """The process-wide client, created on first use from the current settings."""
    global _backend
    if _backend is None:
        _backend = QwenClient(make_transport(get_settings()))
    return _backend


async def close_backend() -> None:
    """Close and forget the process-wide client. Idempotent."""
    global _backend
    backend, _backend = _backend, None
    if backend is not None:
        await backend.close()
