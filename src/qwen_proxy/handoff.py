"""A conversation that a limit sends elsewhere, to another account, model or route, where its whole history does not fit: it
goes on there with a summary of its earlier part (QWEN_PROXY_HANDOFF).

Public API: SUMMARY_SECONDS, enabled, Known, Handoff, Writer, Target, Leaving, web_target, hand_off, again,
UploadRefused, answer.

:class:`Leaving` is the conversation in one request, :class:`Target` where it goes and how much that takes, and
:func:`hand_off` gives the messages to open it there with. The summary itself is ``rollover``'s (prompt, checks, tail). It
is written, in this order, by

1. nobody, when the chat the conversation leaves was opened with one: that one goes along;
2. another model in the old chat, which holds everything, when only the model asked for is limited there: one of the
   user's backup models, or :data:`SUMMARY_MODEL`;
3. the target, which is sent the earlier part in pieces that each fit it.

The sends of all summaries of a request are at most half of what it had left at the first (``chat_cache._Share``), and all
of it takes at most :data:`SUMMARY_SECONDS`. A captcha or a block met by one ends what the request asks of that account
(``SendBudget.stopped``). Nothing of it reaches the client.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, replace
from functools import partial
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from . import fallback, rollover, timing as timings, waits
from .contracts import ContentEvent, ErrorEvent, ToolCallsEvent
from .errors import (
    AuthError, CaptchaRequired, ConversationTooLong, ModelQuotaExhausted, QuotaExhausted, RateLimited, WafBlocked,
)
from .rollover import SummaryFailed

if TYPE_CHECKING:
    from .chat_cache import ChatCache, _Record
    from .contracts import ChatBackend, ChatRequest, Message, OpenAITool

__all__ = ["SUMMARY_SECONDS", "enabled", "Known", "Handoff", "Writer", "Target", "Leaving", "web_target", "hand_off", "again",
           "UploadRefused", "answer"]

log = logging.getLogger(__name__)

SUMMARY_SECONDS = 180.0  # for all summaries of one request; then it goes on as without them
_LEAST_SECONDS = 30.0    # with less than this left of the request's own time (SendBudget.until) none is begun
SUMMARY_MODEL = "qwen3.8-max"  # the user's own choice for it (2026-12-23); no other model is asked that they did not set
_CHAT_WRITERS = 2        # how many models of the old chat are asked
_LOOK_SECONDS = 1.0      # how often it is checked whether a captcha there waits for a person
_SMALLEST_PIECE = 1000   # characters: a target with less room than this next to a summary is no use
_A_CAPTCHA = (CaptchaRequired, WafBlocked)  # or a block
_OF_THE_ACCOUNT = (AuthError, *_A_CAPTCHA, QuotaExhausted)  # whatever the model
# What stops the target's own turn too: its caller has to hear of it.
_OF_THE_TARGET = (*_OF_THE_ACCOUNT, ModelQuotaExhausted)


class UploadRefused(SummaryFailed):
    """Qwen takes no upload of a long tool result that a summary is asked of."""


def enabled(settings: Any = None, *, moves: bool) -> bool:
    """``moves``: whether the turn has another account to go to (``server.moving``); only then does ``auto`` follow rotation, so that
    nobody with one account gets summaries for a smaller backup model that they did not ask for. Without chat reuse the next turn
    would need a summary again, so there is none then."""
    from .settings import get_settings

    settings = settings or get_settings()
    mode = settings.handoff.strip().lower()
    return settings.reuse_chats and (mode == "summarize" or mode == "auto" and settings.rotate and moves)


@dataclass(frozen=True)
class Known:
    """A summary of the conversation's first ``tail`` messages but the system's. ``task``: ``rollover.Reduced.task``."""

    text: str
    tail: int
    task: tuple[int, ...] | None = None


@dataclass(frozen=True)
class Handoff:
    """What the new chat gets, and what the target's chat reuse keeps of it (``chars``: as it counts them), so that the
    next turns go on there. ``asked``: a summary was written for it."""

    messages: list[Message]
    known: Known
    chars: int
    asked: bool


@dataclass(frozen=True)
class Writer:
    """Who can write a summary: ``write(leaving, count, limit)`` returns one of the first ``count`` messages, but the
    system's, at most ``rollover.summary_limit(limit)`` long. ``new``: how many of the newest messages it does not know, for
    one that is not sent them (None: it is). ``account`` (id): when a captcha or a limit stops one, no other of the same is asked."""

    name: str
    write: Callable[[Leaving, int, int], Awaitable[str]]
    new: int | None = None
    account: str | None = None


@dataclass(frozen=True)
class Target:
    """Where the conversation goes. ``size`` measures messages as they would be sent there, with everything that goes
    along (system text, tools, project instruction), and ``cap`` is the most of it that is sent. ``limit``: the size at
    which chat reuse there would leave the chat again (``chat_cache._reuse_limit``; ``cap`` on a route without it).
    ``writer``: the target itself, None when it is not to be asked."""

    name: str
    size: Callable[[list[Message]], int]
    cap: int
    limit: int
    writer: Writer | None = None


class Leaving:
    """A conversation that has to go on elsewhere, in one request. ``request`` is the turn with the client's whole history,
    as its old account would be sent it (login included), and ``budget`` the request's sends. With ``web`` and ``backend``, the old
    account, the summary it has already goes along and a new one can be asked in the old chat, by any model but ``but``
    (the one that just failed). ``mine``: the old chat's record is busy with this very turn. ``until``: when the caller must
    go on (monotonic), instead of ``budget.until``; :data:`SUMMARY_SECONDS` holds either way. A caller can add its own
    :attr:`writers`."""

    def __init__(self, request: ChatRequest, budget: fallback.SendBudget, web: Any = None, backend: ChatBackend | None = None, *,
                 but: str | None = None, mine: bool = False, until: float | None = None,
                 any_project: bool = False) -> None:
        self.messages = request.messages
        self.tools: list[OpenAITool] | None = request.tools
        self.known: Known | None = None
        self.writers: list[Writer] = []
        self.budget = budget
        self.until = budget.until if until is None else until
        self.stopped: set[str] = set()  # accounts that a limit or a refused login keeps from writing one
        if web is not None:
            self.known = web.cache.handoff_of(request, any_project=any_project)
            held = web.cache.holding(request)
            if held is not None and backend is not None:
                self.writers = _chat_writers(web, request, backend, *held, but=but, mine=mine)

    @property
    def share(self) -> Any:
        """The sends of all the request's summaries: half of what it had left at the first."""
        from .chat_cache import _Share

        if self.budget.summaries is None:
            self.budget.summaries = _Share(self.budget)
        return self.budget.summaries

    def ready(self, target: Target) -> Handoff | None:
        """The conversation for ``target`` with the summary it has, or None. The task goes along when it fits."""
        if self.known is None:
            return None
        known = self.known
        tasks = [known.task if known.task is not None else rollover.task_turns(self.messages, known.tail), known.task]
        return next((made for task in dict.fromkeys(tasks)
                     if (made := self._with(replace(known, task=task), target, asked=False)) is not None), None)

    def _with(self, known: Known, target: Target, *, asked: bool) -> Handoff | None:
        messages = rollover.rebuild(self.messages, known.text, known.tail, known.task)
        return Handoff(messages, known, rollover._size(messages), asked) if target.size(messages) <= target.cap else None

    def planned(self, target: Target, new: int | None = None) -> rollover.Reduced | None:
        """The conversation for ``target`` with the longest summary allowed in it, or None when even that is too long:
        what must be there word for word does not fit."""
        longest = rollover.summary_limit(target.limit)
        if longest < rollover.SUMMARY_MIN_CHARS:
            return None
        if new is None:
            new = _since_the_last_reply(self.messages)
        for share in (rollover.TAIL_SHARE, rollover.TAIL_SHARE / 4, 0.0):
            try:
                planned = rollover.reduce(self.messages, new, "x" * longest, limit=target.limit, share=share, task=True)
            except ValueError:
                return None
            if planned.dropped > len(planned.task or ()) and target.size(planned.messages) <= target.cap:
                return planned
        return None

    def carry(self, target: Target) -> Callable[[], Awaitable[Handoff]] | None:
        """``ChatRequest.carry`` for ``target``; None when the whole history goes there, or nothing can. A summary there is
        already goes along once chat reuse would leave a chat of the whole again at its next turn; one is only written
        when the target is not sent the whole at all."""
        size = target.size(self.messages)
        if size <= target.limit or self.ready(target) is None and (size <= target.cap or self.planned(target) is None):
            return None
        return partial(hand_off, self, target)


