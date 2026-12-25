"""Which account of a group takes a turn, and which one takes it over when a limit stops the first: pure logic, no FastAPI,
no network, nothing sent. ``server.moving`` drives a :class:`Turn` for the web chat, ``server.code_moving`` one for Qwen Code.

Public API: EVENTS, CAPTCHA, RESERVE, ORDERS, CAPTCHA_MODES, UNKNOWN_SECONDS, parse_events, Rules, current_rules, event_of,
Member, members, first, moving_groups, Ask, Trouble, why_not, returning, ordered, routes, Turn, verdict, Homes.

A turn starts at its conversation's *home* (:class:`Homes`), else at the group's first account, and :class:`Turn` hands out
one account after the other: only members of the group, none twice for the same model, none once output began. When every
account is out of the model asked for, a backup model may answer once, on the conversation's own account, as it would
without a group. When nothing is left the turn ends with the error of the account that is back first (:func:`verdict`).
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from . import accounts
from .accounts import BROWSER, CODE, DEFAULT, Accounts, Group
from .errors import (
    AccountDisabled,
    AccountError,
    AccountNotSignedIn,
    AuthError,
    CaptchaRequired,
    ConfigError,
    ConversationTooLong,
    ModelQuotaExhausted,
    ModelUnavailable,
    ProjectError,
    QuotaExhausted,
    QwenBlocked,
    QwenError,
    RateLimited,
    UploadQuotaExhausted,
    WafBlocked,
)

__all__ = [
    "EVENTS", "CAPTCHA", "RESERVE", "ORDERS", "CAPTCHA_MODES", "UNKNOWN_SECONDS", "parse_events", "Rules", "current_rules",
    "event_of", "Member", "members", "first", "moving_groups", "Ask", "Trouble", "why_not", "returning", "ordered", "routes",
    "Turn", "verdict", "Homes",
]

# What can move a turn, by QWEN_PROXY_ROTATE_ON. A captcha and Qwen Code's reserve have settings of their own.
EVENTS = ("chat_limit", "model_limit", "upload_limit", "block", "code_quota", "code_rate")
DEFAULT_EVENTS = "chat_limit,model_limit,upload_limit,code_quota"  # not block: it is a risk for the next account too
CAPTCHA, RESERVE = "captcha", "code_reserve"
_OF_A_LIST = {BROWSER: ("chat_limit", "model_limit", "upload_limit", "block", CAPTCHA), CODE: ("code_quota", "code_rate", RESERVE)}
_OF_THE_MODEL = ("model_limit", "no_model")  # the account can still answer with another model
ORDERS = ("list", "least_used")
CAPTCHA_MODES = ("never", "wait", "now")
UNKNOWN_SECONDS = 900.0  # a limit without a reset time is asked again after this (usage.MODEL_PROBE_SECONDS)
_OFF = ("", "off", "none", "0", "false", "no")


# ---------------------------------------------------------------------------
# Rules


def parse_events(text: str | None) -> frozenset[str]:
    """``QWEN_PROXY_ROTATE_ON``: a comma list of :data:`EVENTS`; ``off`` or empty gives none."""
    value = (text or "").strip().lower()
    if value in _OFF:
        return frozenset()
    events = {word.strip() for word in value.split(",") if word.strip()}
    unknown = sorted(events - set(EVENTS))
    if unknown:
        raise ValueError(f"unknown {', '.join(map(repr, unknown))}; use {', '.join(EVENTS)} or off")
    return frozenset(events)


@dataclass(frozen=True)
class Rules:
    """The QWEN_PROXY_ROTATE settings. ``captcha``: ``never`` stays, with the wait for the person as without a group,
    ``wait`` moves after nobody solved it in time, ``now`` leaves it to that person and moves at once."""

    on: bool = False
    events: frozenset[str] = parse_events(DEFAULT_EVENTS)
    order: str = "list"
    go_back: bool = False  # a conversation returns to the group's first account once that works again
    reserve: bool = True
    captcha: str = "never"

    def leaves(self, event: str | None) -> bool:
        """Whether a turn that ``event`` stopped may go to another account."""
        if not self.on or event is None:
            return False
        if event == CAPTCHA:
            return self.captcha != "never"
        return self.reserve if event == RESERVE else event in self.events


def current_rules(settings: Any = None) -> Rules:
    if settings is None:
        from .settings import get_settings

        settings = get_settings()
    return Rules(settings.rotate, parse_events(settings.rotate_on), settings.rotate_order.lower(), settings.rotate_return,
                 settings.rotate_reserve, settings.rotate_captcha.lower())


def event_of(exc: BaseException, kind: str = BROWSER) -> str | None:
    """The event an error of a turn is, or None: a plain 429, a stall or a rejection says nothing about the account."""
    if kind == CODE:
        return "code_quota" if isinstance(exc, QuotaExhausted) else "code_rate" if isinstance(exc, RateLimited) else None
    for event, classes in (("chat_limit", QuotaExhausted), ("model_limit", ModelQuotaExhausted),
                           ("upload_limit", UploadQuotaExhausted), ("block", QwenBlocked),
                           (CAPTCHA, (CaptchaRequired, WafBlocked))):
        if isinstance(exc, classes):
            return event
    return None


def routes(mode: str, *, explicit: bool = False) -> tuple[str, ...]:
    """The lists of a group to go through, in order, for QWEN_CODE_MODE ``mode``. Both serve the same model, so a weaker
    one comes after both. ``fallback`` means while the web chat is blocked: that of every account of the group."""
    if explicit:
        return (CODE,)
    return {"prefer": (CODE, BROWSER), "fallback": (BROWSER, CODE)}.get(mode, (BROWSER,))


# ---------------------------------------------------------------------------
# Members


@dataclass(frozen=True)
class Member:
    """An account in a group's list. ``runtime``: its state (``account_runtime``), for :func:`why_not`."""

    id: str
    label: str
    kind: str = BROWSER
    enabled: bool = True
    runtime: Any = field(default=None, compare=False, repr=False)


