"""Opt-in, text-only ntfy alerts for a new manual verification wait."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import aiohttp

from . import wireguard
from .ntfy_config import validate_topic
from .settings import Settings

if TYPE_CHECKING:
    from .account_runtime import WebAccount

__all__ = ["send", "send_test", "schedule", "close"]

log = logging.getLogger(__name__)
_TIMEOUT = 4.0
_tasks: set[asyncio.Task[bool]] = set()


def _click(settings: Settings, account: WebAccount | None = None) -> str | None:
    """The verification page of ``account``, which only its id names: the text goes through somebody else's server."""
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
    page = "verify" if account is None else f"verify/{account.id}"
    return f"http://{tunnel.ip}:{port}/ui#{page}" if tunnel else None


async def _publish(settings: Settings, account: WebAccount | None = None, *, test: bool = False, login: bool = False) -> int:
    """Publish once: the HTTP status of the ntfy server. Neither its reply nor what this raises is safe to log or show."""
    topic = validate_topic(settings.ntfy_url)
    if not topic:
        raise ValueError
    headers = {"Title": "CAPTCHA test" if test else "Login needed" if login else "CAPTCHA needed"}
    click = _click(settings, account)
    if click:
        headers["Click"] = click
    body = ("Test notification. No action needed." if test else "Please log in to Qwen in Chrome." if login
            else "Please complete verification in Chrome.")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_TIMEOUT), trust_env=False,
                                     cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False,
                                     skip_auto_headers={"User-Agent", "Accept-Encoding"}) as http:
        async with http.post(topic, headers=headers, data=body, allow_redirects=False) as response:
            return response.status


async def send(settings: Settings, account: WebAccount | None = None, *, test: bool = False, login: bool = False) -> bool:
    """Publish once. ``account``: the added one that needs the person; ``login``: to log in, not for a captcha."""
    try:
        return 200 <= await _publish(settings, account, test=test, login=login) < 300
    except Exception:
        return False


async def send_test(settings: Settings) -> tuple[bool, str]:
    """One test alert, and what became of it in a sentence for the person, without the topic."""
    if not settings.ntfy_url:
        return False, "Phone alerts are off: there is no topic yet."
    try:
        server = urlsplit(validate_topic(settings.ntfy_url)).netloc
    except ValueError:
        return False, "The saved ntfy address cannot be used. Set a new one."
    try:
        status = await _publish(settings, test=True)
    except asyncio.TimeoutError:
        return False, f"{server} did not answer within {_TIMEOUT:g} seconds. Try again."
    except Exception:
        return False, f"{server} could not be reached. Check the internet connection of this computer."
    if 200 <= status < 300:
        return True, f"{server} took it. It shows on every device that subscribed to the topic."
    if status in (401, 403):
        return False, f"{server} does not let qwen-proxy send to this topic. Use another topic."
    if status == 429:
        return False, f"{server} takes no more alerts for now. Try again later."
    return False, f"{server} refused it (HTTP {status})."


def schedule(settings: Settings, account: WebAccount | None = None, *, login: bool = False) -> asyncio.Task[bool] | None:
    """Detach from the waiter and its request context, including on cancellation. The task is True once the alert was taken;
    None: there is none to send."""
    if not getattr(settings, "ntfy_url", ""):
        return None
    work = send(settings, account, login=login)
    try:
        task = contextvars.Context().run(asyncio.create_task, work)
    except Exception:
        work.close()
        log.warning("Could not schedule phone notification")
        return None
    _tasks.add(task)
    task.add_done_callback(_tasks.discard, context=contextvars.Context())
    return task


async def close() -> None:
    """Cancel outstanding notifications on server shutdown."""
    tasks = tuple(_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
