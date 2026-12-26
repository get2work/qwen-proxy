"""The web dashboard: the page at ``/ui`` and its JSON API under ``/ui/api``.

Public API: UI_DIR, ASSET_TYPES, CSP, install_dashboard, UiHeaders.

The page is plain files in ``server/ui/`` (``index.html`` and ``assets/*.css|js|svg``), served with a
strict CSP. The API reads what the server already keeps (``/health``, the account checks, chats.json,
mcp.json, the settings) and changes only what the CLI can change, through the same functions. No GET
starts a process, calls Qwen or changes anything, and a GET another site's page sends (``Sec-Fetch-Site``
other than ``same-origin``/``none``) is refused. Every other route needs ``X-QP-Token`` (from
``GET /ui/api/session``, which only the page's own origin gets) AND ``Sec-Fetch-Site: same-origin`` (on
WireGuard: an exact Origin and, if sent, same-origin Fetch Metadata). Settings that
widen who can reach the server or choose a program or folder it uses (:data:`LOCKED`) are read-only here; those of the
phone alerts, WireGuard, the local model and the browser are for this computer and its WireGuard peers (``setup_api``).
``QWEN_PROXY_UI=0`` (``serve --no-ui``) turns all of ``/ui`` into 404s. Everything stays behind the
Host/Origin guard, which gives ``/ui`` no CORS.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__
from ..account_runtime import not_for_this_caller
from ..accounts import DEFAULT
from ..chat_log import ChatRecord
from ..contracts import ChatBackend, is_chat_id, is_chat_uuid
from ..errors import AccountError, ConfigError, InvalidRequest, QwenError, classify
from ..mcp.config import DEFAULT_TIMEOUT, ServerEntry
from ..restarting import AT_START as _RESTART
from ..settings import (
    SETTINGS,
    SPECS_BY_KEY,
    Settings,
    SettingSpec,
    config_file_path,
    format_value,
    get_settings,
    parse_value,
)
from ..wireguard import trusted
from . import eventlog, setup_api
from .accounts_api import add_routes as add_account_routes
from .control_api import add_routes as add_control_routes
from .live_api import Live, add_routes as add_live_routes

__all__ = ["UI_DIR", "ASSET_TYPES", "CSP", "LOCKED", "install_dashboard", "UiHeaders"]

log = logging.getLogger("qwen_proxy.server")

UI_DIR = Path(__file__).parent / "ui"
ASSET_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
_HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "content-security-policy": CSP,
}
# Read at use time, so tests can shorten them.
KEEPALIVE_SECONDS = 15.0
POLL_SECONDS = 1.0
RECHECK_EVERY = 30.0
PROBE_TIMEOUT = 20.0
IMPORT_TTL = 300.0
MAX_IDS = 200
_PROJECT_KEYS = {"QWEN_PROJECTS_ALLOWED", "QWEN_PROJECT_MAP", "QWEN_PROJECT", "QWEN_PROJECT_ID"}
_MCP_FIELDS = ("name", "transport", "command", "args", "env", "url", "headers", "timeout", "disabled")
_KEEP = ("***", "")  # an edit form sends these for a stored env/header value it was not shown
# Who may reach the server, and which programs, profile, config and folders it uses: `config set` only, for experts.
LOCKED = frozenset({
    "QWEN_HOST", "QWEN_PUBLIC_URL", "QWEN_PROXY_ALLOWED_HOSTS", "QWEN_PROXY_ALLOWED_ORIGINS", "QWEN_PROXY_UI",
    "QWEN_CHROME", "QWEN_BROWSER_PROFILE", "QWEN_PROXY_MCP_CONFIG", "QWEN_PROXY_URL",
    "QWEN_PROXY_DUMP_SSE", "QWEN_PROXY_ALLOW_API_RESET", "QWEN_PROXY_UPDATE_REPO",
})
LOCKED_NOTE = "change this with `qwen-proxy config set`"
_EXPERTS_NOTE = "Only for experts, not changeable here. `qwen-proxy config set` changes them."
UNUSED = frozenset({"QWEN_PROXY_URL"})  # still accepted in config.env; nothing reads it, so the page has no row for it
_LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING, "ERROR": logging.ERROR}
# (name, what the group is for, its settings in display order)
_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Login", "How qwen-proxy logs in to chat.qwen.ai, and how it logs back in after a logout.",
     ("QWEN_API_KEY", "QWEN_TOKEN", "QWEN_PROXY_AUTO_LOGIN", "QWEN_PROXY_LOGIN_EMAIL", "QWEN_PROXY_LOGIN_PASSWORD")),
    ("Qwen Code", "A second route to Qwen through your Qwen Code subscription, which draws on the weekly Agent limit.",
     ("QWEN_CODE_MODE", "QWEN_CODE_RESERVE", "QWEN_CODE_MODELS", "QWEN_CODE_CACHE", "QWEN_CODE_DEDUPE",
      "QWEN_CODE_USER_AGENT")),
    ("Local assistance", "A local model can help with masked tool-call structure without seeing raw user content. "
                         "Reviewing assistant text requires a separate opt-in.",
     ("QWEN_PROXY_MLX_MODE", "QWEN_PROXY_MLX_MODEL", "QWEN_PROXY_MLX_PORT", "QWEN_PROXY_MLX_URL",
      "QWEN_PROXY_MLX_MODEL_ID", "QWEN_PROXY_MLX_TIMEOUT", "QWEN_PROXY_MLX_AUTO_UPDATE", "QWEN_PROXY_MLX_REVIEW")),
    ("Captchas", "What happens when Qwen shows a captcha or blocks, and how the Qwen tab is kept looking active.",
     ("QWEN_PROXY_CAPTCHA_SOLVE", "QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS", "QWEN_PROXY_CAPTCHA_SOUND",
      "QWEN_PROXY_CAPTCHA_FOCUS", "QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET", "QWEN_PROXY_BACKOFF",
      "QWEN_PROXY_BLOCK_BACKOFF", "QWEN_PROXY_ACTIVITY")),
    ("Pacing", "How many requests go to Qwen at once and how quickly, to stay clear of its limits.",
     ("QWEN_PROXY_MAX_CONCURRENT", "QWEN_PROXY_MIN_INTERVAL", "QWEN_PROXY_NEWCHAT_JITTER",
      "QWEN_PROXY_MAX_PER_MINUTE", "QWEN_PROXY_ACCOUNT_GAP")),
    ("Accounts", "How the accounts of a group (docs/ACCOUNTS.md) stand in for each other at a limit.",
     ("QWEN_PROXY_ROTATE", "QWEN_PROXY_ROTATE_ON", "QWEN_PROXY_ROTATE_CAPTCHA", "QWEN_PROXY_ROTATE_ORDER",
      "QWEN_PROXY_ROTATE_RETURN", "QWEN_PROXY_ROTATE_RESERVE", "QWEN_PROXY_HANDOFF")),
    ("Chats", "How conversations map to Qwen chats: reuse, titles and how the history is written.",
     ("QWEN_REUSE_CHATS", "QWEN_REUSE_MAX_CHARS", "QWEN_PROXY_ROLLOVER", "QWEN_PROXY_CHAT_TITLE",
      "QWEN_PROXY_TITLE_SKIP", "QWEN_PROXY_PROMPT_STYLE")),
    ("Models", "What the models send back, backup models when one fails, and context window sizes.",
     ("QWEN_PROXY_REASONING", "QWEN_PROXY_FALLBACK_MODELS", "QWEN_PROXY_FALLBACK_ON", "QWEN_PROXY_FALLBACK_NOTE",
      "QWEN_PROXY_CONTEXT_LENGTH",
      "QWEN_PROXY_VIDEO_TIMEOUT", "QWEN_PROXY_STALL_TIMEOUT")),
    ("Refusals", "How answers that refuse the request are spotted and retried.",
     ("QWEN_PROXY_REFUSAL_DETECT", "QWEN_PROXY_REFUSAL_RETRIES", "QWEN_PROXY_REFUSAL_UNDO",
      "QWEN_PROXY_REFUSAL_PATTERNS")),
    ("Projects", "Which Qwen project chats go into, and whether clients may choose one per request.",
     ("QWEN_PROJECT", "QWEN_PROJECT_ID", "QWEN_PROJECT_HEADER", "QWEN_PROJECT_FROM_PROMPT", "QWEN_PROJECT_MAP",
      "QWEN_PROJECTS_ALLOWED", "QWEN_PROXY_LIST_PROJECT_MODELS")),
    ("Browser", "The browser qwen-proxy drives to reach chat.qwen.ai.",
     ("QWEN_BROWSER", "QWEN_BROWSER_HEADLESS", "QWEN_PROXY_BROWSER_PATH", "QWEN_CHROME", "QWEN_BROWSER_PROFILE")),
    ("Server", "Where the server listens, who may reach it, and its logging.",
     ("QWEN_PORT", "QWEN_HOST", "QWEN_PUBLIC_URL", "QWEN_PROXY_ALLOWED_HOSTS", "QWEN_PROXY_ALLOWED_ORIGINS",
      "QWEN_PROXY_WIREGUARD", "QWEN_PROXY_UI", "QWEN_DEBUG", "QWEN_PROXY_DUMP_SSE")),
    ("MCP", "The built-in HTTP endpoint at /mcp, the MCP servers file and legacy stdio settings.",
     ("QWEN_PROXY_MCP_CONFIG", "QWEN_PROXY_MCP_MODEL", "QWEN_PROXY_MCP_TIMEOUT", "QWEN_PROXY_MCP_LOG_LEVEL")),
    ("Updates and usage", "Whether qwen-proxy looks for a newer version on GitHub, keeps a record of its use of Qwen, and "
                          "whether the API may spend a reset card.",
     ("QWEN_PROXY_SEND_LOG", "QWEN_PROXY_UPDATE_CHECK", "QWEN_PROXY_UPDATE_REPO", "QWEN_PROXY_ALLOW_API_RESET")),
)
_UPPER = {"API", "URL", "SSE", "MCP", "MLX", "UI", "ID"}

GetBackend = Callable[[], Awaitable[ChatBackend]]


class BadUiToken(QwenError):
    http_status = 403
    error_type = "invalid_request_error"
    code = "bad_ui_token"


class Forbidden(QwenError):
    http_status = 403
    error_type = "invalid_request_error"
    code = "forbidden"


class SettingLocked(QwenError):
    http_status = 403
    error_type = "invalid_request_error"
    code = "setting_locked"


class NotFound(QwenError):
    http_status = 404
    error_type = "invalid_request_error"
    code = "not_found"


class UiMissing(QwenError):
    http_status = 503
    code = "ui_missing"


class McpExists(QwenError):
    http_status = 409
    error_type = "invalid_request_error"
    code = "mcp_exists"


class StaleImport(InvalidRequest):
    code = "stale_import"


class FieldErrors(InvalidRequest):
    """A 400 whose body also names the form fields that are wrong: ``error.fields = {field: message}``."""

    def __init__(self, fields: dict[str, str], *, code: str = "invalid_request") -> None:
        super().__init__(next(iter(fields.values())))
        self.fields = fields
        self.code = code


# ---------------------------------------------------------------------------
# Headers on every /ui response


def _is_ui(path: str) -> bool:
    return path == "/ui" or path.startswith("/ui/")


class UiHeaders:
    """ASGI middleware: the dashboard's security headers (CSP, no-store, nosniff, ...) on every ``/ui*`` response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_ui(scope["path"]):
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, with_headers)


