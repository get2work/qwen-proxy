"""Qwen API keys, token choice and refresh (spec §2.9).

An API key is a Qwen access token (JWT, ~15 min) plus, optionally, its refresh
token (~30 days, not rotated). Accepted forms: ``base64(access|refresh)``,
``access|refresh`` or a bare JWT, each optionally prefixed with ``Bearer ``.

Public API: parse_api_key, looks_like_api_key, jwt_expiry, account_id, KeyStore, KEYS, pick_key.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .contracts import TokenPair
from .errors import AuthError, KeyExpired

if TYPE_CHECKING:
    from .contracts import Transport
    from .settings import Settings

__all__ = [
    "REFRESH_MARGIN",
    "parse_api_key",
    "looks_like_api_key",
    "jwt_expiry",
    "account_id",
    "KeyStore",
    "KEYS",
    "pick_key",
]

log = logging.getLogger(__name__)

REFRESH_MARGIN = 120.0
"""Seconds before the JWT ``exp`` at which the access token is refreshed."""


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
    lock: asyncio.Lock | None = None
    loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)

    def get_lock(self) -> asyncio.Lock:
        # asyncio.Lock binds to the loop that first uses it; a new loop gets a new lock.
        loop = asyncio.get_running_loop()
        if self.lock is None or self.loop is not loop:
            self.lock, self.loop = asyncio.Lock(), loop
        return self.lock


class KeyStore:
    """In-memory token pairs per API key: an LRU of ``max_keys``, refreshed on demand.

    The access token is refreshed :data:`REFRESH_MARGIN` seconds before it expires,
    or when ``force_refresh`` is set (after a 401). Refreshes of one key are
    serialised, and a refresh is skipped when another caller already replaced the
    stale token. Pairs are never written to disk.
    """

    def __init__(self, max_keys: int = 32, *, clock: Callable[[], float] = time.time) -> None:
        self.max_keys = max_keys
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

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

    def _expiring(self, pair: TokenPair) -> bool:
        exp = jwt_expiry(pair.access)
        return exp is not None and exp - self._clock() <= REFRESH_MARGIN

    async def access_token(self, key: str, transport: Transport, *, force_refresh: bool = False) -> TokenPair:
        """The current pair for ``key``, refreshed through ``transport`` when due.

        Raises AuthError for a key that does not parse, and KeyExpired when a
        forced refresh is impossible (no refresh token) or the refresh is refused.
        """
        key = _strip_bearer(key)
        entry = self._entry(key)
        seen = entry.pair
        if not force_refresh and not self._expiring(seen):
            return seen
        async with entry.get_lock():
            current = entry.pair
            if current.access != seen.access:
                return current
            if current.refresh is None:
                if force_refresh:
                    raise KeyExpired("the API key has no refresh token; fetch a new key with the bookmarklet")
                return current
            fresh = await transport.refresh_tokens(current.refresh)
            # The refresh token is not rotated, so an answer without one keeps ours.
            entry.pair = TokenPair(fresh.access, fresh.refresh or current.refresh)
            log.info("refreshed the Qwen access token for key ...%s", key[-6:])
            return entry.pair


KEYS = KeyStore()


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
    if body_token and body_token.strip():
        return _strip_bearer(body_token)
    for header in (auth_header, api_key_header):
        if header and looks_like_api_key(header):
            return _strip_bearer(header)
    configured = settings.effective_api_key
    return configured.strip() if configured and configured.strip() else None
