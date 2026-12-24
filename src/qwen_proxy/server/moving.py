"""A web chat turn that goes to the next account of its group when a limit stops it (``QWEN_PROXY_ROTATE``).

Public API: WEB_EVENTS, HOMES, MOVES, clear, web_rules, Carried, Placed, Prepared, Moving, usable, signed_in, held, place,
not_running.

:class:`Moving` drives one ``rotation.Turn``: the app prepares the turn for an account (its login, its project, a request of
its own), its events are passed on, and a limit before the first of them goes to the next account with the whole history the
client sent. Nothing of one account is carried to another but the text, the client's files, and the project's name and
instruction.

Moves now: the chat limit, a model's limit and the upload limit, to accounts whose Chrome runs and is signed in. Starting a
Chrome, captchas and blocks come later. Qwen Code: ``code_moving``. A conversation too long for an account: ``handoff``.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from .. import accounts, handoff, rotation
from ..account_runtime import DEFAULT_WEB, RUNTIMES, Chosen, web_of
from ..accounts import BROWSER
from ..attachments import IMAGE_PARTS, file_part
from ..contracts import ChatBackend, ChatRequest, ErrorEvent, StreamEvent
from ..errors import AccountError, AccountNotSignedIn, ConversationTooLong, ProjectError, ProjectNotFound, QwenError
from ..fallback import SendBudget
from ..model_info import prompt_cap, prompt_chars
from ..projects import ProjectDetails, ProjectRef
from ..rotation import Ask, Homes, Member, Rules, Trouble, Turn
from ..send_log import WEB, recent_sends
from ..settings import get_settings
from .eventlog import current, note

__all__ = [
    "WEB_EVENTS", "HOMES", "MOVES", "clear", "web_rules", "Carried", "Placed", "Prepared", "Moving", "usable", "signed_in",
    "held", "place", "not_running",
]

log = logging.getLogger("qwen_proxy.server")

WEB_EVENTS = frozenset({"chat_limit", "model_limit", "upload_limit"})
AWAY_SECONDS = 60.0  # an account without a running Chrome is not looked for again for this long

HOMES = Homes()
_away: dict[str, float] = {}  # account id -> until when (monotonic)
_files_noted: set[tuple[str, str]] = set()


class MoveStats:
    """``/health.rotation``."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.moves = 0
        self.by_event: dict[str, int] = {}
        self.last: dict[str, Any] | None = None

    def record(self, move: Mapping[str, Any]) -> None:
        self.moves += 1
        self.by_event[move["event"]] = self.by_event.get(move["event"], 0) + 1
        self.last = {**move, "at": time.time()}

    def health(self) -> dict[str, Any]:
        return {"moves": self.moves, "by_event": dict(self.by_event), "last": dict(self.last) if self.last else None}


MOVES = MoveStats()


def clear() -> None:
    """Forget every conversation's account and the counts (tests)."""
    HOMES.clear()
    MOVES.clear()
    _away.clear()
    _files_noted.clear()


def web_rules(chosen: Chosen) -> Rules | None:
    """The rules for a turn on ``chosen``; None when it stays there: rotation is off, or its group has no second account
    this caller may use."""
    rules = rotation.current_rules()
    if not rules.on or chosen.group is None or chosen.only_default or chosen.known is None:
        return None
    events = rules.events & WEB_EVENTS
    if not events or sum(m.enabled for m in rotation.members(chosen.known, chosen.group, BROWSER)) < 2:
        return None
    # The parts of the rules that no step serves yet.
    return Rules(True, events, rules.order, rules.go_back, captcha="never", reserve=False)


@dataclass(frozen=True)
class Carried:
    """The instruction of the project a conversation began in, where its account has another one under that name. Every new
    chat of the conversation there starts with it (``ChatRequest.preface``)."""

    project: str
    instruction: str


@dataclass(frozen=True)
class Placed:
    """The turn's project on one account. ``instruction``: what Qwen itself puts before its chats; ``said``: what there is
    to say about it (``moves``)."""

    id: str | None = None
    name: str | None = None
    instruction: str = ""
    carried: Carried | None = None
    said: str | None = None