# ---------------------------------------------------------------------------
# Request helpers


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _int_param(request: Request, name: str, default: int, low: int, high: int) -> int:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise InvalidRequest(f"{name} must be an integer") from None
    if not low <= value <= high:
        raise InvalidRequest(f"{name} must be from {low} to {high}")
    return value


async def _body(request: Request) -> dict[str, Any]:
    from .app import _json_body

    return await _json_body(request)


def _id_list(body: dict[str, Any]) -> list[str]:
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        raise InvalidRequest("ids must be a non-empty list of chat ids")
    if len(ids) > MAX_IDS:
        raise InvalidRequest(f"at most {MAX_IDS} ids per call")
    if len(set(ids)) != len(ids):
        raise InvalidRequest("ids must not repeat")
    bad = [i for i in ids if not is_chat_id(i)]
    if bad:
        raise InvalidRequest(f"not a Qwen chat id: {bad[0][:80]!r}")
    return ids


def _origin_of(scheme: str, netloc: str) -> tuple[str, str | None, int | None] | None:
    try:
        parts = urlsplit(f"{scheme}://{netloc}")
        port = parts.port or {"http": 80, "https": 443}.get(scheme)
    except ValueError:
        return None
    return scheme, parts.hostname, port


def _same_origin(request: Request, origin: str) -> bool:
    try:
        given = urlsplit(origin.strip())
    except ValueError:
        return False
    if given.path not in ("", "/") or given.query or given.username:
        return False
    host = request.headers.get("host", "")
    mine = _origin_of(request.url.scheme, host)
    theirs = _origin_of(given.scheme.lower(), given.netloc)
    return mine is not None and mine == theirs


# ---------------------------------------------------------------------------
# Read helpers


def _label(key: str) -> str:
    name = key.removeprefix("QWEN_PROXY_").removeprefix("QWEN_")
    words = [w if w in _UPPER else w.lower() for w in name.split("_")]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _pending(spec: SettingSpec, settings: Settings, stored: dict[str, str]) -> str | None:
    """What config.env holds for SPEC when the running server uses something else (saved, not applied yet), in
    the form ``value`` takes; a secret shows ``"set"`` or ``""``. A key the file no longer holds while the running
    value came from it is pending its default."""
    from ..settings_store import mask

    raw = stored.get(spec.key, "")
    if not spec.is_secret:
        raw = mask(spec.key, raw)
    if raw.strip():  # an empty value counts as unset, as when settings load
        try:
            wanted = format_value(spec, parse_value(spec, raw))
        except ConfigError:
            wanted = raw  # a hand-edited value the next start refuses: shown as it is
    elif settings.source_of(spec.key) == "config":
        wanted = format_value(spec, spec.default_value())
    else:
        return None
    running = settings.get(spec.key)
    if spec.is_secret:
        return None if wanted == (running or "") else "set" if wanted else ""
    return None if wanted == format_value(spec, running) else wanted


def _setting_row(spec: SettingSpec, settings: Settings, stored: dict[str, str], locked_why: str | None) -> dict[str, Any]:
    source = settings.winning_source(spec.key)
    value = settings.get(spec.key)
    if spec.is_secret:
        shown = "set" if value else None
        default = None
    else:
        shown = format_value(spec, value) if value is not None else None
        default_value = spec.default_value()
        default = format_value(spec, default_value) if default_value is not None else None
    row = {
        "key": spec.key, "label": spec.label or _label(spec.key), "help": spec.help,
        "kind": "str" if spec.kind in ("path", "float") else spec.kind, "value": shown, "source": source,
        # A locked one is changed in config.env only, which the running server does not read again.
        "default": default, "restart": spec.key in _RESTART or spec.key in LOCKED, "overridden": source in ("flag", "env", ".env"),
        "locked": locked_why is not None, "locked_why": locked_why, "input": spec.input_type,
        "choices": [{"value": c.value, "label": c.label, "hint": c.hint} for c in spec.choices] or None,
        "min": spec.minimum, "max": spec.maximum, "step": spec.step_size, "unit": spec.unit,
        "placeholder": spec.placeholder, "separator": spec.list_separator,
        "pending": _pending(spec, settings, stored),
    }
    return setup_api.browser_row(row) if spec.key == setup_api.BROWSER else row