def members(known: Accounts, group: Group, kind: str, runtime: Callable[[Any], Any] | None = None) -> tuple[Member, ...]:
    """``group``'s accounts of one list, in its order. ``runtime`` gives the state of one (its config; None: the default
    account)."""
    configs = {a.id: a for a in getattr(known, kind)}
    found = []
    for account_id in getattr(group, kind):
        config = None if account_id == DEFAULT else configs[account_id]
        found.append(Member(account_id, DEFAULT if config is None else config.label, kind,
                            config is None or config.enabled, runtime(config) if runtime else None))
    return tuple(found)


def first(candidates: Iterable[Member]) -> Member | None:
    """The account a request of the group runs on: the first enabled one."""
    return next((m for m in candidates if m.enabled), None)


def moving_groups(known: Accounts | None = None) -> list[Group]:
    """The groups in which something moves a turn: one of their lists has a second enabled account. None with the rules off, or
    when accounts.json cannot be used (``known``: what it holds)."""
    rules = current_rules()
    if not rules.on:
        return []
    try:
        known = accounts.load() if known is None else known
    except ConfigError:
        return []
    return [group for group in known.groups
            if any(sum(m.enabled for m in members(known, group, kind)) > 1 and any(map(rules.leaves, events))
                   for kind, events in _OF_A_LIST.items())]


@dataclass(frozen=True)
class Ask:
    """What a turn needs. ``automatic``: not a ``code/`` id, so Qwen Code's reserve counts. ``new_file``: it has a file
    that must be uploaded. ``backup``: a backup model may answer when the model is limited everywhere."""

    model: str
    automatic: bool = True
    new_file: bool = False
    backup: bool = False


@dataclass(frozen=True)
class Trouble:
    """Why a member cannot take the turn: an event, or ``disabled``, ``signed_out``, ``no_model``, ``not_running``,
    ``too_long`` (the conversation, for its model) or ``failed``.
    ``back_at``: when it should be over (epoch s), None when nobody can say."""

    event: str
    error: QwenError
    back_at: float | None = None


def _back_at(exc: QwenError, now: float) -> float | None:
    if isinstance(exc, QwenBlocked):
        return exc.retry_at if exc.retry_at is not None else now + exc.retry_after
    if isinstance(exc, (QuotaExhausted, ModelQuotaExhausted, UploadQuotaExhausted)):
        return exc.recovers_at or now + UNKNOWN_SECONDS
    if isinstance(exc, RateLimited):
        return now + (getattr(exc, "retry_after", None) or UNKNOWN_SECONDS)
    return None  # a captcha: when a person comes


