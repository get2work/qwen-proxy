"""A web chat turn that goes to the next account of its group when a limit stops it (``QWEN_PROXY_ROTATE``, on by default; a
group without a second enabled account never gets here: :func:`web_rules`).

Public API: WEB_EVENTS, HOMES, MOVES, clear, web_rules, Carried, Placed, Prepared, Moving, usable, signed_in,
open_account, held, place, not_running, check_group, in_group,
still_on.

:class:`Moving` drives one ``rotation.Turn``: the app prepares the turn for an account (its login, its project, a request of
its own), its events are passed on, and a limit before the first of them goes to the next account with the whole history the
client sent. Nothing of one account is carried to another but the text, the client's files, and the project's name and
instruction.

The next account's Chrome is started when it does not run, once for all turns (``shared.STARTS``), and only after everything
that can be known without it says that the turn can go there. Of many turns that move at once one goes first
(``shared.SCOUTS``). A captcha or a block moves a turn only when Qwen cannot have it (``QwenError.taken``) and ``BREAKER``
allows it; ``captcha.LEAVES`` is how the captcha code asks. After every wait the group is read again (:func:`in_group`), and
an account that was switched off is asked nothing more, not even about the turn it had. A conversation too long for an
account: ``handoff``. Qwen Code: ``code_moving``.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from .. import accounts, captcha, handoff, rotation, timing, waits
from ..account_runtime import DEFAULT_WEB, RUNTIMES, Chosen, web_of
from ..accounts import BROWSER
from ..attachments import IMAGE_PARTS, file_part
from ..breaker import BREAKER, HOLD
from ..contracts import ChatBackend, ChatRequest, ErrorEvent, StreamEvent
from ..errors import (
    AccountDisabled,
    AccountError,
    AccountNotSignedIn,
    CaptchaRequired,
    ConversationTooLong,
    ProjectError,
    ProjectNotFound,
    QwenError,
    WafBlocked,
)
from ..fallback import SendBudget
from ..model_info import prompt_cap, prompt_chars
from ..projects import ProjectDetails, ProjectRef
from ..rotation import Ask, Homes, Member, Rules, Trouble, Turn
from ..send_log import WEB, recent_sends
from ..settings import get_settings
from . import shared
from .eventlog import current, note
from .shared import SCOUTS, STARTS, Scout

__all__ = [
    "WEB_EVENTS", "HOMES", "MOVES", "clear", "web_rules", "Carried", "Placed", "Prepared", "Moving", "usable", "signed_in",
    "open_account", "held", "place", "not_running", "check_group", "in_group", "still_on",
]

log = logging.getLogger("qwen_proxy.server")

WEB_EVENTS = frozenset({"chat_limit", "model_limit", "upload_limit", "block"})
_WALLS = (rotation.CAPTCHA, "block")  # they can belong to this computer rather than to the account

HOMES = Homes()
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
        return {"moves": self.moves, "by_event": dict(self.by_event), "last": dict(self.last) if self.last else None,
                **shared.health()}


MOVES = MoveStats()


def clear() -> None:
    """Forget every conversation's account and the counts (tests)."""
    HOMES.clear()
    MOVES.clear()
    shared.clear()
    _files_noted.clear()


