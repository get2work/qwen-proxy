"""Rolling a conversation that outgrew its Qwen chat over into a new chat with a summary (QWEN_PROXY_ROLLOVER).

Public API: MODES, TAIL_SHARE, SUMMARY_SHARE, SUMMARY_MAX_CHARS, SUMMARY_MIN_CHARS, SUMMARY_GAP, SUMMARY_ASK,
SUMMARY_LABEL, SUMMARY_FILES, SUMMARY_ATTACHED, SummaryFailed, Reduced, Rollover, parse_mode, summary_limit, summary_prompt,
summary_problem, summary_messages, group_starts, task_turns, tail_budget, reduce, rebuild, decide, roll_over.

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

A conversation that a limit sends elsewhere (``handoff``) uses the same summary, with ``task``: the messages that say what it
is about (:func:`task_turns`) stay word for word too, and the summarized files are attached again.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .attachments import FILE_PARTS, IMAGE_PARTS, part_names
from .errors import AuthError, CaptchaRequired, RateLimited
from .refusals import _APOLOGY, _ZH_SORRY, _clean, looks_like_refusal
from .tools import (
    _ENVELOPE, _NATIVE, _TORN, _WHOLE, PROSE_LIMIT, _find, _missing_args_batch, _only_reading, _prose_after,
    _tagged_batch, _tagged_head,
)

if TYPE_CHECKING:
    from .contracts import Message, OpenAITool, StreamEvent

__all__ = [
    "MODES", "TAIL_SHARE", "SUMMARY_SHARE", "SUMMARY_MAX_CHARS", "SUMMARY_MIN_CHARS", "SUMMARY_GAP", "SUMMARY_ASK",
    "SUMMARY_LABEL", "SUMMARY_FILES", "SUMMARY_ATTACHED", "SummaryFailed", "Reduced", "Rollover", "parse_mode", "summary_limit",
    "summary_prompt", "summary_problem", "summary_messages", "group_starts", "task_turns", "tail_budget", "reduce", "rebuild",
    "decide", "roll_over",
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
_CALLED = re.compile(r'(?:"name"\s*:\s*"|\[Tool call:\s*)([^"\\\s\]]{1,100})')
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」|`[^`\n]*`')
_FACTS = 5  # different ones: a refusal has hardly any, a summary of a long conversation has more...
_FACT_LINES = 3  # ...on this many lines: a refusal names what it will not touch in a sentence
_FACT = re.compile(r"(?a:\b(?=[\w./:-]*(?:\d|\w_\w|\w\w\.\w))\w(?:[\w./:-]*\w)?)")  # a number, a file, a setting
_NUMBERED = re.compile(r"^\W*\d+[.)]", re.MULTILINE)
# What may stand above the first sentence: a heading, a bold line, a label.
_HEADING = re.compile(r"\A\s*(?:#{1,6} .*|\*\*[^*\n]+\*\*:?|[^\n.!?。！？]{1,40}[:：])[ \t]*\n")
# What may stand before the phrase (cleaned, lower-cased) when it is the writer who declines.
_WRITER = re.compile(
    rf"(?:|(?:{_APOLOGY}|{_ZH_SORRY}|(?:i|i'm|i've|i'd|as an ai|thanks|thank you|hello|hi)\b|我(?!们)|本助手|您好|你好|感谢|谢谢).*"
    r"|(?:this|that|it|your)(?: \S+){0,2} |(?:这个?|该|此|你的|您的)(?:请求|问题|要求|内容|话题).{0,6})")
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
SUMMARY_ATTACHED = "Attached to an earlier message of this conversation:"


class SummaryFailed(Exception):
    """The old chat gave no usable summary; the message says why."""


@dataclass
class Reduced:
    """What the new chat gets, and its size as the chat cache counts it."""

    messages: list[Message]
    chars: int
    kept: int       # history messages before the new ones kept verbatim (system messages not counted)
    dropped: int    # history messages the summary stands for: the tail starts at this non-system message
    task: tuple[int, ...] | None = None  # those of them kept word for word all the same (task_turns)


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


def _is_refusal(body: str) -> bool:
    """Whether the model refused to write one: a phrase of ``refusals`` (as QWEN_PROXY_REFUSAL_DETECT and _PATTERNS say) opens
    the reply, or follows words in which the writer speaks of itself or of the request. A summary may name what a policy
    forbids or what "we cannot" do. One that holds :data:`_FACTS` names and numbers on :data:`_FACT_LINES` lines is taken whatever its
    first words are."""
    from .client import _detection
    from .settings import get_settings

    detect, patterns = _detection(get_settings())
    facts = [set(_FACT.findall(line)) for line in _NUMBERED.sub("", body).splitlines()]
    if detect != "all" or len(set().union(*facts)) >= _FACTS and sum(map(bool, facts)) >= _FACT_LINES:
        return False
    text, above = _QUOTED.sub(" ", body), ""
    while text != above:
        found = looks_like_refusal(text, extra_patterns=patterns)
        if found is not None and (found.source == "custom" or _WRITER.fullmatch(_clean(text)[:found.start])):
            return True
        text, above = _HEADING.sub("", text), text  # one at a time: a refusal can be a bold line itself
    return False


def summary_problem(text: str | None, tools: list[OpenAITool] | None = None, *, limit: int | None = None) -> str | None:
    """Why ``text`` is not a usable summary, or None."""
    body = (text or "").strip()
    if not body:
        return "the reply was empty"
    if _ENVELOPE.match(body) or _NATIVE.search(body) or _has_tool_call(
            body, tools or [{"name": name} for name in dict.fromkeys(_CALLED.findall(body))]):  # else what it calls itself
        return "the reply contains a tool call"
    if len(body) < SUMMARY_MIN_CHARS:
        return f"the reply has only {len(body)} characters"
    if limit is not None and len(body) > summary_limit(limit):
        return f"the reply has {len(body)} characters, over the {summary_limit(limit)} allowed under the {limit} cap"
    return "the reply is a refusal" if _is_refusal(body) else None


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


def task_turns(messages: list[Message], tail: int) -> tuple[int, ...]:
    """Which non-system messages before the ``tail``-th say what the conversation is about: the user's first ones and,
    when no user message is in the tail, the newest ones."""
    users = [m.get("role") == "user" for m in messages if m.get("role") not in _SYSTEM_ROLES]
    if True not in users:
        return ()
    begin = first = users.index(True)
    while first < len(users) and users[first]:
        first += 1
    found = set(range(begin, first))
    if True not in users[tail:]:
        last = len(users) - 1 - users[::-1].index(True)
        while last >= 0 and users[last]:
            found.add(last)
            last -= 1
    return tuple(sorted(n for n in found if n < tail))


def tail_budget(limit: int, fixed: int, share: float = TAIL_SHARE) -> int:
    """Characters left for the verbatim tail next to ``fixed`` (the summary pair and the new messages)."""
    return max(0, min(int(limit * share), limit - fixed))


def reduce(messages: list[Message], new: int, summary: str, *, limit: int, share: float = TAIL_SHARE,
           task: bool = False) -> Reduced:
    """The new chat's messages: the system messages before the tail, the summary pair, the tail, the ``new`` last
    non-system messages. The tail is whole groups from the end within :func:`tail_budget`; the group holding the
    first new message is always kept, so new tool results keep the call they answer. ``task``: :func:`task_turns` too."""
    turns = [i for i, m in enumerate(messages) if m.get("role") not in _SYSTEM_ROLES]
    if not 0 < new <= len(turns):
        raise ValueError(f"{new} new message(s) in a conversation of {len(turns)}")
    first_new = turns[-new]
    bounds = [s for s in group_starts(messages) if s <= first_new]
    core = bounds[-1]
    # The pair is longest when everything before the core is summarized: its files are all named.
    budget = tail_budget(limit, _size(_opening(messages, core, summary, _task(messages, core, task)))
                         + _size(messages[core:]), share)
    tail, used = core, 0
    for k in range(len(bounds) - 2, -1, -1):
        size = _size(messages[bounds[k]:bounds[k + 1]])
        if used + size > budget:
            break
        used, tail = used + size, bounds[k]
    while tail < core and messages[tail].get("role") in _RESULT_ROLES:
        tail = next(s for s in bounds if s > tail)  # an orphan result: its call is in the summary
    kept = _task(messages, tail, task)
    out = _assemble(messages, tail, _opening(messages, tail, summary, kept))
    return Reduced(out, _size(out), _count(messages[tail:first_new]), _count(messages[:tail]), kept)


def _task(messages: list[Message], tail: int, task: bool) -> tuple[int, ...] | None:
    return task_turns(messages, _count(messages[:tail])) if task else None


def _opening(messages: list[Message], tail: int, summary: str, task: tuple[int, ...] | None) -> list[Message]:
    """What stands for the messages before ``tail``, but for the system's: the summary pair, and with ``task`` the
    messages of it (the conversation's first ones before the pair, the newest after it) and the others' files."""
    if task is None:
        return summary_messages(summary, _summarized_files(messages, tail))
    turns = [m for m in messages[:tail] if m.get("role") not in _SYSTEM_ROLES]
    begin = [n for i, n in enumerate(task) if n - task[0] == i]
    files = _attached_again([m for n, m in enumerate(turns) if n not in task])
    return ([turns[n] for n in begin] + files + summary_messages(summary)
            + [turns[n] for n in task if n not in begin])


def _attached_again(messages: list[Message]) -> list[Message]:
    """The files and images of ``messages`` without their text: one message for each, as each holds a number of files a
    message may have."""
    out: list[Message] = []
    for message in messages:
        content = message.get("content")
        parts = [part for part in (content if isinstance(content, list) else [])
                 if isinstance(part, dict) and part.get("type") in (*FILE_PARTS, *IMAGE_PARTS)]
        if parts:
            names = ", ".join(part_names([message])) or "a file"
            out.append({"role": "user", "content": [{"type": "text", "text": f"{SUMMARY_ATTACHED} {names}."}, *parts]})
    return out


def _assemble(messages: list[Message], tail: int, opening: list[Message]) -> list[Message]:
    return [m for m in messages[:tail] if m.get("role") in _SYSTEM_ROLES] + opening + list(messages[tail:])


def rebuild(messages: list[Message], summary: str, dropped: int, task: tuple[int, ...] | None = None) -> list[Message]:
    """What a chat opened by :func:`reduce` holds once the conversation is ``messages``: the same summary, word for
    word from its ``dropped``-th non-system message on (so it can be moved to another chat). ``task``: ``Reduced.task``."""
    turns = [i for i, m in enumerate(messages) if m.get("role") not in _SYSTEM_ROLES]
    tail = turns[dropped] if dropped < len(turns) else len(messages)
    return _assemble(messages, tail, _opening(messages, tail, summary, task))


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
