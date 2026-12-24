"""A Qwen Code turn over the Qwen Code accounts of its group (``QWEN_PROXY_ROTATE``): the counterpart of ``moving``.

Public API: CODE_EVENTS, MOVE_SECONDS, STREAM_MOVE_SECONDS, code_rules, CodeMoving, OneCode.

:meth:`CodeMoving.take` gives the turn to one account after the other until one serves it. The weekly limit, a rate limit and
the reserve move it, as the rules say; an account that is not signed in, not verified or signed in as someone else is passed
over. Once an account served it (streamed: its first event came) nothing moves. With no account left a ``code/`` id gets the
error of the one that is back first, and any other turn goes to the web route, which moves by itself (``moving``) and whose
limit is then told together with those met here (:meth:`CodeMoving.then`).

A group with one usable Qwen Code account has nothing to move here: it takes its turns as without a group. :class:`OneCode`
adds only what concerns the web accounts next to it.

Qwen Code has no pacing. What bounds the requests: one attempt per account and client request, and a limit that was met is
remembered (``CodeState``), so later requests pass that account over without sending anything until it is due back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from functools import partial
from typing import Any

from .. import accounts, rotation, send_log
from ..account_runtime import DEFAULT_CODE, DEFAULT_WEB, RUNTIMES, Chosen, CodeRuntime, WebAccount, web_of
from ..accounts import BROWSER, CODE
from ..code import router
from ..code.backend import CodeQuotaExhausted
from ..code.router import Instruction, Unserved, WebStream, current_mode, fresh_pct, in_time, note_route, wanted
from ..contracts import DEFAULT_MODEL, ChatBackend, ErrorEvent, StreamEvent
from ..errors import AccountDisabled, AccountError, AccountsUnreadable, AuthError, ConversationTooLong, ProjectError, QwenError
from ..model_info import prompt_chars
from ..models import parse_model_id
from ..projects import ProjectDetails, ProjectRef
from ..rotation import CAPTCHA, RESERVE, Ask, Member, Rules, Trouble, Turn
from . import moving
from .eventlog import current, note

__all__ = ["CODE_EVENTS", "MOVE_SECONDS", "STREAM_MOVE_SECONDS", "code_rules", "CodeMoving", "OneCode"]

log = logging.getLogger("qwen_proxy.server")

CODE_EVENTS = frozenset({"code_quota", "code_rate"})
# How long one client request may wait before no other account is asked.
MOVE_SECONDS, STREAM_MOVE_SECONDS = 240.0, 420.0
LEAST_SECONDS = 5.0  # what a wait gets when the deadline is over: the turn is not to end for that alone
_UNUSABLE = {"signed_out": "is not logged in to Qwen Code", "wrong_login": "has another Qwen login than its own",
             "unverified": "is not verified: Qwen did not say whose login it is"}


def code_rules(chosen: Chosen) -> Rules | None:
    """The rules for a Qwen Code turn on ``chosen``; None when it stays there: rotation is off, or its group has no second
    Qwen Code account this caller may use."""
    rules = rotation.current_rules()
    if not rules.on or chosen.group is None or chosen.only_default or chosen.known is None:
        return None
    if sum(m.enabled for m in rotation.members(chosen.known, chosen.group, CODE)) < 2:
        return None
    return Rules(True, rules.events & CODE_EVENTS, rules.order, rules.go_back, reserve=rules.reserve, captcha="never")


class _CodeTurn(Turn):
    """No conversation lives in a Qwen Code account, so the turn's own one too is passed over when it cannot be used."""

    def _stays(self, event: str) -> bool:
        return event != "disabled" and event not in _UNUSABLE and super()._stays(event)

    def _leaves(self, exc: QwenError, event: str | None, sent: bool) -> bool:
        # A refused project is refused with every account.
        return not isinstance(exc, ProjectError) and super()._leaves(exc, event, sent)

    def passes(self, trouble: Trouble) -> bool:
        """``trouble`` is the matter with the current account itself; whether the turn goes on without it. Like :meth:`next`,
        which asks the rules only about the turn's own account."""
        assert self.current is not None
        self._note(self.current, trouble, self.ask.model)
        self._may_go = self.current is not self._own or not self._stays(trouble.event)
        return self._may_go


