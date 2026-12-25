"""Whether captchas and blocks may still send turns to another account (``QWEN_PROXY_ROTATE_CAPTCHA``, the ``block`` event).

Public API: Breaker, BREAKER.

Two accounts that meet one within :data:`WINDOW` seconds have their computer or network in common: another account would only
be the third. Such moves then stop for :data:`HOLD` seconds, for every group. Moves because of limits go on. A captcha that
the person solved does not count. Kept in memory: a restart forgets it, and a second proxy does not know of it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

__all__ = ["Breaker", "BREAKER"]

log = logging.getLogger(__name__)

WINDOW = 600.0
HOLD = 600.0


class Breaker:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self.clear()

    def clear(self) -> None:
        self._met: dict[tuple[str, str], float] = {}  # (account id, captcha or block) -> when it last met one
        self.until: float | None = None
        self.accounts: list[str] = []

    @property
    def open(self) -> bool:
        return self.until is not None and self._clock() < self.until

    def note(self, account: str, what: str = "block") -> None:
        """``account`` met a ``captcha`` that needs a person, or a ``block``."""
        now = self._clock()
        self._met = {met: at for met, at in self._met.items() if now - at < WINDOW} | {(account, what): now}
        accounts = sorted({a for a, _ in self._met})
        if len(accounts) < 2 or self.open:
            return
        self.until, self.accounts = now + HOLD, accounts
        if _in_use():
            log.warning("accounts %s met a captcha or a block within %g min: it is probably this computer or its network. For "
                        "%g min no turn goes to another account because of one; limits still move turns",
                        ", ".join(self.accounts), WINDOW / 60, HOLD / 60)

    def solved(self, account: str) -> None:
        """The captcha of ``account`` is gone. What it stopped with another one stays stopped."""
        self._met.pop((account, "captcha"), None)

    def health(self) -> dict[str, Any]:
        return {"open": self.open, "until": self.until if self.open else None, "accounts": self.accounts if self.open else []}


def _in_use() -> bool:
    from .rotation import CAPTCHA, current_rules, moving_groups

    rules = current_rules()
    return (rules.leaves(CAPTCHA) or rules.leaves("block")) and bool(moving_groups())


BREAKER = Breaker()