def why_not(member: Member, ask: Ask) -> Trouble | None:
    """What keeps ``member`` from taking the turn, as far as it is known here: nothing is asked, started or used up."""
    if not member.enabled:
        return Trouble("disabled", AccountDisabled(f"account {member.label} is disabled"))
    return (_code_trouble if member.kind == CODE else _web_trouble)(member, ask)


def _web_trouble(member: Member, ask: Ask) -> Trouble | None:
    from .captcha import block_error

    web = member.runtime
    usage, captcha = web.usage, web.captcha
    found = []
    for event, error, entry in (("chat_limit", usage.chat_limit(), usage.chat_limited),
                                ("upload_limit", usage.limit_of_uploads() if ask.new_file else None, usage.upload)):
        if error is not None:
            found.append(Trouble(event, error, error.recovers_at or entry["next_probe"]))
    blocked = block_error(captcha)
    if blocked is not None:
        found.append(Trouble("block", blocked, blocked.retry_at))
    if captcha.pending:
        found.append(Trouble(CAPTCHA, CaptchaRequired(f"a captcha waits for you in the Chrome of account {member.label}")))
    limit = usage.limit_of(ask.model)
    if limit is not None:
        found.append(Trouble("model_limit", limit, limit.recovers_at or _entry(usage, ask.model)["next_probe"]))
    if web.live.entries() and web.live.entry(ask.model) is None:
        found.append(Trouble("no_model", ModelUnavailable(f"account {member.label} does not have the model {ask.model}")))
    if not found:
        return None
    # The whole account's troubles come first; the account is back when the last of them is over.
    return replace(found[0], back_at=max((t.back_at for t in found if t.back_at is not None), default=None))


def _entry(usage: Any, model: str) -> dict[str, Any]:
    from .usage import model_key

    return usage.model_limits[model_key(model)]


def _code_trouble(member: Member, ask: Ask) -> Trouble | None:
    from .code.backend import CodeQuotaExhausted, CodeRateLimited
    from .code.router import current_reserve, fresh_pct

    route = member.runtime.route
    state, now = route.state, route._wall()
    if state.exhausted_until is not None and now < state.exhausted_until:
        return Trouble("code_quota", CodeQuotaExhausted(f"the weekly Qwen Code limit of account {member.label} is used up",
                                                        reset_at=state.exhausted_until), state.exhausted_until)
    if state.cooldown_until is not None and now < state.cooldown_until:
        return Trouble("code_rate", CodeRateLimited(f"Qwen Code rate-limits account {member.label}",
                                                    retry_after=state.cooldown_until - now), state.cooldown_until)
    if route.auth.load() is None:
        return Trouble("signed_out", AccountNotSignedIn(f"account {member.label} is not logged in to Qwen Code"))
    left, reserve = fresh_pct(route.web.usage), current_reserve()
    if ask.automatic and (left is None or left <= reserve):
        said = "is not known" if left is None else f"has {left:g}% left, at or below the {reserve}% reserve"
        return Trouble(RESERVE, QwenError(f"the weekly Agent limit of account {member.label} {said}"))
    return None


def returning(rules: Rules, candidates: Sequence[Member], ask: Ask, messages: Sequence[Mapping[str, Any]],
              look: Callable[[Member, Ask], Trouble | None] = why_not) -> Rules:
    """``rules`` for one turn: ``go_back`` stays on only when the conversation may return to the group's first account now. That
    is when the person says something new, not between a tool call and its result, and when no limit of that account is known
    any more: :func:`why_not` lets a turn find out whether one is over, and that turn is not to be this one, whose whole
    history would be sent for it. With ``least_used`` no account is the first one. ``look``: the loop's own :func:`why_not`.
    With the rules off (part of the reply is out) the turn stays where the conversation is, whatever the order."""
    if not rules.on:
        return replace(rules, order="list", go_back=False)
    if not rules.go_back:
        return rules
    back = rules.order == "list" and bool(candidates) and bool(messages) and messages[-1].get("role") == "user"
    return replace(rules, go_back=back and look(candidates[0], ask) is None and _no_limit(candidates[0], ask))


def _no_limit(member: Member, ask: Ask) -> bool:
    if member.kind == CODE:
        return True  # its state has no probes, and every turn there brings its whole history anyway
    return not any(kind == "chat" or (kind == "upload" and ask.new_file) or (kind == "model" and model == _key(ask.model))
                   for kind, model, _, _ in member.runtime.usage.limits())