async def hand_off(leaving: Leaving, target: Target) -> Handoff:
    """The messages that open the conversation ``leaving`` on ``target`` with a summary of its earlier part: the system
    text, the task as the user wrote it, the summary, and the latest messages word for word with every tool call and its
    results; the files of the summarized part are attached again. Safe to call again in the same request, also for
    another target: a summary is written once.

    To be called only when the whole history does not fit (``target.size(messages) > target.cap``) or the conversation has
    a summary; :meth:`Leaving.planned` says without a send whether it can work. Raises ConversationTooLong when there is
    no usable summary: the caller goes on as without this module. A limit, a captcha, a block or a refused login of the
    target itself is raised as it is. Never cut here: messages, tools and instruction are what the caller measures in ``target.size``."""
    with waits.waiting():  # the turn is out, and still this is no answer of Qwen's
        if (left := waits.left()) < math.inf:
            leaving.until = min(time.monotonic() + left, leaving.budget.until or math.inf)
        return await _hand_off(leaving, target)


async def _hand_off(leaving: Leaving, target: Target) -> Handoff:
    started = time.monotonic()
    made = leaving.ready(target)
    if made is not None:
        _noted(0.0)
        return made
    budget = leaving.budget
    if budget.summary_until is None:
        budget.summary_until = started + SUMMARY_SECONDS
    if leaving.until is not None:
        spare = leaving.until - started
        budget.summary_until = min(budget.summary_until, leaving.until if spare >= _LEAST_SECONDS else started)
    why: list[str] = []
    theirs = target.writer.account if target.writer is not None else None
    try:
        for writer in [*leaving.writers, *([target.writer] if target.writer is not None else [])]:
            if theirs in budget.stopped:
                break
            planned = leaving.planned(target, writer.new)
            if planned is None or writer.account in leaving.stopped or writer.account in budget.stopped:
                continue
            left = budget.summary_until - time.monotonic()
            if left <= 0 or not leaving.share.left:
                why.append("its time is over" if left <= 0 else "its sends are used up")
                break
            if writer is not target.writer:
                leaving.writers.remove(writer)  # asked once, whatever comes of it
            count = max(planned.dropped, leaving.known.tail if leaving.known is not None else 0)
            try:
                text = await asyncio.wait_for(writer.write(leaving, count, target.limit), left)
            except asyncio.TimeoutError:
                why.append(f"none after {time.monotonic() - started:.0f} s")
                break
            except Exception as exc:
                if writer.account is not None and isinstance(exc, _A_CAPTCHA):
                    budget.stopped[writer.account] = exc
                if writer is target.writer and isinstance(exc, _OF_THE_TARGET):
                    raise
                if writer.account is not None and isinstance(exc, _OF_THE_ACCOUNT):
                    leaving.stopped.add(writer.account)
                why.append(f"{writer.name}: {rollover._why(exc)}")
                continue
            problem = rollover.summary_problem(text, leaving.tools, limit=target.limit)
            if problem is None:
                known = Known(text.strip(), count, rollover.task_turns(leaving.messages, count))
                made = leaving._with(known, target, asked=True)
                problem = "with it the conversation is still too long"
            if made is None:
                why.append(f"{writer.name}: {problem}")
                continue
            leaving.known = known
            log.info("Handoff: %d message(s) summarized by %s in %.1f s (%d characters) for %s, which gets %d of %d characters",
                     count, writer.name, time.monotonic() - started, len(known.text), target.name, made.chars,
                     rollover._size(leaving.messages))
            return made
    finally:
        _noted(time.monotonic() - started, "summary" if made is not None else None)
    if theirs in budget.stopped:
        raise budget.stopped[theirs]  # it cannot take the turn either
    reason = "; ".join(why) or "it has no room for one"
    log.warning("Handoff: no summary of the conversation for %s (%s)", target.name, reason)
    raise ConversationTooLong(f"the conversation is too long for {target.name}, and there is no summary of it ({reason})")


