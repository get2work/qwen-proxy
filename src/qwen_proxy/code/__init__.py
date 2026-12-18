"""The Qwen Code subscription route: chat turns sent to api.qwen.ai with the account's own Qwen Code login.

Public API: snapshot, close.

``auth`` (device-flow login, rotating refresh, ``~/.qwen-proxy/code_credentials.json``), ``backend`` (the
OpenAI-compatible pass-through to ``https://api.qwen.ai/compatible-mode/v1``) and ``router`` (which turns go
there, QWEN_CODE_MODE), ``login_flow`` (a device login run in the background: startup offer, dashboard) and ``tab``
(opens the approval page in the proxy's Chrome). The route draws on the weekly Agent limit that ``usage.py`` reads; web chat does not.
"""

from __future__ import annotations

from typing import Any

__all__ = ["snapshot", "close"]


def snapshot() -> dict[str, Any]:
    """``/health.code`` and the dashboard: mode, login, plan, reserve, weekly %, counters; never a token."""
    from .router import CODE

    return CODE.snapshot()


async def close() -> None:
    """Close the route's HTTP sessions (server shutdown)."""
    from .router import CODE

    await CODE.close()