def _code_body() -> dict[str, Any]:
    """The Qwen Code route as /health shows it, plus the dashboard's login flow; from memory and the login file only."""
    from .. import code
    from ..code.login_flow import LOGIN

    return {**code.snapshot(), "login": LOGIN.snapshot()}


def _doctor(settings: Settings) -> list[dict[str, Any]]:
    """The doctor's findings for the running server, from what it last read (nothing is sent to Qwen here)."""
    from ..account import ACCOUNT, findings

    path = settings.config_path or config_file_path()
    rows: list[dict[str, Any]] = [{
        "id": "config", "label": "Config file", "state": "ok",
        "detail": str(path) + ("" if path.is_file() else " (not created; defaults in use)"), "fix": None,
    }]
    if settings.browser:
        rows.append({"id": "transport", "label": "Transport", "state": "ok",
                     "detail": f"browser: {settings.browser_choice or 'auto-detected'}, DevTools port 9222", "fix": None})
    elif settings.effective_api_key:
        rows.append({"id": "transport", "label": "Transport", "state": "ok",
                     "detail": "browser-less mode (QWEN_BROWSER=0)", "fix": None})
    else:
        rows.append({"id": "transport", "label": "Transport", "state": "warn",
                     "detail": "browser-less mode (QWEN_BROWSER=0) without QWEN_API_KEY",
                     "fix": "every request must carry an API key, or set QWEN_API_KEY"})
    login = "QWEN_API_KEY" if settings.effective_api_key else "the browser's login"
    state = {True: "ok", False: "bad", None: "unknown"}[ACCOUNT.logged_in]
    rows.append({
        "id": "login", "label": "Logged in", "state": state,
        "detail": {True: f"logged in ({login})", False: f"not logged in ({login})",
                   None: "not checked yet"}[ACCOUNT.logged_in],
        "fix": "log in at chat.qwen.ai (`qwen-proxy warmup`) or set a fresh QWEN_API_KEY"
        if ACCOUNT.logged_in is False else None,
    })
    rows.extend(f.as_dict() for f in findings(ACCOUNT))
    rows.append(_update_row(settings))
    return rows


def _update_row(settings: Settings) -> dict[str, Any]:
    """The update check as a doctor row, from its last result (nothing is sent to GitHub here)."""
    from ..updates import UPDATES

    status = UPDATES.status(settings)
    if not status["enabled"]:
        state, detail = "unknown", "update check off (QWEN_PROXY_UPDATE_CHECK=off)"
    elif status["behind"]:
        state, detail = "warn", UPDATES.summary()
    elif status["behind"] == 0:
        state, detail = "ok", UPDATES.summary()
    else:
        state, detail = "unknown", UPDATES.summary()
    return {"id": "update", "label": "Update", "state": state, "detail": detail,
            "fix": status["command"] if status["behind"] else None}


def _server_row(entry: ServerEntry) -> dict[str, Any]:
    """A server as the page sees it: arguments and the URL masked, env and header values never shown."""
    from ..mcp.config import describe_target, mask_url, masked_args, self_reason

    return {
        "name": entry.name, "transport": entry.transport, "target": describe_target(entry),
        "command": entry.command, "args": masked_args(entry.args),
        "env": dict.fromkeys(entry.env, "***"), "headers": dict.fromkeys(entry.headers, "***"),
        "url": mask_url(entry.url) if entry.url else None,
        "disabled": entry.disabled, "timeout": entry.timeout, "auto_approve": list(entry.auto_approve),
        "allowed_tools": None if entry.allowed_tools is None else list(entry.allowed_tools),
        "is_self": self_reason(entry) is not None,
    }


def _secret_map(field: str, given: Any, stored: dict[str, str], problems: dict[str, str]) -> dict[str, str]:
    """``env``/``headers`` from a form: ``"***"``, ``""`` or the mask of the stored value keeps it, null removes the
    key, a key left out is kept. Any other mask-like value is refused, never saved."""
    from ..mcp.config import _mask_value, is_mask

    if not isinstance(given, dict):
        problems[field] = f"{field} must be an object of name -> value"
        return stored
    result = dict(stored)
    for key, value in given.items():
        if not isinstance(key, str) or not key.strip() or any(c in key for c in "\r\n\x00"):
            problems[field] = f"{field}: {str(key)[:40]!r} is not a usable name"
        elif value is None:
            result.pop(key, None)
        elif not isinstance(value, str) or "\x00" in value:
            problems[field] = f"{field}: the value of {key} must be text"
        elif value in _KEEP or (is_mask(value) and value != stored.get(key)):
            if key not in stored or (value not in _KEEP and value != _mask_value(stored[key])):
                problems[field] = f"{field}: re-enter the secret value for {key}"
        else:
            result[key] = value
    return result


def _entry_from_form(body: dict[str, Any], old: ServerEntry | None) -> ServerEntry:
    """The server the add/edit form describes. ``old`` is the stored one (an edit): fields left out keep its
    values, masked arguments and URL sent back unchanged keep the stored ones. Raises FieldErrors."""
    from ..mcp.config import field_problems, self_reason, unmask_args, unmask_url

    problems = {key: "not a field of an MCP server" for key in body if key not in _MCP_FIELDS}
    if old is None:
        entry = ServerEntry(name="", transport="stdio")  # a new server: no auto-approved tools, every tool allowed
    else:
        entry = replace(old, args=list(old.args), env=dict(old.env), headers=dict(old.headers), extra=dict(old.extra))
    if old is None or "name" in body:
        name = body.get("name")
        if isinstance(name, str) and name.strip():
            entry.name = name.strip()
        else:
            problems["name"] = "give the server a name"
    if old is None or "transport" in body:
        transport = body.get("transport")
        if transport not in ("stdio", "http", "sse"):
            problems["transport"] = "choose stdio, http or sse"
        elif transport != entry.transport:
            entry.transport = transport
            if transport == "stdio":
                entry.url, entry.headers = None, {}
            else:
                entry.command, entry.args, entry.cwd = None, [], None
    stdio = entry.transport == "stdio"
    if "command" in body:
        command = body["command"]
        if command is not None and not isinstance(command, str):
            problems["command"] = "command must be text"
        else:
            entry.command = (command or "").strip() or None
    if "args" in body:
        args = body["args"]
        if args is None:
            entry.args = []
        elif not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            problems["args"] = "args must be a list of text"
        else:
            try:
                entry.args = unmask_args(args, old.args if old is not None and old.transport == "stdio" else [])
            except ValueError as exc:
                index, mask = exc.args
                problems["args"] = f"re-enter the secret value for argument {index + 1} (shown as {mask})"
    if "url" in body:
        url = body["url"]
        if url is not None and not isinstance(url, str):
            problems["url"] = "url must be text"
        else:
            url = (url or "").strip() or None
            try:
                entry.url = url and unmask_url(url, old.url if old is not None else None)
            except ValueError as exc:
                problems["url"] = f"re-enter the secret value for the url (shown as {exc.args[0]})"
    if "env" in body and body["env"] is not None:
        entry.env = _secret_map("env", body["env"], entry.env, problems)
    if "headers" in body and body["headers"] is not None:
        entry.headers = _secret_map("headers", body["headers"], entry.headers, problems)
    if "timeout" in body:
        timeout = body["timeout"]
        if timeout is None:
            entry.timeout = DEFAULT_TIMEOUT
        elif isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 86400:
            problems["timeout"] = "timeout must be a number of seconds from 1 to 86400"
        else:
            entry.timeout = float(timeout)
    if "disabled" in body:
        if isinstance(body["disabled"], bool):
            entry.disabled = body["disabled"]
        else:
            problems["disabled"] = "disabled must be true or false"
    if not problems:
        problems = field_problems(entry)
    if problems:
        raise FieldErrors(problems)
    if reason := self_reason(entry):
        field = "command" if stdio else "url"
        raise FieldErrors({field: f"this {reason} (recursion guard)"}, code="mcp_self")
    return entry