def web_rules(chosen: Chosen) -> Rules | None:
    """The rules for a turn on ``chosen``; None when it stays there: rotation is off, or its group has no second account
    this caller may use."""
    rules = rotation.current_rules()
    if not rules.on or chosen.group is None or chosen.only_default or chosen.known is None:
        return None
    events, walls = rules.events & WEB_EVENTS, rules.captcha
    if not (events or walls != "never") or sum(m.enabled for m in rotation.members(chosen.known, chosen.group, BROWSER)) < 2:
        return None
    if BREAKER.open:  # not None: a conversation that moved stays where it went
        events, walls = events - {"block"}, "never"
    return Rules(True, events, rules.order, rules.go_back, captcha=walls, reserve=False)  # the reserve is Qwen Code's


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
    one (``home``: the account it comes from), ``run`` its events (``app._turn_events``). Before that ``reach(member, home,
    fits, start)`` gets an account to move to ready; ``fits`` is asked with the length of the project's instruction first,
    and without ``start`` nothing is started or waited for."""

    def __init__(self, chosen: Chosen, rules: Rules, ask: Ask, messages: Sequence[Mapping[str, Any]],
                 request: Callable[[], ChatRequest],
                 prepare: Callable[[Member, Any, Member | None, Carried | None], Awaitable[Prepared]],
                 run: Callable[[Prepared], AsyncIterator[StreamEvent]], enter: Callable[[Any], None],
                 reach: Callable[[Member, Member, Callable[[int], None], bool], Awaitable[None]] | None = None,
                 answering: Any = None) -> None:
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
        self._reach = reach
        self._ready: Prepared | None = None
        self.from_code = False  # Qwen Code could not take the turn
        self._picked: Member | None = None  # begin() left it to events()
        self._scout: Scout | None = None
        self._walled = False  # a captcha or a block sent the turn on
        self._stopped = False  # and the breaker ended that
        self._on = self.turn.own
        self._answering: Any = answering
        self._started = time.monotonic()

    @property
    def answering(self) -> Any:
        return self._answering

    async def begin(self) -> None:
        """What takes long (another account, a person) is left to :meth:`events`: a client that leaves is noticed there."""
        if self.turn.rules.order == "least_used":
            self.turn.by_use(await recent_sends(self._ids, WEB, self.turn.ask.model))
        self._settle()
        member = self._pick()
        if self._answering is not None and self.turn.own is not None:
            self._answering.account = self.turn.own.id
        if member == self.turn.own and not self._behind_captcha(member):
            await self._try(member)
        else:
            self._picked = member

    async def events(self) -> AsyncIterator[StreamEvent]:
        try:
            if self._ready is None:
                await self._next()
            async with contextlib.aclosing(self._attempts()) as attempts:
                async for event in attempts:
                    yield event
        finally:
            self._scout_back()
            self._at_captchas(None)

    async def _attempts(self) -> AsyncIterator[StreamEvent]:
        while True:
            assert self._ready is not None
            events, began, self._posted = self._run(self._ready), False, self.budget.posted
            self._at_captchas(self.turn.current)
            try:
                with waits.answering():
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
                self._scout_back()
                if not self._may_leave(exc) or not self.budget.left:
                    raise self._final(exc)
            finally:
                await _aclose(events)
            await self._next()

    async def _next(self) -> None:
        """The next account, prepared; raises the error the turn ends with when there is none."""
        while True:
            member, self._picked = self._picked or self._pick(), None
            if await self._try(member):
                return

    def _pick(self) -> Member:
        try:
            return self.turn.next()
        except QwenError:
            self._enter(self.turn.own)  # the error is told on the conversation's own account
            raise

    async def _try(self, member: Member) -> bool:
        """Prepare the turn for ``member``; False when it goes on elsewhere."""
        own = self.turn.own
        assert own is not None
        needed = own in self.turn.troubles  # else the order alone puts ``member`` first: nobody waits for that
        self._enter(member)
        self._posted = self.budget.posted
        self._at_captchas(member)
        try:
            if member == own:
                await self._person(member)
                await self._still(member)()
                ready = await self._prepare(member, self._answering, None, self._carried)
                await self._address(member, ready)
                await self._remember_project(ready)
            else:
                self._skipped_wall(own)
                if self._reach is not None:
                    await self._reach(member, own, lambda more: self._fits(member, more), needed)
                if needed:
                    self._scout = await SCOUTS.go(member, self.turn.ask.model, lambda: self._look(member, self.turn.ask))
                ready = await self._prepare(member, self._answering, own, self._carried)
                await self._address(member, ready)
        except QwenError as exc:
            self._scout_back()
            if not self._may_leave(exc):
                raise self._final(exc)
            if not needed and member != own and isinstance(exc, AccountError):
                self.turn._failed.pop(member, None)
                self.turn._queue.append(member)  # it may be started once the turn needs it
            log.info("account %s cannot take the turn%s: %s", member.label, "" if member == own else " over", exc.message)
            return False
        except BaseException:
            self._scout_back()
            raise
        finally:
            self._at_captchas(None)
        self._ready, self._answering = ready, ready.answering
        self._answering.account = member.id
        if member != self._on:
            self._moved(member, ready.project.said)
        return True

    def _scout_back(self) -> None:
        scout, self._scout = self._scout, None
        if scout is not None:
            SCOUTS.back(scout)

    def _may_leave(self, exc: QwenError) -> bool:
        """``Turn.may_leave``. A captcha or a block moves a turn only when Qwen cannot have it, or it could be answered twice."""
        event, posted = rotation.event_of(exc), self.budget.posted - self._posted
        assert self.turn.current is not None
        if event is not None:
            SCOUTS.bad(self.turn.current.id)
        if isinstance(exc, WafBlocked):  # the captcha code notes the others itself
            BREAKER.note(self.turn.current.id)
        if event not in _WALLS or not self.turn.rules.leaves(event):
            return self.turn.may_leave(exc, sent=posted > 0)
        taken = posted > (0 if exc.taken else 1)
        leaves = self.turn.may_leave(exc, sent=taken)
        if taken:
            log.warning("the turn stays on account %s after a captcha or a block: Qwen may have it already", self.turn.current.label)
            return False
        self._stopped = leaves and BREAKER.open
        self._walled = self._walled or leaves
        return leaves and not self._stopped

    def _final(self, exc: QwenError) -> QwenError:
        error = self.turn.final(exc)
        if self._stopped:
            error = rotation._copy(error)
            error.message += (f"; two accounts met a captcha or a block, so for up to {HOLD / 60:g} minutes no turn goes to another "
                              "account because of one")
            error.args = (error.message,)
        return error

    # -- captchas and blocks ----------------------------------------------------

    def _at_captchas(self, member: Member | None) -> None:
        """What the captcha code asks while the turn is on ``member``. With the rules off it waits as without a group."""
        captcha.LEAVES.set(self._leaves_captcha if member is not None and self.turn.rules.on else None)
        captcha.AGAIN.set(None if member is None else self._still(member))

    def _still(self, member: Member) -> Callable[[], Awaitable[None]]:
        """Raises when ``member`` may not have the turn any more: the turn may have waited since it was picked."""
        assert self.turn.own is not None
        return partial(in_group, self.group, self.turn.own, member)

    def _settle(self) -> None:
        """Behind a captcha or a block that nobody else can take the turn from, it goes on as without a group."""
        own, rules = self.turn.own, self.turn.rules
        if own is None or not (rules.leaves(rotation.CAPTCHA) or rules.leaves("block")):
            return
        trouble = rotation.why_not(own, self.turn.ask)
        if trouble is not None and trouble.event in _WALLS and not self._others():
            self.turn.rules = replace(rules, captcha="never", events=rules.events - {"block"})

    def _others(self) -> bool:
        here = self.turn.current or self.turn.own
        return any(m != here and self._look(m, self.turn.ask) is None for m in self.turn._queue)

    def _leaves_captcha(self, posting: bool) -> str | None:
        """``captcha.LEAVES``. A turn that a captcha or a block has already moved once does not wait at the next one."""
        rules = self.turn.rules
        if not rules.leaves(rotation.CAPTCHA) or self.budget.posted - self._posted > posting:
            return None
        if self._walled:
            return "now"
        return rules.captcha if not BREAKER.open and self._others() else None

    def _behind_captcha(self, member: Member) -> bool:
        return member.runtime.captcha.pending and self._leaves_captcha(False) == "wait"

    async def _person(self, member: Member) -> None:
        """The captcha of the turn's own account was there before it: wait with the others, and send nothing into it."""
        state = member.runtime.captcha
        if not self._behind_captcha(member):
            if captcha._kept() and not (state.pending or state.blocked):
                self.budget.stopped.pop(member.id, None)  # what a summary met there was solved in the meantime
            return
        started = timing.clock()
        try:
            with shared.waiting_for_person(member.id), waits.person():
                solved = await state.until_solved(time.monotonic() + waits.person_left())
        finally:
            timing.note_captcha(started)
        blocked = captcha.block_error(state)
        if blocked is not None:
            raise blocked
        if not solved:
            raise CaptchaRequired(f"a captcha waits for you in the Chrome of account {member.label}, and nobody solved it in time")
        self.budget.stopped.pop(member.id, None)  # else create_chat raises what a summary met there
        self.turn._notes.pop((member, None), None)  # the captcha is over: what comes now is told, and a backup model may answer

    def _skipped_wall(self, own: Member) -> None:
        """The turn's own account was passed over for a captcha or a block that is still there."""
        trouble, state = self.turn.troubles.get(own), own.runtime.captcha
        if trouble is not None and trouble.event in _WALLS:
            self._walled = True
            if state.blocked or state.pending:  # else it was solved just now
                BREAKER.note(own.id, "block" if state.blocked else "captcha")

    async def _remember_project(self, ready: Prepared) -> None:
        """Behind a captcha the account cannot be asked what its project holds, and without that no turn may leave it."""
        rules = self.turn.rules
        if not ready.project.id or not (rules.leaves(rotation.CAPTCHA) or rules.leaves("block")):
            return
        try:
            await web_of(ready.backend).projects.details(ready.project.id, ready.backend.transport, token=ready.login.token)
        except QwenError as exc:
            if rotation.event_of(exc) in _WALLS:
                raise
            log.info("could not read what project %s holds: %s", ready.project.name, exc.message)

    # -- the request ------------------------------------------------------------

    async def _address(self, member: Member, ready: Prepared) -> None:
        """What the turn gets from this module for ``member``. A ConversationTooLong when an account it would move to, or come
        to from Qwen Code, is not sent that much: the whole prompt with what the project there adds to it."""
        moved, carried = member != self.turn.own, ready.project.carried
        if not moved and self._carried is not None and self._carried.project == ready.project.name:
            carried = self._carried
        ready.chat = replace(ready.chat, sends=self.budget, hold=self._holds, all_files=moved, may_send=self._still(member),
                             preface=carried.instruction if carried else None)
        arrives = not moved and self.from_code and self.turn.home is None and not _has_chat(ready)
        more = prompt_chars(await _instruction(ready) if arrives else ready.project.instruction)
        if moved or arrives:
            ready.chat.carry = self._carry(member, ready, more)
        elif ready.use_cache and handoff.enabled(moves=True):
            ready.chat.carry = partial(handoff.again, member.runtime, ready.chat, more)
        if (moved or arrives) and ready.chat.carry is None:
            from ..client import new_chat_chars

            self._must_fit(member, ready.chat.model, new_chat_chars(ready.chat) + more)

    def _carry(self, member: Member, ready: Prepared, more: int) -> Callable[[], Awaitable[Any]] | None:
        """``ChatRequest.carry``: the summary the conversation has already goes along, and one is made when it is too long."""
        if not (ready.use_cache and handoff.enabled(moves=True)):
            return None
        if self._leaving is None:
            own = self.turn.own
            assert own is not None
            backend, login = ready.left or (None, None)
            # ``may_send``: nothing is asked in the old chat once that account was switched off, now or later.
            asked = replace(self._request(), account=own.id, may_send=self._still(own))
            if login is not None:
                asked = replace(asked, token=login.token, account=login.account)
            self._leaving = handoff.Leaving(asked, self.budget, own.runtime if member != own else None, backend, any_project=True)
        return self._leaving.carry(handoff.web_target(member.runtime, ready.chat, ready.backend, more=more))

    def _summary_fits(self, member: Member, more: int = 0) -> bool:
        """Whether an account that is not sent the whole conversation (and ``more`` with it) can go on with a summary."""
        if not handoff.enabled(moves=True):
            return False
        own = self.turn.own.runtime  # type: ignore[union-attr]
        asked = replace(self._request(), account=own.id)
        return handoff.Leaving(asked, self.budget, own, any_project=True).carry(
            handoff.web_target(member.runtime, asked, more=more)) is not None

    def _fits(self, member: Member, more: int = 0) -> None:
        """A ConversationTooLong when the account can be sent neither the conversation, with ``more``, nor a summary of it."""
        try:
            self._must_fit(member, self.turn.ask.model, self._chars() + more)
        except ConversationTooLong:
            if not self._summary_fits(member, more):
                raise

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
        SCOUTS.good(self.turn.current.id, self.turn.ask.model)
        self._scout_back()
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
        starting = STARTS.trouble(member)
        if starting is not None:
            return starting
        try:
            self._fits(member)
        except ConversationTooLong as exc:
            return Trouble("too_long", exc)
        return None

    def _chars(self) -> int:
        if self._size is None:
            from ..client import new_chat_chars

            self._size = new_chat_chars(self._request())
        return self._size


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


