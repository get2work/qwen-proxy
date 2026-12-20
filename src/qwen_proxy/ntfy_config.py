"""Validate the secret ntfy endpoint without resolving the host."""

import ipaddress
import re

# Match the raw input: URL parsers can discard controls, empty ports and empty queries.
_ENDPOINT = re.compile(
    r"https://([a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\])(?::([0-9]{1,5}))?/[a-z0-9_-]{1,64}",
    re.ASCII | re.IGNORECASE,
)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII | re.IGNORECASE)


def _valid_host(host: str) -> bool:
    try:
        if host.startswith("["):
            ipaddress.IPv6Address(host[1:-1])
        elif re.fullmatch(r"[0-9]+|0[xX][0-9a-fA-F]+", host.rsplit(".", 1)[-1]):
            # Do not let abbreviated, octal or out-of-range addresses pass as DNS names.
            ipaddress.IPv4Address(host)
        else:
            return all(_LABEL.fullmatch(label) for label in host.split("."))
    except ValueError:
        return False
    return True


def validate_topic(value: str) -> str:
    """Accept an empty setting or exactly one HTTPS topic, preserving its case."""
    if value == "":
        return ""
    match = _ENDPOINT.fullmatch(value) if isinstance(value, str) else None
    if not match or not _valid_host(match[1]) or not 1 <= int(match[2] or 443) <= 65535:
        raise ValueError("expected an HTTPS ntfy URL with one topic (1-64 letters, digits, underscores or hyphens)")
    return value