class _NextToWeb:
    """What the web accounts of the group mean for a turn that Qwen Code could take, and its limits for their answer."""

    def __init__(self, chosen: Chosen, body: Mapping[str, Any], messages: Sequence[Mapping[str, Any]]) -> None:
        assert chosen.group is not None and chosen.known is not None
        self.group = chosen.group.name
        self.web: moving.Moving | None = None  # the web route's turn, when that one can move
        self.troubles: dict[Member, Trouble] = {}  # why no account here took the turn that went to the web route
        self._chosen = chosen
        self._body = body
        self._messages = messages
        self._instruction: Instruction | None = None

    def _members(self, kind: str, runtime: Callable[[Any], Any]) -> tuple[Member, ...]:
        assert self._chosen.group is not None and self._chosen.known is not None
        return rotation.members(self._chosen.known, self._chosen.group, kind, runtime)

    def _runtime(self, config: Any) -> Any:
        assert self._chosen.known is not None
        return DEFAULT_CODE if config is None else RUNTIMES._code_of(config, self._chosen.known)

    def _web_is_down(self) -> bool:
        """QWEN_CODE_MODE=fallback: the turn's own web account has a captcha or a block, and no other can take the turn: each is
        known to have something in the way too, or the rules do not let the turn go there. A group without a web account:
        that of the Qwen Code account's own login."""
        everyone = [m for m in self._members(BROWSER, lambda c: DEFAULT_WEB if c is None else RUNTIMES.web(c)) if m.enabled]
        home = moving.HOMES.get(self.group, BROWSER, self._messages)
        own = next((m for m in everyone if m.id == home), next(iter(everyone), None))
        if own is None:
            assert self._chosen.code is not None
            return self._chosen.code.route._web_down()
        event = _shut(own.runtime.captcha)
        if event is None:
            return False
        rules = None if self._body.get("parent_id") else moving.web_rules(self._chosen)
        ask = Ask(parse_model_id(str(self._body.get("model") or DEFAULT_MODEL)).base)
        return rules is None or not rules.leaves(event) or all(rotation.why_not(m, ask) is not None for m in everyone)

    async def then(self, web_turn: Callable[[], Awaitable[tuple[AsyncIterator[StreamEvent], Any]]],
                   ) -> tuple[AsyncIterator[StreamEvent], Any]:
        """The web route's turn. When that ends at a limit too, the client hears of the account of both lists that is back
        first."""
        try:
            events, answering = await web_turn()
            self._measure()
        except QwenError as exc:
            raise self._told(exc)
        return self._events(events) if self.troubles else events, answering

    def _measure(self) -> None:
        """A ConversationTooLong when the web account the turn begins on is not sent that much. ``moving`` measures only the
        accounts a turn goes to: its own one has the conversation in a chat, but not one that was on Qwen Code so far."""
        web = self.web
        if web is None or not self.troubles or web._ready is None:
            return
        member, ready = web.turn.current, web._ready
        if member != web.turn.own or web.turn.home is not None or (ready.use_cache and _has_chat(ready)):
            return
        from ..client import new_chat_chars

        assert member is not None
        there = prompt_chars(self._instruction.text) if self._instruction is not None else 0
        try:
            web._must_fit(member, ready.chat.model, new_chat_chars(ready.chat) + there)
        except ConversationTooLong as exc:
            web.turn.may_leave(exc, sent=False)  # noted; it is told below
            raise

    async def _events(self, events: AsyncIterator[StreamEvent]) -> AsyncIterator[StreamEvent]:
        began = False
        async with contextlib.aclosing(events):  # type: ignore[type-var]
            try:
                async for event in events:
                    if not began and isinstance(event, ErrorEvent):
                        raise event.error
                    began = True
                    yield event
            except QwenError as exc:
                if began:
                    raise
                raise self._told(exc)

    def _told(self, exc: QwenError) -> QwenError:
        event, web = rotation.event_of(exc), self._chosen.web
        if not self.troubles or web is None or (event is None and not isinstance(exc, ConversationTooLong)):
            return exc
        now = time.time()
        back = exc.usable_at or rotation._back_at(exc, now)
        here = {replace(m, label=f"{m.label} (Qwen Code)"): t for m, t in self.troubles.items()}
        first = min((t.back_at for t in here.values() if t.back_at is not None), default=None)
        if first is not None and (back is None or first < back):
            met = dict(self.web.turn.troubles) if self.web is not None else {}
            own = Member(web.id or accounts.DEFAULT, web.label)
            return rotation.verdict(self.group, {**(met or {own: Trouble(event or "too_long", exc, back)}), **here})
        told = rotation._copy(exc)
        told.usable_at = back
        each = ", ".join(f"{m.label} {rotation._says(t, now)}" for m, t in here.items())
        told.message += f"; nor can Qwen Code ({each})"
        told.args = (told.message,)
        return told