async def again(web: Any, request: ChatRequest, more: int) -> Handoff | None:
    """``ChatRequest.carry`` on the conversation's own account: a reply asked for again, or an edited question, starts a new
    chat there, with the summary the conversation came with when a chat of the whole is too long. Nothing is asked for it."""
    leaving = Leaving(request, request.sends, web)
    if leaving.known is None:
        return None
    target = web_target(web, request, more=more)
    made = leaving.ready(target) if target.size(leaving.messages) > target.limit else None
    if made is not None:
        _noted(0.0)
    return made


def _noted(seconds: float, mode: str | None = "summary") -> None:
    from .server.eventlog import note

    if mode is not None:
        note(rollover=mode)
    timings.current().rollover += seconds


def _since_the_last_reply(messages: list[Message]) -> int:
    turns = [m.get("role") for m in messages if m.get("role") not in rollover._SYSTEM_ROLES]
    return next((n for n, role in enumerate(reversed(turns)) if role == "assistant"), len(turns)) or 1


async def answer(backend: ChatBackend, turn: ChatRequest, share: Any) -> str:
    """The text of one turn of the proxy's own, sent out of ``share`` (``turn.sends``) and timed apart from the client's."""
    outer, own = timings.current(), timings.Timing()
    token = timings.CURRENT.set(own)  # its attempts and stamps are not the turn's
    text: list[str] = []
    events = backend.create_chat(turn)
    try:
        async for event in events:
            if isinstance(event, ErrorEvent):
                raise event.error
            if isinstance(event, ToolCallsEvent):
                raise SummaryFailed("the reply contains a tool call")
            if isinstance(event, ContentEvent):
                text.append(event.text)
    except RateLimited as exc:
        # Out of its share on a 429 (a model's limit): the turn still has sends, and models not tried here.
        if share.left or isinstance(exc, QuotaExhausted):
            raise
        raise SummaryFailed(f"its {share.limit} send(s) went on 429s: {exc.message}") from exc
    finally:
        close = getattr(events, "aclose", None)
        if close is not None:
            await close()
        timings.CURRENT.reset(token)
        outer.captcha += own.captcha
    return "".join(text)


