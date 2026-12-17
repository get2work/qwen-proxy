"""The ``bx-umidtoken`` header, fetched from Alibaba's UM collector (spec §2.1).

The token comes from a JS blob at :data:`MidToken.URL` and is reused for
``max_uses`` requests before being fetched again. The fetch happens once even
when many requests ask at the same time: the first caller holds the lock and the
others get its result.

Public API: MidToken.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..errors import TransportError

if TYPE_CHECKING:  # pragma: no cover - typing only
    import aiohttp

__all__ = ["MidToken"]


class MidToken:
    """A cached ``bx-umidtoken``. One instance per transport."""

    URL = "https://sg-wum.alibaba.com/w/wu.json"
    HEADER = "bx-umidtoken"
    PATTERN = re.compile(r"(?:umx\.wu|__fycb)\('([^']+)'\)")
    ATTEMPTS = 2
    RETRY_DELAY = 1.0

    def __init__(
        self,
        session_factory: Callable[[], "aiohttp.ClientSession"] | None = None,
        *,
        max_uses: int = 100,
    ) -> None:
        self._session_factory = session_factory
        self._max_uses = max_uses
        self._token: str | None = None
        self._uses = 0
        self._lock = asyncio.Lock()

    @property
    def uses(self) -> int:
        """How many times the current token has been handed out."""
        return self._uses

    async def get(self) -> str:
        """The current token, fetching a new one when there is none or it is spent."""
        async with self._lock:
            if self._token is not None and self._uses < self._max_uses:
                self._uses += 1
                return self._token
            token = await self._fetch()
            self._token = token
            self._uses = 1
            return token

    async def attach(self, headers: dict[str, str]) -> dict[str, str]:
        """Add the token to ``headers`` in place; leave them alone if it cannot be fetched.

        The token is one WAF signal among several, so a dead collector must not
        fail the request it was meant to help.
        """
        try:
            headers[self.HEADER] = await self.get()
        except TransportError:
            pass
        return headers

    async def _fetch(self) -> str:
        last = ""
        for attempt in range(self.ATTEMPTS):
            if attempt:
                await asyncio.sleep(self.RETRY_DELAY)
            try:
                text = await self._download()
            except Exception as exc:  # any transport failure is worth one more try
                last = f"{type(exc).__name__}: {exc}"
                continue
            match = self.PATTERN.search(text)
            if match:
                return match.group(1)
            last = "no token in the response"
        raise TransportError(f"could not fetch {self.HEADER} ({last})")

    async def _download(self) -> str:
        session_factory = self._session_factory
        if session_factory is None:
            import aiohttp

            session_factory = aiohttp.ClientSession
        async with session_factory() as session:
            async with session.get(self.URL) as response:
                return await response.text()
