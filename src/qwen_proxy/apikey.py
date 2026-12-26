"""Qwen API keys, token choice and refresh (spec §2.9).

An API key is a Qwen access token (JWT, ~15 min) plus, optionally, its refresh
token (~30 days, not rotated). Accepted forms: ``base64(access|refresh)``,
``access|refresh`` or a bare JWT, each optionally prefixed with ``Bearer ``.

Public API: parse_api_key, looks_like_api_key, jwt_expiry, account_id, refusal_details, refusal_text,
KeyStore, KEYS, request_key, pick_key, default_login.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextvars
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .contracts import TokenPair
from .errors import AuthError, KeyExpired, KeyRevoked

if TYPE_CHECKING:
    from .contracts import Transport
    from .settings import Settings

__all__ = [
    "REFRESH_MARGIN",
    "EARLY_REFRESH",
    "parse_api_key",
    "looks_like_api_key",
    "jwt_expiry",
    "account_id",
    "refusal_details",
    "refusal_text",
    "KeyStore",
    "KEYS",
    "request_key",
    "pick_key",
    "default_login",
]

log = logging.getLogger(__name__)

REFRESH_MARGIN = 120.0
"""Seconds before the JWT ``exp`` at which a request waits for the access token to be refreshed."""
EARLY_REFRESH = 2 * REFRESH_MARGIN
"""Seconds before the JWT ``exp`` from which it is refreshed in the background, so a request finds a fresh one."""
_REVOKED = re.compile(r"revok", re.IGNORECASE)


def refusal_details(answer: object) -> dict[str, str] | None:
    """Qwen's own ``{code, details}`` from a refused refresh answer (``data`` or ``error``), or None."""
    if not isinstance(answer, dict):
        return None
    for part in (answer.get("data"), answer.get("error")):
        if isinstance(part, dict) and (part.get("code") or part.get("details") or part.get("message")):
            return {"code": str(part.get("code") or ""), "details": str(part.get("details") or part.get("message") or "")}
    return None


def refusal_text(details: dict[str, str] | None) -> str:
    """``": Unauthorized: Token is revoked..."`` for a KeyExpired message, or ``""``."""
    if not details:
        return ""
    return ": " + ": ".join(part[:200] for part in (details["code"], details["details"]) if part)


def _strip_bearer(value: str) -> str:
    value = value.strip()
    if value[:7].lower() == "bearer ":
        value = value[7:].strip()
    return value


def _is_jwt(token: str) -> bool:
    parts = token.split(".")
    return token.startswith("eyJ") and len(parts) == 3 and all(parts)


def _b64decode(text: str) -> bytes | None:
    # Tolerate the url-safe alphabet and missing padding.
    text = text.replace("-", "+").replace("_", "/")
    text += "=" * (-len(text) % 4)
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def _split_pair(text: str) -> TokenPair | None:
    access, _, refresh = text.partition("|")
    access, refresh = access.strip(), refresh.strip()
    if not _is_jwt(access):
        return None
    return TokenPair(access, refresh or None)


def parse_api_key(value: str) -> TokenPair | None:
    """Decode any accepted key form into a pair; None if the access part is not a JWT."""
    if not value:
        return None
    text = _strip_bearer(value)
    if "|" in text or _is_jwt(text):
        return _split_pair(text)
    raw = _b64decode(text)
    if raw is None:
        return None
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return _split_pair(decoded)


def looks_like_api_key(value: str | None) -> bool:
    """True if ``value`` is a Qwen key (its access part is a JWT), so placeholders like ``sk-...`` are not."""
    return bool(value) and parse_api_key(value) is not None  # type: ignore[arg-type]