async def _watched(web: Any, reply: Coroutine[Any, Any, str], budget: fallback.SendBudget, *, leave: bool) -> str:
    """``reply``, from the account ``web``. ``leave``: not when a captcha there is left to a person: that takes as long as all
    summaries may, and somebody else can write this one. A captcha that still waits when it is given up is that account's."""
    from .accounts import DEFAULT

    asking = asyncio.ensure_future(reply)
    try:
        while not (await asyncio.wait({asking}, timeout=_LOOK_SECONDS))[0]:
            if leave and web.captcha.pending and web.captcha._handed:
                raise CaptchaRequired(f"a captcha waits for a person in the Chrome of account {web.label}")
        return asking.result()
    finally:
        if not asking.done():
            if web.captcha.pending:
                budget.stopped[web.id or DEFAULT] = CaptchaRequired(
                    f"a captcha waits for a person in the Chrome of account {web.label}")
            asking.cancel()
            await asyncio.wait({asking})


# ---------------------------------------------------------------------------
# The web chat


def web_target(web: Any, request: ChatRequest, backend: ChatBackend | None = None, *, more: int = 0) -> Target:
    """The web account ``web`` for ``request``, a turn as it would be sent there. ``more``: what a project there adds to it.
    ``backend``: its client, when it may write the summary itself."""
    from .accounts import DEFAULT
    from .chat_cache import _reuse_limit
    from .client import new_chat_chars
    from .model_info import prompt_cap
    from .settings import get_settings

    settings = get_settings()
    cap = prompt_cap(request.model, web.live, settings)
    limit = min(_reuse_limit(request.model, settings, web.live)[0], cap)
    name = f"{request.model} on account {web.label}"

    def size(messages: list[Message]) -> int:
        return new_chat_chars(replace(request, messages=messages)) + more

    writer = None if backend is None else Writer(name, partial(_in_pieces, backend, request, cap - more),
                                                 account=web.id or DEFAULT)
    return Target(name, size, cap, limit, writer)


