"""Error hierarchy shared by every lane, and its mapping to OpenAI-style HTTP errors.

Raise the most specific class. The server turns any exception into a response
with :func:`classify`; the body is always ``{"error": {"message", "type", "code"}}``.

| Exception             | HTTP | type                  | code                     |
|-----------------------|------|-----------------------|--------------------------|
| InvalidRequest        | 400  | invalid_request_error | invalid_request          |
| UnsupportedMediaType  | 415  | invalid_request_error | unsupported_media_type   |
| ProjectError (+subs)  | 400  | invalid_request_error | project_error / ...      |
| UnknownAccount, UnknownGroup | 400 | invalid_request_error | unknown_account / unknown_group |
| AccountNotSignedIn    | 401  | authentication_error  | account_not_signed_in    |
| AccountDisabled, AccountForbidden | 403 | invalid_request_error | account_disabled / account_forbidden |
| AccountConflict, WrongLogin | 409 | invalid_request_error | account_conflict / account_wrong_login |
| AccountsUnreadable    | 503  | server_error          | accounts_unreadable      |
| LoginUnchecked        | 503  | server_error          | account_login_unchecked  |
| AuthError, KeyExpired | 401  | authentication_error  | invalid_api_key          |
| KeyRevoked            | 401  | authentication_error  | key_revoked              |
| ModelUnavailable      | 404  | invalid_request_error | model_not_found          |
| RateLimited           | 429  | rate_limit_error      | rate_limit_exceeded      |
| QuotaExhausted        | 429  | rate_limit_error      | quota_exhausted (+ recovers_at) |
| ModelQuotaExhausted   | 429  | rate_limit_error      | model_quota_exhausted (+ model, recovers_at) |
| UploadQuotaExhausted  | 429  | rate_limit_error      | upload_quota_exhausted (+ recovers_at) |
| CaptchaRequired       | 503  | server_error          | captcha_required         |
| QwenBlocked           | 503  | server_error          | qwen_blocked (Retry-After; + scope, retry_after, retry_at) |
| UpstreamTimeout (+UpstreamStalled), TimeoutError | 504 | server_error | upstream_timeout |
| other QwenError, ConnectionError, aiohttp errors | 502 | server_error | upstream_error |
| anything else (a bug) | 500  | server_error          | internal_error           |
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "QwenError",
    "InvalidRequest",
    "UnsupportedMediaType",
    "AuthError",
    "KeyExpired",
    "KeyRevoked",
    "RateLimited",
    "QuotaExhausted",
    "ModelQuotaExhausted",
    "UploadQuotaExhausted",
    "ModelUnavailable",
    "CaptchaRequired",
    "QwenBlocked",
    "UpstreamTimeout",
    "UpstreamStalled",
    "UpstreamRejected",
    "WafBlocked",
    "EmptyReply",
    "TransportError",
    "ConnectionLost",
    "ProjectError",
    "ProjectNotFound",
    "ProjectLimitReached",
    "ProjectRoutingDisabled",
    "AccountError",
    "UnknownAccount",
    "UnknownGroup",
    "AccountDisabled",
    "AccountForbidden",
    "AccountConflict",
    "WrongLogin",
    "SameLogin",
    "AccountNotSignedIn",
    "ChromeNotRunning",
    "LoginUnchecked",
    "ConversationTooLong",
    "AccountsUnreadable",
    "ConfigError",
    "BindError",
    "ErrorInfo",
    "classify",
]


class QwenError(Exception):
    """Base for every expected failure. Unclassified subclasses map to 502 upstream_error.

    ``status`` is the upstream HTTP status when there was one; ``details`` is
    free-form context for logs (never sent to clients). ``usable_at`` (epoch s) is when an
    account of a group is back, set when all of them are limited (``rotation``). ``posted`` False: a turn failed
    before anything of it was posted. ``taken`` False: a captcha or a block stopped the post, and Qwen does not have the turn.
    ``said``: what a verdict over several accounts says after this account's name, when it is no limit.
    """

    http_status: int = 502
    error_type: str = "server_error"
    code: str = "upstream_error"
    usable_at: float | None = None
    posted = True
    taken = True
    said: str | None = None

    def __init__(self, message: str = "", *, status: int | None = None, details: Any = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.details = details


class InvalidRequest(QwenError):
    """The client's request is malformed (bad field, n != 1, missing prompt...)."""

    http_status = 400
    error_type = "invalid_request_error"
    code = "invalid_request"


class UnsupportedMediaType(InvalidRequest):
    """A JSON endpoint got a body that is not declared ``application/json``."""

    http_status = 415
    code = "unsupported_media_type"


class AuthError(QwenError):
    """Qwen answered 401, or the API key is unusable."""

    http_status = 401
    error_type = "authentication_error"
    code = "invalid_api_key"


class KeyExpired(AuthError):
    """The refresh token was refused; the user must fetch a new key (bookmarklet)."""


