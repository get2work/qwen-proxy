"""Dashboard controls of the app that owns this server. No launcher, installer or arbitrary command here."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Request

from .. import ending, restarting, tray_desktop, tray_diagnostics
from ..errors import InvalidRequest, QwenError
from ..settings import get_settings
from . import control_api, eventlog

__all__ = ["add_routes"]

_WHY = {
    "not_allowed": "Only this computer or a trusted WireGuard peer can use the app controls.",
    "old_app": "Quit the Qwen Proxy app and open it again to use these controls.",
    "no_app": "Start this server from the Qwen Proxy app to use these controls.",
    "other_start": "The server restarted. Refresh the page first.",
    "busy": "The app is busy. Refresh its status in a moment.",
    "stopping": "The server is stopping.",
    "no_answer": "The app did not answer. Check the app before trying again.",
    "changed": "Launch at Login changed. Refresh its status first.",
    "login_failed": "Cannot confirm the change. Check the launcher and refresh Launch at Login.",
    "expired": "The offer expired or changed. Check for updates again.",
    "failed": "The app could not finish that action. Check its status.",
}


class Unavailable(QwenError):
    http_status = 409
    error_type = "invalid_request_error"

    def __init__(self, code: str):
        self.code = code if code in _WHY else "failed"
        super().__init__(_WHY[self.code])


def _obstacle(request: Request) -> str | None:
    if not control_api.may_restart(request) or "via" in request.headers or "x-forwarded" in request.headers:
        return "not_allowed"
    app = restarting.APP
    if app.gone or not (app.listens or app.started):
        return "no_app"
    if not app.desktop or not app.listens:
        return "old_app"
    return None


async def _status(request: Request, action: str = "status") -> dict[str, Any]:
    from .dashboard import Forbidden, _body

    problem = _obstacle(request)
    if problem and action != "status":
        if problem == "not_allowed":
            raise Forbidden(_WHY[problem])
        raise Unavailable(problem)
    body = {"id": control_api.ID, "available": not problem, "message": problem and _WHY[problem],
            "login": {"enabled": None, "revision": None, "message": None}, "update": {"message": "", "offer": None},
            "crash": None}
    if problem == "not_allowed":
        return body
    if not problem:
        fields = {} if action == "status" else await _body(request)
        if action != "status" and fields.pop("id", None) != control_api.ID:
            raise Unavailable("other_start")
        if not tray_desktop.valid(action, fields):
            raise InvalidRequest("Use the controls on the page and confirm the exact update before installing.")
        if eventlog.stopping():
            raise Unavailable("stopping")
        if action == "install":
            settings = get_settings()
            after = control_api._after(request, settings, control_api._waiting(settings))
        reply = await restarting.APP.command(action, fields)
        if not reply:
            raise Unavailable("no_answer")
        if "error" in reply:
            raise Unavailable(reply["error"])
        if action == "install":
            if reply.get("accepted") is not True:
                raise Unavailable("failed")
            return {"id": control_api.ID, "after": after}
        body.update(login=reply["login"], update=reply["update"])

    crash = []

    def read() -> bool:
        crash.append(tray_diagnostics.latest())
        return True

    if await ending.within(1, read):
        body["crash"] = crash[0]
    return body


def add_routes(router: APIRouter, writes: Sequence[Any]) -> None:
    @router.get("/ui/api/desktop")
    async def desktop(request: Request) -> dict[str, Any]:
        return await _status(request)

    @router.post("/ui/api/desktop/check", dependencies=list(writes))
    async def check(request: Request) -> dict[str, Any]:
        return await _status(request, "check")

    @router.post("/ui/api/desktop/login", dependencies=list(writes))
    async def login(request: Request) -> dict[str, Any]:
        return await _status(request, "login")

    @router.post("/ui/api/desktop/install", dependencies=list(writes), status_code=202)
    async def install(request: Request) -> dict[str, Any]:
        return await _status(request, "install")