def _mcp_entry(name: str) -> tuple[Path, Any]:
    from ..mcp.config import config_path, load_servers

    path = config_path()
    try:
        entry = next((e for e in load_servers(path, errors=[]) if e.name == name), None)
    except ConfigError as exc:
        raise InvalidRequest(str(exc)) from None
    if entry is None:
        raise NotFound(f"no MCP server named {name!r} in {path}")
    return path, entry


def _bool_map(body: dict[str, Any], key: str) -> dict[str, bool] | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, dict) or not all(isinstance(k, str) and k and isinstance(v, bool) for k, v in value.items()):
        raise InvalidRequest(f"{key} must be an object of tool name -> true/false")
    return value


class _State:
    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(32)
        self.live = Live()
        self.started = time.time()
        self.started_mono = time.monotonic()
        self.rechecked: float | None = None
        self.tools: dict[str, list[str]] = {}
        self.imports: dict[str, tuple[float, Any]] = {}   # key -> (expiry, ImportCandidate) of the last listing
        self.pending: set[str] = set()                    # saved settings the running server does not use yet


def _apply_live(running: Settings, key: str, value: str | None) -> bool:
    """Give the running server a value just saved to the config file; False when it cannot use it now
    (a flag, the environment or a .env file wins, or the server reads it only at start)."""
    if running.winning_source(key) in ("flag", "env", ".env") or key in _RESTART:
        return False
    spec = SPECS_BY_KEY[key]
    if value is None:
        setattr(running, spec.attr, spec.default_value())
        running.sources[key] = "default"
    else:
        running.set(key, value, source="config")
    if spec.is_secret:
        eventlog.set_secrets(eventlog.secret_values(running))
    return True


def _save_settings(state: _State, updates: dict[str, str | None]) -> list[str]:
    """Validate and store several settings as ``config set`` does, then apply each to the running server where it
    can be; the rest are remembered as pending. Returns the override notes. Raises ConfigError."""
    from .. import settings_store

    notes = settings_store.set_values(updates)
    running = get_settings()
    for key, value in updates.items():
        if _apply_live(running, key, value):
            state.pending.discard(key)
        else:
            state.pending.add(key)
    return notes


def _projects_body(state: _State, note: str | None = None) -> dict[str, Any]:
    from ..model_info import LIVE
    from ..models import FALLBACK_MODELS, project_variants
    from ..projects import PROJECTS, configured_names

    settings = get_settings()
    health = PROJECTS.health()
    default = {"name": settings.project, "id": health["id"]} if settings.project or settings.project_id else None
    known = PROJECTS.known()
    used = {p["id"]: p["last_used"] for p in known}
    bases = list(LIVE.entries()) or list(FALLBACK_MODELS)
    names = configured_names(settings)
    folded = {a.casefold() for a in settings.projects_allowed}
    entries = []
    for name in names:
        qwen_id = PROJECTS.id_of(name)
        entries.append({
            "name": name,
            "directories": [d for d, n in settings.project_map.items() if n == name],
            "default": name == settings.project,
            "allowed": name.casefold() in folded,
            "qwen_id": qwen_id,
            "last_used": _iso(used[qwen_id]) if qwen_id in used else None,
            "models": project_variants(bases, [name]) if settings.project_header else [],
        })
    return {
        "default": default, "allowed": list(settings.projects_allowed), "map": dict(settings.project_map),
        "from_prompt": settings.project_from_prompt, "header": settings.project_header,
        "known": [{**p, "last_used": _iso(p["last_used"])} for p in known],
        "last": health["last"], "warning": health["warning"],
        "models": project_variants(bases, names) if settings.project_header else [],
        "restart": bool(state.pending & _PROJECT_KEYS), "entries": entries, "note": note,
    }


def _project_form(body: dict[str, Any]) -> tuple[str, str | None, bool]:
    from ..projects import check_project_name

    problems: dict[str, str] = {k: "not a field of a project" for k in body if k not in ("name", "directory", "make_default")}
    name = body.get("name")
    try:
        name = check_project_name(name if isinstance(name, str) else "")
    except ValueError as exc:
        problems["name"] = str(exc)
    directory = body.get("directory")
    if directory is not None and not isinstance(directory, str):
        problems["directory"] = "directory must be text"
    else:
        directory = (directory or "").strip() or None
        if directory and (len(directory) > 1024 or any(c in directory for c in "=;\r\n\x00")):
            problems["directory"] = "a folder path cannot contain = or ; (the QWEN_PROJECT_MAP separators)"
    make_default = body.get("make_default", False)
    if not isinstance(make_default, bool):
        problems["make_default"] = "make_default must be true or false"
    if problems:
        raise FieldErrors(problems)
    return name, directory, make_default


def _map_text(mapping: dict[str, str]) -> str | None:
    return ";".join(f"{d}={n}" for d, n in mapping.items()) or None


# ---------------------------------------------------------------------------
# The routes


