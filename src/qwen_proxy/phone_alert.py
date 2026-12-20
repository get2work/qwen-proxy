"""Opt-in, text-only ntfy alerts for a new manual verification wait."""

from __future__ import annotations

import asyncio
import contextvars
import logging

import aiohttp

from . import wireguard
from .ntfy_config import validate_topic
from .settings import Settings

__all__ = ["send", "schedule", "close"]

log = logging.getLogger(__name__)
_TIMEOUT = 4.0
_tasks: set[asyncio.Task[bool]] = set()


def _click(settings: Settings) -> str | None:
    if settings.ntfy_target == "jump":
        return "https://app.jumpdesktop.com/"
    if settings.ntfy_target != "verify" or not settings.ui:
        return None
    port = settings.port
    if type(port) is not int or not 0 < port <= 65535:
        return None
    try:
        tunnel = wireguard.interface(settings.wireguard)
    except ValueError:
        return None
    return f"http://{tunnel.ip}:{port}/ui#verify" if tunnel else None


async def send(settings: Settings, *, test: bool = False) -> bool:
    """Publish once. Neither a transport exception nor a server reply is safe to log."""
    try:
        topic = validate_topic(settings.ntfy_url)
        if not topic:
            return False
        headers = {"Title": "CAPTCHA test" if test else "CAPTCHA needed"}
        click = _click(settings)
        if click:
            headers["Click"] = click
        body = "Test notification. No action needed." if test else "Please complete verification in Chrome."
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_TIMEOUT), trust_env=False,
                                         cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False,
                                         skip_auto_headers={"User-Agent", "Accept-Encoding"}) as http:
            async with http.post(topic, headers=headers, data=body, allow_redirects=False) as response:
                return 200 <= response.status < 300
    except Exception:
        return False


def schedule(settings: Settings) -> None:
    """Detach from the waiter and its request context, including on cancellation."""
    if not getattr(settings, "ntfy_url", ""):
        return
    work = send(settings)
    try:
        task = contextvars.Context().run(asyncio.create_task, work)
    except Exception:
        work.close()
        log.warning("Could not schedule phone notification")
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard, context=contextvars.Context())


async def close() -> None:
    """Cancel outstanding notifications on server shutdown."""
    tasks = tuple(_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
