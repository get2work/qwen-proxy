"""Backup models: which model to try next when a text chat fails before output or is refused, so the client gets
the next model's answer instead of the error; pure.

Public API: FALLBACK_REASONS, MAX_CHAIN, MAX_REFUSAL_RETRIES, MAX_SENDS, TEXT_CHAT_TYPES, FallbackRules, Switch,
AttemptPlan, FallbackStats, FALLBACKS, SendBudget, parse_chain, parse_reasons, reason_for, is_rejection,
is_client_rejection, plan.

Settings (read with ``getattr`` so this works before they exist):

* ``fallback_models``: a plain chain for every model (``qwen3.7-max,qwen3.8-max``) or rules
  per BASE model (``qwen4-max=qwen3.7-max,qwen3.8-max;qwen3.7-max=qwen3.8-max;*=qwen3.8-max``).
  ``model=`` with nothing after it means "no backups for that model", even with a ``*`` rule.
  Rules are not followed transitively: each requested model uses its own list only.
* ``fallback_on``: comma list of ``unavailable, rate_limit, upstream, refusal``; ``off`` or empty
  disables falling back.
* ``refusal_retries`` (0..3): same-model retries after a refusal that no backup handles.

Only text chats fall back (:data:`TEXT_CHAT_TYPES`). Image, image edit, video and TTS are never
switched to another model or chat, and a video is sent once: it costs credits when it is sent. An
image may be sent again after a 429, which means Qwen did not accept it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .errors import (
    AuthError,
    CaptchaRequired,
    EmptyReply,
    InvalidRequest,
    ModelUnavailable,
    ProjectError,
    QuotaExhausted,
    QwenError,
    RateLimited,
    TransportError,
    UploadQuotaExhausted,
    UpstreamRejected,
    UpstreamStalled,
    UpstreamTimeout,
    WafBlocked,
)
from .models import ModelRef, parse_model_id

__all__ = [
    "FALLBACK_REASONS",
    "MAX_CHAIN",
    "MAX_REFUSAL_RETRIES",
    "MAX_SENDS",
    "TEXT_CHAT_TYPES",
    "FallbackRules",
    "Switch",
    "AttemptPlan",
    "FallbackStats",
    "FALLBACKS",
    "SendBudget",
    "parse_chain",
    "parse_reasons",
    "reason_for",
    "is_rejection",
    "is_client_rejection",
    "plan",
]

logger = logging.getLogger(__name__)

FALLBACK_REASONS: tuple[str, ...] = ("unavailable", "rate_limit", "upstream", "refusal")
DEFAULT_FALLBACK_ON = ",".join(FALLBACK_REASONS)
MAX_CHAIN = 5
MAX_REFUSAL_RETRIES = 3
# Upstream sends per client request, over 429 resends, backups, refusal retries, chat moves and the 401 re-run.
MAX_SENDS = 8
# Every contracts.CHAT_TYPES entry except t2i, image_edit and t2v; anything not listed never falls back.
TEXT_CHAT_TYPES: tuple[str, ...] = ("t2t", "search", "artifacts", "web_dev", "deep_research", "travel", "learn", "slides")

_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_OFF = ("", "off", "none", "0", "false", "no")


# ---------------------------------------------------------------------------
# Rules


@dataclass(frozen=True)
class FallbackRules:
    """Parsed ``fallback_models``. ``per_model`` keys are lower-cased base ids; ``default`` is the ``*`` chain."""

    default: tuple[str, ...] = ()
    per_model: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.default) or any(self.per_model.values())

    def chain_for(self, model_id: str) -> list[str]:
        """The ordered backups for ``model_id``, at most :data:`MAX_CHAIN`.

        Resolved by the BASE model; the requested id's suffixes and ``@project`` are carried
        to every backup (``qwen4-max-thinking@p`` -> ``qwen3.7-max-thinking@p``). The
        requested base never appears, and a backup is listed once (case-insensitive).
        """
        text = model_id.strip()
        base = parse_model_id(text).base
        tail = text[len(base):]  # parse_model_id only strips from the end, so base is a prefix
        backups = self.per_model.get(base.strip().lower(), self.default)
        seen = {base.strip().lower()}
        chain: list[str] = []
        for backup in backups:
            if backup.lower() in seen:
                continue
            seen.add(backup.lower())
            chain.append(backup + tail)
            if len(chain) == MAX_CHAIN:
                break
        return chain


def _check_base(model: str, where: str) -> str:
    if model and parse_model_id(model) != ModelRef(base=model):
        raise ValueError(f"{where}: write the base model id, not {model!r}; "
                         "variant suffixes and @project are taken from the requested model")
    if not _MODEL_ID.fullmatch(model):
        raise ValueError(f"{where}: {model!r} is not a model id")
    return model


def _backups(text: str, where: str) -> tuple[str, ...]:
    return tuple(_check_base(item.strip(), where) for item in text.split(",") if item.strip())


def parse_chain(text: str | None) -> FallbackRules:
    """Parse ``fallback_models``. Raises ValueError with a message the config CLI can show."""
    text = (text or "").strip()
    if not text:
        return FallbackRules()
    if "=" not in text:
        if ";" in text:
            raise ValueError("fallback models: separate backups with ',' ; ';' only separates model=backups rules")
        return FallbackRules(default=_backups(text, "fallback models"))
    default: tuple[str, ...] | None = None
    per_model: dict[str, tuple[str, ...]] = {}
    for number, rule in enumerate(text.split(";"), 1):
        rule = rule.strip()
        if not rule:
            continue
        where = f"fallback rule {number} {rule!r}"
        key, sep, chain = rule.partition("=")
        key = key.strip()
        if not sep:
            raise ValueError(f"{where} has no '=': write model=backup1,backup2")
        if "=" in chain:
            raise ValueError(f"{where} has two '=': separate rules with ';'")
        if not key:
            raise ValueError(f"{where} names no model before '=' (use * for every other model)")
        backups = _backups(chain, where)
        if key == "*":
            if default is not None:
                raise ValueError(f"{where}: '*' has a rule already")
            default = backups
            continue
        lowered = _check_base(key, where).lower()
        if lowered in per_model:
            raise ValueError(f"{where}: {key!r} has a rule already")
        per_model[lowered] = backups
    return FallbackRules(default=default or (), per_model=per_model)


def parse_reasons(text: str | None) -> frozenset[str]:
    """Parse ``fallback_on``: a comma list of :data:`FALLBACK_REASONS`; ``off`` or empty gives no reasons."""
    value = (text or "").strip().lower()
    if value in _OFF:
        return frozenset()
    reasons = {word.strip() for word in value.split(",") if word.strip()}
    unknown = sorted(reasons - set(FALLBACK_REASONS))
    if unknown:
        raise ValueError(f"fallback_on: unknown {', '.join(map(repr, unknown))}; "
                         f"use {', '.join(FALLBACK_REASONS)} or off")
    return frozenset(reasons)


# ---------------------------------------------------------------------------
# Errors

# Content-safety rejections. One of the INPUT is final (every model's input gets the same check); any other may be
# about what this model wrote, so another model is tried.
_SECURITY = re.compile(r"inspection|security|sensitive|inappropriate|risk|violat|moderat|illegal|prohibit|"
                       r"安全|敏感|违规|违法|风险|审核", re.IGNORECASE)
_INPUT = re.compile(r"\binput\b|输入", re.IGNORECASE)
# Raised by upload/TTS before a model is involved; another model would fail the same way.
_NOT_THE_MODEL = ("downloading ", "upload refused", "OSS upload", "TTS ")


def reason_for(exc: BaseException, *, output_started: bool = False) -> str | None:
    """The fallback reason for an error before output: ``unavailable``, ``rate_limit``, ``upstream``, or None.

    Everything another model could answer falls back: ModelUnavailable; RateLimited (after client.py's own 429
    retries; ModelQuotaExhausted, one model's limit, at once, remembered or not); UpstreamRejected (a 4xx or
    ``success:false`` before output, a content-safety verdict that is not about the input included); a plain
    QwenError with an HTTP 5xx status; EmptyReply; UpstreamStalled before output (client.py sends it to a new chat).
    Refusals are client.py's ``refusal`` reason. Never: anything once ``output_started``,
    AuthError/KeyExpired/KeyRevoked, QuotaExhausted (the chat limit is the account's, so every model shares it;
    chat.qwen.ai FE 0.3.65 names no model in it), UploadQuotaExhausted (likewise the account's),
    CaptchaRequired and WafBlocked (the same tab: the Qwen Code route's
    business), InvalidRequest, ProjectError, a plain UpstreamTimeout and TransportError (the way to Qwen, not the
    model), an input content-safety verdict, a 401/403, upload/TTS failures, client disconnects (CancelledError)
    and every non-QwenError.
    """
    if output_started or not isinstance(exc, QwenError):
        return None
    if isinstance(exc, UpstreamStalled):
        return None if exc.output else "upstream"
    if isinstance(exc, EmptyReply):
        return "upstream"
    if isinstance(exc, (AuthError, CaptchaRequired, InvalidRequest, ProjectError, WafBlocked,
                        UpstreamTimeout, TransportError, QuotaExhausted, UploadQuotaExhausted)):
        return None
    if isinstance(exc, ModelUnavailable):
        return "unavailable"
    if isinstance(exc, RateLimited):
        return "rate_limit"
    said = f"{exc.message} {exc.details if exc.details is not None else ''}"
    if exc.status in (401, 403) or exc.message.startswith(_NOT_THE_MODEL):
        return None
    if _SECURITY.search(said) and (_INPUT.search(said) or not isinstance(exc, UpstreamRejected)):
        return None
    if isinstance(exc, UpstreamRejected):
        return "upstream"
    if type(exc) is QwenError and isinstance(exc.status, int) and exc.status >= 500:
        return "upstream"
    return None


# What a passing failure says: sending the same thing later may work.
_TRANSIENT = re.compile(r"internal|try again|retry|later|timeout|timed out|busy|overload|temporar|"
                        r"繁忙|稍后|超时|重试", re.IGNORECASE)


def is_rejection(exc: BaseException) -> bool:
    """Qwen answered this send with an error before output: UpstreamRejected (a 4xx or ``success:false``,
    content-safety ones included) or a plain HTTP error such as a 500. Not a login error, a captcha, a
    429, an unknown model, a WAF page, a timeout, a transport failure or a client that left."""
    return isinstance(exc, UpstreamRejected) or (type(exc) is QwenError and exc.status is not None)


def is_client_rejection(exc: BaseException) -> bool:
    """A rejection shaped like "this request is wrong" (``Bad_Request``, a 4xx), not a 5xx, a
    passing failure (``internal_error``, "try again later") or a content-safety verdict."""
    if not isinstance(exc, UpstreamRejected) or isinstance(exc, RateLimited):
        return False
    if exc.status is not None and not 400 <= exc.status < 500:
        return False
    said = f"{exc.message} {exc.details if exc.details is not None else ''}"
    return not (_TRANSIENT.search(said) or _SECURITY.search(said))


class SendBudget:
    """The upstream sends one client request may still make (:data:`MAX_SENDS`); shared by its re-runs. ``posted``: how
    many turns really went out, as a send also counts when its new chat could not be made. ``until``: when the request
    may wait no longer for anything but its answer (monotonic; None: nobody said), and ``summary_until`` the same for its
    summaries, set at the first (``handoff``). ``summaries``: the sends of all its summaries. ``stopped``: the accounts (id)
    where a captcha or a block met one of them, with that error: nothing more is asked there (``QwenClient.create_chat``)."""

    def __init__(self, limit: int = MAX_SENDS) -> None:
        self.limit = limit
        self.used = 0
        self.posted = 0
        self.until: float | None = None
        self.summary_until: float | None = None
        self.summaries: SendBudget | None = None
        self.stopped: dict[str, QwenError] = {}
        self.last_error: QwenError | None = None

    @property
    def left(self) -> int:
        return max(0, self.limit - self.used)

    def take(self) -> bool:
        """Count one send; False (nothing counted) when none is left."""
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


# ---------------------------------------------------------------------------
# Plans


@dataclass(frozen=True)
class Switch:
    """One move to another attempt. ``from_model == to_model`` is a same-model refusal retry."""

    from_model: str
    to_model: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"from": self.from_model, "to": self.to_model, "reason": self.reason}

    def __str__(self) -> str:
        return f"{self.from_model} -> {self.to_model} ({self.reason})"


@dataclass
class FallbackStats:
    """``/health.fallback``: switches per reason, same-model refusal retries, and the last switch."""

    by_reason: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FALLBACK_REASONS, 0))
    retries: int = 0
    last: dict[str, str] | None = None

    def record(self, switch: Switch) -> None:
        if switch.from_model == switch.to_model:
            self.retries += 1
        else:
            self.by_reason[switch.reason] = self.by_reason.get(switch.reason, 0) + 1
        self.last = switch.as_dict()

    def health(self) -> dict[str, Any]:
        return {"by_reason": dict(self.by_reason), "retries": self.retries, "last": self.last}

    def clear(self) -> None:
        self.by_reason = dict.fromkeys(FALLBACK_REASONS, 0)
        self.retries = 0
        self.last = None


FALLBACKS = FallbackStats()


@dataclass
class AttemptPlan:
    """The attempts for one request, the requested model first. Mutable: :meth:`next` advances it.

    ``backups`` is empty for non-text chats and when ``reasons`` is empty. A refusal moves to
    the next backup when ``refusal`` is in ``reasons`` and backups are configured; otherwise
    it retries the CURRENT model up to ``refusal_retries`` times. Every switch is appended to
    ``switches`` and, if ``stats`` is set, recorded there. ``text`` is False for image, video and
    TTS: they never go to another model or chat (a 429 still sends them again, but never a video).
    """

    requested: str
    backups: tuple[str, ...] = ()
    reasons: frozenset[str] = frozenset()
    refusal_retries: int = 0
    stats: FallbackStats | None = None
    text: bool = True
    attempts: list[str] = field(default_factory=list)
    switches: list[Switch] = field(default_factory=list)
    _next_backup: int = field(default=0, init=False, repr=False)
    _retries_used: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.attempts:
            self.attempts.append(self.requested)

    @property
    def current(self) -> str:
        """The model of the latest attempt (report it in the response and the log)."""
        return self.attempts[-1]

    @property
    def fell_back(self) -> bool:
        return self.current != self.requested

    def next(self, after_reason: str) -> str | None:
        """The model to try after the current attempt failed for ``after_reason``, or None to give up.

        ``after_reason`` is one of :data:`FALLBACK_REASONS` (from :func:`reason_for`, or
        ``"refusal"``); anything else raises ValueError.
        """
        if not self.has_next(after_reason):
            return None
        if after_reason in self.reasons and self._next_backup < len(self.backups):
            model = self.backups[self._next_backup]
            self._next_backup += 1
        else:
            self._retries_used += 1
            model = self.current
        switch = Switch(self.current, model, after_reason)
        self.attempts.append(model)
        self.switches.append(switch)
        if self.stats is not None:
            self.stats.record(switch)
        return model

    def has_next(self, after_reason: str) -> bool:
        """Whether :meth:`next` would give a model for ``after_reason``; changes nothing."""
        if after_reason not in FALLBACK_REASONS:
            raise ValueError(f"unknown fallback reason {after_reason!r}")
        if after_reason in self.reasons and self._next_backup < len(self.backups):
            return True
        return (after_reason == "refusal" and not self._backups_take_refusals
                and self._retries_used < self.refusal_retries)

    @property
    def _backups_take_refusals(self) -> bool:
        return bool(self.backups) and "refusal" in self.reasons


def _setting(settings: Any, name: str, default: Any) -> Any:
    if settings is None:
        from .settings import get_settings

        settings = get_settings()
    return getattr(settings, name, default)


def plan(
    request_model: str,
    *,
    settings: Any = None,
    chat_type: str | None,
    fallback_models: str | None = None,
    fallback_on: str | None = None,
    refusal_retries: int | None = None,
    stats: FallbackStats | None = None,
) -> AttemptPlan:
    """The attempt plan for one request: ``request_model`` (the id as the client sent it) first.

    Explicit values win over ``settings`` (default: ``settings.get_settings()``, read only if
    a value is missing). ``chat_type`` is the resolved Qwen chat type (``"tts"`` for speech);
    if it, or the model id's own suffix, is not in :data:`TEXT_CHAT_TYPES` the plan is the
    requested model alone, with no retries. A bad ``fallback_models``/``fallback_on`` value
    is logged and treated as no fallback, so a misconfiguration never fails a request.
    Pass ``stats=FALLBACKS`` to count the switches for ``/health``.
    """
    if fallback_models is None:
        fallback_models = _setting(settings, "fallback_models", "")
    if fallback_on is None:
        fallback_on = _setting(settings, "fallback_on", DEFAULT_FALLBACK_ON)
    if refusal_retries is None:
        refusal_retries = _setting(settings, "refusal_retries", 1)
    kinds = {chat_type or "t2t", parse_model_id(request_model).chat_type or "t2t"}
    if not kinds <= set(TEXT_CHAT_TYPES):
        return AttemptPlan(request_model, stats=stats, text=False)
    try:
        reasons = parse_reasons(fallback_on)
        backups = tuple(parse_chain(fallback_models).chain_for(request_model)) if reasons else ()
    except ValueError as exc:
        logger.warning("Backup models are off: %s", exc)
        reasons, backups = frozenset(), ()
    retries = max(0, min(MAX_REFUSAL_RETRIES, int(refusal_retries if refusal_retries is not None else 1)))
    return AttemptPlan(request_model, backups, reasons, retries, stats)