async def _aclose(events: Any) -> None:
    close = getattr(events, "aclose", None)
    if close is not None:
        await close()


def not_running(account_id: str) -> bool:
    """Whether the account's Chrome could not be started for a turn within the last minute: turns pass it over until then."""
    return STARTS.failed(account_id)


def check_group(group: str, home: Member, member: Member) -> None:
    """Raise an AccountDisabled unless ``group`` still has both accounts, and ``member`` is still on: the group may have been
    changed since the turn began, and what the conversation holds stays inside it."""
    known = accounts.load_groups()
    found = known.group(group)
    enabled = {m.id: m.enabled for m in rotation.members(known, found, BROWSER)} if found is not None else {}
    gone = next((m for m in (home, member) if m.id not in enabled), None)
    if gone is None and enabled[member.id]:
        return
    if found is None:
        what, said = f"group {group} was removed", "was not asked, as the group was removed"
    elif gone is None:
        what, said = f"account {member.label} was disabled", "is disabled"
    else:
        what = f"account {gone.label} was taken out of group {group}"
        said = "left the group" if gone == member else f"was not asked, as {gone.label} left the group"
    error = AccountDisabled(f"{what} while the turn waited")
    error.said = said
    raise error


async def in_group(group: str, home: Member, member: Member) -> None:
    """:func:`check_group`, which cannot say it while the file is just being replaced."""
    await shared.once_readable(lambda: check_group(group, home, member))