@dataclass
class Prepared:
    """A turn ready for one account."""

    backend: ChatBackend
    login: Any
    chat: ChatRequest
    use_cache: bool
    answering: Any
    project: Placed = Placed()
    left: tuple[ChatBackend, Any] | None = None  # the account it comes from, and the login there


class Moving:
    """One turn over the accounts of its group. :meth:`begin` prepares the first one, so that what stops it there is still
    an HTTP error; :meth:`events` then gives the events of the account that answers.

    ``request()`` is the turn without anything of an account, ``prepare(member, answering, home, carried)`` gives it for
    one (``home``: the account it comes from), ``run`` its events (``app._turn_events``)."""

    def __init__(self, chosen: Chosen, rules: Rules, ask: Ask, messages: Sequence[Mapping[str, Any]],
                 request: Callable[[], ChatRequest],
                 prepare: Callable[[Member, Any, Member | None, Carried | None], Awaitable[Prepared]],
                 run: Callable[[Prepared], AsyncIterator[StreamEvent]], enter: Callable[[Any], None]) -> None:
        assert chosen.group is not None and chosen.known is not None
        self.group = chosen.group.name
        self.messages = messages
        self.budget = SendBudget()  # of the whole request: fallback.MAX_SENDS over all its accounts
        home, self._carried = HOMES.find(self.group, BROWSER, messages)
        everyone = rotation.members(chosen.known, chosen.group, BROWSER,
                                    lambda config: DEFAULT_WEB if config is None else RUNTIMES.web(config))
        self._ids = [m.id for m in everyone]
        self._files = any(map(_binary, _parts(messages)))
        rules = rotation.returning(rules, everyone, replace(ask, new_file=self._files), messages)
        self.turn = Turn(self.group, rotation.ordered(everyone, rules, home), ask, rules, home=home, look=self._look)
        self._size: int | None = None
        self._leaving: handoff.Leaving | None = None  # the conversation, when it goes on with a summary
        self._posted = 0  # turns posted before the current account got this one
        self._request = request
        self._prepare = prepare
        self._run = run
        self._enter = enter
        self._ready: Prepared | None = None
        self.from_code = False  # Qwen Code could not take the turn
        self._on = self.turn.own
        self._answering: Any = None
        self._started = time.monotonic()

    @property
    def answering(self) -> Any:
        return self._answering

    async def begin(self) -> None:
        if self.turn.rules.order == "least_used":
            self.turn.by_use(await recent_sends(self._ids, WEB, self.turn.ask.model))
        await self._next()

    async def events(self) -> AsyncIterator[StreamEvent]:
        while True:
            assert self._ready is not None
            events, began, self._posted = self._run(self._ready), False, self.budget.posted
            try:
                async for event in events:
                    if not began:
                        if isinstance(event, ErrorEvent):
                            raise event.error  # nothing went out yet
                        began = True
                        self._landed()
                    yield event
                return
            except QwenError as exc:
                if began:
                    raise
                if rotation.event_of(exc) == "upload_limit":
                    self._files = True  # the turn cannot do without an upload
                leaves = self.turn.may_leave(exc, sent=self.budget.posted != self._posted)
                if not leaves or not self.budget.left:
                    raise self.turn.final(exc)
            finally:
                await _aclose(events)
            await self._next()

    async def _next(self) -> None:
        """The next account, prepared; raises the error the turn ends with when there is none."""
        while True:
            try:
                member = self.turn.next()
            except QwenError:
                self._enter(self.turn.own)  # the error is told on the conversation's own account
                raise
            self._enter(member)
            try:
                ready = await self._prepare(member, self._answering, None if member == self.turn.own else self.turn.own,
                                            self._carried)
                await self._address(member, ready)
            except QwenError as exc:
                if not self.turn.may_leave(exc, sent=False):
                    raise self.turn.final(exc)
                log.info("account %s cannot take the turn over: %s", member.label, exc.message)
                continue
            self._ready, self._answering = ready, ready.answering
            self._answering.account = member.id
            if member != self._on:
                self._moved(member, ready.project.said)
            return

    async def _address(self, member: Member, ready: Prepared) -> None:
        """What the turn gets from this module for ``member``. A ConversationTooLong when an account it would move to, or come
        to from Qwen Code, is not sent that much: the whole prompt with what the project there adds to it."""
        moved, carried = member != self.turn.own, ready.project.carried
        if not moved and self._carried is not None and self._carried.project == ready.project.name:
            carried = self._carried
        ready.chat = replace(ready.chat, sends=self.budget, hold=self._holds, all_files=moved,
                             preface=carried.instruction if carried else None)
        arrives = not moved and self.from_code and self.turn.home is None and not _has_chat(ready)
        more = prompt_chars(await _instruction(ready) if arrives else ready.project.instruction)
        if moved or arrives:
            ready.chat.carry = self._carry(member, ready, more)
        elif ready.use_cache and handoff.enabled():
            ready.chat.carry = partial(handoff.again, member.runtime, ready.chat, more)
        if (moved or arrives) and ready.chat.carry is None:
            from ..client import new_chat_chars

            self._must_fit(member, ready.chat.model, new_chat_chars(ready.chat) + more)

    def _carry(self, member: Member, ready: Prepared, more: int) -> Callable[[], Awaitable[Any]] | None:
        """``ChatRequest.carry``: the summary the conversation has already goes along, and one is made when it is too long."""
        if not (ready.use_cache and handoff.enabled()):
            return None
        if self._leaving is None:
            assert self.turn.own is not None
            backend, login = ready.left or (None, None)
            asked = self._request()
            if login is not None:
                asked = replace(asked, token=login.token, account=login.account)
            self._leaving = handoff.Leaving(asked, self.budget, self.turn.own.runtime if backend else None, backend,
                                             any_project=True)
        return self._leaving.carry(handoff.web_target(member.runtime, ready.chat, ready.backend, more=more))

    def _summary_fits(self, member: Member, more: int = 0) -> bool:
        """Whether an account that is not sent the whole conversation (and ``more`` with it) can go on with a summary."""
        if not handoff.enabled():
            return False
        own = self.turn.own.runtime  # type: ignore[union-attr]
        asked = replace(self._request(), account=own.id)
        return handoff.Leaving(asked, self.budget, own, any_project=True).carry(
            handoff.web_target(member.runtime, asked, more=more)) is not None

    def _must_fit(self, member: Member, model: str, size: int) -> None:
        most = prompt_cap(model, member.runtime.live, get_settings())
        if size > most:
            raise ConversationTooLong(f"the conversation is too long for account {member.label} (about {size} of at most "
                                      f"{most} characters)")

    def _holds(self, exc: QwenError) -> bool:
        if not self.budget.left:
            return False
        if self.turn.current != self.turn.own and self.budget.posted == self._posted:
            return True  # nothing went out there: another account takes the model before a backup model does
        return self.turn.holds(exc)

    def _landed(self) -> None:
        self.turn.landed()
        assert self.turn.current is not None
        assert self._ready is not None
        carried = self._carried if self.turn.current == self.turn.own else self._ready.project.carried
        HOMES.put(self.group, BROWSER, self.messages, self.turn.current.id, carried)

    def _moved(self, member: Member, project_note: str | None) -> None:
        left, self._on = self._on, member
        assert left is not None
        event = self.turn.why_left(left)
        if event is None:
            return
        move: dict[str, Any] = {"from": left.id, "to": member.id, "event": event,
                                "ms": int((time.monotonic() - self._started) * 1000)}
        if self.turn.backup:
            move["backup"] = True
        if project_note:
            move["project"] = project_note
        summary = current()
        if summary is not None:
            summary.moves.append(move)
        MOVES.record(move)
        log.info("the turn goes from account %s (%s) to %s (%s): %s%s%s", left.label, left.id, member.label, member.id,
                 move["event"], ", for a backup model" if self.turn.backup else "",
                 f"; its project there: {project_note}" if project_note else "")

    def _look(self, member: Member, ask: Ask) -> Trouble | None:
        """``rotation.why_not``, and what matters for an account the whole conversation would have to be sent to."""
        if member == self.turn.own:
            return rotation.why_not(member, ask)  # its upload limit stops only a turn that fails without the upload
        found = rotation.why_not(member, replace(ask, new_file=self._files))
        if found is not None:
            return found
        if not_running(member.id):
            return Trouble("not_running", _not_running(member.label))
        if self._size is None:
            from ..client import new_chat_chars

            self._size = new_chat_chars(self._request())
        try:
            self._must_fit(member, ask.model, self._size)
        except ConversationTooLong as exc:
            if not self._summary_fits(member):
                return Trouble("too_long", exc)
        return None