def jwt_expiry(token: str) -> float | None:
    """The ``exp`` claim of a JWT as a Unix time (signature not verified), or None."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    raw = _b64decode(parts[1])
    if raw is None:
        return None
    try:
        claims = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp)


def account_id(key: str) -> str:
    """A stable id for the login behind ``key``: sha256 hex of the key (``Bearer `` and spaces ignored)."""
    return hashlib.sha256(_strip_bearer(key).encode("utf-8")).hexdigest()


@dataclass
class _Entry:
    pair: TokenPair
    previous: str | None = None  # the access token before it: a request that began with it can still be running
    revoked: str | None = None  # why Qwen refused the refresh token; it is not asked again
    lock: asyncio.Lock | None = None
    loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)
    ahead: asyncio.Future[None] | None = field(default=None, repr=False)  # the background refresh
    ahead_failed: str | None = field(default=None, repr=False)  # the access token it failed for: not tried again

    def get_lock(self) -> asyncio.Lock:
        # asyncio.Lock binds to the loop that first uses it; a new loop gets a new lock.
        loop = asyncio.get_running_loop()
        if self.lock is None or self.loop is not loop:
            self.lock, self.loop = asyncio.Lock(), loop
        return self.lock


class KeyStore:
    """In-memory token pairs per API key: an LRU of ``max_keys``, refreshed on demand.

    The access token is refreshed in the background from :data:`EARLY_REFRESH` seconds
    before it expires (once per access token), and by the request itself from
    :data:`REFRESH_MARGIN` seconds, or when ``force_refresh`` is set (after a 401).
    Refreshes of one key are serialised, and a refresh is skipped when another caller
    already replaced the stale token. Pairs are never written to disk.
    """

    def __init__(self, max_keys: int = 32, *, clock: Callable[[], float] = time.time) -> None:
        self.max_keys = max_keys
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._background: set[asyncio.Future[None]] = set()

    def __len__(self) -> int:
        return len(self._entries)

    async def close(self) -> None:
        """Stop the background refreshes of this event loop (shutdown)."""
        loop = asyncio.get_running_loop()
        tasks = [t for t in self._background if t.get_loop() is loop and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _entry(self, key: str) -> _Entry:
        entry = self._entries.get(key)
        if entry is None:
            pair = parse_api_key(key)
            if pair is None:
                raise AuthError("not a Qwen API key: expected base64(access|refresh), access|refresh or a JWT")
            entry = self._entries[key] = _Entry(pair)
            while len(self._entries) > self.max_keys:
                self._entries.popitem(last=False)
        else:
            self._entries.move_to_end(key)
        return entry

    def holds(self, key: str, access: str) -> bool:
        """Whether ``access`` is the access token of ``key``, or the one just before it."""
        entry = self._entries.get(_strip_bearer(key))
        return entry is not None and access in (entry.pair.access, entry.previous)

    def _expiring(self, pair: TokenPair, margin: float = REFRESH_MARGIN) -> bool:
        exp = jwt_expiry(pair.access)
        return exp is not None and exp - self._clock() <= margin

    async def access_token(self, key: str, transport: Transport, *, force_refresh: bool = False, ahead: bool = True) -> TokenPair:
        """The current pair for ``key``, refreshed through ``transport`` when due.

        Raises AuthError for a key that does not parse, and KeyExpired when a
        forced refresh is impossible (no refresh token) or the refresh is refused;
        KeyRevoked (logged once) when Qwen refuses a refresh token that has not expired.
        """
        key = _strip_bearer(key)
        entry = self._entry(key)
        seen = entry.pair
        if not force_refresh and not self._expiring(seen):
            if ahead and self._expiring(seen, EARLY_REFRESH):
                self._refresh_later(key, entry, transport)
            return seen
        return await self._refresh(key, entry, seen, transport, force_refresh)

    def _refresh_later(self, key: str, entry: _Entry, transport: Transport) -> None:
        seen = entry.pair
        if seen.refresh is None or entry.revoked or entry.ahead_failed == seen.access:
            return
        running = entry.ahead
        if running is not None and not running.done() and running.get_loop() is asyncio.get_running_loop():
            return
        # An empty context: the request that started it may be over, and its timing and record are not this task's.
        task = entry.ahead = contextvars.Context().run(
            asyncio.ensure_future, self._refresh_ahead(key, entry, seen, transport))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _refresh_ahead(self, key: str, entry: _Entry, seen: TokenPair, transport: Transport) -> None:
        try:
            await self._refresh(key, entry, seen, transport, False)
        except Exception as exc:  # the request at REFRESH_MARGIN tries again and reports what fails
            entry.ahead_failed = seen.access
            log.warning("could not refresh the Qwen access token for key ...%s ahead of time (%s, status %s); "
                        "retrying when it is due", key[-6:], type(exc).__name__, getattr(exc, "status", None))

    async def _refresh(self, key: str, entry: _Entry, seen: TokenPair, transport: Transport,
                       force_refresh: bool) -> TokenPair:
        async with entry.get_lock():
            current = entry.pair
            if current.access != seen.access:
                return current
            if current.refresh is None:
                if force_refresh:
                    raise KeyExpired("the API key has no refresh token; fetch a new key with the bookmarklet")
                return current
            if entry.revoked:
                raise KeyRevoked(entry.revoked)
            try:
                fresh = await transport.refresh_tokens(current.refresh)
            except KeyExpired as exc:
                raise self._refused(key, entry, exc) from exc
            # The refresh token is not rotated, so an answer without one keeps ours.
            entry.previous, entry.pair = current.access, TokenPair(fresh.access, fresh.refresh or current.refresh)
            log.info("refreshed the Qwen access token for key ...%s", key[-6:])
            return entry.pair

    def _refused(self, key: str, entry: _Entry, exc: KeyExpired) -> KeyExpired:
        """Name why Qwen refused the refresh token: expired by date, or revoked."""
        exp = jwt_expiry(entry.pair.refresh or "")
        if exp is not None and exp <= self._clock():
            when = time.strftime("%Y-%m-%d", time.localtime(exp))
            return KeyExpired(f"the API key's refresh token expired on {when}; copy a new key with the bookmarklet",
                              status=exc.status, details=exc.message)
        said = exc.details if isinstance(exc.details, dict) else None
        if said is not None:
            # Qwen said why. Seen live: HTTP 200 {success:false, data:{code:"Unauthorized",
            # details:"Token is revoked, please login again."}}
            if not _REVOKED.search(f"{said.get('code', '')} {said.get('details', '')}"):
                return exc
        elif exc.status not in (200, 401, 403):
            return exc  # no answer about the key itself (e.g. HTTP 500)
        entry.revoked = (
            "Qwen revoked the refresh token of this API key; it does that when the browser session the key "
            "was copied from renews its login or logs out. Copy a new key with the bookmarklet, or use "
            "browser mode (QWEN_BROWSER=1)"
        )
        log.warning("%s (key ...%s)", entry.revoked, key[-6:])
        return KeyRevoked(entry.revoked, status=exc.status, details=said or exc.message)


KEYS = KeyStore()


def request_key(body_token: str | None, auth_header: str | None, api_key_header: str | None) -> str | None:
    """The key a request brings itself: body ``token`` > a Qwen-looking ``Authorization``/``x-api-key``."""
    if body_token and body_token.strip():
        return _strip_bearer(body_token)
    for header in (auth_header, api_key_header):
        if header and looks_like_api_key(header):
            return _strip_bearer(header)
    return None


def pick_key(
    body_token: str | None,
    auth_header: str | None,
    api_key_header: str | None,
    settings: Settings,
) -> str | None:
    """The key for one request: body ``token`` > a Qwen-looking ``Authorization``/``x-api-key`` > settings.

    Headers that do not look like a Qwen key (``sk-...``, ``qwen-proxy``) are ignored,
    since OpenAI clients insist on sending something. None means the browser's own login.
    """
    key = request_key(body_token, auth_header, api_key_header)
    if key is not None:
        return key
    configured = settings.effective_api_key
    return configured.strip() if configured and configured.strip() else None


def default_login(settings: Settings) -> tuple[str | None, str | None]:
    """(account id, API key) of the login used without a per-request key; (None, None) = the browser's."""
    key = (settings.effective_api_key or "").strip() or None
    return (account_id(key) if key else None), key