class KeyRevoked(KeyExpired):
    """Qwen refused an API key's refresh token that has not expired: it was revoked."""

    code = "key_revoked"


class RateLimited(QwenError):
    """Qwen answered 429."""

    http_status = 429
    error_type = "rate_limit_error"
    code = "rate_limit_exceeded"


class QuotaExhausted(RateLimited):
    """Qwen's chat limit of the account is used up (``quota_exhausted``); ``recovers_at`` is epoch seconds or None.

    Account-wide: it is not sent again, and no backup model is tried.
    """

    code = "quota_exhausted"

    def __init__(self, message: str = "", *, recovers_at: float | None = None, status: int | None = None,
                 details: Any = None):
        super().__init__(message, status=status, details=details)
        self.recovers_at = recovers_at


class ModelQuotaExhausted(RateLimited):
    """Qwen's limit for ONE model is used up ("You've reached the limit for Qwen4-Max ..."); other models still answer,
    so a backup model may take the turn. ``model`` is the Qwen model id (set by the client, which knows it),
    ``recovers_at`` epoch seconds or None, ``said`` Qwen's text with the time filled in."""

    code = "model_quota_exhausted"

    def __init__(self, message: str = "", *, model: str | None = None, recovers_at: float | None = None,
                 said: str = "", status: int | None = None, details: Any = None):
        super().__init__(message, status=status, details=details)
        self.model = model
        self.recovers_at = recovers_at
        self.said = said


class UploadQuotaExhausted(RateLimited):
    """Qwen's daily file-upload limit of the account is used up; its chat may still answer. ``recovers_at`` is epoch
    seconds (Qwen gives whole hours, so it is approximate) or None, ``said`` Qwen's text.

    No backup model is tried: every model needs the same upload.
    """

    code = "upload_quota_exhausted"

    def __init__(self, message: str = "", *, recovers_at: float | None = None, said: str = "", status: int | None = None,
                 details: Any = None):
        super().__init__(message, status=status, details=details)
        self.recovers_at = recovers_at
        self.said = said


class ModelUnavailable(QwenError):
    """Qwen answered Not_Found for the model (guests get a reduced catalog)."""

    http_status = 404
    error_type = "invalid_request_error"
    code = "model_not_found"


class CaptchaRequired(QwenError):
    """A captcha is pending and was not solved by a human in time (or cannot be: headless)."""

    http_status = 503
    code = "captcha_required"


class QwenBlocked(CaptchaRequired):
    """Web session verification cooldown. ``retry_after`` is the seconds left when noticed;
    ``retry_at`` is the local deadline in epoch seconds when known, not an upstream reset time. ``sent`` False: the
    request it stopped never went out."""

    code = "qwen_blocked"
    sent = True

    def __init__(self, message: str = "", *, retry_after: float, retry_at: float | None = None,
                 clock: Callable[[], float] = time.time, status: int | None = None, details: Any = None):
        super().__init__(message, status=status, details=details)
        self.retry_after = retry_after
        self.retry_at = retry_at
        self._clock = clock

    def retry_seconds(self) -> int:
        # Checking whether the page changed or delivering a stream event can take time.
        remaining = self.retry_after if self.retry_at is None else self.retry_at - self._clock()
        return max(1, math.ceil(remaining))


class UpstreamTimeout(QwenError):
    """Qwen or the browser went silent past the idle limit."""

    http_status = 504
    code = "upstream_timeout"


class UpstreamStalled(UpstreamTimeout):
    """Qwen answered, then sent nothing usable for the reply past QWEN_PROXY_STALL_TIMEOUT (``stall.StallWatch``).

    ``seconds``: how long it had been silent. ``response_id``: Qwen's id of the stalled reply, when it named one.
    ``output``: part of the answer had already reached the caller, so the turn cannot be sent again.
    """

    def __init__(self, message: str = "", *, seconds: float = 0.0, response_id: str | None = None,
                 status: int | None = None, details: Any = None):
        super().__init__(message, status=status, details=details)
        self.seconds = seconds
        self.response_id = response_id
        self.output = False


class UpstreamRejected(QwenError):
    """Qwen refused the request before any output (HTTP 4xx or ``success:false``).

    Chat reuse falls back once to a new chat on this.
    """


class WafBlocked(QwenError):
    """The Aliyun WAF answered with an HTML/challenge body instead of JSON/SSE."""


class EmptyReply(QwenError):
    """The stream ended with no events at all (often a captcha in the browser window)."""


class TransportError(QwenError):
    """The transport itself failed (CDP, Chrome launch, socket)."""


class ConnectionLost(TransportError):
    """The DevTools websocket or HTTP connection died mid-operation."""


class ProjectError(QwenError):
    """Qwen Projects resolution failed. Always a 400; subclasses refine ``code``."""

    http_status = 400
    error_type = "invalid_request_error"
    code = "project_error"


class ProjectNotFound(ProjectError):
    code = "project_not_found"


class ProjectLimitReached(ProjectError):
    code = "project_limit_reached"