async def _instruction(ready: Prepared) -> str:
    """What the project of a turn on its own account puts before the chat, for its size; nothing when Qwen does not say."""
    if not ready.project.id:
        return ""
    try:
        details = await web_of(ready.backend).projects.details(ready.project.id, ready.backend.transport, token=ready.login.token)
    except QwenError as exc:
        log.info("the instruction of project %s is not counted: %s", ready.project.name, exc.message)
        return ""
    return details.instruction


def _has_chat(ready: Prepared) -> bool:
    from ..payload import prompt_style

    if not ready.use_cache:
        return False
    plan = web_of(ready.backend).cache._plan(replace(ready.chat, prompt_style=prompt_style(ready.chat)))
    return plan.record is not None or plan.rollover is not None


def _parts(messages: Sequence[Mapping[str, Any]]) -> list[Any]:
    return [part for m in messages if isinstance(m.get("content"), list) for part in m["content"]]


def _binary(part: Any) -> bool:
    """A part that only an upload can carry."""
    if isinstance(part, dict) and part.get("type") in IMAGE_PARTS:
        return True
    item = file_part(part)
    return item is not None and item.kind != "text"


def not_running(account_id: str) -> bool:
    """Whether a turn found no Chrome there a moment ago (``AWAY_SECONDS``)."""
    return _away.get(account_id, 0.0) > time.monotonic()