def ordered(candidates: Sequence[Member], rules: Rules, home: str | None = None,
            sends: Mapping[str, int] | None = None) -> list[Member]:
    """The order to try: the conversation's ``home``, then the group's own order or the least used first (``sends``: by
    account id, :func:`send_log.recent_sends`; None: not known, so the group's own). With ``go_back`` the group's first account
    comes before the home."""
    queue = list(candidates)
    if rules.order == "least_used" and sends is not None:
        queue.sort(key=lambda m: sends.get(m.id, 0))  # equal ones stay in the group's order
    at_home = next((m for m in candidates if m.id == home), None)
    if at_home is None:
        return queue
    front = [candidates[0], at_home] if rules.go_back else [at_home]
    return list(dict.fromkeys([*front, *queue]))


# ---------------------------------------------------------------------------
# One turn


class Turn:
    """The accounts one turn goes through, one list of a group (``queue``: :func:`ordered`, ``home``: the account the
    conversation is on). :meth:`next` gives the first and each further one, and nothing once :meth:`may_leave` refused the
    error of the current one or it began to answer (:meth:`landed`): the caller raises :meth:`final` then. ``look`` is
    :func:`why_not`. Another list of the group is another Turn; :func:`verdict` takes the :attr:`troubles` of both."""

    def __init__(self, group: str, queue: Sequence[Member], ask: Ask, rules: Rules, *, home: str | None = None,
                 look: Callable[[Member, Ask], Trouble | None] = why_not, clock: Callable[[], float] = time.time) -> None:
        self.group = group
        self.ask = ask
        self.rules = rules
        self.current: Member | None = None
        self.began = False
        self.backup = False  # the one attempt of a backup model: the account in use is out of the model asked for
        self._queue = list(dict.fromkeys(queue))
        self._alone = sum(m.enabled for m in self._queue) < 2
        # Where the turn belongs, and ends as it would without a group.
        self._own = next((m for m in self._queue if m.id == home and m.enabled), None) or first(self._queue)
        self.home = home if self._own is not None and self._own.id == home else None
        self._may_go = True
        # What is known, by account and model (None: the whole account): a failed backup model says nothing about the
        # model asked for. An error that is no limit is kept apart, as it is not over at any time.
        self._notes: dict[tuple[Member, str | None], Trouble] = {}
        self._failed: dict[Member, Trouble] = {}
        self._look = look
        self._clock = clock

    def by_use(self, sends: Mapping[str, int] | None) -> None:
        """Before the first :meth:`next`: the least used account comes first. It is one the turn goes *to*: the turn's own stays
        the group's first, whose project the others are compared with. So an account nobody ever signed in to, the least used
        of all, is passed over like any other that cannot be used."""
        self._queue = ordered(self._queue, self.rules, self.home, sends)

    def why_left(self, left: Member) -> str | None:
        """What going on elsewhere than on ``left`` is recorded as: its trouble, or ``return``. None: it is no move, a new
        conversation starts where the order says."""
        trouble = self.troubles.get(left)
        return trouble.event if trouble is not None else None if self.home is None else "return"

    def next(self) -> Member:
        """The next account; raises the :func:`verdict` when none is left."""
        if not self._may_go:
            raise RuntimeError("the turn stays on its account: it answers, or may_leave() did not let it go")
        self._may_go = False
        while self._queue:
            member = self._queue.pop(0)
            trouble = self._look(member, self.ask)
            if trouble is not None:
                self._note(member, trouble, self.ask.model)
            if trouble is None or (member is self._own and self._stays(trouble.event)):
                self.current = member
                return member
        if self._own is not None and self._backup_can_answer():
            self.current, self.backup = self._own, True
            return self._own
        raise verdict(self.group, self.troubles, self._own, self._clock)

    def _backup_can_answer(self) -> bool:
        """Once per turn, and only when nothing but the model asked for is the matter with the turn's own account."""
        limit = self._notes.get((self._own, _key(self.ask.model)))
        return (self.ask.backup and self.rules.on and not self.backup and (self._own, None) not in self._notes
                and limit is not None and limit.event == "model_limit")

    def _note(self, member: Member, trouble: Trouble, model: str) -> None:
        self._notes[member, _key(model) if trouble.event in _OF_THE_MODEL else None] = trouble

    @property
    def own(self) -> Member | None:
        """The account the conversation is on, else the first of the group."""
        return self._own

    @property
    def troubles(self) -> dict[Member, Trouble]:
        """Per account, what keeps it from answering with any model that was tried there, and until when."""
        return {m: self._trouble(m) for m in dict.fromkeys([*(m for m, _ in self._notes), *self._failed])}

    def _trouble(self, member: Member) -> Trouble:
        whole = self._notes.get((member, None))
        models = [t for (m, model), t in self._notes.items() if m == member and model is not None]
        soonest = min(models, key=_back_order, default=None)
        if whole is None or soonest is None:
            return whole or soonest or self._failed[member]
        return whole if whole.back_at is None else max(whole, soonest, key=_back_order)

    def _stays(self, event: str) -> bool:
        """Whether the turn goes to its own account all the same, to end there as it would without a group."""
        if self._alone or not self.rules.leaves(event):
            return True
        return event == CAPTCHA and self.rules.captcha == "wait"

    def landed(self) -> None:
        """The current account sent its first event: the turn stays there, and it is the conversation's home."""
        self.began = True

    def may_leave(self, exc: QwenError, *, sent: bool = True) -> bool:
        """Whether the turn may go on elsewhere after ``exc``; noted for the verdict either way. A limit may as the rules
        say. An account it moved *to* is also left when it cannot be used (signed out, no such project or model, or
        anything else before the turn was ``sent`` there), so that the first one's limit is what the client hears of."""
        assert self.current is not None
        event = event_of(exc, self.current.kind)
        if event is None:
            self._failed[self.current] = Trouble("too_long" if isinstance(exc, ConversationTooLong) else "failed", exc)
        else:
            model = exc.model if self.backup and isinstance(exc, ModelQuotaExhausted) else None
            self._note(self.current, Trouble(event, exc, _back_at(exc, self._clock())), model or self.ask.model)
        self._may_go = not (self.began or self._alone) and self._leaves(exc, event, sent)
        return self._may_go

    def _leaves(self, exc: QwenError, event: str | None, sent: bool) -> bool:
        if self.rules.on and self.current is not self._own and (
                not sent or isinstance(exc, (AuthError, AccountError, ProjectError, ModelUnavailable))):
            return True
        return self.rules.leaves(event)

    def final(self, exc: QwenError) -> QwenError:
        """What the client gets when the turn ends with ``exc`` on the current account: a limit after others is the
        verdict. Any other failure is told as it is: it is what happened to the turn, and asking again can work. Not so
        when the turn may go on (:meth:`may_leave`) and only its sends are used up: that account was never asked. A block that
        the turn stays at is the verdict too when every other account is known to be out and one of them is at a limit."""
        event = event_of(exc, self.current.kind) if self.current is not None else None
        if event == "block" and self.rules.on and not (self.began or self._may_go):
            others = {m: self._look(m, self.ask) for m in self._queue}
            if all(others.values()) and any(isinstance(t.error, RateLimited) for t in others.values() if t is not None):
                for member, trouble in others.items():
                    if trouble is not None:
                        self._note(member, trouble, self.ask.model)
        troubles = self.troubles
        told = self.current is None or (event is None and not self._may_go)
        if self.began or len(troubles) < 2 or told:
            return exc
        return verdict(self.group, troubles, self._own, self._clock)

    def holds(self, exc: QwenError) -> bool:
        """Whether ``exc``, a model the current account cannot use now, ends the attempt there (``create_chat`` raises it)
        instead of a backup model answering at once. Not on the turn's own account when no other can take the model: the
        backup model answers right there, and that was its one attempt."""
        limited = isinstance(exc, ModelQuotaExhausted) and self.rules.leaves("model_limit")
        missing = isinstance(exc, ModelUnavailable) and self.rules.on and self.current is not self._own
        if self.began or self.backup or self._alone or not (limited or missing):
            return False
        if self.current is not self._own or any(self._look(m, self.ask) is None for m in self._queue):
            return True
        self._note(self.current, Trouble("model_limit", exc, _back_at(exc, self._clock())), self.ask.model)
        self.backup = True
        return False