class ProjectRoutingDisabled(ProjectError):
    code = "project_routing_disabled"


class AccountError(QwenError):
    """The request cannot run on the account it names or belongs to. Never answered by another account instead."""

    http_status = 400
    error_type = "invalid_request_error"
    code = "account_error"


class UnknownAccount(AccountError):
    code = "unknown_account"


class UnknownGroup(AccountError):
    code = "unknown_group"


class AccountDisabled(AccountError):
    http_status = 403
    code = "account_disabled"


class AccountForbidden(AccountError):
    """A caller that is neither local nor a trusted WireGuard peer named an account."""

    http_status = 403
    code = "account_forbidden"


class AccountConflict(AccountError):
    """The request names one account or group and carries something of another (a chat, a project, an API key)."""

    http_status = 409
    code = "account_conflict"


class WrongLogin(AccountError):
    """The account's Chrome (or Qwen Code login) is signed in with another Qwen login than the account's. ``other``: the label
    of the account it was compared with, when that is not what it had itself before."""

    http_status = 409
    code = "account_wrong_login"

    def __init__(self, message: str = "", *, other: str | None = None) -> None:
        super().__init__(message)
        self.other = other


class SameLogin(WrongLogin):
    """...and it is the login of ``other``."""


class AccountNotSignedIn(AccountError, AuthError):
    http_status = 401
    error_type = "authentication_error"
    code = "account_not_signed_in"


class ChromeNotRunning(AccountError):
    """The account's Chrome does not run, and what was asked is not worth starting it (``browser.RUNNING_ONLY``)."""

    http_status = 503
    error_type = "server_error"


class LoginUnchecked(AccountError):
    """Qwen did not say whose login an added account's Chrome has. Not an AuthError: the sign-in may be fine."""

    http_status = 503
    error_type = "server_error"
    code = "account_login_unchecked"


class ConversationTooLong(AccountError):
    """The whole conversation is longer than the model of an account it would move to is sent."""


class AccountsUnreadable(AccountError):
    """accounts.json cannot be used, so nothing can be said about the account a request names. ``busy``: another program
    has it open right now, so asking again soon can work."""

    http_status = 503
    error_type = "server_error"
    code = "accounts_unreadable"
    busy = False


class ConfigError(Exception):
    """Bad configuration (settings value, mcp.json). Not an HTTP error; the CLI reports it."""


class BindError(ConfigError):
    """A listen address could not be bound; ``__cause__`` is the OSError. ``wireguard``: it is the second listener's."""

    def __init__(self, message: str, *, host: str, port: int, wireguard: bool = False):
        super().__init__(message)
        self.host = host
        self.port = port
        self.wireguard = wireguard


@dataclass(frozen=True)
class ErrorInfo:
    """What the server sends for an exception."""

    http_status: int
    error_type: str
    code: str
    message: str
    extra: Mapping[str, Any] | None = None  # more fields of the error object

    def body(self) -> dict[str, dict[str, Any]]:
        return {"error": {"message": self.message, "type": self.error_type, "code": self.code, **(self.extra or {})}}

    @property
    def is_bug(self) -> bool:
        return self.http_status == 500


def iso_time(epoch: float | None) -> str | None:
    """Epoch seconds as an ISO time in the local zone, or None."""
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone().isoformat(timespec="seconds")


def _is_aiohttp_error(exc: BaseException) -> bool:
    # Checked by module so this file does not import aiohttp.
    return any(cls.__module__.startswith("aiohttp") for cls in type(exc).__mro__)


def classify(exc: BaseException) -> ErrorInfo:
    """Map any exception to its HTTP status, OpenAI error type and code."""
    if isinstance(exc, QwenError):
        message = exc.message or exc.__class__.__name__
        extra = None
        if isinstance(exc, QwenBlocked):
            until = exc.retry_at
            if until is None:
                until = time.time() + max(0, exc.retry_after)
            else:
                message = "The proxy web session is in a local cooldown after a verification block; retry later"
            extra = {"scope": "proxy_web_session", "retry_after": exc.retry_seconds(),
                     "retry_at": datetime.fromtimestamp(until, timezone.utc).astimezone().isoformat()}
        elif isinstance(exc, ModelQuotaExhausted):
            extra = {"model": exc.model, "recovers_at": iso_time(exc.recovers_at)}
        elif isinstance(exc, (QuotaExhausted, UploadQuotaExhausted)):
            extra = {"recovers_at": iso_time(exc.recovers_at)}
        return ErrorInfo(exc.http_status, exc.error_type, exc.code, message, extra)
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return ErrorInfo(504, "server_error", "upstream_timeout", str(exc) or "upstream timed out")
    if isinstance(exc, ConnectionError) or _is_aiohttp_error(exc):
        return ErrorInfo(502, "server_error", "upstream_error", str(exc) or exc.__class__.__name__)
    return ErrorInfo(500, "server_error", "internal_error", "internal error: " + (str(exc) or exc.__class__.__name__))