def _not_running(label: str) -> AccountError:
    return AccountError(f"the Chrome of account {label} is not running")


async def _aclose(events: Any) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        await close()


async def usable(member: Member, default: Callable[[], Awaitable[ChatBackend]]) -> None:
    """Raise an AccountError unless the Chrome of an account to move to runs. Nothing is started, and an account that was
    not in use yet is not for this."""
    from .. import cdp

    web = member.runtime
    if web is not DEFAULT_WEB and not web.started:
        up = await cdp.probe(web.config.port) is not None
    else:
        backend = await default() if web is DEFAULT_WEB else web.client()
        up = await _runs(backend)
    if not up:
        _away[member.id] = time.monotonic() + AWAY_SECONDS
        raise _not_running(member.label)
    _away.pop(member.id, None)


async def _runs(backend: ChatBackend) -> bool:
    running = getattr(backend.transport, "running", None)  # only a Chrome can be off
    return running is None or await running()


async def signed_in(member: Member, backend: ChatBackend, login: Any) -> None:
    """Raise an AccountError when nobody is signed in there: Qwen would answer as to a guest."""
    if login.token is None and not await backend.transport.logged_in():
        raise AccountNotSignedIn(f"account {member.label} is not signed in to chat.qwen.ai")


# ---------------------------------------------------------------------------
# The project


