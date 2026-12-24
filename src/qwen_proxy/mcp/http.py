"""Local Streamable HTTP MCP on the proxy's own socket.

Public API: endpoint_url, McpEndpoint. The banner and /health share the startup SDK check.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import logging
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from ..wireguard import trusted

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

    from ..settings import Settings

__all__ = ["endpoint_url", "McpEndpoint"]

log = logging.getLogger("qwen_proxy.mcp.http")


def _loopback_ip(host: str) -> bool:
    try:
        return bool(host) and "%" not in host and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local_host(host: str) -> bool:
    if ":" in host:
        return host.startswith("[") and host.endswith("]") and _loopback_ip(host[1:-1])
    return host == "localhost" or _loopback_ip(host)


# One process-wide Settings per run. Cache failed imports too: /health is polled.
_checked: tuple[weakref.ReferenceType[Settings], type | None] | None = None


def _manager_class(settings: Settings) -> type | None:
    global _checked
    if _checked is not None and _checked[0]() is settings:
        return _checked[1]
    manager = None
    try:
        if importlib.util.find_spec("mcp") is not None:
            # build_server also needs the lowlevel API, not just the HTTP transport.
            import mcp.types  # noqa: F401
            from mcp.server.lowlevel import Server  # noqa: F401
            from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

            manager = StreamableHTTPSessionManager
    except Exception as exc:  # incompatible optional dependencies can fail during module initialization
        log.warning("MCP endpoint unavailable: %s: %s; check the [mcp] extra", type(exc).__name__, exc)
    _checked = weakref.ref(settings), manager
    return manager


def endpoint_url(settings: Settings) -> str | None:
    """The local endpoint, never the advertised public URL or a configured upstream proxy."""
    host = settings.host.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if not _local_host(host) or not 0 < settings.port <= 65535:
        return None
    if _manager_class(settings) is None:
        return None
    return f"http://{host}:{settings.port}/mcp"


def _local_request(scope: Scope, port: int, *, typed: bool = False) -> bool:
    """Whether a program or page of this computer asks. ``typed``: so may an address the person typed into a browser."""
    from starlette.datastructures import Headers

    client, server = scope.get("client"), scope.get("server")
    if not client or not _loopback_ip(client[0]) or not server or server[1] != port:
        return False
    if server[0] != "localhost" and not _loopback_ip(server[0]):
        return False
    headers = Headers(scope=scope)
    if any(k in ("forwarded", "x-real-ip") or k.startswith("x-forwarded-") for k in headers):
        return False
    hosts = headers.getlist("host")
    if len(hosts) != 1:
        return False
    host = hosts[0].lower()
    name = host.removesuffix(f":{port}")
    if (name == host and port != 80) or not _local_host(name):
        return False
    return (headers.getlist("origin") in ([], [f"http://{host}"])
            and headers.getlist("sec-fetch-site") in ([], ["same-origin"], *([["none"]] if typed else [])))


class McpEndpoint:
    """Exact ASGI path behind RequestGuard. A Starlette Mount would redirect /mcp to /mcp/."""

    def __init__(self) -> None:
        self._handle: ASGIApp | None = None
        self._settings: Settings | None = None

    @asynccontextmanager
    async def run(self, settings: Settings) -> AsyncIterator[None]:
        url = endpoint_url(settings)
        if url is None:
            yield
            return
        manager_class = _manager_class(settings)
        assert manager_class is not None
        try:
            from .server import QwenTools, build_server

            tools = QwenTools(url=url.removesuffix("/mcp"), model=settings.mcp_model,
                              timeout=settings.mcp_timeout, mcp_config=settings.mcp_config)
            manager = manager_class(app=build_server(tools), stateless=True)
        except (ImportError, TypeError, AttributeError) as exc:
            global _checked
            _checked = weakref.ref(settings), None
            log.warning("MCP endpoint unavailable: %s", exc)
            yield
            return

        # The SDK manager owns a task group and its run() may only be entered once.
        async with manager.run():
            self._settings = settings
            self._handle = manager.handle_request
            try:
                yield
            finally:
                self._handle = None
                self._settings = None

    def middleware(self, app: ASGIApp) -> ASGIApp:
        from starlette.responses import Response

        async def route(scope: Scope, receive: Receive, send: Send) -> None:
            settings = self._settings
            if scope["type"] != "http" or scope["path"] != "/mcp" or self._handle is None or settings is None:
                await app(scope, receive, send)
            elif not (_local_request(scope, settings.port) or trusted(scope, settings)):
                await Response(status_code=403)(scope, receive, send)
            elif scope["method"] != "POST":
                # Stateless: no session to delete and no standalone GET event stream.
                await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            else:
                await self._handle(scope, receive, send)

        return route
