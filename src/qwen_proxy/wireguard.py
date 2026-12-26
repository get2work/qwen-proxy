"""The optional second listener: interface validates its address, trusted checks one ASGI request."""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING

from starlette.datastructures import Headers

if TYPE_CHECKING:
    from starlette.types import Scope

    from .settings import Settings

__all__ = ["interface", "trusted", "cut_off"]

_PRIVATE = tuple(ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _usable(address: ipaddress.IPv4Address, network: ipaddress.IPv4Network) -> bool:
    # Both ends of a point-to-point /31 and the single address of a /32 are usable.
    return address in network and (
        network.prefixlen >= 31 or address not in (network.network_address, network.broadcast_address)
    )


def interface(value: str) -> ipaddress.IPv4Interface | None:
    """A literal RFC 1918 host with an explicit /24 through /32, or empty to disable."""
    if value == "":
        return None
    try:
        address = ipaddress.IPv4Interface(value)
    except (ValueError, TypeError):
        raise ValueError("expected a private IPv4 address and prefix, e.g. 10.77.0.5/24") from None
    if (str(address) != value or address.network.prefixlen < 24
            or not any(address.ip in block for block in _PRIVATE) or not _usable(address.ip, address.network)):
        raise ValueError("expected an RFC 1918 host address with /24 through /32, e.g. 10.77.0.5/24")
    return address


def cut_off(scope: Scope, tunnel: ipaddress.IPv4Interface) -> str | None:
    """For a currently trusted peer, what a change of the trusted network would mean."""
    client = scope["client"]
    assert client is not None  # trusted() checked it
    peer = ipaddress.IPv4Address(client[0])
    if _usable(peer, tunnel.network):
        return None
    return (f"After a restart this device ({peer}) cannot open the dashboard: its address is not a usable peer address "
            f"in {tunnel.network}. Change the setting on this computer or from a device still in that network.")


def trusted(scope: Scope, settings: Settings) -> bool:
    """Authorize only direct peers on the second socket. Never infer the listener or peer from headers."""
    server, client = scope.get("server"), scope.get("client")
    if not settings.wireguard or not server or not client or scope.get("scheme", "http") != "http":
        return False
    try:
        tunnel = interface(settings.wireguard)
        if "%" in settings.host or not ipaddress.ip_address(settings.host).is_loopback:
            return False
        peer = ipaddress.IPv4Address(client[0])
    except ValueError:
        return False
    port = settings.port
    if tunnel is None or not 0 < port <= 65535 or tuple(server) != (str(tunnel.ip), port):
        return False
    if not _usable(peer, tunnel.network):
        return False

    headers = Headers(raw=[(name.lower(), value) for name, value in scope.get("headers", ())])
    if any(k in ("forwarded", "via", "x-real-ip", "x-forwarded") or k.startswith("x-forwarded-") for k in headers):
        return False
    host = f"{tunnel.ip}:{port}"
    authorities = (host, str(tunnel.ip)) if port == 80 else (host,)
    hosts = headers.getlist("host")
    if len(hosts) != 1 or hosts[0] not in authorities:
        return False
    origins = headers.getlist("origin")
    sites = headers.getlist("sec-fetch-site")
    if sites == ["none"]:  # Direct navigation from the address bar, not a fetch from another page.
        return not origins and scope.get("method") in ("GET", "HEAD")
    if origins and not any(origins == [f"http://{authority}"] for authority in authorities):
        return False
    return sites in ([], ["same-origin"])
