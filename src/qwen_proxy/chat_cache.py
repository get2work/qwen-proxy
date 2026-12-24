"""Chat reuse: continue a Qwen chat instead of resending history (spec §4).

OpenAI clients resend the whole conversation every turn. When a request extends
a conversation this proxy already answered, only the new messages are posted, as
a follow-up in the same Qwen chat under our last reply.

A conversation is identified by a hash chain over its non-system messages
(``chain_i = sha256(chain_{i-1} + "\\n" + message_key(m_i))``). After each reply the
record is stored under the chain that includes that reply, so the next request,
which repeats it, finds the record at the position of its last matching
assistant message.

A conversation that outgrows its chat rolls over to a new one (``rollover``, QWEN_PROXY_ROLLOVER): with ``summary``
the new chat gets a handoff summary and the latest messages, and its record is keyed on the client's whole history
but counts only what the chat holds, so later turns continue it; the outgrown chat's record goes. With ``full`` the
new chat gets the whole history and the outgrown chat's record stays, as before the setting existed.

Public API: message_key, ChatCache, CACHE.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import fallback, rollover, timing as timings
from .attachments import without_data
from .contracts import ContentEvent, DoneEvent, ErrorEvent, ToolCallsEvent
from .errors import QuotaExhausted, RateLimited

if TYPE_CHECKING:
    from .contracts import ChatBackend, ChatRequest, Message, OpenAITool, StreamEvent
    from .model_info import LiveModels

__all__ = ["REUSABLE_CHAT_TYPES", "message_key", "ChatCache", "CACHE"]

log = logging.getLogger(__name__)

REUSABLE_CHAT_TYPES = ("t2t", "search")
_SYSTEM_ROLES = ("system", "developer")
# Why the backend left a reused chat (ChatRequest.on_leave): last_reason, and how the log line says it.
_LEFT = {"rejected": ("follow-up rejected", "which Qwen rejected a turn in"),
         "stalled": ("follow-up stalled", "where Qwen's reply stalled")}
_LEFT_REASONS = frozenset(reason for reason, _ in _LEFT.values())


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _content_key(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return _collapse(content)
    if isinstance(content, list):
        pieces = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                pieces.append(str(part.get("text", "")))
            else:
                pieces.append(_canonical(_digested(part)))
        return _collapse(" ".join(pieces))
    return _collapse(_canonical(content))


def _digested(value: Any) -> Any:
    """``value`` with each base64 ``data:`` URL as its header and a sha256 of it: the same key for the same file, without
    copying a 27 MB string several times over (a 20 MB attachment peaked at 207 MB traced while keyed in full)."""
    if isinstance(value, str):
        if value[:5].lower() != "data:" or ";base64," not in value[:200]:
            return value
        digest = hashlib.sha256()
        for start in range(0, len(value), 1 << 20):
            digest.update(value[start:start + (1 << 20)].encode("utf-8"))
        return f"{value[:value.index(',')]},sha256:{digest.hexdigest()}"
    if isinstance(value, list):
        return [_digested(item) for item in value]
    if isinstance(value, dict):
        return {key: _digested(item) for key, item in value.items()}
    return value


def _call_key(call: Any) -> list[str]:
    function = call.get("function", call) if isinstance(call, dict) else {}
    name = str(function.get("name", ""))
    args = function.get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return [name, _collapse(args)]
    return [name, _canonical(args)]


def message_key(message: Message) -> str:
    """Canonical JSON of what identifies a message: role, content and (assistant) tool calls.

    Whitespace in content is collapsed; ids and ``name`` are ignored. For an
    assistant turn that made tool calls the content is left out, because clients
    differ in whether they echo text next to the calls.
    """
    role = str(message.get("role", ""))
    calls = message.get("tool_calls") or []
    if role == "assistant":
        call_keys = [_call_key(c) for c in calls]
        content = "" if call_keys else _content_key(message.get("content"))
        return _canonical([role, content, call_keys])
    return _canonical([role, _content_key(message.get("content"))])


async def _aclose(events: object) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        await close()


def _link(previous: str, key: str) -> str:
    return hashlib.sha256((previous + "\n" + key).encode("utf-8")).hexdigest()


def _chars(message: Message) -> int:
    # An attachment's base64 is not text in the chat: counted, a 2 MB file would roll the chat over on the next turn.
    size = len(_content_key(without_data(message.get("content"))))
    for call in message.get("tool_calls") or []:
        size += sum(len(part) for part in _call_key(call))
    return size


def _system_chain(messages: Iterable[Message]) -> str:
    chain, turns = "", 0
    for message in messages:
        if message.get("role") in _SYSTEM_ROLES:
            chain = _link(chain, f"{turns}:{message_key(message)}")
        else:
            turns += 1
    return chain


def _named_results(assistant: Message, suffix: list[Message]) -> list[Message]:
    """Give tool results their call's name: a follow-up omits the assistant turn that names it."""
    names: dict[str, str] = {}
    for call in assistant.get("tool_calls") or []:
        if isinstance(call, dict) and call.get("id"):
            function = call.get("function") if isinstance(call.get("function"), dict) else call
            if function.get("name"):
                names[str(call["id"])] = str(function["name"])
    return [
        {**m, "name": names[str(m.get("tool_call_id"))]}
        if m.get("role") == "tool" and not m.get("name") and str(m.get("tool_call_id")) in names
        else m
        for m in suffix
    ]


