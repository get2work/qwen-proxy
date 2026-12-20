"""Control window links for the active tray snapshot, built on the background worker."""

from __future__ import annotations

import asyncio
import ipaddress
from urllib.parse import urlsplit

from .tray_process import ProxyStatus, _origin
from .wireguard import interface


async def _has_mcp(origin: str) -> bool:
    import aiohttp

    # The running MCP middleware answers non-POST requests with 405, even on HEAD.
    timeout = aiohttp.ClientTimeout(total=1.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as http:
            async with http.head(origin + "/mcp", allow_redirects=False) as response:
                return response.status == 405 and response.headers.get("Allow") == "POST"
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


def links_for(snapshot: ProxyStatus) -> tuple[tuple[str, str], ...]:
    if snapshot.state not in ("running", "external"):
        return ()
    origin = snapshot.origin or (snapshot.url or "").removesuffix("/ui")
    try:
        url = urlsplit(origin)
        host = ipaddress.ip_address(url.hostname or "")
        port = url.port
        if not port or not host.is_loopback or "%" in origin or origin != _origin(str(host), port):
            return ()
    except ValueError:
        return ()

    dashboard = snapshot.url == origin + "/ui"
    paths = [("Dashboard", "/ui")] if dashboard else []
    paths.extend([("API base", "/v1"), ("Models", "/v1/models"), ("Chat", "/v1/chat/completions")])
    if asyncio.run(_has_mcp(origin)):
        paths.append(("MCP", "/mcp"))
    if dashboard:
        paths.append(("Verification", "/ui#verify"))

    links = [(label, origin + path) for label, path in paths]
    if snapshot.state == "running" and snapshot.wireguard:
        try:
            tunnel = interface(snapshot.wireguard)
        except ValueError:
            tunnel = None
        if tunnel is not None:
            base = _origin(str(tunnel.ip), port)
            links.extend(("WireGuard " + label, base + path) for label, path in paths)
    return tuple(links)