def _own_turn(request: ChatRequest, **changes: Any) -> ChatRequest:
    """``request`` as a turn of the proxy's own: that model only, no tools, nothing told to the client's request."""
    return replace(request, tools=None, kind="summary", fallback=False, history=None, preface=None, all_files=False,
                   on_model=None, on_leave=None, hold=None, carry=None, smaller=None, **changes)


def _chat_writers(web: Any, request: ChatRequest, backend: ChatBackend, old: _Record, new: int, *, but: str | None,
                  mine: bool) -> list[Writer]:
    """The models that can be asked in the old chat: the one asked for, the user's backup models and :data:`SUMMARY_MODEL`,
    if they take a chat of its size and nothing known keeps them from answering."""
    from .accounts import DEFAULT
    from .model_info import overrides_from, reuse_limit
    from .settings import get_settings
    from .usage import model_key

    overrides, live = overrides_from(get_settings()), web.live
    backups = fallback.plan(request.model, chat_type=request.chat_type).backups
    models = [m for m in dict.fromkeys([request.model, *backups, SUMMARY_MODEL])
              if (but is None or model_key(m) != model_key(but))
              and old.chars <= reuse_limit(m, live.entry(m), overrides=overrides) and not _kept_from(web, m)]
    return [Writer(f"{m} in the old chat", partial(_in_the_old_chat, web, old, request, backend, m, mine, but is None), new,
                   web.id or DEFAULT)
            for m in models[:_CHAT_WRITERS]]


def _kept_from(web: Any, model: str) -> bool:
    """Whether something known keeps ``model`` from answering there. A limit does until its time is over: a summary is not
    the turn that finds out whether it still holds."""
    from .accounts import DEFAULT
    from .rotation import Ask, Member, why_not
    from .usage import model_key

    return (why_not(Member(web.id or DEFAULT, web.label, runtime=web), Ask(model)) is not None
            or web.usage.chat()["exhausted"] or model_key(model) in web.usage.model_limits)


async def _in_the_old_chat(web: Any, old: _Record, request: ChatRequest, backend: ChatBackend, model: str, mine: bool,
                           elsewhere: bool, leaving: Leaving, count: int, limit: int) -> str:
    running = getattr(backend.transport, "running", None)
    if running is not None and not await running():
        raise SummaryFailed("its Chrome does not run")
    if _kept_from(web, model):
        raise SummaryFailed("it is limited by now")
    prompt = rollover.summary_prompt(rollover.summary_limit(limit))

    async def asked() -> str:  # in a task of its own
        from .captcha import AGAIN

        if request.may_send is not None:
            AGAIN.set(request.may_send)  # about this account, not the one the turn goes to
        cache: ChatCache = web.cache
        return await cache.ask(old, _own_turn(request, model=model), backend, prompt, leaving.share, mine=mine)

    text = await _watched(web, asked(), leaving.budget, leave=elsewhere)
    if rollover.summary_problem(text, leaving.tools, limit=limit) is not None:
        old.asked = None  # or the next model would seem to give the same reply
    return text


async def _in_pieces(backend: ChatBackend, request: ChatRequest, room: int, leaving: Leaving, count: int, limit: int) -> str:
    """Each piece in a chat of its own, with the summary of those before it. Long tool results go as files, else as text."""
    try:
        return await _piece_by_piece(backend, request, room, leaving, count, limit, as_text=False)
    except UploadRefused:
        return await _piece_by_piece(backend, request, room, leaving, count, limit, as_text=True)