async def still_on(group: str, member: Member) -> bool:
    """Whether ``member`` is in ``group`` and on. Else nothing more goes to it, not even a question about its project."""
    try:
        await in_group(group, member, member)
    except AccountDisabled:
        return False
    return True


async def usable(member: Member, default: Callable[[], Awaitable[ChatBackend]],
                 opened: Callable[[Member], Awaitable[None]] | None) -> None:
    """The Chrome of an account to move to runs, or is started now (``opened``, once for all turns; None: not for this turn);
    else an AccountError. Not when the account is known to be signed out: no message would go there."""
    from .. import cdp

    web = member.runtime
    if web is not DEFAULT_WEB and not web.started:
        up = await cdp.probe(web.config.port) is not None
    else:
        backend = await default() if web is DEFAULT_WEB else web.client()
        up = await _runs(backend)
    if up:
        return
    if opened is None:
        raise AccountError(f"the Chrome of account {member.label} is not running")
    if web.switches.logged_in is False:
        error = _signed_out(member)
        STARTS.fail(member, error)
        raise error
    await STARTS.wait(member, opened)


def _signed_out(member: Member) -> AccountNotSignedIn:
    how = "" if member.id == accounts.DEFAULT else (
        f"; Sign in on the dashboard's Accounts page or `qwen-proxy accounts login {member.id}` opens its Chrome, leave that open")
    error = AccountNotSignedIn(f"account {member.label} is not signed in to chat.qwen.ai{how}")
    error.said = "is not signed in"
    return error