def _key(model: str) -> str:
    from .usage import model_key

    return model_key(model)


def _back_order(trouble: Trouble) -> float:
    return math.inf if trouble.back_at is None else trouble.back_at


def verdict(group: str, troubles: Mapping[Member, Trouble], own: Member | None = None,
            clock: Callable[[], float] = time.time) -> QwenError:
    """The error of the account that is back first, of its own class and with that time (``usable_at``), naming what keeps
    the others. ``own``: whose error is told when nobody knows a time. A block that ends first is told as the limit of another
    account, when one is at a limit: the group as a whole is not blocked, and a client treats a 429 as something to wait for."""
    if not troubles:
        return AccountError(f"group {group} has no account for this request")
    chosen = min(troubles.values(), key=_back_order)
    if chosen.back_at is None and own in troubles:
        chosen = troubles[own]
    back = chosen.back_at
    if isinstance(chosen.error, QwenBlocked):
        chosen = min((t for t in troubles.values() if isinstance(t.error, RateLimited)), key=_back_order, default=chosen)
    error = _copy(chosen.error)
    error.usable_at = back
    if len(troubles) > 1:
        each = ", ".join(f"{m.label} {_says(t, clock())}" for m, t in troubles.items())
        error.message += f"; no account of group {group} can take it now ({each})"
        error.args = (error.message,)
    return error