async def _piece_by_piece(backend: ChatBackend, request: ChatRequest, room: int, leaving: Leaving, count: int, limit: int, *,
                          as_text: bool) -> str:
    from .account_runtime import web_of
    from .client import new_chat_chars

    longest, known = rollover.summary_limit(limit), leaving.known
    so_far, begin = (known.text, known.tail) if known is not None else (None, 0)
    turn = _own_turn(request, sends=leaving.share, followup=False, conversation_id=None, parent_id=None)
    prompt: Message = {"role": "user", "content": rollover.summary_prompt(longest)}
    turns = [m for m in leaving.messages if m.get("role") not in rollover._SYSTEM_ROLES]

    def size(messages: list[Message]) -> int:
        return new_chat_chars(replace(turn, messages=messages))

    head = size([*rollover.summary_messages(max(so_far or "", "x" * longest, key=len)), prompt])
    pieces = _pieces([_without_files(m) for m in turns[begin:count]], size, room - head, as_text=as_text)
    if len(pieces) > leaving.share.left:
        raise SummaryFailed(f"it takes {len(pieces)} pieces, and {leaving.share.left} send(s) are left for them")
    for number, piece in enumerate(pieces, 1):
        before = rollover.summary_messages(so_far) if so_far else []
        so_far = await _watched(web_of(backend), answer(backend, replace(
            turn, messages=[*before, *piece, prompt], title_text=f"Handoff summary {number} of {len(pieces)}"),
            leaving.share), leaving.budget, leave=False)
        problem = rollover.summary_problem(so_far, leaving.tools, limit=limit)
        if problem:
            raise SummaryFailed(problem)
    return so_far or ""


def _without_files(message: Message) -> Message:
    """The files go to the target with the turn itself; its summary only has to know of them."""
    from .attachments import FILE_PARTS, IMAGE_PARTS, part_names

    content = message.get("content")
    if not isinstance(content, list):
        return message
    parts = [p for p in content if not (isinstance(p, dict) and p.get("type") in (*FILE_PARTS, *IMAGE_PARTS))]
    if len(parts) < len(content):
        parts.append({"type": "text", "text": f"(attached here: {', '.join(part_names([message])) or 'a file'})"})
    return {**message, "content": parts}


def _pieces(messages: Sequence[Message], size: Callable[[list[Message]], int], room: int, *, as_text: bool = False,
            ) -> list[list[Message]]:
    """``messages`` in pieces of at most ``room``, each as full as it gets. A tool call stays with its results, and a message
    is only cut when it is longer than a piece. ``as_text``: a long tool result, which is otherwise uploaded, too."""
    from .chat_cache import _named_results
    from .client import _is_large_result
    from .tools import preprocess

    if room < _SMALLEST_PIECE:
        raise SummaryFailed("it has no room for a summary")
    units: list[tuple[list[Message], int]] = []
    for begin, end in pairwise([*rollover.group_starts(list(messages)), len(messages)]):
        group = [messages[begin], *_named_results(messages[begin], list(messages[begin + 1:end]))]
        if as_text:
            group = [preprocess([m])[0] if _is_large_result(m) else m for m in group]
        sizes = [size([m]) for m in group]
        if sum(sizes) <= room:
            units.append((group, sum(sizes)))
            continue
        for message, long in zip(group, sizes):
            units += [([message], long)] if long <= room else [([m], size([m])) for m in _cut(message, room)]
    pieces: list[list[Message]] = [[]]
    used = 0
    for unit, long in units:
        if used + long > room:
            pieces.append([])
            used = 0
        pieces[-1] += unit
        used += long
    return pieces


def _cut(message: Message, room: int) -> list[Message]:
    from .tools import preprocess

    most = (room - _SMALLEST_PIECE // 2) // 2  # dense text counts double (model_info.prompt_chars)
    return [{"role": m["role"], "content": m["content"][n:n + most]}
            for m in preprocess([message]) for n in range(0, len(m["content"]), most)]
