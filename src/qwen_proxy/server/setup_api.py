"""The dashboard's routes that set up the phone alerts, the WireGuard address and the local model, and who may change what.

Public API: TRUSTED, allow, follow, locked_why, browser_row, tunnel_status, add_routes.

The settings here send something out, install something or say who gets in, so only a trusted caller changes them
(:func:`may_change`), and :func:`allow` asks first where a slip would cost something: a 409 whose message is the question, then
the same request with ``confirm``. Only a trusted caller making a topic or asking to subscribe gets the topic name.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import secrets
import socket
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request

from .. import cdp, mlx_managed, mlx_worker, phone_alert, restarting, settings_store
from ..errors import ConfigError, InvalidRequest, QwenError
from ..mlx_support import MLX, weights
from ..settings import SPECS_BY_KEY, Settings, format_value, get_settings, parse_value
from ..tunnel import TUNNEL, has_address
from ..wireguard import cut_off, interface, trusted

__all__ = ["TRUSTED", "allow", "follow", "locked_why", "browser_row", "tunnel_status", "add_routes"]

log = logging.getLogger("qwen_proxy.server")

TOPIC, TARGET, WIREGUARD, BROWSER = ("QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET", "QWEN_PROXY_WIREGUARD",
                                     "QWEN_PROXY_BROWSER_PATH")
_MODEL = {name: f"QWEN_PROXY_MLX_{name.upper()}" for name in (
    "mode", "port", "url", "model", "model_id", "review", "auto_update", "timeout")}
# Only this computer or a trusted WireGuard peer changes these; `dashboard.LOCKED` nobody.
TRUSTED = frozenset({TOPIC, TARGET, WIREGUARD, BROWSER, *(key for name, key in _MODEL.items() if name != "timeout")})
_SOURCES = {"flag": "on the command line", "env": "in the environment", ".env": "in a .env file"}
_NOT_HERE = "The managed local model needs a Mac with Apple silicon."

_BROWSERS = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave", "chromium": "Chromium"}
_NEEDS = {
    "verify": "Opens the verification page. Needs the WireGuard address and WireGuard switched on on the phone.",
    "jump": "Opens Jump Desktop on the web, without WireGuard. Needs Jump Desktop on this computer and your sign-in to it.",
    "none": "Opens nothing. You go to the computer yourself.",
}

_STEPS = {
    "environment": "Making a Python environment for the local model.",
    "packages": "Installing the packages for the local model from PyPI.",
    "model": "Loading the model. The first time several gigabytes are downloaded.",
}
_STEP_FAILED = {
    "environment": "The Python environment for the local model could not be made. Check the free space on the disk.",
    "packages": "The packages for the local model could not be installed. Check the internet connection and the free space on the disk.",
    "model": "The model could not be downloaded or loaded. Check the internet connection, the free space on the disk and the memory.",
}
_SETUP_FAILED = "The folder of the local model cannot be used. Another qwen-proxy may be using it."
_ERRORS = {  # mlx_support's words
    "Invalid MLX timeout": "The saved time limit cannot be used.",
    "Invalid local assistant URL": "The saved address of the local server cannot be used.",
    "Invalid MLX port": "The saved port of the local server cannot be used.",
    "MLX cannot use the proxy port": "The local server's port is the one of qwen-proxy itself. Use the port of your local server.",
    "Invalid local assistant model ID": "The saved model ID cannot be used.",
    "Managed MLX requires Apple Silicon macOS": _NOT_HERE,
    "MLX request cancelled": "The last question to the local model was cut off.",
    "MLX request timed out": "The local model did not answer in time.",
    "MLX request failed or returned an invalid response": "The local model did not answer, or not in a usable way.",
}


class _Refused(QwenError):
    http_status = 409
    error_type = "invalid_request_error"


class NeedsConfirmation(_Refused):
    code = "needs_confirmation"


class Overridden(_Refused):
    code = "overridden"


class NotHere(_Refused):
    code = "not_here"


class AlertsOff(_Refused):
    code = "alerts_off"


class NotAllowed(_Refused):
    http_status = 403
    code = "not_allowed"


def may_change(request: Request) -> bool:
    from .app import _trusted_caller

    return _trusted_caller(request, reads=request.method in ("GET", "HEAD"))


def _only_trusted(request: Request, what: str) -> None:
    if not may_change(request):
        raise NotAllowed(f"Only this computer or a trusted WireGuard peer can {what}.")


def _overridden(settings: Settings, key: str) -> str | None:
    where = _SOURCES.get(settings.winning_source(key))
    return where and f"{key} is set {where}, which wins over what is saved here. Change it there."


# ---------------------------------------------------------------------------
# One rule for every change of a setting


def locked_why(key: str, locked: frozenset[str], request: Request) -> str | None:
    """Why the page shows no input for a setting; None: it does."""
    if key in locked:
        return "expert"
    return "not_allowed" if key in TRUSTED and not may_change(request) else None


def allow(request: Request, updates: Mapping[str, str | None], confirmed: bool) -> bool:
    """Raise unless the caller may save these changes. True only for a confirmed start of the managed model."""
    now = get_settings()
    refused = sorted(key for key in updates if key in TRUSTED)
    if refused:
        _only_trusted(request, f"change {refused[0]}")
    if not refused:
        return False
    new = {}
    for key, raw in updates.items():
        spec = SPECS_BY_KEY[key]
        new[key] = spec.default_value() if raw is None else parse_value(spec, settings_store._stored_form(key, raw, force=False))
    questions = [_browser_question(new[BROWSER], now)] if BROWSER in new else []
    if WIREGUARD in new:
        questions.append(_tunnel_question(new[WIREGUARD], now, request))
    if new.get(TOPIC) and now.ntfy_url not in ("", new[TOPIC]):
        questions.append("The alerts then go to the new topic only. Every phone has to subscribe to it; the old topic gets nothing more.")
    start_managed = False
    if any(key in new for key in _MODEL.values()):
        question, start_managed = _model_question(new, now)
        questions.append(question)
    text = " ".join(filter(None, questions))
    if text and not confirmed:
        raise NeedsConfirmation(text)
    return start_managed and confirmed


async def follow(updates: Mapping[str, Any], start_managed: bool) -> None:
    """What was just saved and applied is used at once by who reads it only when told."""
    if any(key in updates for key in _MODEL.values()):
        await MLX.follow(get_settings(), start_managed=start_managed, timeout_only=updates.keys() == {_MODEL["timeout"]})


def _name(value: str | None) -> str | None:
    """The browser name in a value of the setting; None: a path, or nothing."""
    name = (value or "").strip().lower()
    return name if name in cdp.BROWSER_NAMES else None


def _browser_question(value: str | None, now: Settings) -> str | None:
    name = _name(value)
    if value and name is None:
        raise InvalidRequest("Choose chrome, edge, brave or chromium. The path of a program can only be set with "
                             f"`qwen-proxy config set {BROWSER}`.")
    if name and not cdp.chrome_candidates(name):
        raise InvalidRequest(f"{_BROWSERS[name]} was not found on this computer.")
    saved = settings_store.stored_values().get(BROWSER) or ""
    says = []
    if saved.strip() and _name(saved) is None:
        says.append(f"The program set in config.env, {saved.strip()}, is taken out; the page cannot set it again.")
    if name != _name(now.browser_path) or (now.browser_path and _name(now.browser_path) is None):
        which = _BROWSERS[name] if name else "the first browser it finds (Chrome, Chromium, Edge, Brave)"
        says.append(f"After a restart qwen-proxy uses {which}. A browser other than the one before is not signed in to Qwen: "
                    "you may have to sign in there again.")
    return " ".join(says) or None


def _taken(address: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((address, port))
    except OSError as exc:
        return exc.errno == errno.EADDRINUSE
    return False


def _next_port(now: Settings) -> int:
    """The port after a restart, which a change of the address needs as well."""
    from .control_api import _waiting

    for spec, _, raw in _waiting(now):
        if spec.key == "QWEN_PORT":
            try:
                return parse_value(spec, raw) if (raw or "").strip() else spec.default_value()
            except ConfigError:  # it is put back
                break
    return now.port


def _tunnel_question(value: str, now: Settings, request: Request) -> str | None:
    from ..mcp.http import _loopback_ip

    try:
        old = interface(now.wireguard)
    except ValueError:
        old = None
    new = interface(value)
    if new == old:
        return None
    from_there = trusted(request.scope, now)
    if new is None:
        return ("After a restart no other device gets to the dashboard, the API or /mcp over WireGuard"
                + (", this one included. It is switched on again on the computer itself." if from_there else "."))
    if not _loopback_ip(now.host):
        raise InvalidRequest("The WireGuard address needs QWEN_HOST to be a loopback address such as 127.0.0.1.")
    port = _next_port(now)
    where = f"http://{new.ip}:{port}/ui" if port else f"{new.ip}, on a port that the system picks,"
    says = [f"After a restart the dashboard is at {where} for every device in {new.network}, and each of them can "
            "do everything on it, adding MCP servers included: programs that run on this computer."]
    if from_there and (warning := cut_off(request.scope, new)):
        says.append(warning)
    if new.network.num_addresses == 1:
        says.append("With /32 that is no other device: use the size of the WireGuard net, often /24.")
    moved = old is not None and old.ip != new.ip
    if moved:
        says.append(f"It is no longer at {old.ip}" + (", which this device uses now." if from_there else "."))
    if not has_address(str(new.ip)):
        says.append(f"This computer does not have the address {new.ip} now. Until it does, only this computer itself gets in.")
        if moved and restarting.APP.listens and has_address(str(old.ip)):
            says.append(f"If it is still missing at the restart, {old.ip} is kept.")
    elif not (old is not None and old.ip == new.ip and port == now.port) and port and _taken(str(new.ip), port):
        says.append(f"Another program uses port {port} there now: qwen-proxy does not start with this address until that is over.")
    return " ".join(says)


def _model_question(new: Mapping[str, Any], now: Settings) -> tuple[str, bool]:
    after = SimpleNamespace(**{name: new.get(key, now.get(key)) for name, key in _MODEL.items()})
    says = []
    retry = _MODEL["mode"] in new and MLX.snapshot()["state"] == "unavailable"
    start = after.mode == "managed" and (now.mlx_mode != "managed" or weights(after.model) != weights(now.mlx_model) or retry)
    if start:
        if not mlx_worker.supported():
            raise NotHere(_NOT_HERE)
        # The environment can disappear between the question and the actual start.
        says.append("If needed, qwen-proxy installs Python packages from PyPI in a folder of their own.")
        says.append(f"It downloads the model {weights(after.model)}, several gigabytes, from Hugging Face if it is not here yet, "
                    "and keeps it in this computer's memory.")
    if after.auto_update and not now.mlx_auto_update:
        says.append("At a start, at most once a week, qwen-proxy installs newer packages for the managed local model from PyPI by itself.")
    if after.review != "off" and now.mlx_review == "off":
        says.append("The local model gets excerpts of Qwen's replies, which can hold private text. "
                    + ("Every web reply is held back until it was looked at." if after.review == "all" else "A reply that is looked at comes later."))
    return " ".join(says), start


# ---------------------------------------------------------------------------
# What the pages show


def browser_row(row: dict[str, Any]) -> dict[str, Any]:
    """The row of the browser setting: the four names, and a path only where one is set already."""
    choices = [{"value": name, "label": label, "hint": f"Use {label}, if it is installed."} for name, label in _BROWSERS.items()]
    row = {**row, "input": "select", "placeholder": None, "help": "Which browser to start; without a choice the first one it finds. The path "
           "of another Chromium-based program can only be set with `qwen-proxy config set`."}
    for field in ("value", "pending"):
        row[field] = _name(row[field]) or row[field]
        if row[field] and row[field] not in [choice["value"] for choice in choices]:
            choices.append({"value": row[field], "label": row[field], "hint": "The program set outside the dashboard."})
    return {**row, "choices": choices}


def tunnel_status(request: Request, settings: Settings) -> dict[str, Any] | None:
    """How the running server stands with the WireGuard address, for ``GET /ui/api/status``."""
    if TUNNEL.state == "off" or not may_change(request):
        return None
    return {"address": TUNNEL.address, "url": f"http://{TUNNEL.address}:{TUNNEL.port}/ui" if settings.ui else None, "state": TUNNEL.state,
            "message": TUNNEL.message}


def _missing(target: str, settings: Settings) -> str | None:
    if target != "verify":
        return None
    if not settings.wireguard:
        return "There is no WireGuard address yet, so the alert comes without a link."
    return TUNNEL.message


def _alerts(request: Request) -> dict[str, Any]:
    settings = get_settings()
    allowed = may_change(request)
    return {
        "on": bool(settings.ntfy_url), "server": urlsplit(settings.ntfy_url).netloc if allowed and settings.ntfy_url else None,
        "changeable": allowed and _overridden(settings, TOPIC) is None,
        "message": _overridden(settings, TOPIC) if allowed else
        "Only this computer or a trusted WireGuard peer can change the phone alerts.",
        "target": settings.ntfy_target,
        "targets": [{"value": choice.value, "label": choice.label, "needs": _NEEDS[choice.value],
                     "ready": (note := _missing(choice.value, settings) if allowed else None) is None, "note": note}
                    for choice in SPECS_BY_KEY[TARGET].choices],
    }


def _subscribe(settings: Settings) -> dict[str, str]:
    url = urlsplit(settings.ntfy_url)
    return {"topic": url.path[1:], "server": f"https://{url.netloc}", "web": settings.ntfy_url, "app": f"ntfy://{url.netloc}{url.path}"}


def _says(status: Mapping[str, Any]) -> str:
    state, step = status["state"], MLX.step
    if state == "starting":
        return _STEPS[step[0]] if step else "Preparing the local model."
    if state == "unavailable":
        return _error(status) or "The local model cannot be used."
    return {"off": "The local model is off.", "busy": "The local model is answering."}.get(state) or (
        "The local model is ready." if status["mode"] == "managed" else
        "Set to use your local server. Whether it answers shows a test, or the next time it is needed.")


def _error(status: Mapping[str, Any]) -> str | None:
    if status["state"] != "unavailable":
        return None
    if status["error"] == "MLX setup or model warmup failed":
        return _STEP_FAILED[MLX.step[0]] if MLX.step else _SETUP_FAILED
    says = _ERRORS.get(status["error"], status["error"])
    asked = status["mode"] == "external" and (status["error"] or "").startswith("MLX request")
    return f"{says} Check that your local server runs, and its address and model ID." if asked else says


async def _local_model(request: Request) -> dict[str, Any]:
    settings, status, step = get_settings(), MLX.snapshot(), MLX.step
    allowed = may_change(request)
    progress = None
    if status["state"] == "starting" and step:
        progress = {"step": step[0], "number": list(_STEPS).index(step[0]) + 1, "of": len(_STEPS),
                    "since": datetime.fromtimestamp(step[1], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "downloaded": await asyncio.to_thread(mlx_managed.downloaded, status["model"]) if step[0] == "model" else None}
    possible = mlx_worker.supported()
    return {
        "changeable": allowed,
        "message": None if allowed else "Only this computer or a trusted WireGuard peer can change the local model.",
        "managed": {"possible": possible, "message": None if possible else _NOT_HERE, "installed": possible and mlx_managed.installed()},
        "settings": {name: settings.get(key) for name, key in _MODEL.items()},
        "overridden": {name: where for name, key in _MODEL.items() if (where := _SOURCES.get(settings.winning_source(key)))},
        "state": status["state"], "says": _says(status), "progress": progress, "error": _error(status),
        "running": {"model": status["model"], "version": status["version"]} if status["mode"] != "off" else None,
    }


def _model_updates(body: Mapping[str, Any]) -> dict[str, str | None]:
    """The settings a body of the local model's form asks for. Raises FieldErrors."""
    from .dashboard import FieldErrors

    kinds = {"bool": (bool, "true or false"), "int": (int, "a whole number"), "float": ((int, float), "a number"), "str": (str, "text")}
    updates: dict[str, str | None] = {}
    problems = {name: "not a field of the local model" for name in body if name not in (*_MODEL, "confirm")}
    for name, value in body.items():
        if name not in _MODEL:
            continue
        spec = SPECS_BY_KEY[_MODEL[name]]
        kind, words = kinds[spec.kind]
        if value is None:
            updates[spec.key] = None
        elif not isinstance(value, kind) or (isinstance(value, bool) and spec.kind != "bool"):
            problems[name] = f"{name} must be {words}"
        else:
            try:
                updates[spec.key] = settings_store._stored_form(spec.key, format_value(spec, value), force=False)
            except ConfigError as exc:
                problems[name] = str(exc).removeprefix(f"{spec.key}: ")
    if problems:
        raise FieldErrors(problems)
    if not updates:
        raise InvalidRequest(f"nothing to change: send one of {', '.join(_MODEL)}")
    return updates


