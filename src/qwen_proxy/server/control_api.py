"""The dashboard's routes about the server itself: whether the page can restart it, and what a restart brings.

Public API: add_routes, may_restart.

The restart is the one of the app that runs the server (``restarting``, ``tray_process``); a server started otherwise says why
there is none. Which saved settings wait for it is what ``GET /ui/api/settings`` calls ``pending``.
"""

from __future__ import annotations

import logging
import os
import secrets
import sys
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request

from .. import ending, restarting
from ..errors import ConfigError, QwenError
from ..settings import (SETTINGS, SPECS_BY_KEY, Settings, SettingSpec, config_file_path, format_value, get_settings,
                        parse_value)
from ..tunnel import has_address
from ..wireguard import cut_off, interface, trusted
from . import eventlog

__all__ = ["add_routes", "may_restart"]

log = logging.getLogger("qwen_proxy.server")

ID = secrets.token_hex(8)  # of this start of the server
_WHY_NOT = {
    "not_allowed": "Only this computer or a trusted WireGuard peer can restart qwen-proxy.",
    "old_app": "The Qwen Proxy app is older than this server. Quit the app once and open it again; then this page can restart "
               "qwen-proxy.",
    "terminal": "qwen-proxy was started with a command, so it can only be restarted where that was done.",
    "no_app": "The Qwen Proxy app does not run this server, so nothing would start it again.",
}
_OPEN_THE_APP = " Started from the Qwen Proxy app, it can be restarted here."
_NOT_NOW = {
    "update": "The Qwen Proxy app is installing an update, which restarts qwen-proxy by itself.",
    "stopping": "qwen-proxy is already being stopped.",
    "busy": "The Qwen Proxy app is busy with something else. Try again in a moment.",
    "no_answer": "The Qwen Proxy app did not answer. Close its menu if it is open and try again, or choose Restart from its icon.",
    "other_start": "qwen-proxy was restarted since this page last looked.",
}


class NotRestarted(QwenError):
    http_status = 409
    error_type = "invalid_request_error"

    def __init__(self, code: str) -> None:
        super().__init__(_why_not(code) if code in _WHY_NOT else _NOT_NOW[code])
        self.code = code


class NotAllowed(NotRestarted):
    http_status = 403


def may_restart(request: Request) -> bool:
    """Who may restart the server and acknowledge what was put back. The whole rule is here."""
    from .app import _trusted_caller

    return _trusted_caller(request, reads=request.method in ("GET", "HEAD"))


def _why_not(code: str) -> str:
    return _WHY_NOT[code] + (_OPEN_THE_APP if code == "terminal" and sys.platform in ("darwin", "win32") else "")


def _obstacle(request: Request) -> str | None:
    if not may_restart(request):
        return "not_allowed"
    if restarting.APP.listens:
        return None
    if restarting.APP.started and not restarting.APP.gone:
        return "old_app"
    return "terminal" if ending.serving() and not restarting.APP.gone else "no_app"


def _waiting(settings: Settings) -> list[tuple[SettingSpec, str, str | None]]:
    """The settings a restart brings in: the spec, ``pending`` as the settings page has it, and what config.env holds. One that
    a flag, the environment or a .env file sets does not change with a restart."""
    from ..settings_store import stored_values
    from .dashboard import UNUSED, _pending

    stored = stored_values(settings.config_path or config_file_path())
    rows = [(spec, _pending(spec, settings, stored), stored.get(spec.key)) for spec in SETTINGS
            if spec.key not in UNUSED and settings.winning_source(spec.key) not in ("flag", "env", ".env")]
    return [(spec, pending, raw) for spec, pending, raw in rows if pending is not None]


def _runs_on(spec: SettingSpec, settings: Settings) -> str | None:
    """What config.env holds when the next start is to be as this one."""
    return format_value(spec, settings.get(spec.key)) if settings.source_of(spec.key) == "config" else None


