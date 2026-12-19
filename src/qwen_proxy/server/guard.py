"""Host and Origin checks on every request: the server answers local API clients only.

Public API: RequestGuard, loopback_host.

Any web page can POST to ``http://127.0.0.1:<port>`` without a CORS preflight
(``text/plain`` or a form), and DNS rebinding can point a page's own origin at the
proxy. Browsers always send ``Host`` and, on those requests, ``Origin``; API clients
(curl, the OpenAI SDK, Enma Studio) send no Origin. So the Host must be a loopback
name with the server's port, the QWEN_PUBLIC_URL host or one in
QWEN_PROXY_ALLOWED_HOSTS, and an Origin, when present, must be loopback or in
QWEN_PROXY_ALLOWED_ORIGINS. Those origins also get CORS: preflights are answered
and responses carry ``Access-Control-Allow-Origin``. Neither the dashboard (``/ui``)
nor the local MCP endpoint (``/mcp``) gets CORS. The optional WireGuard socket
has its own stricter checks and never goes through these allowlists or CORS.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import wireguard
from ..settings import Settings, get_settings

__all__ = ["RequestGuard", "loopback_host"]

log = logging.getLogger("qwen_proxy.server")

_DEFAULT_PORTS = {"http": 80, "https": 443}
# An Origin is exactly scheme://host[:port]; anything else (a path, userinfo, "localhost:8090.evil.com") is foreign.
_ORIGIN = re.compile(r"(https?)://(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::(\d{1,5}))?")
_CORS_METHODS = "GET, POST, HEAD, OPTIONS"
_CORS_HEADERS = "authorization, content-type, x-api-key, x-qwen-project"


def loopback_host(name: str) -> bool:
    """``localhost``, ``*.localhost`` or a loopback IP (``127.0.0.0/8``, ``::1``)."""
    name = name.strip("[]").lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _host_port(value: str) -> tuple[str, int | None] | None:
    """``name[:port]`` (IPv6 in brackets) as (lower-case name, port or None); None when malformed."""
    if not value or any(c in value for c in "@/?#\\ "):
        return None
    try:
        parts = urlsplit("//" + value)
        name, port = parts.hostname, parts.port
    except ValueError:
        return None
    return (name, port) if name else None


def _allowed_hosts(settings: Settings) -> list[str]:
    entries = list(settings.allowed_hosts)
    if settings.public_url:
        public = urlsplit(settings.public_url.strip())
        if public.netloc:
            entries.append(public.netloc)
    return entries


def _host_problem(scope: Scope, host: str | None, settings: Settings) -> str | None:
    if host is None:
        return None  # only HTTP/1.0 clients omit Host, and no browser is one
    parsed = _host_port(host)
    if parsed is None:
        return f"malformed Host header {host!r}"
    name, port = parsed
    scheme = scope.get("scheme", "http")
    port = port if port is not None else _DEFAULT_PORTS.get(scheme, 80)
    for entry in _allowed_hosts(settings):
        if entry.strip() == "*":
            return None
        allowed = _host_port(entry.strip())
        if allowed and allowed[0] == name and allowed[1] in (None, port):
            return None
    server = scope.get("server") or (None, None)
    server_port = server[1] if server[1] is not None else _DEFAULT_PORTS.get(scheme, 80)
    if loopback_host(name) and port == server_port:
        return None
    return (
        f"Host {host!r} is not allowed: the proxy answers loopback names on port {server_port}; "
        "add the host to QWEN_PROXY_ALLOWED_HOSTS to allow it"
    )


def _origin_problem(origin: str, settings: Settings) -> str | None:
    wanted = origin.strip().lower().rstrip("/")
    for entry in settings.allowed_origins:
        entry = entry.strip().lower().rstrip("/")
        if entry == "*" or entry == wanted:
            return None
    match = _ORIGIN.fullmatch(wanted)
    if match and int(match[3] or 80) <= 65535 and loopback_host(match[2]):
        return None
    return (
        f"requests from the web page {origin!r} are refused; "
        "add its origin to QWEN_PROXY_ALLOWED_ORIGINS to allow it"
    )


class RequestGuard:
    """ASGI middleware refusing (403) a non-local Host or a foreign Origin, before any endpoint runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        settings = get_settings()
        origin = headers.get("origin")
        code = "forbidden_host"
        if settings.wireguard and _tunnel_request(scope, headers, settings):
            if wireguard.trusted(scope, settings):
                await self.app(scope, receive, send)
                return
            problem = "WireGuard requests require a direct peer on the configured listener and the same origin"
        else:
            problem = _host_problem(scope, headers.get("host"), settings)
        if problem is None and origin is not None:
            problem = _origin_problem(origin, settings)
            code = "forbidden_origin"
        path = scope.get("path", "")
        if problem is None and origin is not None and not _is_ui(path) and path.rstrip("/") != "/mcp":
            if scope.get("method") == "OPTIONS" and "access-control-request-method" in headers:
                await _preflight(origin, headers)(scope, receive, send)
                return
            send = _with_cors(send, origin)
        if problem is None:
            await self.app(scope, receive, send)
            return
        log.warning("refused %s %s: %s", scope.get("method"), scope.get("path"), problem)
        body = {"error": {"message": problem, "type": "invalid_request_error", "code": code}}
        await JSONResponse(body, status_code=403)(scope, receive, send)


def _tunnel_request(scope: Scope, headers: Headers, settings: Settings) -> bool:
    # In dual-bind mode only the loopback socket may use the general Host policy.
    server = scope.get("server")
    if not server or not server[0] or not loopback_host(server[0]):
        return True
    # Reserve the tunnel Host even when the primary listener allows '*'.
    address = settings.wireguard.partition("/")[0]
    return any(parsed and parsed[0].rstrip(".") == address
               for parsed in map(_host_port, headers.getlist("host")))


def _is_ui(path: str) -> bool:
    return path == "/ui" or path.startswith("/ui/")


def _preflight(origin: str, headers: Headers) -> Response:
    return Response(status_code=204, headers={
        "access-control-allow-origin": origin,
        "access-control-allow-methods": _CORS_METHODS,
        "access-control-allow-headers": headers.get("access-control-request-headers") or _CORS_HEADERS,
        "access-control-max-age": "600",
        "vary": "Origin",
    })


def _with_cors(send: Send, origin: str) -> Send:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            response = MutableHeaders(scope=message)
            response["access-control-allow-origin"] = origin
            response.add_vary_header("Origin")
        await send(message)

    return wrapped
