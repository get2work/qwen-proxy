"""Which account a captcha button of the dashboard is for.

Public API: named, in_use.
"""

from __future__ import annotations

from fastapi import Request

from ..account_runtime import RUNTIMES, not_for_this_caller
from ..accounts import DEFAULT, load
from ..contracts import ChatBackend
from ..errors import ConfigError, InvalidRequest

__all__ = ["named", "in_use"]


async def named(request: Request) -> str | None:
    """The added account the page names, None for the default one. A caller that is not shown the added accounts in the
    status is refused, whether there is such an account or not."""
    from .app import _json_body, _trusted_caller

    account = (await _json_body(request)).get("account") if await request.body() else None
    if account is None or account == DEFAULT:
        return None
    if not isinstance(account, str):
        raise InvalidRequest("account must be the id of an account")
    if not _trusted_caller(request):
        raise not_for_this_caller()
    return account


def in_use(account: str) -> ChatBackend | None:
    """The added account's client when a request has used it: nothing is made or started for a click. None for an account
    that was removed meanwhile; a file that cannot be read now removes none."""
    try:
        if all(config.id != account for config in load().browser):
            return None
    except ConfigError:
        pass
    web = RUNTIMES._web.get(account)
    return web.client() if web is not None and web.started else None