# ---------------------------------------------------------------------------
# The routes


def add_routes(router: APIRouter, writes: Sequence[Any], save: Callable[[dict[str, str | None]], list[str]]) -> None:
    """``save``: store several settings and give the running server those it can take over."""
    from .dashboard import _body

    def saved(updates: dict[str, str | None]) -> None:
        try:
            save(updates)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        except OSError as exc:
            raise QwenError(f"config.env cannot be written ({type(exc).__name__}); nothing was changed") from None

    def free(key: str) -> None:
        if message := _overridden(get_settings(), key):
            raise Overridden(message)

    def topic_set() -> Settings:
        settings = get_settings()
        if not settings.ntfy_url:
            raise AlertsOff("Phone alerts are off: there is no topic yet.")
        return settings

    @router.get("/ui/api/alerts")
    async def alerts(request: Request) -> dict[str, Any]:
        return _alerts(request)

    @router.post("/ui/api/alerts/topic", dependencies=list(writes))
    async def alerts_topic(request: Request) -> dict[str, Any]:
        _only_trusted(request, "change the phone alerts")
        free(TOPIC)
        updates: dict[str, str | None] = {TOPIC: f"https://ntfy.sh/qwen-{secrets.token_urlsafe(24)}"}
        allow(request, updates, (await _body(request)).get("confirm") is True)
        saved(updates)
        log.info("dashboard: made a new topic for the phone alerts")
        return {**_alerts(request), "subscribe": _subscribe(get_settings())}

    @router.post("/ui/api/alerts/subscribe", dependencies=list(writes))  # no GET: the answer is a secret
    async def alerts_subscribe(request: Request) -> dict[str, str]:
        _only_trusted(request, "see the topic of the phone alerts")
        return _subscribe(topic_set())

    @router.post("/ui/api/alerts/test", dependencies=list(writes))
    async def alerts_test(request: Request) -> dict[str, Any]:
        _only_trusted(request, "send a test alert")
        ok, message = await phone_alert.send_test(topic_set())
        log.info("dashboard: test alert %s", "sent" if ok else "failed")
        return {"ok": ok, "message": message}

    @router.post("/ui/api/alerts/off", dependencies=list(writes))
    async def alerts_off(request: Request) -> dict[str, Any]:
        _only_trusted(request, "change the phone alerts")
        free(TOPIC)
        saved({TOPIC: None})
        log.info("dashboard: phone alerts switched off")
        return _alerts(request)

    @router.get("/ui/api/local-model")
    async def local_model(request: Request) -> dict[str, Any]:
        return await _local_model(request)

    @router.post("/ui/api/local-model", dependencies=list(writes))
    async def local_model_change(request: Request) -> dict[str, Any]:
        _only_trusted(request, "change the local model")
        body = await _body(request)
        updates = _model_updates(body)
        for key in updates:
            free(key)
        start_managed = allow(request, updates, body.get("confirm") is True)
        saved(updates)
        log.info("dashboard: changed the local model (%s)", ", ".join(sorted(updates)))
        await follow(updates, start_managed)
        return await _local_model(request)

    @router.post("/ui/api/local-model/test", dependencies=list(writes))
    async def local_model_test(request: Request) -> dict[str, Any]:
        _only_trusted(request, "test the local model")
        status = MLX.snapshot()
        if status["state"] in ("off", "starting", "busy") or (status["mode"] == "managed" and status["state"] == "unavailable"):
            return {"ok": False, "message": _says(status)}
        ok = await MLX.answers()
        return {"ok": ok, "message": "The local model answered." if ok else _says(MLX.snapshot())}
