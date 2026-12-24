"""Qwen's usage and limits: the plan, the weekly Agent limit, credits and reset cards, read the way chat.qwen.ai
(FE 0.3.65) reads them, and the chat limit, the per-model limits and the file-upload limit as the last turns met them.

Public API: ENTITLEMENT, MEMBER, CACHE_SECONDS, MODEL_PROBE_SECONDS, PARTS, AGENT_ONLY, ResetConflict, ResetDisabled,
UnknownResetCard, UsageState, USAGE,
unwrap, parse_agent, parse_credits, parse_history, parse_cards, parse_plan, login_token, model_key.

The services are ``sg-entitlement.qwen.com`` and ``sg-member.qwen.com``, not chat.qwen.ai; every request goes
through the transport's ``fetch_entitlement``, which sends only ``contracts.ENTITLEMENT_CALLS``. Answers are wrapped
as ``{success, httpCode, data, errMsg}``. Reads are cached :data:`CACHE_SECONDS`; each part fails on its own and
keeps its last good value. A reset card (``use_reset_card``) is spent only when a person asks: CLI, dashboard, or
``POST /v1/usage/reset`` with ``QWEN_PROXY_ALLOW_API_RESET``. It restores the weekly Agent limit only.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from .clocks import age_clock
from .contracts import ENTITLEMENT_HOST, MEMBER_HOST, Transport
from .errors import (AuthError, InvalidRequest, ModelQuotaExhausted, QuotaExhausted, QwenError, UploadQuotaExhausted,
                     UpstreamRejected)
from .models import parse_model_id

__all__ = [
    "ENTITLEMENT", "MEMBER", "CACHE_SECONDS", "MODEL_PROBE_SECONDS", "PARTS", "AGENT_ONLY", "ResetConflict",
    "ResetDisabled", "UnknownResetCard", "UsageState", "USAGE", "unwrap", "parse_agent", "parse_credits",
    "parse_history", "parse_cards", "parse_plan", "login_token", "model_key",
]

log = logging.getLogger(__name__)

ENTITLEMENT = f"https://{ENTITLEMENT_HOST}"
MEMBER = f"https://{MEMBER_HOST}"
CACHE_SECONDS = 180.0
# While a model is remembered as limited, one turn is sent to it this often, so a wrong or missing reset time heals
# itself: a refused probe costs Qwen's sub-second limit reply, a good one clears the mark.
MODEL_PROBE_SECONDS = 900.0  # the upload limit too
_NO_RESET_SECONDS = 86400.0  # a limit Qwen gave no reset time for is taken as over after this
HISTORY_SIZE = 20
_FE_VERSION = "0.3.65"
# part -> (method, URL, extra query parameters)
_READS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "plan": ("POST", MEMBER + "/api/member/level/query", {}),
    "agent": ("GET", ENTITLEMENT + "/api/entitlement/agent/usage", {}),
    "credits": ("GET", ENTITLEMENT + "/api/entitlement/credits/query", {}),
    "credits_history": ("GET", ENTITLEMENT + "/api/entitlement/credits/credits/history",
                        {"pageNum": 1, "pageSize": HISTORY_SIZE}),
    "reset_cards": ("GET", ENTITLEMENT + "/api/entitlement/reset_card/remain", {}),
}
PARTS: tuple[str, ...] = tuple(_READS)
RESET_URL = ENTITLEMENT + "/api/entitlement/reset_card/use"
AGENT_ONLY = ("A reset card restores the weekly Agent limit only (Qwen Code, Agent, Coder, Deep Research); "
              "ordinary chat has its own limit, which it does not change.")
_GRANT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


class ResetConflict(QwenError):
    """Qwen answered the reset with 409 (the FE accepts that status and shows Qwen's message)."""

    http_status = 409
    error_type = "invalid_request_error"
    code = "reset_conflict"


class ResetDisabled(QwenError):
    """``POST /v1/usage/reset`` while QWEN_PROXY_ALLOW_API_RESET is off."""

    http_status = 403
    error_type = "invalid_request_error"
    code = "reset_disabled"


class UnknownResetCard(QwenError):
    http_status = 404
    error_type = "invalid_request_error"
    code = "unknown_reset_card"


# ---------------------------------------------------------------------------
# Parsing (pure)


def unwrap(answer: Any, what: str) -> Any:
    """``data`` of a ``{success, httpCode, data, errMsg}`` answer; raises with Qwen's message otherwise.

    A transport's failed answer (``{"success": False, "status": n, ...}``) raises AuthError for 401/403.
    An answer that is not the envelope is returned as it is, as the FE does.
    """
    if not isinstance(answer, Mapping):
        raise UpstreamRejected(f"{what}: the answer was not a JSON object")
    status = answer.get("status") if "httpCode" not in answer else None
    if answer.get("success") is False and isinstance(status, int):
        body = answer.get("body") if isinstance(answer.get("body"), Mapping) else {}
        said = _said(body) or str(answer.get("raw") or "").strip()[:200]
        text = f"{what}: HTTP {status}" + (f": {said}" if said else "")
        if status in (401, 403):
            raise AuthError(text, status=status)
        raise UpstreamRejected(text, status=status)
    if isinstance(answer.get("success"), bool) and "httpCode" in answer:
        if not answer["success"] or answer.get("errMsg"):
            raise UpstreamRejected(f"{what}: {_said(answer) or 'Qwen said no'}", status=_int(answer.get("httpCode")))
        return answer.get("data")
    return answer


def _said(body: Mapping[str, Any]) -> str:
    for key in ("errMsg", "errorMsg", "message", "details", "errorCode", "code"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return ""


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _iso(value: Any) -> str | None:
    """An ISO time (local zone) from epoch ms or s, or a date string Qwen sent (kept as it is)."""
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return text or None
        value = text
    number = _number(value)
    if number is None or number <= 0:
        return None
    seconds = number / 1000 if number > 1e11 else number
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _data(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def parse_agent(data: Any) -> dict[str, Any]:
    """``agent/usage``: ``remainingPercent``, ``resetAt`` (epoch ms), ``memberType``, ``lowCredits{agent, ...}``."""
    data = _data(data)
    percent = _number(data.get("remainingPercent"))
    low = _data(data.get("lowCredits"))
    agent_low = low.get("agent")
    return {
        "remaining_percent": None if percent is None else max(0.0, min(100.0, percent)),
        "resets_at": _iso(data.get("resetAt")),
        "member_type": data.get("memberType") if isinstance(data.get("memberType"), str) else None,
        "low": agent_low if isinstance(agent_low, bool) else None,
        "low_credits": {k: v for k, v in low.items() if isinstance(v, bool)} or None,
    }


def parse_credits(data: Any) -> dict[str, Any]:
    """``credits/query``: ``creditsRemain`` (whether any credits are left)."""
    remain = _data(data).get("creditsRemain")
    return {"any_left": remain if isinstance(remain, bool) else None}


def parse_history(data: Any) -> dict[str, Any]:
    """``credits/credits/history``: the balance and the latest entries (``amount`` signed by ``state``)."""
    data = _data(data)
    entries = []
    for item in data.get("usageList") if isinstance(data.get("usageList"), list) else []:
        item = _data(item)
        if not item:
            continue
        amount, sign = _number(item.get("amount")), item.get("state")
        if amount is not None and sign in ("+", "-"):
            # Live (2026-12-17): the amount is unsigned and ``state`` is "+" or "-".
            amount = abs(amount) if sign == "+" else -abs(amount)
        entries.append({
            "id": None if item.get("id") is None else str(item["id"]),
            "title": item.get("title") if isinstance(item.get("title"), str) else None,
            "date": _iso(item.get("date")),
            "state": None if item.get("state") is None else str(item["state"]),
            "amount": amount,
        })
    return {
        "total": _number(data.get("totalCredits")),
        "subscription": _number(data.get("subscriptionCredits")),
        "bonus": _number(data.get("bonusCredits")),
        "history": entries[:HISTORY_SIZE],
    }


def parse_cards(data: Any) -> list[dict[str, Any]]:
    """``reset_card/remain``: ``coupons[{grantId, resetPeriod, gmtExpire}]``; a coupon without an id is left out."""
    coupons = _data(data).get("coupons")
    cards = []
    for coupon in coupons if isinstance(coupons, list) else []:
        coupon = _data(coupon)
        grant = coupon.get("grantId")
        if grant is None or str(grant) == "":
            continue
        period = coupon.get("resetPeriod")
        cards.append({"id": str(grant), "period": period if isinstance(period, str) else None,
                      "expires": _iso(coupon.get("gmtExpire"))})
    return cards


def parse_plan(data: Any) -> dict[str, Any]:
    """``member/level/query``: the tier as the FE names it (``go`` is lite; free, lite, plus, pro; else free),
    ``expireTime`` and Qwen's ``subscribeStatus`` number, as sent."""
    data = _data(data)
    raw = next((data[k] for k in ("memberType", "member_type", "productType", "tier", "level")
                if data.get(k) is not None), None)
    tier = raw.lower() if isinstance(raw, str) else "free"
    tier = "lite" if tier == "go" else tier if tier in ("free", "lite", "plus", "pro") else "free"
    status = data.get("subscribeStatus")
    return {"tier": tier, "raw_tier": raw if isinstance(raw, str) else None, "expires": _iso(data.get("expireTime")),
            "status": status if _int(status) is not None else None}


_PARSERS: dict[str, Callable[[Any], Any]] = {
    "plan": parse_plan, "agent": parse_agent, "credits": parse_credits, "credits_history": parse_history,
    "reset_cards": parse_cards,
}


async def login_token(transport: Transport, settings: Any = None) -> str | None:
    """The API key's access token when the server uses one (QWEN_API_KEY), else None: the browser's own login."""
    from .apikey import KEYS, default_login
    from .settings import get_settings

    _, key = default_login(settings or get_settings())
    return (await KEYS.access_token(key, transport)).access if key else None


def model_key(model: str | None) -> str:
    """The Qwen model id a per-model limit is kept under: ``qwen4-max-thinking@p`` -> ``qwen4-max``."""
    return parse_model_id(model).base.strip().lower() if model else ""


def _message(exc: BaseException) -> str:
    return getattr(exc, "message", None) or str(exc) or type(exc).__name__


# ---------------------------------------------------------------------------
# State


class UsageState:
    """The last read of each part (kept when a later read of it fails) and the chat limit."""

    def __init__(self, *, clock: Callable[[], float] = age_clock, wall: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._wall = wall
        self._locks: dict[int, asyncio.Lock] = {}
        self.clear()

    def clear(self) -> None:
        self.parts: dict[str, Any] = {}
        self.parts_at: dict[str, float] = {}  # self._clock() of each part's last good read
        self.errors: dict[str, str] = {}
        self.read_at: float | None = None      # self._clock() of the last read
        self.updated_at: float | None = None   # wall time of the last read that got any part
        self.available: bool | None = None
        # The chat limit: since, recovers_at, until, next_probe (wall times or None), message, details
        self.chat_limited: dict[str, Any] | None = None
        # model_key -> since, recovers_at, seen_at, next_probe (wall times or None), said, message
        self.model_limits: dict[str, dict[str, Any]] = {}
        # The file-upload limit: recovers_at, seen_at, until, next_probe (wall times or None), said, message
        self.upload: dict[str, Any] | None = None
        self.reads = 0

    def _lock(self) -> asyncio.Lock:
        # A lock per event loop: tests and the CLI each run their own loop.
        key = id(asyncio.get_running_loop())
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks = {key: lock}
        return lock

    @property
    def fresh(self) -> bool:
        return not self.stale_for(CACHE_SECONDS)

    def stale_for(self, seconds: float) -> bool:
        """True when the last read is ``seconds`` old or more, or there was none."""
        return self.read_at is None or self._clock() - self.read_at >= seconds

    def part_age(self, name: str) -> float | None:
        """Seconds since ``name`` was last read successfully, or None (never)."""
        at = self.parts_at.get(name)
        return None if at is None else max(0.0, self._clock() - at)

    # -- reading ------------------------------------------------------------------

    async def read(self, transport: Transport, token: str | None = None, *, refresh: bool = False) -> dict[str, Any]:
        """The summary, read from Qwen when ``refresh`` or the cache is older than :data:`CACHE_SECONDS`."""
        async with self._lock():
            if refresh or not self.fresh:
                await self._read(transport, token)
        return self.summary()

    async def _read(self, transport: Transport, token: str | None) -> None:
        self.read_at = self._clock()
        self.reads += 1
        reason = await self._unavailable(transport, token)
        if reason is not None:
            self.available = False
            self.errors = dict.fromkeys(PARTS, f"unavailable: {reason}")
            log.info("Qwen usage is unavailable: %s", reason)
            return
        params = await self._params(transport)
        names = list(_READS)
        results = await asyncio.gather(*(self._part(transport, token, name, params) for name in names),
                                       return_exceptions=True)
        errors: dict[str, str] = {}
        for name, result in zip(names, results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, BaseException):
                text, named = _message(result), name.replace("_", " ") + ": "
                errors[name] = text[len(named):] if text.startswith(named) else text  # the key names the part
            else:
                self.parts[name] = result
                self.parts_at[name] = self._clock()
        self.errors = errors
        self.available = len(errors) < len(names)
        if self.available:
            self.updated_at = self._wall()
        if errors:
            log.info("Qwen usage: could not read %s", "; ".join(f"{k}: {v}" for k, v in errors.items()))

    async def _unavailable(self, transport: Transport, token: str | None) -> str | None:
        if not callable(getattr(transport, "fetch_entitlement", None)):
            return "this transport cannot reach Qwen's usage service"
        if token:
            return None
        if transport.kind != "browser":
            return "browser-less mode needs QWEN_API_KEY to read Qwen's usage"
        try:
            logged_in = await transport.logged_in()
        except QwenError as exc:
            return f"the browser is not reachable ({exc.message})"
        return None if logged_in else "the browser is not logged in to chat.qwen.ai"

    async def _params(self, transport: Transport) -> dict[str, str]:
        locale: dict[str, str] = {}
        ask = getattr(transport, "locale", None)
        if callable(ask):
            try:
                locale = await ask()
            except QwenError as exc:
                log.debug("Qwen usage: no page locale (%s)", exc.message)
        version = getattr(transport, "fe_version", None) or getattr(transport, "version", None) or _FE_VERSION
        return {"biz_id": "ai_qwen", "chat_client": "h5", "device": "pc", "fr": "pc", "pr": "qwen-i18n",
                "la": locale.get("la") or "en-US", "tz": locale.get("tz") or "UTC", "wv": str(version)}

    async def _part(self, transport: Transport, token: str | None, name: str, params: dict[str, str]) -> Any:
        method, base, extra = _READS[name]
        url = f"{base}?{urlencode({**params, **extra})}"
        answer = await transport.fetch_entitlement(method, url, token=token)  # type: ignore[attr-defined]
        return _PARSERS[name](unwrap(answer, name.replace("_", " ")))

    # -- reset cards ----------------------------------------------------------------

    async def use_reset_card(self, transport: Transport, grant_id: str, token: str | None = None) -> dict[str, Any]:
        """Spend the reset card ``grant_id`` (one of the cards Qwen lists now), then read the usage again.

        Logged at WARNING. HTTP 409 is read as chat.qwen.ai reads it: Qwen's own answer, a ResetConflict when it is
        not a success. Never sent twice.
        """
        if not isinstance(grant_id, str) or not _GRANT_ID.fullmatch(grant_id):
            raise InvalidRequest("grant id must be the id of one of the account's reset cards")
        listed = await self.read(transport, token, refresh=True)
        cards = listed["reset_cards"]
        if cards is None:
            raise UpstreamRejected(f"could not read the reset cards: {self.errors.get('reset_cards', 'unknown error')}")
        if not any(card["id"] == grant_id for card in cards):
            raise UnknownResetCard(f"the account has no reset card {grant_id!r}"
                                   + (f"; it has {', '.join(c['id'] for c in cards)}" if cards else "; it has none"))
        log.warning("Using Qwen reset card %s: it restores the weekly Agent limit only", grant_id)
        params = await self._params(transport)
        answer = await transport.fetch_entitlement(  # type: ignore[attr-defined]
            "POST", f"{RESET_URL}?{urlencode(params)}", {"grantId": grant_id}, token=token)
        failure: QwenError | None = None
        if answer.get("success") is False and answer.get("status") == 409:
            body = answer.get("body") if isinstance(answer.get("body"), Mapping) else {}
            if not (body.get("success") is True and not body.get("errMsg")):
                failure = ResetConflict(f"Qwen did not use reset card {grant_id} (HTTP 409"
                                        + (f": {_said(body)})" if _said(body) else ")"))
        else:
            try:
                unwrap(answer, "reset card")
            except QwenError as exc:
                failure = exc
        async with self._lock():
            await self._read(transport, token)
        if failure is not None:
            log.warning("Qwen reset card %s was not used: %s", grant_id, failure.message)
            raise failure
        log.warning("Used Qwen reset card %s; Agent limit now %s%% left", grant_id,
                    (self.parts.get("agent") or {}).get("remaining_percent"))
        return {"ok": True, "grant_id": grant_id, "note": AGENT_ONLY, "usage": self.summary()}

    # -- the chat limit ---------------------------------------------------------------

    def note_chat_limit(self, exc: QuotaExhausted) -> None:
        now, old = self._wall(), self.chat_limited
        if old is None or now >= old["until"] or old["recovers_at"] != exc.recovers_at:
            log.warning("%s", exc.message)
        since = old["since"] if old is not None and now < old["until"] else now
        self.chat_limited = {"since": since, "recovers_at": exc.recovers_at, "until": exc.recovers_at or now + _NO_RESET_SECONDS,
                             "next_probe": now + MODEL_PROBE_SECONDS, "message": exc.message, "details": exc.details}

    def note_chat_ok(self, before: dict[str, Any] | None) -> None:
        """A turn was answered: the limit is over, unless Qwen refused another one since this one was sent (``before``: what
        :attr:`chat_limited` was then)."""
        if self.chat_limited is not None and self.chat_limited is before:
            log.info("Qwen's chat limit is available again")
            self.chat_limited = None

    def chat_limit(self) -> QuotaExhausted | None:
        """The limit while it holds, for choosing an account: a look, never a probe. None too when the last refusal is
        :data:`MODEL_PROBE_SECONDS` old: a turn may then find out."""
        entry, now = self.chat_limited, self._wall()
        if entry is None or now >= entry["until"] or now >= entry["next_probe"]:
            return None
        return QuotaExhausted(entry["message"], recovers_at=entry["recovers_at"], details=entry["details"])

    def chat(self) -> dict[str, Any]:
        entry = self.chat_limited
        if entry is None or self._wall() >= entry["until"]:
            return {"exhausted": False, "recovers_at": None}
        return {"exhausted": True, "recovers_at": _iso(entry["recovers_at"])}

    # -- per-model limits -------------------------------------------------------------

    def note_model_limit(self, exc: ModelQuotaExhausted) -> None:
        """Qwen answered a turn with its limit for ``exc.model``: one WARNING, and later turns for it skip Qwen."""
        key = model_key(exc.model)
        if not key:
            return
        now = self._wall()
        old = self.model_limits.get(key)
        # A refused probe of the same limit is not news.
        say = log.info if old is not None and old["recovers_at"] == exc.recovers_at else log.warning
        say("Qwen's limit for %s is reached; %s; requests for it are not sent to Qwen (one every %g s is, to see "
            "whether it is back)", key,
            f"it is back at {_iso(exc.recovers_at)}" if exc.recovers_at else "Qwen did not say when it is back",
            MODEL_PROBE_SECONDS)
        same = old is not None and (old["recovers_at"] is None or now < old["recovers_at"])
        self.model_limits[key] = {"since": old["since"] if same else now, "recovers_at": exc.recovers_at, "seen_at": now,
                                  "next_probe": now + MODEL_PROBE_SECONDS, "said": exc.said, "message": exc.message}

    def note_model_ok(self, model: str | None, before: dict[str, Any] | None) -> None:
        """A turn on ``model`` was answered: its limit is over, unless Qwen refused another one since this one was sent
        (``before``: its entry in :attr:`model_limits` then)."""
        key = model_key(model)
        if before is not None and self.model_limits.get(key) is before:
            del self.model_limits[key]
            log.info("Qwen's limit for %s is over: it answered again", key)

    def model_limit(self, model: str | None) -> ModelQuotaExhausted | None:
        """The error to answer a turn for ``model`` with, without sending it, while its limit holds; None once the
        reset time passed, and once every :data:`MODEL_PROBE_SECONDS` (that turn is sent, as a probe)."""
        known = self.limit_of(model)
        entry = self.model_limits.get(model_key(model))
        if known is None and entry is not None:
            entry["next_probe"] = self._wall() + MODEL_PROBE_SECONDS
            log.info("Qwen's limit for %s: sending one turn to see whether it is back", model_key(model))
        return known

    def limit_of(self, model: str | None) -> ModelQuotaExhausted | None:
        """What :meth:`model_limit` would answer, without using up the probe: for choosing an account."""
        key = model_key(model)
        self._expire_models()
        entry = self.model_limits.get(key)
        if entry is None or self._wall() >= entry["next_probe"]:
            return None
        return ModelQuotaExhausted(f"{entry['message']}; not sent to Qwen", model=key, recovers_at=entry["recovers_at"],
                                   said=entry["said"])

    def _expire_models(self) -> None:
        now = self._wall()
        for key, entry in list(self.model_limits.items()):
            if entry["recovers_at"] is not None and now >= entry["recovers_at"]:
                del self.model_limits[key]
                log.info("Qwen's limit for %s should be back now", key)

    def models(self) -> list[dict[str, Any]]:
        """The ``models`` list of the usage block: each model whose limit Qwen reported and that is not back."""
        self._expire_models()
        return [{"model": key, "exhausted": True, "recovers_at": _iso(entry["recovers_at"]),
                 "seen_at": _iso(entry["seen_at"]), "message": entry["said"]}
                for key, entry in sorted(self.model_limits.items())]

    # -- the file-upload limit ----------------------------------------------------------

    def note_upload_limit(self, exc: UploadQuotaExhausted) -> None:
        """Qwen refused an upload for its daily limit: later turns skip the call. One WARNING per episode; the reset
        time comes in whole hours, so a refusal within an hour after it is still the same one."""
        now, old = self._wall(), self.upload
        if old is not None and now >= old["until"] + 3600:
            old = None
        say = log.warning if old is None else log.info
        say("Qwen's daily file-upload limit is reached; %s; until then large tool results and text files go into the prompt "
            "as text and other files of a new message are refused (one upload every %g s is tried, to see whether it is back)",
            f"it is back at about {_iso(exc.recovers_at)}" if exc.recovers_at else "Qwen did not say when it is back",
            MODEL_PROBE_SECONDS)
        self.upload = {"recovers_at": exc.recovers_at, "seen_at": now if old is None else old["seen_at"],
                       "until": exc.recovers_at or now + _NO_RESET_SECONDS, "next_probe": now + MODEL_PROBE_SECONDS,
                       "said": exc.said, "message": exc.message}

    def note_upload_ok(self, before: dict[str, Any] | None) -> None:
        """An upload was taken: the limit is over, unless another was refused since this one began (``before``: what
        :attr:`upload` was then)."""
        if self.upload is not None and self.upload is before:
            log.info("Qwen takes file uploads again")
            self.upload = None

    def upload_limit(self) -> UploadQuotaExhausted | None:
        """The error to answer an upload with, without asking Qwen, while the limit holds; None once its time passed,
        and once every :data:`MODEL_PROBE_SECONDS` (that upload is the probe)."""
        known, entry, now = self.limit_of_uploads(), self.upload, self._wall()
        if known is None and entry is not None and now < entry["until"]:
            entry["next_probe"] = now + MODEL_PROBE_SECONDS
            log.info("Qwen's file-upload limit: trying one upload to see whether it is back")
        return known

    def limit_of_uploads(self) -> UploadQuotaExhausted | None:
        """What :meth:`upload_limit` would answer, without using up the probe: for choosing an account."""
        entry, now = self.upload, self._wall()
        if entry is None or now >= entry["until"] or now >= entry["next_probe"]:
            return None
        return UploadQuotaExhausted(entry["message"], recovers_at=entry["recovers_at"], said=entry["said"])

    def uploads(self) -> dict[str, Any]:
        """The ``uploads`` object of the usage block."""
        entry = self.upload
        if entry is None or self._wall() >= entry["until"]:
            return {"exhausted": False, "recovers_at": None, "seen_at": None, "message": None}
        return {"exhausted": True, "recovers_at": _iso(entry["recovers_at"]), "seen_at": _iso(entry["seen_at"]),
                "message": entry["said"]}

    # -- output ---------------------------------------------------------------------

    def limits(self) -> list[tuple[str, str | None, float | None, float | None]]:
        """Every limit that holds: chat, model or upload, its model, since when it was met and when Qwen said it ends."""
        self._expire_models()
        found = []
        if self.chat_limited is not None and self.chat()["exhausted"]:
            found.append(("chat", None, self.chat_limited["since"], self.chat_limited["recovers_at"]))
        found += [("model", key, entry["since"], entry["recovers_at"]) for key, entry in sorted(self.model_limits.items())]
        if self.upload is not None and self.uploads()["exhausted"]:
            found.append(("upload", None, self.upload["seen_at"], self.upload["recovers_at"]))
        return found

    def summary(self, *, history: bool = True) -> dict[str, Any]:
        """``/v1/usage``: plan, agent, credits, reset_cards, chat, models, uploads, updated_at, errors
        (``history=False``: /health)."""
        parts = self.parts
        plan, agent = parts.get("plan"), parts.get("agent")
        credits_, ledger = parts.get("credits"), parts.get("credits_history")
        credits_out = None
        if credits_ is not None or ledger is not None:
            ledger = ledger or {}
            credits_out = {"total": ledger.get("total"), "subscription": ledger.get("subscription"),
                           "bonus": ledger.get("bonus"), "any_left": (credits_ or {}).get("any_left")}
            if history:
                credits_out["history"] = list(ledger.get("history") or [])
        return {
            "available": self.available,
            "plan": None if plan is None else {k: plan[k] for k in ("tier", "expires", "status")},
            "agent": None if agent is None else {k: agent[k] for k in ("remaining_percent", "resets_at", "low")},
            "credits": credits_out,
            "reset_cards": None if parts.get("reset_cards") is None else [dict(c) for c in parts["reset_cards"]],
            "chat": self.chat(),
            "models": self.models(),
            "uploads": self.uploads(),
            "updated_at": _iso(self.updated_at),
            "errors": dict(self.errors),
        }

    def health(self) -> dict[str, Any]:
        """``/health.usage``: :meth:`summary` without the credit history; never reads Qwen."""
        return self.summary(history=False)


USAGE = UsageState()