async def held(ref: ProjectRef, backend: ChatBackend, token: str | None, account: str | None,
               ) -> tuple[ProjectRef | None, ProjectDetails]:
    """Which project the turn has on its own account (``ProjectRegistry.find``), and what that project gives its chats.
    Nothing is created or started there. An AccountError when that cannot be said: a ProjectError would mean it has none."""
    projects, transport, nothing = web_of(backend).projects, backend.transport, ProjectDetails("", 0)
    used, details = ref, None
    if not ref.id:
        if await _runs(backend):
            used, project_id = await projects.find(ref, transport, token=token, account=account)
            if used is None or (project_id is None and not used.id):
                return used, nothing
            if not used.id:
                details = await projects.details(project_id or "", transport, token=token, max_age=0)
        else:
            details = projects.last_details(ref.name or "")
    if used.id:
        raise AccountError("QWEN_PROJECT_ID names a project of one Qwen login; other accounts do not have it")
    if details is None or (details.listing is None and not details.files):
        raise AccountError(f"what project {used.name} holds on the other account cannot be read")
    return used, details


async def place(ref: ProjectRef | None, there: ProjectDetails, carried: Carried | None, backend: ChatBackend,
                token: str | None, account: str | None) -> Placed:
    """The turn's project ``ref`` on the account it goes to, by its name; created there when it may be. It must have every
    file it has on the turn's own account (``there``), or the answer would be given without them: else a ProjectError. The
    chat gets the instruction it began with, ``carried`` from an earlier account or that of ``there``: from the project when
    that has none of its own, else as system text of the new chat (``Placed.carried``)."""
    if ref is None:
        return Placed()
    web, name = web_of(backend), ref.name or ""
    projects, transport = web.projects, backend.transport
    if carried is not None and carried.project == name:
        there = replace(there, instruction=carried.instruction)
    first, notes = there.instruction, []

    def lacks_files(files: str) -> ProjectError:
        if (name, web.label) not in _files_noted:
            _files_noted.add((name, web.label))
            log.warning("project %s has %d file(s) that account %s does not have (%s): its turns do not go there. Add the "
                        "files to the project on that account too", name, there.files, web.label, files)
        return ProjectError(f"project {name} lacks its files on account {web.label}")

    wanted = replace(ref, source="suffix")  # never the default project in its place
    try:
        _, project_id = await projects.find(wanted, transport, token=token, account=account)
    except ProjectNotFound:
        if there.files:
            raise lacks_files("no such project there") from None
        raise
    if project_id is None:
        if there.files:
            raise lacks_files("no such project there")
        project_id = await projects.ensure(wanted, transport, token=token, account=account, instruction=first)
        mine, notes = ProjectDetails(first, 0), ["created"]
    else:
        mine = await projects.details(project_id, transport, token=token, max_age=0)
    missing = _missing(there, mine)
    if missing is None or missing:
        raise lacks_files("they cannot be compared" if missing is None else f"{len(missing)} missing there")
    if mine.files > there.files:
        notes.append(f"{mine.files - there.files} more file(s)")
    kept = None
    if first.strip() and not mine.instruction.strip():
        try:
            await projects.set_instruction(str(project_id), first, transport, token=token)
            mine = replace(mine, instruction=first)
            notes.append("instruction filled in")
            log.info("project %s had no instruction on account %s and got the one it has elsewhere", name, web.label)
        except QwenError as exc:
            mine = await projects.details(project_id, transport, token=token, max_age=0)  # it may have been set all the same
            log.warning("project %s has no instruction on account %s, and setting it failed (%s): the conversation brings it "
                        "along unless it is there now", name, web.label, exc.message)
    if mine.instruction.strip() != first.strip():
        if first.strip():
            kept = Carried(name, first)
            notes.append("another instruction, the first one goes along" if mine.instruction.strip()
                         else "no instruction, the first one goes along")
        else:
            notes.append("an instruction of its own")
    note(project=name, project_source=ref.source)
    return Placed(str(project_id), name, mine.instruction, kept, "; ".join(notes) or None)


def _missing(there: ProjectDetails, mine: ProjectDetails) -> list[tuple[str, int]] | None:
    """The files (name and size) of ``there`` that ``mine`` lacks; None when that cannot be said."""
    if not there.files:
        return []
    if there.listing is None or mine.listing is None:
        return None
    return list((Counter(there.listing) - Counter(mine.listing)).elements())
