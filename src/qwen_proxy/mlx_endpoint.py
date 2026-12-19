"""Loopback addresses for an external OpenAI-compatible assistant."""

import re

# Match the raw input: URL parsers may silently strip controls or accept an empty port.
_ENDPOINT = re.compile(
    r"(?i:(https?://(?:localhost|127\.0\.0\.1|\[::1\])))(?::([0-9]{1,5}))?"
    r"(?:/v1(?:/chat/completions)?)?/?", re.ASCII
)


def completion_url(url: str) -> str:
    """Expand a loopback origin, /v1 base or chat endpoint without resolving the host."""
    match = _ENDPOINT.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise ValueError("expected an HTTP or HTTPS loopback URL with no path, /v1 or /v1/chat/completions")
    origin, port = match.groups()
    if port is not None:
        if not 1 <= int(port) <= 65535:
            raise ValueError("port must be from 1 to 65535")
        origin += f":{int(port)}"
    return origin.lower() + "/v1/chat/completions"