class CodeMoving(_NextToWeb):
    """The Qwen Code side of one client request. ``asked`` names the turn's project, ``read`` reads it through the group's
    web account (``backend``); ``default`` gives the default account's backend when it is in use. ``until`` (monotonic): no
    other account is asked after that; Qwen's own time does not count."""

    def __init__(self, chosen: Chosen, rules: Rules, request: Any, body: Mapping[str, Any],
                 messages: Sequence[Mapping[str, Any]], backend: ChatBackend | None, *,
                 asked: Callable[[], ProjectRef | None], read: Callable[[], Awaitable[ProjectDetails | None]],
                 default: Callable[[], ChatBackend | None], enter: Callable[[Any], None], until: float | None = None) -> None:
        super().__init__(chosen, body, messages)
        self._rules = rules
        self._request = request
        self._backend = backend
        self._asked_project = asked
        self._read = read
        self._default = default
        self._enter = enter
        self._everyone = self._members(CODE, self._runtime)
        self._tried: set[str] = set()   # by an attempt of this request: never asked again
        self._known: set[str] = set()   # those whose login was looked at, so an unknown weekly % is really unknown
        self._on: Member | None = None
        self._failed: Any = None        # the route of the last account that failed before output
        self._started = time.monotonic()
        seconds = STREAM_MOVE_SECONDS if body.get("stream") is True else MOVE_SECONDS
        self._until = until if until is not None else self._started + seconds

    async def take(self, web: WebStream | None = None, *, stalled: bool = False,
                   continues: tuple[dict[str, str], bool] | None = None) -> Any:
        """The response of the account that serves the turn; None: the web route goes on. See ``CodeRoute.attempt``."""
        route = wanted(self._body)
        down = stalled or route.explicit or current_mode() != "fallback" or self._web_is_down()
        if route.backend == "web" or not down:
            self._enter(self._chosen.code)
            note_route(route if route.backend == "web" else replace(
                route, backend="web", reason="the web route of the group is up (QWEN_CODE_MODE=fallback)"), stalled=stalled)
            return None
        home, ask = moving.HOMES.get(self.group, CODE, self._messages), Ask(str(route.model), automatic=not route.explicit)
        rules = rotation.returning(self._rules, self._everyone, ask, self._messages, self._look)
        queue = [m for m in rotation.ordered(self._everyone, rules, home) if m.id not in self._tried]
        turn = _CodeTurn(self.group, queue, ask, rules, home=home, look=self._look)
        if rules.order == "least_used":
            turn.by_use(await _recent_sends([m.id for m in queue], ask.model))
        self._on, before = turn.own, len(self._tried)
        if turn.own is not None:
            self._enter(turn.own.runtime)
        while True:
            try:
                if len(self._tried) > before and time.monotonic() >= self._until:
                    raise rotation.verdict(self.group, turn.troubles, turn.own)
                member = turn.next()
            except QwenError as exc:
                self._tell(turn)
                return self._out(turn, exc, explicit=route.explicit, stalled=stalled)
            trouble = await self._trouble(member, turn.ask)
            if trouble is not None and turn.passes(trouble):
                continue
            self._tell(turn)
            self._tried.add(member.id)
            asked = time.monotonic()
            try:
                found = await member.runtime.route.attempt(
                    self._body, transport=self._transport(member), instruction=self._read_once, request=self._request,
                    web=web, stalled=stalled, web_down=True, continues=continues, posting=partial(self._moved, turn, member))
            except QwenError as exc:  # a code/ id's, or what came after the first event of a reply that is not streamed
                if self._goes_on(turn, exc):
                    continue
                raise turn.final(exc)
            finally:
                self._until += time.monotonic() - asked  # an answer is no wait
            if not isinstance(found, Unserved):
                return self._served(turn, member, found)
            if isinstance(found.error, QwenError):
                self._failed = member.runtime.route
                if self._goes_on(turn, found.error):
                    continue
                member.runtime.route.leave_to_web(found, stalled=stalled)
            else:  # nothing was sent: its limit does not move turns, or another request met it just now
                trouble = self._look(member, turn.ask) if found.event is not None else None
                if trouble is not None and turn.passes(trouble):
                    continue
            self.troubles = turn.troubles
            return None

    # -- one account ------------------------------------------------------------------------

    async def _trouble(self, member: Member, ask: Ask) -> Trouble | None:
        """What keeps ``member`` from taking the turn, once Qwen said whose login it is."""
        runtime = member.runtime
        if isinstance(runtime, CodeRuntime):
            confirmed = True
            try:
                await asyncio.wait_for(runtime.confirm(), self._left())
            except asyncio.TimeoutError:
                confirmed = False
            except AccountError as exc:
                return Trouble("wrong_login", exc)
            if not (confirmed and runtime.confirmed) and runtime.route.auth.load() is not None:
                return Trouble("unverified", QwenError(f"Qwen did not say whose Qwen Code login account {member.label} has"))
        self._known.add(member.id)
        return await self._taken_out(member) or self._look(member, ask)

    async def _taken_out(self, member: Member) -> Trouble | None:
        """The group can be edited while a turn waits: nothing goes to an account that is no longer in it, or is off."""
        for pause in (*accounts.BUSY_WAITS, None):
            try:
                known = accounts.load_groups()
                break
            except AccountsUnreadable as exc:
                if pause is None or not exc.busy:
                    return Trouble("disabled", exc)
            await asyncio.sleep(pause)
        group = known.group(self.group)
        off = {a.id for a in known.code if not a.enabled}
        if group is not None and member.id in group.code and member.id not in off:
            return None
        return Trouble("disabled", AccountDisabled(f"account {member.label} is disabled or no longer in group {self.group}"))

    def _left(self) -> float:
        return max(LEAST_SECONDS, self._until - time.monotonic())

    def _look(self, member: Member, ask: Ask) -> Trouble | None:
        """``rotation.why_not``, with the reserve as the weekly limit it is a part of. An account whose login was not looked
        at yet is not known by its weekly %: that is its browser account's."""
        found = rotation.why_not(member, ask)
        if found is None or found.event != RESERVE:
            return found
        route = member.runtime.route
        route._read_usage_if_stale(self._transport(member))  # or it would never be found to be back
        if fresh_pct(route.web.usage) is None and (current_mode() == "fallback" or member.id not in self._known):
            return None
        return _at_reserve(member, found)

    def _transport(self, member: Member) -> Any:
        """For reading the weekly % again: only of a browser account in use, as that never starts another Chrome."""
        web = member.runtime.route.web
        backend = None
        if web is self._chosen.web:
            backend = self._backend
        elif web is DEFAULT_WEB:
            backend = self._default()
        elif isinstance(web, WebAccount) and web.started:
            backend = web.client()
        return None if backend is None else backend.transport

    @staticmethod
    def _goes_on(turn: _CodeTurn, exc: QwenError) -> bool:
        return turn.passes(Trouble("signed_out", exc)) if isinstance(exc, AuthError) else turn.may_leave(exc)

    def _served(self, turn: _CodeTurn, member: Member, response: Any) -> Any:
        turn.landed()
        self.troubles = {}
        member.runtime.route.state.passed_over = None
        moving.HOMES.put(self.group, CODE, self._messages, member.id)
        response.headers["X-Qwen-Account"] = member.id
        return response

    def _moved(self, turn: _CodeTurn, member: Member) -> None:
        """The turn is going out to ``member``: only now is it a move."""
        self._enter(member.runtime)
        left, self._on = self._on, member
        if left is None or left == member:
            return
        event = turn.why_left(left)
        if event is None:
            return
        move = {"from": left.id, "to": member.id, "event": event, "ms": int((time.monotonic() - self._started) * 1000),
                "route": CODE}
        summary = current()
        if summary is not None:
            summary.moves.append(move)
        moving.MOVES.record(move)
        log.info("the Qwen Code turn goes from account %s (%s) to %s (%s): %s", left.label, left.id, member.label, member.id,
                 event)

    def _tell(self, turn: _CodeTurn) -> None:
        """One WARNING per account and reason that a person has to do something about."""
        for member, trouble in turn.troubles.items():
            state = member.runtime.route.state
            if trouble.event in _UNUSABLE and state.passed_over != trouble.event:
                state.passed_over = trouble.event
                log.warning("Qwen Code account %s (%s) %s; turns of group %s pass it over. `qwen-proxy accounts login %s`",
                            member.label, member.id, _UNUSABLE[trouble.event], self.group, member.id)

    def _out(self, turn: _CodeTurn, exc: QwenError, *, explicit: bool, stalled: bool) -> None:
        """No account can take the turn: ``exc`` for a ``code/`` id, or in a group without a web account."""
        if turn.own is not None:
            self._enter(turn.own.runtime)
        if explicit or self._chosen.web is None:
            raise exc
        self.troubles = turn.troubles
        if self._failed is not None:
            self._failed.state.fallbacks += 1
        why = ", ".join(t.error.message if t.event == RESERVE else f"{m.label} {rotation._says(t, time.time())}"
                        for m, t in self.troubles.items())
        why = f"no Qwen Code account of group {self.group} can take it" + (f" ({why})" if why else "")
        note(backend="web", backend_reason=f"web route stalled; {why}" if stalled else why)
        log.info("%s; the turn %s", why, "ends with the web route's stall" if stalled else "goes to the web route")

    # -- the project --------------------------------------------------------------------------

    async def _read_once(self) -> Instruction:
        """The instruction of the turn's project, from the group's web account and the same whichever Qwen Code account gets
        it; what was read of it last while that account cannot be asked."""
        if self._instruction is None:
            project = self._asked_project()
            self._instruction = Instruction() if project is None else await self._read_project(project)
        return self._instruction

    async def _read_project(self, project: ProjectRef) -> Instruction:
        web = self._chosen.web
        if web is None or self._backend is None:
            details, why = None, "the group has no web account to read it from"
        elif _shut(web.captcha) is not None:
            details, why = None, "the web route has a captcha or a block"
        else:
            details, why = await in_time(self._read(), min(router.PROJECT_SECONDS, self._left()))
            if why is None:
                return Instruction() if details is None else _said(project, details)
        details = web.projects.last_details(project.name) if web is not None and project.name else None
        if details is not None:
            log.info("Qwen Code route: the project's instruction is the one that was read last (%s)", why)
            return _said(project, details)
        log.warning("Qwen Code route: this turn goes without its project's instruction (%s)", why)
        return Instruction(missing=why)


