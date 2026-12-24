"""Open the Qwen Code approval page for the person: in the proxy's own Chrome (signed in to chat.qwen.ai), else in
the default browser.

Public API: open_in_chrome, devtools_port.

The page opens in a new window of the proxy's Chrome (``Target.createTarget`` on the browser's DevTools socket): the
Qwen tab the proxy works in is never navigated, closed or hidden behind a new tab of its own window. The URL holds
the login's user code, so it is never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import webbrowser
from urllib.parse import urlsplit

import aiohttp

from .. import accounts
from .auth import WEB_ORIGIN

__all__ = ["open_in_chrome", "devtools_port"]

log = logging.getLogger(__name__)

_PROBE_TIMEOUT = 1.5  # nothing on the port: the default browser instead, without making the person wait
_CREATE_TIMEOUT = 5.0


def devtools_port() -> int | None:
    """The DevTools port of the proxy's Chrome, or None when the proxy runs without one (QWEN_BROWSER=0)."""
    from .. import cdp
    from ..settings import get_settings

    return cdp.DEFAULT_PORT if get_settings().browser else None


def _check(url: str) -> None:
    parts = urlsplit(url)
    if (f"{parts.scheme}://{parts.netloc}" != WEB_ORIGIN or not url.startswith(WEB_ORIGIN + "/")
            or any(c.isspace() or c == "\\" or ord(c) < 32 for c in url)):
        raise ValueError(f"only {WEB_ORIGIN} pages are opened")


async def open_in_chrome(url: str, *, port: int | None = None) -> str:
    """Open ``url`` (a page on https://chat.qwen.ai, else ValueError): ``"chrome"`` (a new window of the proxy's
    Chrome), ``"browser"`` (the default browser) or ``"none"``. ``port`` defaults to :func:`devtools_port`;
    0: no Chrome of the proxy, only the default browser. On a Mac with several accounts never the default browser: the
    person opens the link where the right login is."""
    _check(url)
    port = devtools_port() if port is None else port
    if port:
        try:
            if await _new_window(url, port):
                log.info("opened the Qwen Code approval page in a new window of the proxy's Chrome")
                return "chrome"
        except Exception as exc:  # the default browser is the way out of any failure here
            log.debug("could not open a window over DevTools on port %s (%s)", port, type(exc).__name__)
    if sys.platform == "darwin" and (port == 0 or accounts.configured()):
        # macOS hands a link to any running Chrome: one of the proxy's, where another account would approve the code.
        log.info("did not open the Qwen Code approval page: macOS could open it in another account's Chrome")
        return "none"
    try:
        opened = await asyncio.to_thread(webbrowser.open, url, 2)
    except Exception as exc:
        log.debug("webbrowser.open failed (%s)", type(exc).__name__)
        opened = False
    if opened:
        log.info("opened the Qwen Code approval page in the default browser")
        return "browser"
    return "none"


async def _new_window(url: str, port: int) -> bool:
    """False when nothing usable answers on ``port`` (no browser, or a headless one nobody can see)."""
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_PROBE_TIMEOUT)) as session:
            async with session.get(f"{base}/json/version") as resp:
                info = await resp.json(content_type=None) if resp.status == 200 else None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return False
    if not isinstance(info, dict) or not isinstance(info.get("webSocketDebuggerUrl"), str):
        return False
    if "headless" in f"{info.get('Browser', '')} {info.get('User-Agent', '')}".lower():
        return False
    return await asyncio.wait_for(_create_target(info["webSocketDebuggerUrl"], url), _CREATE_TIMEOUT)


async def _create_target(ws_url: str, url: str) -> bool:
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url, max_msg_size=0) as ws:
            await ws.send_str(json.dumps({"id": 1, "method": "Target.createTarget",
                                          "params": {"url": url, "newWindow": True}}))
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                reply = json.loads(msg.data)
                if reply.get("id") == 1:
                    return bool((reply.get("result") or {}).get("targetId"))
    return False
