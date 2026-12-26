"""Plain startup panel for the serving terminal."""

import re
from urllib.parse import quote, urlsplit

from . import __version__
from .contracts import DEFAULT_MODEL
from .mcp.http import endpoint_url
from .server.guard import loopback_host
from .settings import Settings, display_url
from .tunnel import TUNNEL


def banner(settings: Settings) -> str:
    transport = "Chrome (DevTools)" if settings.browser else "HTTP (no browser)"
    lines = [
        f"  qwen-proxy {__version__}  |  {transport} transport",
        "  " + "-" * 56,
        f"  Default model   {DEFAULT_MODEL}",
    ]
    if settings.mlx_mode in ("managed", "external"):
        model = "Qwen3.5 9B 4bit" if settings.mlx_model == "9b" else "Qwen3.5 4B 4bit"
        if settings.mlx_mode == "managed":
            lines.append(f"  Local assist    Loading {model}")
        else:
            label = "custom model" if settings.mlx_model_id else model
            lines.append(f"  Local assist    External configured ({label})")
    if settings.project_id:
        lines.append("  Project         Set by ID")
    elif settings.project:
        name = settings.project if settings.project.isascii() and settings.project.isprintable() else "Set by name"
        lines.append(f"  Project         {name[:60]}")

    # Never echo userinfo, query or fragment.
    try:
        url = urlsplit(display_url(settings))
        host = (url.hostname or "").encode("idna").decode("ascii")
        if url.scheme not in ("http", "https") or not re.fullmatch(r"[a-zA-Z0-9_.:-]+", host):
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if url.port is not None:
            authority += f":{url.port}"
        path = quote(re.sub(r"%(?![0-9a-fA-F]{2})", "%25", url.path), safe="/%")
        base = f"{url.scheme}://{authority}{path}"
    except ValueError:
        lines.extend(["", "  Links unavailable. Check QWEN_PUBLIC_URL and QWEN_HOST."])
    else:
        lines.append("")
        if settings.ui:
            lines.extend([f"  Web UI          {base}/ui", f"  Logs            {base}/ui#logs", ""])
        lines.extend([
            f"  API base        {base}/v1",
            f"  Models          {base}/v1/models",
            f"  Chat            {base}/v1/chat/completions",
        ])
    mcp = endpoint_url(settings)
    unavailable = "[mcp] extra required" if loopback_host(settings.host) else "local binds only"
    lines.extend(["", f"  MCP (HTTP)      {mcp or unavailable}"])
    if settings.wireguard and 0 < settings.port <= 65535:
        from .wireguard import interface

        try:
            tunnel = interface(settings.wireguard)
        except ValueError:
            tunnel = None
        if tunnel is not None:
            paths = ("/ui  " if settings.ui else "") + "/v1" + ("  /mcp" if mcp else "")
            lines.append(f"  WireGuard       http://{tunnel.ip}:{settings.port}   {paths}"
                         + ("   (once the tunnel is up)" if TUNNEL.state == "waiting" else ""))
    lines.extend(["", "  Ctrl+C to stop"])
    return "\n".join(lines)