class OneCode(_NextToWeb):
    """For a group with one usable Qwen Code account, which ``app._code_turn`` serves as without a group. Only the group knows
    whether its web chat is down (``fallback``), and that a turn the web accounts cannot take either can go on here."""

    def __init__(self, chosen: Chosen, body: Mapping[str, Any], messages: Sequence[Mapping[str, Any]]) -> None:
        super().__init__(chosen, body, messages)
        self._down: bool | None = None

    @classmethod
    def of(cls, chosen: Chosen, body: Mapping[str, Any], messages: Sequence[Mapping[str, Any]]) -> OneCode | None:
        """None when rotation is off, or this caller may not know of the group."""
        off = not rotation.current_rules().on or chosen.group is None or chosen.only_default or chosen.known is None
        return None if off or chosen.code is None else cls(chosen, body, messages)

    def web_down(self, *, stalled: bool) -> bool | None:
        """For ``CodeRoute.serve``; None: it does not matter for this turn."""
        self._down = None if stalled or current_mode() != "fallback" else self._web_is_down()
        return self._down

    def not_served(self) -> None:
        """The account did not take the turn. When it is back is told with the web accounts' limits, and at once by a group
        without a web account: the turn could go nowhere else."""
        route = wanted(self._body)
        if route.backend == "web" or self._down is False:
            return
        member = next(m for m in self._members(CODE, self._runtime) if m.enabled)
        trouble = rotation.why_not(member, Ask(str(route.model)))
        if trouble is not None and trouble.event == RESERVE:
            trouble = _at_reserve(member, trouble)
        if trouble is None or trouble.back_at is None:
            return
        if self._chosen.web is None:
            raise rotation.verdict(self.group, {member: trouble})
        self.troubles = {member: trouble}

    def _told(self, exc: QwenError) -> QwenError:
        return exc if self.web is None else super()._told(exc)  # nothing in the group moves this turn: as without one


def _shut(captcha: Any) -> str | None:
    return "block" if captcha.blocked else CAPTCHA if captcha.pending else None


def _at_reserve(member: Member, found: Trouble) -> Trouble:
    """The reserve as the weekly limit it is a part of, with its time when the weekly % is known."""
    usage = member.runtime.route.web.usage
    back = None if fresh_pct(usage) is None else _epoch((usage.parts.get("agent") or {}).get("resets_at"))
    return Trouble(RESERVE, CodeQuotaExhausted(found.error.message, reset_at=back), back)


def _said(project: ProjectRef, details: ProjectDetails) -> Instruction:
    return Instruction(project.name or project.id or "", details.instruction, details.files)


def _has_chat(ready: moving.Prepared) -> bool:
    from ..payload import prompt_style

    plan = web_of(ready.backend).cache._plan(replace(ready.chat, prompt_style=prompt_style(ready.chat)))
    return plan.record is not None or plan.rollover is not None


async def _recent_sends(ids: list[str], model: str) -> dict[str, int] | None:
    # Without the count in the record of sends the group's own order is used.
    read = getattr(send_log, "recent_sends", None)
    return None if read is None else await read(ids, CODE, model)


def _epoch(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None
