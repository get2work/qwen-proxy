"""Rolling a conversation that outgrew its Qwen chat over into a new chat with a summary (QWEN_PROXY_ROLLOVER).

Public API: MODES, TAIL_SHARE, SUMMARY_SHARE, SUMMARY_MAX_CHARS, SUMMARY_MIN_CHARS, SUMMARY_GAP, SUMMARY_ASK,
SUMMARY_LABEL, SUMMARY_FILES, SummaryFailed, Reduced, Rollover, parse_mode, summary_limit, summary_prompt, summary_problem,
summary_messages, group_starts, tail_budget, reduce, rebuild, decide, roll_over.

When a reused chat would grow past its cap (``chat_cache._reuse_limit``), ``full`` starts a new chat with the client's
whole history, which is already over the cap, so every later turn rolls over again. ``summary`` asks the OLD chat (it
holds the history on Qwen's side) for a handoff summary and opens the new chat with: the system messages, the summary
as a user ask + assistant reply pair, the latest messages verbatim (at most :data:`TAIL_SHARE` of the cap, never
splitting a tool call from its results), and the new messages. Sizes are counted like the chat cache counts them
(``chat_cache._chars`` over non-system messages), so the cache record can store the reduced size. A summary is at
most :func:`summary_limit` long, and none is asked within :data:`SUMMARY_GAP` turns of the last one.

Attachments: the messages kept verbatim keep their file and image parts, so the new chat's turn attaches them again
(``client._attach_parts``, within Qwen's per-message caps); the files of the summarized messages are named after the
summary (:data:`SUMMARY_FILES`), so the model knows they existed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .attachments import part_names
from .errors import AuthError, CaptchaRequired, RateLimited
from .tools import (
    _ENVELOPE, _NATIVE, _TORN, _WHOLE, PROSE_LIMIT, _find, _missing_args_batch, _only_reading, _prose_after,
    _tagged_batch, _tagged_head,
)

if TYPE_CHECKING:
    from .contracts import Message, OpenAITool, StreamEvent

__all__ = [
    "MODES", "TAIL_SHARE", "SUMMARY_SHARE", "SUMMARY_MAX_CHARS", "SUMMARY_MIN_CHARS", "SUMMARY_GAP", "SUMMARY_ASK",
    "SUMMARY_LABEL", "SUMMARY_FILES", "SummaryFailed", "Reduced", "Rollover", "parse_mode", "summary_limit", "summary_prompt",
    "summary_problem", "summary_messages", "group_starts", "tail_budget", "reduce", "rebuild", "decide", "roll_over",
]

log = logging.getLogger(__name__)

MODES = ("summary", "full")
TAIL_SHARE = 0.25            # the verbatim tail gets at most this share of the cap
SUMMARY_SHARE = 0.10         # a summary gets at most this share of the cap...
SUMMARY_MAX_CHARS = 40_000   # ...and never more than this; asked for, and reserved before the reply is known
SUMMARY_MIN_CHARS = 500      # shorter is no handoff of a conversation that filled a chat
SUMMARY_GAP = 3              # turns after a summary was asked before another is: one that did not shrink the chat
                             # enough would otherwise be asked again every turn
_RESULT_ROLES = ("tool", "function")
_SYSTEM_ROLES = ("system", "developer")  # as chat_cache, which imports this module
# Account-wide: a full re-send would meet them too, so they reach the client as from any turn.
_PASS_ON = (AuthError, CaptchaRequired, RateLimited)

# The new chat sees the summary as an earlier exchange. Assistant text is rendered as it is in both prompt styles;
# a system or user message would go through context_blocks.split_text in the ``user`` style, which moves path,
# date and XML lines out of place.
SUMMARY_ASK = "Summarize everything we have established so far, as a handoff for a new chat."
SUMMARY_LABEL = ("Handoff summary of the earlier part of this conversation, carried over from a previous chat that "
                 "grew too long. The most recent messages follow word for word.")
SUMMARY_FILES = "Files and images attached in the summarized part, not attached in this chat:"


class SummaryFailed(Exception):
    """The old chat gave no usable summary; the message says why."""


@dataclass
class Reduced:
    """What the new chat gets, and its size as the chat cache counts it."""

    messages: list[Message]
    chars: int
    kept: int       # history messages before the new ones kept verbatim (system messages not counted)
    dropped: int    # history messages the summary stands for: the tail starts at this non-system message


@dataclass
class Rollover:
    mode: str                    # "summary", or "full" after a fallback
    messages: list[Message]      # what the new chat gets
    chars: int | None            # its size for the cache record; None: the whole history, as before
    reason: str | None = None    # why it fell back to full
    summary: str | None = None   # the handoff, kept so the chat can be rebuilt (:func:`rebuild`)
    dropped: int = 0
    seconds: float = 0.0         # the summary turn in the old chat
    asked: bool = False          # the old chat was asked for a summary, whatever came of it

    @property
    def summary_chars(self) -> int:
        return len(self.summary or "")


def parse_mode(value: str | None) -> str:
    """``summary`` or ``full`` (QWEN_PROXY_ROLLOVER). Raises ValueError for anything else."""
    mode = (value or "summary").strip().lower()
    if mode not in MODES:
        raise ValueError(f"rollover {value!r}: use {' or '.join(MODES)}")
    return mode


def summary_limit(limit: int) -> int:
    """The longest summary accepted under a cap of ``limit`` characters."""
    return min(int(limit * SUMMARY_SHARE), SUMMARY_MAX_CHARS)


def summary_prompt(max_chars: int = SUMMARY_MAX_CHARS) -> str:
    """The turn sent into the old chat."""
    return (
        "Summarize everything we have established so far into a dense, structured handoff I can paste into a new "
        "chat. Include:\n"
        "1. Core objective and rules: the main goal, constraints and standing instructions.\n"
        "2. Key decisions and current state: exact code versions, values, facts and choices that are settled.\n"
        "3. Open tasks: what still has to be solved or built next.\n\n"
        "Leave out conversational filler, failed attempts and superseded drafts, but keep exact names, numbers, file "
        f"paths, addresses, offsets and edge cases. Keep it to about {max_chars * 3 // 4:,} characters, "
        f"{max_chars:,} at most. Do not call any tool. Reply with the summary only."
    )


def _has_tool_call(body: str, tools: list[OpenAITool]) -> bool:
    # split_tool_calls would log excerpts and skip _find when a tagged batch fails validation.
    if head := _tagged_head(body):
        try:
            if _tagged_batch(body, tools, head)[0]:
                return True
        except (ValueError, RecursionError):
            pass
    try:
        if _missing_args_batch(body, tools)[0]:  # whatever the prose before it says
            return True
    except (ValueError, RecursionError):
        pass
    if _only_reading(body, tools, quiet=True)[0]:
        return True
    calls, markup, rejected, _ = _find(body, tools)
    # A broken batch that could not be recovered is no summary either, unless it is an example.
    last = max((end for _, end, why in rejected if why in (*_WHOLE, _TORN)), default=None)
    return bool(calls) or last is not None and _prose_after(body, last, markup) <= PROSE_LIMIT


def summary_problem(text: str | None, tools: list[OpenAITool] | None = None, *, limit: int | None = None) -> str | None:
    """Why ``text`` is not a usable summary, or None."""
    body = (text or "").strip()
    if not body:
        return "the reply was empty"
    if _ENVELOPE.match(body) or _NATIVE.search(body) or (tools and _has_tool_call(body, tools)):
        return "the reply contains a tool call"
    if len(body) < SUMMARY_MIN_CHARS:
        return f"the reply has only {len(body)} characters"
    if limit is not None and len(body) > summary_limit(limit):
        return f"the reply has {len(body)} characters, over the {summary_limit(limit)} allowed under the {limit} cap"
    return None


def summary_messages(summary: str, files: list[str] | None = None) -> list[Message]:
    reply = f"{SUMMARY_LABEL}\n\n{summary.strip()}"
    if files:
        reply += f"\n\n{SUMMARY_FILES} {', '.join(files)}."
    return [{"role": "user", "content": SUMMARY_ASK}, {"role": "assistant", "content": reply}]


def _summarized_files(messages: list[Message], tail: int) -> list[str]:
    return part_names([m for m in messages[:tail] if m.get("role") not in _SYSTEM_ROLES])


def _size(messages: list[Message]) -> int:
    from .chat_cache import _chars

    return sum(_chars(m) for m in messages if m.get("role") not in _SYSTEM_ROLES)


def group_starts(messages: list[Message]) -> list[int]:
    """Where each group of non-system messages starts: at every message but a tool result, which stays with the
    call before it. Only the first group can start with a result (one whose call the client already dropped)."""
    starts: list[int] = []
    for i, message in enumerate(messages):
        role = message.get("role")
        if role not in _SYSTEM_ROLES and (role not in _RESULT_ROLES or not starts):
            starts.append(i)
    return starts


def tail_budget(limit: int, fixed: int, share: float = TAIL_SHARE) -> int:
    """Characters left for the verbatim tail next to ``fixed`` (the summary pair and the new messages)."""
    return max(0, min(int(limit * share), limit - fixed))


def reduce(messages: list[Message], new: int, summary: str, *, limit: int, share: float = TAIL_SHARE) -> Reduced:
    """The new chat's messages: the system messages before the tail, the summary pair, the tail, the ``new`` last
    non-system messages. The tail is whole groups from the end within :func:`tail_budget`; the group holding the
    first new message is always kept, so new tool results keep the call they answer."""
    turns = [i for i, m in enumerate(messages) if m.get("role") not in _SYSTEM_ROLES]
    if not 0 < new <= len(turns):
        raise ValueError(f"{new} new message(s) in a conversation of {len(turns)}")
    first_new = turns[-new]
    bounds = [s for s in group_starts(messages) if s <= first_new]
    core = bounds[-1]
    # The pair is longest when everything before the core is summarized: its files are all named.
    budget = tail_budget(limit, _size(summary_messages(summary, _summarized_files(messages, core)))
                         + _size(messages[core:]), share)
    tail, used = core, 0
    for k in range(len(bounds) - 2, -1, -1):
        size = _size(messages[bounds[k]:bounds[k + 1]])
        if used + size > budget:
            break
        used, tail = used + size, bounds[k]
    while tail < core and messages[tail].get("role") in _RESULT_ROLES:
        tail = next(s for s in bounds if s > tail)  # an orphan result: its call is in the summary
    out = _assemble(messages, tail, summary_messages(summary, _summarized_files(messages, tail)))
    return Reduced(out, _size(out), _count(messages[tail:first_new]), _count(messages[:tail]))


def _assemble(messages: list[Message], tail: int, pair: list[Message]) -> list[Message]:
    return [m for m in messages[:tail] if m.get("role") in _SYSTEM_ROLES] + pair + list(messages[tail:])


def rebuild(messages: list[Message], summary: str, dropped: int) -> list[Message]:
    """What a chat opened by :func:`reduce` holds once the conversation is ``messages``: the same summary, word for
    word from its ``dropped``-th non-system message on (so it can be moved to another chat)."""
    turns = [i for i, m in enumerate(messages) if m.get("role") not in _SYSTEM_ROLES]
    tail = turns[dropped] if dropped < len(turns) else len(messages)
    return _assemble(messages, tail, summary_messages(summary, _summarized_files(messages, tail)))


def _count(messages: list[Message]) -> int:
    return sum(1 for m in messages if m.get("role") not in _SYSTEM_ROLES)


def _why(exc: BaseException) -> str:
    return getattr(exc, "message", None) or str(exc) or type(exc).__name__


async def decide(
    messages: list[Message], new: int, *, limit: int, ask: Callable[[str], Awaitable[str]], chat_id: str | None = None,
    tools: list[OpenAITool] | None = None, share: float = TAIL_SHARE, recent: int | None = None,
) -> Rollover:
    """Ask the old chat for a summary (``ask`` sends one turn there and returns its text, or raises) and build the
    new chat's messages; on any failure the whole history, with one WARNING saying why. Nothing is asked when the
    new messages alone would fill the cap (the next turn would roll over again), or when the conversation asked for
    one only ``recent`` turns ago (fewer than :data:`SUMMARY_GAP`). A captcha, block, login or rate limit error from
    ``ask`` is raised: the account would refuse the whole history just the same."""
    started = time.monotonic()
    longest = summary_limit(limit)

    def full(why: str, *, asked: bool = False) -> Rollover:
        log.warning("Chat rollover: no summary from chat %s (%s); sending the whole history to a new chat",
                    chat_id or "?", why)
        return Rollover("full", list(messages), None, why, seconds=time.monotonic() - started, asked=asked)

    try:
        planned = reduce(messages, new, "x" * longest, limit=limit, share=share)
    except ValueError as exc:
        return full(str(exc))
    if planned.chars > limit:
        return full(f"the new messages alone fill the {limit} cap")
    if not planned.dropped:
        return full("the whole history fits in the recent messages")
    if recent is not None and recent < SUMMARY_GAP:
        return full(f"a summary asked {recent} turn(s) ago did not shrink the chat enough")
    try:
        text = await ask(summary_prompt(longest))
    except _PASS_ON:
        raise
    except Exception as exc:  # the user's turn goes on in full whatever the old chat did
        return full(_why(exc), asked=True)
    problem = summary_problem(text, tools, limit=limit)
    if problem:
        return full(problem, asked=True)
    reduced = reduce(messages, new, text, limit=limit, share=share)
    seconds = time.monotonic() - started
    log.info("Chat rollover: chat %s summarized in %.1f s (%d characters); the new chat gets %d of %d characters "
             "(%d message(s) summarized, %d kept word for word)", chat_id or "?", seconds, len(text.strip()),
             reduced.chars, _size(messages), reduced.dropped, reduced.kept)
    return Rollover("summary", reduced.messages, reduced.chars, summary=text.strip(), dropped=reduced.dropped,
                    seconds=seconds, asked=True)


async def roll_over(
    messages: list[Message], new: int, *, limit: int, ask: Callable[[str], Awaitable[str]],
    start: Callable[[Rollover], AsyncIterator[StreamEvent]], chat_id: str | None = None,
    tools: list[OpenAITool] | None = None, share: float = TAIL_SHARE, recent: int | None = None,
) -> AsyncIterator[StreamEvent]:
    """:func:`decide`, then the new chat's turn: ``start`` opens it with the decision's messages and yields its events."""
    decision = await decide(messages, new, limit=limit, ask=ask, chat_id=chat_id, tools=tools, share=share,
                            recent=recent)
    events = start(decision)
    try:
        async for event in events:
            yield event
    finally:
        close = getattr(events, "aclose", None)
        if close is not None:
            await close()