def _says(trouble: Trouble, now: float) -> str:
    if trouble.event == "failed" and trouble.error.said:
        return trouble.error.said
    if trouble.back_at is not None:
        when = time.localtime(trouble.back_at)
        return "until " + time.strftime("%H:%M" if when[:3] == time.localtime(now)[:3] else "%Y-%m-%d %H:%M", when)
    return {"disabled": "is disabled", "signed_out": "is not logged in", "no_model": "lacks the model",
            "wrong_login": "has another login", "unverified": "is not verified",
            "not_running": "has no running Chrome", "too_long": "cannot take a conversation this long",
            CAPTCHA: "waits for a captcha", RESERVE: "is at its reserve"}.get(trouble.event, "failed")


def _copy(exc: QwenError) -> QwenError:
    """copy.copy() calls the class again, which some of these cannot take (QwenBlocked's keywords)."""
    copied = type(exc).__new__(type(exc), *exc.args)
    copied.__dict__.update(exc.__dict__)
    return copied


# ---------------------------------------------------------------------------
# Homes


class Homes:
    """Which account each conversation is on, by group and list, and what it ``carried`` there: in memory, the last
    ``size`` for ``idle`` seconds. The key holds the group, so a home never leads out of it."""

    def __init__(self, size: int = 4096, idle: float = 7200.0, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.size = size
        self.idle = idle
        self._clock = clock
        self._homes: OrderedDict[tuple[str, str, str], tuple[str, float, Any]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._homes)

    def clear(self) -> None:
        self._homes.clear()

    def put(self, group: str, kind: str, messages: Sequence[Mapping[str, Any]], account: str, carried: Any = None) -> None:
        """``account`` answers the request with ``messages``: the next turn repeats them, then that reply."""
        chain = _chains(messages)
        if not chain:
            return
        key = (group, kind, chain[-1][1])
        self._homes.pop(key, None)
        self._homes[key] = account, self._clock(), carried
        while len(self._homes) > self.size:
            self._homes.popitem(last=False)

    def get(self, group: str, kind: str, messages: Sequence[Mapping[str, Any]]) -> str | None:
        """The account that gave the latest reply in ``messages`` that one of this group gave."""
        return self.find(group, kind, messages)[0]

    def find(self, group: str, kind: str, messages: Sequence[Mapping[str, Any]]) -> tuple[str | None, Any]:
        """:meth:`get`, and what the conversation carried there."""
        chain = _chains(messages)
        for (_, before), (role, _) in reversed(list(zip(chain, chain[1:]))):
            found = self._homes.get((group, kind, before)) if role == "assistant" else None
            if found is not None and self._clock() - found[1] < self.idle:
                self._homes[group, kind, before] = found[0], self._clock(), found[2]
                self._homes.move_to_end((group, kind, before))
                return found[0], found[2]
        return None, None


def _chains(messages: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """Role and hash chain of each message but the system's, as chat reuse identifies a conversation."""
    from .chat_cache import _SYSTEM_ROLES, _link, message_key

    chain, out = "", []
    for message in messages:
        if message.get("role") not in _SYSTEM_ROLES:
            chain = _link(chain, message_key(message))
            out.append((str(message.get("role")), chain))
    return out