def _tools_signature(tools: list[OpenAITool] | None) -> str:
    return hashlib.sha256(_canonical(tools).encode("utf-8")).hexdigest() if tools else ""


def _account(request: ChatRequest) -> str | None:
    if request.account:
        return request.account
    return hashlib.sha256(request.token.encode("utf-8")).hexdigest() if request.token else None


class _Share(fallback.SendBudget):
    """A rollover summary turn's sends: half of what the request's ``budget`` has left (rounded down), drawn from
    it, so the turn after keeps the other half and what the summary did not use. Its errors stay its own."""

    def __init__(self, budget: fallback.SendBudget) -> None:
        super().__init__(budget.left // 2)
        self.budget = budget

    def take(self) -> bool:
        return self.budget.left > 0 and super().take() and self.budget.take()


@dataclass
class _Record:
    chat_id: str
    parent_id: str | None
    model: str
    account: str | None
    project_id: str | None
    tools: str
    system: str
    chars: int
    used: float
    busy: bool = False
    answered: str | None = None    # the model that wrote the last reply (a backup model after a fallback)
    handoff: str | None = None     # the summary a rollover opened this chat with...
    tail: int = 0                  # ...and the client's first non-system message it holds word for word
    asked: tuple[str | None, str] | None = None  # (parent_id, reply) of the summary asked here: asked once
    summarized: int | None = None  # turns answered since the conversation last asked for a summary (None: never)


@dataclass
class _Plan:
    """What one request looks like to the cache."""

    end: str                       # chain over all of the request's non-system messages
    chars: int
    model: str                     # the REQUESTED model and chat type: a fallback does not change it
    model_id: str
    account: str | None
    project_id: str | None
    tools: str
    system: str
    key: str | None = None         # the matched record's key, when reusing
    record: _Record | None = None
    suffix: list[Message] | None = None
    handoff: str | None = None     # what the chat was opened with, for the record (_Record.handoff/tail)
    tail: int = 0
    rollover: _Record | None = None  # the chat this conversation outgrew ("too large")...
    rollover_key: str | None = None
    new: int = 0                   # ...and how many of the request's messages follow its last reply
    summarized: int | None = None  # _Record.summarized, carried to the chat the turn is stored in


class ChatCache:
    """An LRU of Qwen chats this proxy answered, keyed by conversation hash chain. The key names no login, so each added
    account has a cache of its own (``account_runtime``); ``live`` is that account's model list, None: model_info.LIVE."""

    def __init__(self, max_chats: int = 256, idle_seconds: float = 7200, *, clock: Callable[[], float] = time.monotonic,
                 live: LiveModels | None = None) -> None:
        self._live = live
        self.max_chats = max_chats
        self.idle_seconds = idle_seconds
        self._clock = clock
        self._records: OrderedDict[str, _Record] = OrderedDict()
        self.reused = 0
        self.new = 0
        self.rollovers = dict.fromkeys(rollover.MODES, 0)
        self.last_reason: str | None = None

    def __len__(self) -> int:
        return len(self._records)

    def clear(self) -> None:
        """Forget every chat and reset the counters."""
        self._records.clear()
        self.reused = self.new = 0
        self.rollovers = dict.fromkeys(rollover.MODES, 0)
        self.last_reason = None

    @staticmethod
    def _enabled() -> bool:
        from .settings import get_settings

        return get_settings().reuse_chats

    def _expire(self) -> None:
        cutoff = self._clock() - self.idle_seconds
        for key in [k for k, r in self._records.items() if r.used < cutoff and not r.busy]:
            del self._records[key]

    def _eligible(self, request: ChatRequest) -> bool:
        return (
            self._enabled()
            and request.chat_type in REUSABLE_CHAT_TYPES
            and not request.files
            and not request.conversation_id
            and not request.followup
        )

    def _ineligible_reason(self, request: ChatRequest) -> str:
        if not self._enabled():
            return "reuse disabled"
        if request.chat_type not in REUSABLE_CHAT_TYPES:
            return f"chat type {request.chat_type}"
        if request.files:
            return "files attached"
        return "follow-up"

    def _plan(self, request: ChatRequest) -> _Plan:
        turns = [m for m in request.messages if m.get("role") not in _SYSTEM_ROLES]
        # The prompt style is part of the key, so one chat never mixes styles; labeled keys are as before it existed.
        chains, chain = [], _style_seed(request.prompt_style)
        for message in turns:
            chain = _link(chain, message_key(message))
            chains.append(chain)
        plan = _Plan(
            end=chain,
            chars=0,
            model=f"{request.model}|{request.chat_type}",
            model_id=request.model,
            account=_account(request),
            project_id=request.project_id,
            tools=_tools_signature(request.tools),
            system=_system_chain(request.messages),
        )
        self._expire()
        match = next(
            (i for i in range(len(turns) - 1, -1, -1)
             if turns[i].get("role") == "assistant" and chains[i] in self._records),
            None,
        )
        if match is None:
            self.last_reason = "no cached chat"
        else:
            key = chains[match]
            record = self._records[key]
            suffix = turns[match + 1:]
            reason = self._mismatch(plan, record, suffix)
            if reason is None:
                plan.key, plan.record, plan.suffix = key, record, _named_results(turns[match], suffix)
                plan.handoff, plan.tail, plan.summarized = record.handoff, record.tail, record.summarized
                return plan
            self.last_reason = reason
            if reason == "too large":
                plan.rollover, plan.rollover_key, plan.new = record, key, len(suffix)
        plan.chars = sum(_chars(m) for m in turns)
        return plan

    def _mismatch(self, plan: _Plan, record: _Record, suffix: list[Message]) -> str | None:
        from .settings import get_settings

        if record.model != plan.model:
            return "model changed"
        if record.account != plan.account:
            return "login changed"
        if record.project_id != plan.project_id:
            return "project changed"
        if record.tools != plan.tools:
            return "tools changed"
        if record.system != plan.system:
            return "system changed"
        if not suffix or any(m.get("role") not in ("user", "tool") for m in suffix):
            return "not a user or tool turn"
        size = record.chars + sum(_chars(m) for m in suffix)
        limit, why = _reuse_limit(plan.model_id, get_settings(), self._live)
        if size > limit:
            log.info("Chat reuse: chat %s would hold %d characters, over the %d limit (%s); starting a new chat",
                     record.chat_id, size, limit, why)
            return "too large"
        if record.busy:
            return "busy"
        # What the chat holds, not the client's history: they differ after a summary rollover.
        plan.chars = size
        return None

    def _store(self, plan: _Plan, done: DoneEvent, reply: Message, *, previous: str | None, record: _Record | None) -> None:
        if previous is not None:
            self._records.pop(previous, None)
        key = _link(plan.end, message_key(reply))
        chars = plan.chars + _chars(reply)
        if record is None:
            record = _Record(done.conversation_id, done.parent_id, plan.model, plan.account, plan.project_id,
                             plan.tools, plan.system, chars, self._clock(), handoff=plan.handoff, tail=plan.tail,
                             summarized=plan.summarized)
        else:
            record.parent_id, record.chars, record.used = done.parent_id, chars, self._clock()
        record.answered = done.model
        if record.summarized is not None:
            record.summarized += 1
        self._records[key] = record
        self._records.move_to_end(key)
        while len(self._records) > self.max_chats:
            self._records.popitem(last=False)

    async def _run(self, request: ChatRequest, backend: ChatBackend, plan: _Plan, *, reusing: bool) -> AsyncIterator[StreamEvent]:
        record = plan.record if reusing else None
        held: ToolCallsEvent | None = None
        text: list[str] = []
        events = backend.create_chat(request)
        try:
            async for event in events:
                if isinstance(event, ToolCallsEvent):
                    # Held until done: streaming clients stop reading at tool_calls, so store first.
                    held = event
                    continue
                if isinstance(event, DoneEvent):
                    if event.reusable and event.conversation_id:
                        reply: Message = {
                            "role": "assistant",
                            "content": "".join(text),
                            "tool_calls": [c.to_openai() for c in held.calls] if held else [],
                        }
                        moved = record is not None and event.conversation_id != record.chat_id
                        if moved:
                            log.info("Chat reuse: chat %s was left for chat %s", record.chat_id, event.conversation_id)
                            if self.last_reason not in _LEFT_REASONS:
                                self.last_reason = "follow-up rejected"
                        self._store(plan, event, reply, previous=plan.key if reusing else None,
                                    record=None if moved else record)
                    elif reusing and plan.key:
                        # The chat moved on without a reply we can key; its old parent is stale.
                        self._records.pop(plan.key, None)
                    if record is not None:
                        record.busy = False
                    if held is not None:
                        yield held
                        held = None
                    yield event
                    continue
                if isinstance(event, ContentEvent):
                    text.append(event.text)
                yield event
            if held is not None:
                yield held
        finally:
            # A consumer that stops early must free the backend's concurrency slot now, not at GC.
            await _aclose(events)

    async def chat(self, request: ChatRequest, backend: ChatBackend) -> AsyncIterator[StreamEvent]:
        """Run ``request`` through ``backend``, as a follow-up in a cached chat when possible.

        Requests the cache does not apply to (reuse disabled, a chat type other
        than t2t/search, files, an explicit conversation_id) pass straight through.
        A follow-up carries the whole conversation as ``history``: the backend moves it to a new
        chat when Qwen rejects it, and the reply is then cached under that chat. The rejected chat is
        forgotten at once (``on_leave``), so a failed move does not leave later turns pointed at it.
        """
        from .payload import prompt_style

        if not self._eligible(request):
            if request.conversation_id:
                log.info("Chat reuse: client chose chat %s", request.conversation_id)
            else:
                log.info("Chat reuse: new chat (%s)", self._ineligible_reason(request))
            events = backend.create_chat(request)
            try:
                async for event in events:
                    yield event
            finally:
                await _aclose(events)
            return
        request = dataclasses.replace(request, prompt_style=prompt_style(request))  # one style for the whole turn
        plan = self._plan(request)
        record = plan.record
        if record is not None and plan.suffix is not None:
            key = plan.key

            def left(chat_id: str, why: str) -> None:
                # Never send another turn to this chat, whether or not the move works.
                reason, said = _LEFT.get(why, _LEFT["rejected"])
                if chat_id == record.chat_id and self._records.get(key or "") is record:
                    del self._records[key]
                    log.info("Chat reuse: forgot chat %s, %s", chat_id, said)
                self.last_reason = reason

            # A chat opened with a summary moves as it is (summary + tail + since), never as the whole history.
            history = (rollover.rebuild(request.messages, record.handoff, record.tail) if record.handoff
                       else list(request.messages))
            followup = dataclasses.replace(
                request, messages=list(plan.suffix), followup=True,
                conversation_id=record.chat_id, parent_id=record.parent_id, history=history,
                on_leave=left, title_text=_title_text(request) if record.handoff else request.title_text,
            )
            log.info("Chat reuse: reused chat %s (%d new message(s))", record.chat_id, len(plan.suffix))
            record.busy = True
            record.used = self._clock()
            yielded = False
            events = self._run(followup, backend, plan, reusing=True)
            try:
                async for event in events:
                    if not yielded:
                        yielded = True
                        self.reused += 1
                        _note_chat("reused", record.chat_id)
                        if self.last_reason not in _LEFT_REASONS:
                            self.last_reason = "reused"
                    yield event
            finally:
                record.busy = False
                await events.aclose()
            return
        self.new += 1
        _note_chat("new", None)
        log.info("Chat reuse: new chat (%s)", self.last_reason)
        if plan.rollover is not None:
            events = self._roll_over(request, backend, plan)
        else:
            events = self._run(request, backend, plan, reusing=False)
        try:
            async for event in events:
                yield event
        finally:
            await events.aclose()

    async def _roll_over(self, request: ChatRequest, backend: ChatBackend, plan: _Plan) -> AsyncIterator[StreamEvent]:
        """The turn of a conversation that outgrew chat ``plan.rollover``, in a new chat: with a summary asked in the
        old chat (``rollover.roll_over``), or the whole history (mode ``full``, or the summary failed). In mode
        ``summary`` the old chat's record goes once the new one is stored; ``full`` keeps it, as before the mode."""
        from .settings import get_settings

        old, old_key = plan.rollover, plan.rollover_key
        assert old is not None
        mode = _rollover_mode(get_settings())
        # One budget over the summary turn and the turn (fallback.MAX_SENDS per client request).
        budget = request.sends if request.sends is not None else fallback.SendBudget()
        request = dataclasses.replace(request, sends=budget)

        async def ask(prompt: str) -> str:
            if old.asked is not None and old.asked[0] == old.parent_id:
                return old.asked[1]  # a re-run of this turn: the old chat already answered
            if old.busy:
                raise rollover.SummaryFailed("the old chat is busy with another turn")
            share = _Share(budget)
            turn = dataclasses.replace(
                request, messages=[{"role": "user", "content": prompt}], tools=None, followup=True,
                # Backups on: the requested model's remembered limit must not fail the turn here (any model can
                # summarize); history=None keeps every resend in this chat.
                conversation_id=old.chat_id, parent_id=old.parent_id, history=None, title_text=None, fallback=True,
                on_model=None, on_leave=None, sends=share, hold=None,
            )
            outer, own = timings.current(), timings.Timing()
            token = timings.CURRENT.set(own)  # its attempts and stamps are not the turn's
            old.busy = True
            text: list[str] = []
            events = backend.create_chat(turn)
            try:
                async for event in events:
                    if isinstance(event, ErrorEvent):
                        raise event.error
                    if isinstance(event, ToolCallsEvent):
                        raise rollover.SummaryFailed("the reply contains a tool call")
                    if isinstance(event, ContentEvent):
                        text.append(event.text)
            except RateLimited as exc:
                # Out of its share on a 429 (a model's limit): the turn still has sends, and models not tried here.
                if share.left or isinstance(exc, QuotaExhausted):
                    raise
                raise rollover.SummaryFailed(f"its {share.limit} send(s) went on 429s: {exc.message}") from exc
            finally:
                old.busy = False
                await _aclose(events)
                timings.CURRENT.reset(token)
                outer.captcha += own.captcha
            old.asked = (old.parent_id, "".join(text))
            return old.asked[1]

        async def start(decision: rollover.Rollover) -> AsyncIterator[StreamEvent]:
            self.rollovers[decision.mode] += 1
            _note_rollover(decision.mode, decision.seconds)
            turn = request
            turn_plan = dataclasses.replace(plan, summarized=0 if decision.asked else old.summarized)
            if decision.mode == "summary":
                turn = dataclasses.replace(request, messages=decision.messages, title_text=_title_text(request))
                turn_plan = dataclasses.replace(turn_plan, chars=decision.chars, handoff=decision.summary,
                                                tail=decision.dropped)
            events = self._run(turn, backend, turn_plan, reusing=False)
            try:
                async for event in events:
                    if (mode == "summary" and isinstance(event, DoneEvent) and event.reusable
                            and event.conversation_id and self._records.get(old_key or "") is old):
                        del self._records[old_key]  # before the yield: a consumer may stop reading at done
                    yield event
            finally:
                await events.aclose()

        if mode == "full":
            log.info("Chat rollover: sending the whole history to a new chat (QWEN_PROXY_ROLLOVER=full)")
            events = start(rollover.Rollover("full", list(request.messages), None))
        else:
            events = rollover.roll_over(
                request.messages, plan.new, limit=_reuse_limit(plan.model_id, get_settings(), self._live)[0], ask=ask,
                start=start, chat_id=old.chat_id, tools=request.tools, recent=old.summarized,
            )
        try:
            async for event in events:
                yield event
        finally:
            await _aclose(events)

    def health(self) -> dict:
        """``/health.chat_reuse``: ``{enabled, cached_chats, reused, new, last_reason, rollovers: {summary, full}}``."""
        self._expire()
        return {
            "enabled": self._enabled(),
            "cached_chats": len(self._records),
            "reused": self.reused,
            "new": self.new,
            "last_reason": self.last_reason,
            "rollovers": dict(self.rollovers),
        }


def _style_seed(style: str | None) -> str:
    return "" if style in (None, "labeled") else f"prompt-style:{style}"


def _note_chat(chat: str, chat_id: str | None) -> None:
    from .server.eventlog import note  # the dashboard's request summary

    note(chat=chat, **({"chat_id": chat_id} if chat_id else {}))


def _note_rollover(mode: str, seconds: float) -> None:
    from .server.eventlog import note

    note(rollover=mode)
    timings.current().rollover += seconds


def _rollover_mode(settings: Any) -> str:
    """QWEN_PROXY_ROLLOVER; anything unrecognised (only a value set in code: loading and the dashboard refuse it)
    is ``full``, the setting's ``off``."""
    try:
        return rollover.parse_mode(settings.rollover)
    except ValueError:
        return "full"


def _title_text(request: ChatRequest) -> str:
    """The title source of the client's own history, for a chat opened with a summary (whose first user message
    is :data:`rollover.SUMMARY_ASK`). A blank keeps it from being searched for one when the history has none."""
    from .chat_log import title_source
    from .context_blocks import skip_patterns
    from .settings import get_settings

    return title_source(request.messages, skip_patterns(getattr(get_settings(), "title_skip", ""))) or " "


def _reuse_limit(model_id: str, settings: Any, live: LiveModels | None = None) -> tuple[int, str]:
    """QWEN_REUSE_MAX_CHARS, or the model's own cap (``model_info.reuse_limit``) when smaller; and why."""
    from .model_info import LIVE, context_for, overrides_from, reuse_limit

    configured = settings.reuse_max_chars
    overrides = overrides_from(settings)
    entry = (live or LIVE).entry(model_id)
    cap = reuse_limit(model_id, entry, overrides=overrides)
    if cap < configured:
        if context_for(model_id, entry, overrides=overrides).source == "default":
            return cap, f"the cap for a model of unknown size, {model_id}"
        return cap, f"the context window of {model_id}"
    return configured, "QWEN_REUSE_MAX_CHARS"


CACHE = ChatCache()