def install_dashboard(
    app: FastAPI, get_backend: GetBackend, current_backend: Callable[[], ChatBackend | None] = lambda: None,
    signed_in: Callable[[Any, ChatBackend], None] = lambda account, backend: None,
) -> None:
    """Add the ``/ui`` routes and headers. Only ``current_backend`` is safe for inspecting an existing tab. ``signed_in``: told
    when somebody signed in in an account's Chrome."""
    state = _State()
    app.state.ui = state
    app.add_middleware(UiHeaders)

    def enabled() -> None:
        if not get_settings().ui:
            raise NotFound("the dashboard is off (QWEN_PROXY_UI=0)")

    def token(request: Request) -> None:
        given = request.headers.get("x-qp-token", "")
        if not hmac.compare_digest(given.encode("utf-8", "replace"), state.token.encode()):
            raise BadUiToken("missing or wrong X-QP-Token: reload the dashboard")

    def same_origin(request: Request) -> None:
        # Private HTTP may lack Fetch Metadata. trusted checks the exact Origin if present; require it here.
        if trusted(request.scope, get_settings()):
            if "origin" not in request.headers:
                raise Forbidden("a dashboard change over WireGuard requires its Origin")
            return
        if request.headers.get("sec-fetch-site") != "same-origin":
            raise Forbidden("this change is accepted only from the dashboard page itself (Sec-Fetch-Site: same-origin)")

    def not_cross_site(request: Request) -> None:
        # Any page can make the browser GET a URL (an <img>, a <script>); none but ours may make it read /ui/api.
        site = request.headers.get("sec-fetch-site")
        if (request.method in ("GET", "HEAD") and request.url.path.startswith("/ui/api/")
                and site is not None and site not in ("same-origin", "none")):
            raise Forbidden("the dashboard API answers only the dashboard page itself")

    async def on_fields(_request: Request, exc: FieldErrors) -> JSONResponse:
        log.info("dashboard: refused: %s", exc.message)
        body = classify(exc).body()
        body["error"]["fields"] = dict(exc.fields)
        return JSONResponse(body, status_code=exc.http_status)

    app.add_exception_handler(FieldErrors, on_fields)  # type: ignore[arg-type]
    router = APIRouter(dependencies=[Depends(enabled), Depends(not_cross_site)])
    # Every route that is not a GET: the page's token, and sent by the page itself.
    writes = [Depends(token), Depends(same_origin)]

    # -- the page ------------------------------------------------------------

    @router.get("/ui")
    @router.get("/ui/")
    async def page() -> Response:
        index = UI_DIR / "index.html"
        if not index.is_file():
            raise UiMissing(f"dashboard files are missing ({index}); reinstall qwen-proxy")
        return Response(index.read_bytes(), media_type="text/html; charset=utf-8")

    @router.get("/ui/assets/{name:path}")
    async def asset(name: str) -> Response:
        missing = NotFound("no such dashboard file")
        if not name or any(bad in name for bad in ("..", "\\", "/", ":", "\x00")) or name.startswith("."):
            raise missing
        media_type = ASSET_TYPES.get(Path(name).suffix.lower())
        if media_type is None:
            raise missing
        folder = (UI_DIR / "assets").resolve()
        target = (folder / name).resolve()
        if target.parent != folder or not target.is_file():
            raise missing
        return Response(target.read_bytes(), media_type=media_type)

    # -- reads ---------------------------------------------------------------

    @router.get("/ui/api/session")
    async def session(request: Request) -> dict[str, Any]:
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        if (site is not None and site != "same-origin") or (origin is not None and not _same_origin(request, origin)):
            raise Forbidden("the dashboard session is only given to the dashboard page itself")
        return {"token": state.token, "version": __version__}

    @router.get("/ui/api/status")
    async def status(request: Request) -> dict[str, Any]:
        from .app import _trusted_caller, health_body

        settings = get_settings()
        health = health_body(_trusted_caller(request, reads=True))
        server = {
            "version": __version__, "started_at": _iso(state.started),
            "uptime_s": int(time.monotonic() - state.started_mono),
            "transport": "browser" if settings.browser else "http",
        }
        if trusted(request.scope, settings):
            base = f"http://{request.scope['server'][0]}:{settings.port}"
            server["mcp_url"] = health["mcp_url"] = base + "/mcp" if health.get("mcp_url") else None
        else:
            base = settings.public_url.rstrip("/") if settings.public_url else str(request.base_url).rstrip("/")
        server["base_url"] = base + "/v1"
        server["wireguard"] = setup_api.tunnel_status(request, settings)
        return {"health": health, "doctor": _doctor(settings), "server": server}

    def told_of_accounts(request: Request) -> bool:
        """Whether the caller may use the added accounts, or there never were any to be told of."""
        from .. import accounts
        from .app import _trusted_caller

        return _trusted_caller(request, reads=True) or not accounts.ever()

    def may_read_log(request: Request) -> None:
        # A line can name an account anywhere in its text, so it is all of them or none.
        if not told_of_accounts(request):
            raise Forbidden("the log is only shown to this computer or a trusted WireGuard peer")

    @router.get("/ui/api/logs")
    async def logs(request: Request) -> dict[str, Any]:
        may_read_log(request)
        after = _int_param(request, "after", 0, 0, 2**62)
        limit = _int_param(request, "limit", 200, 1, 500)
        level_name = (request.query_params.get("level") or "DEBUG").upper()
        if level_name not in _LEVELS:
            raise InvalidRequest(f"level must be one of {', '.join(_LEVELS)}")
        lines, following, dropped = eventlog.LOGS.since(after, limit=limit, level=_LEVELS[level_name])
        return {"lines": [line.as_dict() for line in lines], "next": following, "dropped": dropped}

    @router.get("/ui/api/logs/stream")
    async def log_stream(request: Request) -> StreamingResponse:
        may_read_log(request)
        after = _int_param(request, "after", 0, 0, 2**62)
        return StreamingResponse(_log_events(after, lambda: told_of_accounts(request)), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    @router.get("/ui/api/requests")
    async def requests(request: Request) -> dict[str, Any]:
        limit = _int_param(request, "limit", eventlog.MAX_REQUESTS, 1, eventlog.MAX_REQUESTS)
        told = told_of_accounts(request)
        return {"requests": [r.as_dict(accounts=told) for r in eventlog.REQUESTS.recent(limit)]}

    @router.get("/ui/api/projects")
    async def projects() -> dict[str, Any]:
        return _projects_body(state)

    @router.get("/ui/api/chats")
    async def chats(request: Request) -> dict[str, Any]:
        from ..apikey import default_login
        from ..chat_log import CHATS, parse_age, select

        older = request.query_params.get("older_than")
        try:
            seconds = parse_age(older) if older else None
        except ValueError as exc:
            raise InvalidRequest(f"older_than: {exc}") from None
        now, records, project = time.time(), await CHATS.records_apart(), request.query_params.get("project")

        def row(r: ChatRecord) -> dict[str, Any]:
            return {
                "id": r.id, "title": r.title, "project": r.project or r.project_id, "model": r.model,
                "created": _iso(r.created), "last_used": _iso(r.last_used), "age_s": int(max(0.0, now - r.last_used)),
                "prunable": is_chat_uuid(r.id) and bool(r.owner) and not CHATS.is_running(r.id),
            }

        asked = request.query_params.get("account")
        if asked is None:
            account, _ = default_login(get_settings())
            mine = select(records, account=account)
            rows = [row(r) for r in select(mine, account=account, older_than=seconds, project=project, now=now)]
            return {"chats": rows, "total": len(mine), "path": str(CHATS.path)}

        from . import chat_accounts
        from .app import _trusted_caller

        trusted = _trusted_caller(request, reads=True)
        if not trusted and asked not in ("all", DEFAULT):
            raise not_for_this_caller()
        owners, error = await chat_accounts.owners(records, trusted=trusted)
        shown = {o.account: o for o in owners if asked in ("all", o.id)}
        if not shown and not error:
            raise InvalidRequest("unknown account")
        counts = Counter(r.account for r in records)
        reasons = dict(zip(shown, await asyncio.gather(*(chat_accounts.why_not(o, current_backend) for o in shown.values()))))
        logins = dict(zip(shown, await asyncio.gather(*(chat_accounts.known(o, current_backend) for o in shown.values()))))
        rows = []
        for r in select(records, account=None, every=True, older_than=seconds, project=project, now=now):
            if r.account not in shown:
                continue
            owner = shown[r.account]
            item = row(r) | {"account": owner.id}
            if CHATS.is_running(r.id):
                item["reason"] = "running"
            elif owner.removed:
                item["prunable"] = False
            elif not r.owner:
                item["reason"] = "owner_unknown"
            elif logins[r.account] and r.owner != logins[r.account]:
                item.update(prunable=False, reason="wrong_login")
            rows.append(item)
        return {"chats": rows, "total": sum(counts[account] for account in shown), "path": str(CHATS.path),
                "accounts": [{"id": o.id, "label": o.label, "chats": counts[o.account],
                              **({"reason": reasons[o.account]} if o.account in reasons else {})} for o in owners],
                "accounts_error": error}

    @router.get("/ui/api/mcp")
    async def mcp() -> dict[str, Any]:
        from ..mcp.config import config_path, load_servers

        path = config_path()
        problems: list[str] = []
        try:
            entries = load_servers(path, errors=problems)
        except ConfigError as exc:
            entries, problems = [], [str(exc)]
        return {"path": str(path), "servers": [_server_row(e) for e in entries], "warning": "; ".join(problems) or None}

    @router.get("/ui/api/settings")
    async def settings_list(request: Request) -> dict[str, Any]:
        from ..settings_store import stored_values

        settings = get_settings()
        path = settings.config_path or config_file_path()
        stored = stored_values(path)
        grouped = {key for _, _, keys in _GROUPS for key in keys}
        groups = list(_GROUPS)
        rest = tuple(s.key for s in SETTINGS if s.key not in grouped | UNUSED)
        if rest:
            groups.append(("Other", "Settings not sorted into a group yet.", rest))
        return {
            "path": str(path), "locked_note": _EXPERTS_NOTE,
            "groups": [{"name": name, "description": about,
                        "settings": [_setting_row(SPECS_BY_KEY[k], settings, stored, setup_api.locked_why(k, LOCKED, request))
                                     for k in keys]}
                       for name, about, keys in groups],
        }

    @router.get("/ui/api/models")
    async def models() -> dict[str, Any]:
        from ..fallback import FALLBACK_REASONS, parse_chain, parse_reasons
        from ..model_info import LIVE, model_card, overrides_from
        from ..models import FALLBACK_MODELS, parse_model_id, project_variants
        from ..projects import configured_names

        settings = get_settings()
        overrides = overrides_from(settings)
        ids = list(LIVE.entries()) or list(FALLBACK_MODELS)
        if settings.project_header and settings.list_project_models:
            ids += project_variants(ids, configured_names(settings))
        rows = []
        for model_id in ids:
            card = model_card(model_id, LIVE.entry(model_id), overrides=overrides)
            rows.append({
                "id": model_id, "context": card["context_length"], "max_output": card.get("max_output_tokens"),
                "source": card["context_source"],
                "capabilities": sorted(k for k, v in (card.get("capabilities") or {}).items() if v),
                "project": parse_model_id(model_id).project,
            })
        error = None
        on: list[str] = []
        try:
            parse_chain(settings.fallback_models)
            reasons = parse_reasons(settings.fallback_on)
            on = [r for r in FALLBACK_REASONS if r in reasons]
        except ValueError as exc:
            error = str(exc)
        return {"models": rows, "fallback": {"rules": settings.fallback_models, "on": on, "valid": error is None,
                                             "error": error}}

    @router.get("/ui/api/usage")
    async def usage() -> dict[str, Any]:
        from ..usage import USAGE

        return USAGE.summary()  # what was read last; POST /ui/api/usage/refresh reads Qwen

    @router.get("/ui/api/usage/history")
    async def usage_history(request: Request) -> dict[str, Any]:
        from ..send_log import KEEP_DAYS, SENDS
        from .app import _trusted_caller

        days = _int_param(request, "days", 30, 1, KEEP_DAYS)
        try:
            report = await asyncio.to_thread(SENDS.report, days)
        except ConfigError as exc:
            raise QwenError(str(exc)) from None
        if not _trusted_caller(request, reads=True):  # like the other routes: the added accounts are not named
            report["accounts"] = [account for account in report["accounts"] if account["account"] == DEFAULT]
        return report

    @router.get("/ui/api/update")
    async def update() -> dict[str, Any]:
        from ..updates import UPDATES

        return UPDATES.status()

    @router.get("/ui/api/code")
    async def code_status() -> dict[str, Any]:
        return _code_body()

    # -- writes --------------------------------------------------------------

    @router.post("/ui/api/usage/refresh", dependencies=writes)
    async def usage_refresh(request: Request) -> dict[str, Any]:
        from ..usage import USAGE, login_token

        body = await _body(request)
        force = body.get("refresh") is True and USAGE.stale_for(RECHECK_EVERY)
        transport = (await get_backend()).transport
        return await USAGE.read(transport, await login_token(transport), refresh=force)

    @router.post("/ui/api/usage/reset", dependencies=writes)
    async def usage_reset(request: Request) -> dict[str, Any]:
        from ..usage import USAGE, login_token

        body = await _body(request)
        grant_id = body.get("grantId")
        if not isinstance(grant_id, str) or not grant_id:
            raise FieldErrors({"grantId": "choose a reset card"})
        if body.get("confirm") != f"USE {grant_id}":
            raise FieldErrors({"confirm": f"type USE {grant_id} to use this reset card"})
        log.warning("dashboard: using reset card %s", grant_id)
        transport = (await get_backend()).transport
        return await USAGE.use_reset_card(transport, grant_id, await login_token(transport))

    @router.post("/ui/api/update/check", dependencies=writes)
    async def update_check() -> dict[str, Any]:
        from ..updates import UPDATES

        return await UPDATES.check(force=UPDATES.stale_for(RECHECK_EVERY))  # GitHub allows 60 an hour

    @router.post("/ui/api/code/login", dependencies=writes)
    async def code_login() -> dict[str, Any]:
        from ..code.login_flow import LOGIN

        log.info("dashboard: Qwen Code login started")
        return await LOGIN.start()

    @router.post("/ui/api/code/login/cancel", dependencies=writes)
    async def code_login_cancel() -> dict[str, Any]:
        from ..code.login_flow import LOGIN

        return await LOGIN.cancel()

    @router.post("/ui/api/code/logout", dependencies=writes)
    async def code_logout() -> dict[str, Any]:
        from ..code.login_flow import LOGIN
        from ..code.router import CODE

        await LOGIN.cancel()
        LOGIN.clear()  # an earlier "ok" would still show after the logout
        error = None
        try:
            had = await CODE.auth.logout()
        except QwenError as exc:  # the login is forgotten here either way
            had, error = True, f"logged out here; revoking at auth.qwen.ai failed: {exc.message}"
            log.warning("dashboard: Qwen Code %s", error)
        else:
            log.info("dashboard: %s", "logged out of Qwen Code" if had else "Qwen Code logout: not logged in")
        return {**_code_body(), "logged_out": had, "error": error}

    @router.post("/ui/api/settings", dependencies=writes)
    async def settings_write(request: Request) -> dict[str, Any]:
        from .. import settings_store

        body = await _body(request)
        key = body.get("key")
        if not isinstance(key, str) or key.strip().upper() not in SPECS_BY_KEY:
            raise InvalidRequest(f"unknown setting {str(key)[:80]!r}")
        key = key.strip().upper()
        if key in LOCKED:
            log.warning("dashboard: refused to change %s (locked)", key)
            raise SettingLocked(f"{key} cannot be changed from the dashboard: {LOCKED_NOTE}")
        value = body.get("value")
        if value is not None and not isinstance(value, str):
            raise InvalidRequest("value must be a string, or null to unset it")
        path = config_file_path()
        try:
            start_managed = setup_api.allow(request, {key: value}, body.get("confirm") is True)
            if value is None:
                settings_store.unset_value(key)
                note = settings_store._override_note(key, path)
            else:
                note = settings_store.set_value(key, value)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        running = get_settings()
        source = running.winning_source(key)
        applied = _apply_live(running, key, value)
        restart = not applied and key in _RESTART and source not in ("flag", "env", ".env")
        if applied:
            state.pending.discard(key)
        else:
            state.pending.add(key)
        if source in ("flag", "env", ".env"):
            note = note or f"{key} comes from {'the command line' if source == 'flag' else source}, which wins over {path}"
        elif restart:
            note = note or "takes effect the next time qwen-proxy starts"
        log.info("dashboard: %s %s in %s%s", "unset" if value is None else "set", key, path,
                 "" if applied else " (not applied to the running server)")
        if applied:
            await setup_api.follow({key: value}, start_managed)
        return {"ok": True, "applied": applied, "restart": restart, "note": note}

    @router.post("/ui/api/chats/prune", dependencies=writes)
    async def chats_prune(request: Request) -> dict[str, Any]:
        from ..chat_log import CHATS, parse_age, select
        from . import chat_accounts
        from .app import _trusted_caller

        body = await _body(request)
        ids = _id_list(body)
        older, seconds = body.get("older_than"), None
        if older is not None:
            try:
                seconds = parse_age(older if isinstance(older, str) else "")
            except ValueError as exc:
                raise InvalidRequest(f"older_than: {exc}") from None

        def unused(wanted: list[str]) -> list[str]:
            old = {r.id for r in select(CHATS.current(), account=account, older_than=seconds)}
            return [i for i in wanted if i in old and not CHATS.is_running(i)]

        asked = body.get("account", DEFAULT)
        if not isinstance(asked, str):
            raise InvalidRequest("account must be the id of an account")
        if asked != DEFAULT and not _trusted_caller(request):
            raise not_for_this_caller()
        owner = await chat_accounts.named(asked, await CHATS.records_apart())
        if owner is None:
            raise InvalidRequest("unknown account; nothing was deleted")
        if owner.removed:
            raise InvalidRequest("that account was removed, so its chats can only be forgotten here; nothing was deleted")
        account = owner.account
        mine = {r.id for r in select(await CHATS.records_apart(), account=account)}
        foreign = [i for i in ids if i not in mine or not is_chat_uuid(i)]
        if foreign:
            raise InvalidRequest(f"{len(foreign)} id(s) are not chats qwen-proxy created for this login "
                                 f"(first: {foreign[0]!r}); nothing was deleted")
        if body.get("confirm") != f"DELETE {len(ids)}":
            raise InvalidRequest(f"confirm must be exactly 'DELETE {len(ids)}'")
        named = "account" in body
        if not named and not get_settings().browser and account is None:
            raise InvalidRequest("QWEN_BROWSER=0 needs QWEN_API_KEY to delete chats")
        report, reason = await chat_accounts.delete(owner, ids, unused, get_backend, current_backend)
        await chat_accounts.remove(report.removed)
        log.info("dashboard: deleted %d chat(s)%s, already gone %d, failed %d%s%s", len(report.deleted),
                 f" of account {owner.label}" if owner.config is not None else "",
                 len(report.gone), len(report.failed), f", used since and kept {len(report.kept)}" if report.kept else "",
                 f"; stopped: {report.stopped}" if report.stopped else "")
        errors = [f"{chat_id}: {why}" for chat_id, why in report.failed.items()]
        # What is wrong with an account can name a file, so it is only the reason: the page has words for each.
        said = report.stopped
        if report.cause is None or isinstance(report.cause, AccountError):
            said = None if named else reason
        if said:
            errors.append(f"stopped: {said}")
        if not named and older is None and report.kept:
            errors.append(f"kept {len(report.kept)} chat(s) in use or no longer recorded")
        return {"deleted": len(report.deleted), "gone": len(report.gone), "failed": len(report.failed),
                **({"kept": len(report.kept)} if named or older is not None else {}), "errors": errors,
                **({"stopped": None if reason is None else {"reason": reason, "message": said}} if named else {})}

    @router.post("/ui/api/chats/forget", dependencies=writes)
    async def chats_forget(request: Request) -> dict[str, Any]:
        from ..chat_log import CHATS
        from . import chat_accounts

        ids = _id_list(await _body(request))
        idle = [i for i in ids if not CHATS.is_running(i)]
        await CHATS.records_apart()
        idle = [i for i in idle if not CHATS.is_running(i)]  # a turn may have started while the read waited
        kept = len(ids) - len(idle)
        count = await chat_accounts.remove(idle)
        log.info("dashboard: forgot %d chat(s); they are still on chat.qwen.ai", count)
        return {"forgotten": count, **({"kept": kept} if kept else {})}

    @router.post("/ui/api/mcp/{name}/tools", dependencies=writes)
    async def mcp_tools(name: str) -> dict[str, Any]:
        tools, error = await probe(name)
        rows = [{"name": t.tool, "description": t.description, "allowed": t.allowed, "auto": t.auto_approve}
                for t in tools]
        return {"ok": error is None, "tools": rows, "error": error}

    @router.post("/ui/api/mcp/{name}", dependencies=writes)
    async def mcp_write(name: str, request: Request) -> dict[str, Any]:
        from ..mcp.config import set_allowed_tools, set_auto_approve, set_disabled

        body = await _body(request)
        disabled = body.get("disabled")
        if disabled is not None and not isinstance(disabled, bool):
            raise InvalidRequest("disabled must be true or false")
        approve, allowed = _bool_map(body, "auto_approve"), _bool_map(body, "allowed")
        if disabled is None and not approve and not allowed:
            raise InvalidRequest("nothing to change: send disabled, auto_approve or allowed")
        path, entry = _mcp_entry(name)
        try:
            if disabled is not None:
                set_disabled(path, name, disabled)
            if approve:
                set_auto_approve(path, name, [t for t, on in approve.items() if on], True)
                set_auto_approve(path, name, [t for t, on in approve.items() if not on], False)
            if allowed:
                every = None
                if entry.allowed_tools is None and not all(allowed.values()):
                    every = state.tools.get(name)
                    if every is None:
                        tools, error = await probe(name)
                        if error is not None:
                            raise InvalidRequest(f"{name}: cannot list its tools to block one: {error}")
                        every = [t.tool for t in tools]
                set_allowed_tools(path, name, allowed, every)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        log.info("dashboard: changed MCP server %s in %s", name, path)
        return _server_row(_mcp_entry(name)[1])

    @router.post("/ui/api/captcha/focus", dependencies=writes)
    async def captcha_focus(request: Request) -> dict[str, Any]:
        from . import attention

        try:
            account = await attention.named(request)
            backend = await get_backend() if account is None else attention.in_use(account)
            transport = backend.transport if backend is not None else None
            focus = getattr(transport, "focus", None)
            ok = getattr(transport, "kind", None) == "browser" and callable(focus) and bool(await focus())
        except Exception as exc:  # best effort, like the captcha flow's own focus
            log.info("dashboard: could not bring the browser to the front: %s", classify(exc).message)
            ok = False
        return {"ok": ok}

    @router.post("/ui/api/captcha/recheck", dependencies=writes)
    async def captcha_recheck(request: Request) -> dict[str, str]:
        from ..browser import BrowserTransport
        from . import attention

        try:
            account = await attention.named(request)

            def existing() -> ChatBackend | None:
                return current_backend() if account is None else attention.in_use(account)

            backend = existing()
            transport = backend.transport if backend is not None else None
            if isinstance(transport, BrowserTransport):
                def current() -> bool:
                    return existing() is backend and backend.transport is transport

                result = await transport.recheck_captcha(current)
                if result in ("clear", "cooldown", "verification"):
                    return {"state": result}
        except Exception:  # never expose a page error or backend details
            pass
        return {"state": "unavailable"}

    @router.post("/ui/api/account/recheck", dependencies=writes)
    async def account_recheck() -> list[dict[str, Any]]:
        settings = get_settings()
        now = time.monotonic()
        if state.rechecked is None or now - state.rechecked >= RECHECK_EVERY:
            state.rechecked = now
            await _recheck(settings, get_backend)
        return _doctor(settings)

    # -- adding and editing MCP servers and projects -------------------------

    @router.post("/ui/api/mcp", dependencies=writes)
    async def mcp_add(request: Request) -> dict[str, Any]:
        from ..mcp.config import config_path, describe_target, save_server, server_names

        entry = _entry_from_form(await _body(request), None)
        path = config_path()
        try:
            if entry.name in server_names(path):
                raise McpExists(f"an MCP server named {entry.name!r} exists already")
            save_server(path, entry)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        log.warning("dashboard: added MCP server %s (%s): %s", entry.name, entry.transport, describe_target(entry))
        return _server_row(entry)

    @router.put("/ui/api/mcp/{name}", dependencies=writes)
    async def mcp_edit(name: str, request: Request) -> dict[str, Any]:
        from ..mcp.config import describe_target, replace_server, server_names

        body = await _body(request)
        path, old = _mcp_entry(name)
        entry = _entry_from_form(body, old)
        try:
            if entry.name != name and entry.name in server_names(path):
                raise McpExists(f"an MCP server named {entry.name!r} exists already")
            if not replace_server(path, name, entry):
                raise NotFound(f"no MCP server named {name!r} in {path}")
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        log.warning("dashboard: changed MCP server %s%s (%s): %s", name, f" -> {entry.name}" if entry.name != name else "",
                    entry.transport, describe_target(entry))
        state.tools.pop(name, None)
        return _server_row(_mcp_entry(entry.name)[1])

    @router.delete("/ui/api/mcp/{name}", dependencies=writes)
    async def mcp_delete(name: str, request: Request) -> dict[str, Any]:
        from ..mcp.config import config_path, describe_target, load_servers, remove_server

        body = await _body(request)
        if body.get("confirm") != name:
            raise FieldErrors({"confirm": f"type the server name {name!r} to delete it"})
        path = config_path()
        try:
            entry = next((e for e in load_servers(path, errors=[]) if e.name == name), None)
            removed = remove_server(path, name)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        if not removed:
            raise NotFound(f"no MCP server named {name!r} in {path}")
        log.warning("dashboard: deleted MCP server %s: %s", name,
                    describe_target(entry) if entry is not None else "(an entry that did not load)")
        state.tools.pop(name, None)
        return {"removed": True}

    # A POST: each listing replaces the import keys of the one before.
    @router.post("/ui/api/mcp/import/claude/list", dependencies=writes)
    async def mcp_import_list() -> dict[str, Any]:
        from ..mcp.config import claude_candidates, config_path, describe_target

        settings = get_settings()
        try:
            candidates = claude_candidates(projects=[Path(d) for d in settings.project_map], path=config_path())
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        listing = secrets.token_hex(16)  # keys of an earlier listing stop working
        expires = time.monotonic() + IMPORT_TTL
        state.imports = {}
        rows = []
        for candidate in candidates:
            entry = candidate.entry
            seed = json.dumps([listing, candidate.source, entry.name, entry.transport, entry.command, entry.args,
                               entry.url])
            key = hashlib.sha256(seed.encode()).hexdigest()[:32]
            state.imports[key] = (expires, candidate)
            rows.append({"key": key, "name": entry.name, "transport": entry.transport,
                         "target": describe_target(entry), "source": candidate.source, "status": candidate.status,
                         "note": candidate.reason or None})
        return {"candidates": rows}

    @router.post("/ui/api/mcp/import/claude", dependencies=writes)
    async def mcp_import(request: Request) -> dict[str, Any]:
        from ..mcp.config import config_path, describe_target, merge_candidates

        keys = (await _body(request)).get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > MAX_IDS or not all(isinstance(k, str) for k in keys):
            raise FieldErrors({"keys": f"choose 1 to {MAX_IDS} servers to import"})
        now = time.monotonic()
        found = [state.imports.get(key) for key in dict.fromkeys(keys)]
        if any(item is None or item[0] < now for item in found):
            raise StaleImport("the list of Claude servers is out of date: list them again")
        chosen = [item[1] for item in found if item is not None]
        for key in keys:
            state.imports.pop(key, None)
        skipped = [{"name": c.entry.name, "reason": f"{c.status}: {c.reason}"} for c in chosen if c.status != "new"]
        try:
            done = merge_candidates(config_path(), [c for c in chosen if c.status == "new"])
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        imported = []
        for fresh in done:
            if fresh.status == "new":
                imported.append(fresh.entry.name)
                log.warning("dashboard: imported MCP server %s (%s) from %s: %s", fresh.entry.name,
                            fresh.entry.transport, fresh.source, describe_target(fresh.entry))
            else:
                skipped.append({"name": fresh.entry.name, "reason": f"{fresh.status}: {fresh.reason}"})
        return {"imported": imported, "skipped": skipped}

    @router.post("/ui/api/projects", dependencies=writes)
    async def project_add(request: Request) -> dict[str, Any]:
        from ..projects import PROJECTS, project_dir_key

        name, directory, make_default = _project_form(await _body(request))
        running = get_settings()
        updates: dict[str, str | None] = {}
        if not any(a.casefold() == name.casefold() for a in running.projects_allowed):
            updates["QWEN_PROJECTS_ALLOWED"] = ",".join([*running.projects_allowed, name])
        if directory:
            mapping = {d: n for d, n in running.project_map.items() if project_dir_key(d) != project_dir_key(directory)}
            mapping[directory] = name
            updates["QWEN_PROJECT_MAP"] = _map_text(mapping)
        if make_default and running.project != name:
            updates["QWEN_PROJECT"] = name
            if running.project_id:
                updates["QWEN_PROJECT_ID"] = None  # a pinned id would still beat the new default name
        try:
            notes = _save_settings(state, updates)
        except ConfigError as exc:
            raise FieldErrors({"name": str(exc)}) from None
        if "QWEN_PROJECT" in updates:
            PROJECTS.forget_default()
        log.info("dashboard: project %s added%s%s", name, f" for {directory}" if directory else "",
                 " as the default" if make_default else "")
        return _projects_body(state, "; ".join(notes) or None)

    @router.delete("/ui/api/projects/{name:path}", dependencies=writes)
    async def project_remove(name: str) -> dict[str, Any]:
        from ..projects import PROJECTS

        running = get_settings()
        folded = name.strip().casefold()
        allowed = [a for a in running.projects_allowed if a.casefold() != folded]
        mapping = {d: n for d, n in running.project_map.items() if n.casefold() != folded}
        updates: dict[str, str | None] = {}
        if len(allowed) != len(running.projects_allowed):
            updates["QWEN_PROJECTS_ALLOWED"] = ",".join(allowed) or None
        if len(mapping) != len(running.project_map):
            updates["QWEN_PROJECT_MAP"] = _map_text(mapping)
        if running.project and running.project.casefold() == folded:
            updates["QWEN_PROJECT"] = None
            if running.project_id:
                updates["QWEN_PROJECT_ID"] = None
        if not updates:
            raise NotFound(f"no project named {name!r} in the settings")
        try:
            notes = _save_settings(state, updates)
        except ConfigError as exc:
            raise InvalidRequest(str(exc)) from None
        if "QWEN_PROJECT" in updates:
            PROJECTS.forget_default()
        log.info("dashboard: project %s removed from the settings (nothing deleted at Qwen)", name)
        return _projects_body(state, "; ".join(notes) or None)

    from .retitle_api import add_routes as add_retitle_routes

    add_retitle_routes(router, writes, get_backend, current_backend)
    add_account_routes(router, writes, get_backend, current_backend, signed_in)
    add_control_routes(router, writes)
    add_live_routes(router, writes, state.live)
    setup_api.add_routes(router, writes, lambda updates: _save_settings(state, updates))

    @router.api_route("/ui/{rest:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def nothing_here(rest: str) -> None:
        raise NotFound("no such dashboard path")

    async def probe(name: str) -> tuple[list[Any], str | None]:
        from ..mcp.config import log_path_for, probe_tools

        path, entry = _mcp_entry(name)
        try:
            tools, report = await asyncio.wait_for(
                probe_tools(entry, timeout=PROBE_TIMEOUT, log_path=log_path_for(path)), PROBE_TIMEOUT + 15)
        except asyncio.TimeoutError:
            return [], f"no answer within {PROBE_TIMEOUT:g}s"
        except Exception as exc:  # a server that cannot start is a finding, not a dashboard error
            return [], str(exc) or type(exc).__name__
        if not tools:
            return [], report or "no tools"
        state.tools[name] = [t.tool for t in tools]
        return tools, None

    app.include_router(router)


async def _recheck(settings: Settings, get_backend: GetBackend) -> None:
    """Read the login and the account settings from Qwen now (GETs only, as ``qwen-proxy doctor`` does)."""
    from ..account import ACCOUNT
    from ..apikey import KEYS, default_login

    try:
        backend = await get_backend()
        _, key = default_login(settings)
        login_token = (await KEYS.access_token(key, backend.transport)).access if key else None
        ACCOUNT.logged_in = await backend.logged_in(login_token)
        if ACCOUNT.logged_in:
            await ACCOUNT.check(backend.transport, login_token, force=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("dashboard: account check failed: %s", classify(exc).message)
        ACCOUNT.logged_in = None


async def _log_events(after: int, shown: Callable[[], bool] = lambda: True) -> AsyncIterator[str]:
    """New log lines as SSE events until the client leaves (the response is cancelled), it may not see them any more
    (``shown``) or the server stops."""
    last = after if after <= eventlog.LOGS.last_seq else 0
    quiet = 0.0
    while not eventlog.stopping() and shown():
        lines, following, _ = eventlog.LOGS.since(last, limit=500)
        last = following
        for line in lines:
            yield f"data: {json.dumps(line.as_dict(), ensure_ascii=False)}\n\n"
        if lines:
            quiet = 0.0
            continue
        if await eventlog.LOGS.wait(last, POLL_SECONDS):
            continue
        quiet += POLL_SECONDS
        if quiet >= KEEPALIVE_SECONDS:
            quiet = 0.0
            yield ": keep-alive\n\n"