def _after(request: Request, settings: Settings, waiting: Sequence[tuple[SettingSpec, str, str | None]]) -> dict[str, Any]:
    """Where this caller finds the dashboard after a restart. A saved value that cannot be read counts for nothing: it is put
    back."""
    saved = {spec.key: raw for spec, _, raw in waiting}

    def value(key: str) -> Any:
        spec, now = SPECS_BY_KEY[key], settings.get(key)
        if key not in saved:
            return now
        if not (saved[key] or "").strip():
            return spec.default_value()
        try:
            return parse_value(spec, saved[key] or "")
        except ConfigError:
            return now

    here = urlsplit(f"http://{request.headers.get('host', '')}")
    host, port, missing = here.hostname or "127.0.0.1", value("QWEN_PORT"), ""
    if not value("QWEN_PROXY_UI"):
        return {"url": None, "moves": True, "message": "The saved settings switch the dashboard off (QWEN_PROXY_UI), so this "
                                                       "page does not come back after a restart."}
    if trusted(request.scope, settings):
        try:
            tunnel = interface(value("QWEN_PROXY_WIREGUARD"))
        except ValueError:
            tunnel = interface(settings.wireguard)
        if tunnel is None:
            return {"url": None, "moves": True, "message": "The saved settings switch the WireGuard address off, so this device "
                                                           "cannot open the dashboard after a restart."}
        if warning := cut_off(request.scope, tunnel):
            return {"url": None, "moves": True, "message": warning}
        host = str(tunnel.ip)
        if host != here.hostname and not has_address(host):  # tray_process._cut_off
            missing = f" This computer does not have that address now; if it is still missing then, {here.hostname} is kept."
    elif "QWEN_HOST" in saved:
        host = value("QWEN_HOST")
    # The app hands the port over in the environment: 0 there means a new one each time.
    if port == 0 or ("QWEN_PORT" not in saved and os.environ.get("QWEN_PORT", "").strip() == "0"):
        return {"url": None, "moves": True, "message": "The system picks a new port at each start (QWEN_PORT is 0). After a "
                                                       "restart, open the dashboard from the Qwen Proxy app."}
    url = f"http://{f'[{host}]' if ':' in host else host}:{port}/ui"
    moves = (host, port) != (here.hostname, here.port or 80)
    return {"url": url, "moves": moves,
            "message": f"After a restart the dashboard is at {url}. This page cannot go there by itself.{missing}" if moves else None}


def _label(spec: SettingSpec) -> str:
    from .dashboard import _label

    return spec.label or _label(spec.key)


def _signing_in(request: Request) -> list[str]:
    """Whose sign-in a restart would end; none for a viewer who may not use the accounts."""
    from ..code.login_flow import LOGIN
    from ..signin import SIGNINS
    from .app import _trusted_caller

    if not _trusted_caller(request, reads=request.method in ("GET", "HEAD")):
        return []
    return [*(["Qwen Code"] if LOGIN.snapshot()["state"] == "pending" else []), *SIGNINS.labels()]


def _body_of(request: Request) -> dict[str, Any]:
    settings = get_settings()
    waiting = _waiting(settings)
    obstacle = _obstacle(request)
    return {
        "id": ID,
        "restart": {"possible": obstacle is None, "reason": obstacle, "message": obstacle and _why_not(obstacle),
                    "under_way": restarting.APP.restarting},
        "running_requests": eventlog.REQUESTS.running,
        "signing_in": _signing_in(request),
        "waiting": [{"key": spec.key, "label": _label(spec), "secret": spec.is_secret, "pending": pending}
                    for spec, pending, _ in waiting],
        "after": None if obstacle == "not_allowed" else _after(request, settings, waiting),
        "put_back": [{**note, "label": _label(SPECS_BY_KEY[note["key"]]), "secret": SPECS_BY_KEY[note["key"]].is_secret}
                     for note in restarting.notes()],
    }


def add_routes(router: APIRouter, writes: Sequence[Any]) -> None:
    from . import desktop_api
    from .dashboard import _body

    desktop_api.add_routes(router, writes)

    @router.get("/ui/api/control")
    async def control(request: Request) -> dict[str, Any]:
        return _body_of(request)

    @router.post("/ui/api/control/restart", dependencies=list(writes), status_code=202)
    async def restart(request: Request) -> dict[str, Any]:
        obstacle = _obstacle(request)
        if obstacle is not None:
            raise (NotAllowed if obstacle == "not_allowed" else NotRestarted)(obstacle)
        # A page that has not noticed the last restart would otherwise restart the new server.
        if (await _body(request)).get("id") != ID:
            raise NotRestarted("other_start")
        if eventlog.stopping() and not restarting.APP.restarting:
            raise NotRestarted("stopping")
        settings = get_settings()
        waiting = _waiting(settings)
        log.warning("dashboard: asked the app for a restart (%d requests running, %d settings waiting)",
                    eventlog.REQUESTS.running, len(waiting))
        answer = await restarting.APP.restart({spec.key: (_runs_on(spec, settings), raw) for spec, _, raw in waiting})
        if answer != restarting.RESTARTING:
            code = answer or _obstacle(request) or "no_answer"
            log.warning("dashboard: no restart (%s)", code)
            raise NotRestarted(code)
        return {"id": ID, "after": _after(request, settings, waiting)}

    @router.post("/ui/api/control/put-back/seen", dependencies=list(writes))
    async def seen(request: Request) -> dict[str, Any]:
        if not may_restart(request):
            raise NotAllowed("not_allowed")
        restarting.forget_notes()
        return _body_of(request)