async def _runs(backend: ChatBackend) -> bool:
    running = getattr(backend.transport, "running", None)  # only a Chrome can be off
    return running is None or await running()


async def signed_in(member: Member, backend: ChatBackend, login: Any,
                    opened: Callable[[Member], Awaitable[None]] | None) -> None:
    """Raise an AccountError when nobody is signed in there: Qwen would answer as to a guest. ``opened`` also logs it in, when
    QWEN_PROXY_AUTO_LOGIN is on: that can take a person, so it is waited for as a start is."""
    from ..relogin import method_of

    if login.token is not None or await backend.transport.logged_in():
        return
    if opened is None or method_of(get_settings()) == "off":
        raise _signed_out(member)
    await STARTS.wait(member, opened)


async def open_account(member: Member, backend: ChatBackend) -> None:
    """Start the account's Chrome and make sure of its login, as :data:`shared.STARTS` does it for all turns."""
    await backend.transport.start()
    if member.id == accounts.DEFAULT and get_settings().effective_api_key:
        return
    signed = await backend.transport.logged_in(relogin=True)
    member.runtime.switches.logged_in = signed
    if not signed:
        raise _signed_out(member)


# ---------------------------------------------------------------------------
# The project


async def held(ref: ProjectRef, backend: ChatBackend, token: str | None, account: str | None, *, asked: bool = True,
               ) -> tuple[ProjectRef | None, ProjectDetails]:
    """Which project the turn has on its own account (``ProjectRegistry.find``), and what that project gives its chats. Without
    ``asked``, as behind a captcha, only what was read of it before.
    Nothing is created or started there. An AccountError when that cannot be said: a ProjectError would mean it has none."""
    projects, transport, nothing = web_of(backend).projects, backend.transport, ProjectDetails("", 0)
    used, details = ref, None
    if not ref.id:
        tab = web_of(backend).captcha
        if asked and not (tab.pending or tab.blocked) and await _runs(backend):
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
