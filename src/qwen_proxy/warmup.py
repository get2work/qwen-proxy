"""Qwen-proxy warmup: open Chrome for login/captcha.

Public API: warmup, wait_for_login, LOGIN_WAIT (the server's own sign-ins: signin.py).

Starts Chrome with the configured profile or attaches to an existing browser.
Makes sure a chat.qwen.ai tab is open so the user can log in or finish a
captcha before the first request needs it. An added account's Chrome (its own
profile and port) opens the same way, and :func:`wait_for_login` sees when somebody signed in there.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

import aiohttp

from .contracts import QWEN_BASE_URL, Login
from .errors import TransportError
from .settings import Settings

if TYPE_CHECKING:
    from .accounts import BrowserAccount
    from .browser import BrowserTransport

_LAUNCH_WAIT = 20.0
LOGIN_WAIT = 600.0
_LOOK_EVERY, _ASK_EVERY = 2.0, 10.0  # s: for a token in the tab; Qwen, about a token it did not confirm


async def _open_qwen_tab(port: int) -> None:
    """Open a chat.qwen.ai tab via the DevTools HTTP endpoint unless one is already open."""
    base = f"http://127.0.0.1:{port}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        async with session.get(f"{base}/json/list") as resp:
            targets = await resp.json(content_type=None)
        if any(t.get("type") == "page" and "chat.qwen.ai" in t.get("url", "") for t in targets):
            return
        # Recent Chrome refuses GET on /json/new.
        async with session.put(f"{base}/json/new?{quote(QWEN_BASE_URL + '/', safe=':/')}") as resp:
            resp.raise_for_status()


async def warmup(settings: Settings, account: BrowserAccount | None = None) -> int:
    """Open chat.qwen.ai in the DevTools browser, or in ``account``'s. Returns an exit code."""
    from .cdp import DEFAULT_PORT, launch_chrome, probe, profile_path

    port = DEFAULT_PORT if account is None else account.port
    if not settings.browser and account is None:
        print("note: QWEN_BROWSER=0, so the server will not use this Chrome", file=sys.stderr)
    running = await probe(port)
    if running:
        print(f"{running.get('Browser') or 'A browser'} is already running with DevTools on port {port}.")
        print("note: attaching to the existing browser; it may use a different profile.", file=sys.stderr)
        if settings.browser_choice:
            print(f"note: QWEN_PROXY_BROWSER_PATH={settings.browser_choice} is not used", file=sys.stderr)
    else:
        if settings.browser_headless:
            print("note: QWEN_BROWSER_HEADLESS is ignored here; logging in needs a window", file=sys.stderr)
        try:
            profile = profile_path(settings.browser_profile) if account is None else account.path
            await launch_chrome(
                port=port, profile=profile, headless=False, executable=settings.browser_choice, own_session=account is not None,
            )
        except (OSError, TransportError) as exc:
            print(f"error: could not start the browser: {exc} (QWEN_PROXY_BROWSER_PATH or --browser picks it)",
                  file=sys.stderr)
            return 1
        deadline = time.monotonic() + _LAUNCH_WAIT
        while not await probe(port):
            if time.monotonic() > deadline:
                print(f"error: Chrome did not open DevTools on port {port} within {_LAUNCH_WAIT:.0f}s", file=sys.stderr)
                return 1
            await asyncio.sleep(0.25)
        print(f"Started Chrome with profile {profile} (DevTools port {port}).")
    try:
        await _open_qwen_tab(port)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        print(f"warning: could not open {QWEN_BASE_URL}/ automatically ({exc}); open it in that window", file=sys.stderr)
    then = "then run `qwen-proxy`" if account is None else (
        f"with the Qwen login that account {account.label} is for: the first one the proxy sees there stays its login")
    print(f"Log in at {QWEN_BASE_URL}/ in that window (and finish any captcha), {then}.")
    return 0


async def _tabs(port: int) -> list[dict]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(f"http://127.0.0.1:{port}/json/list") as resp:
                targets = await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return []
    return [t for t in (targets if isinstance(targets, list) else []) if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


async def _qwen_tab(port: int) -> dict | None:
    """An open chat.qwen.ai tab. Never a new one: during a sign-in the only tab can be at Google."""
    return next((t for t in await _tabs(port) if urlsplit(t.get("url", "")).hostname == urlsplit(QWEN_BASE_URL).hostname), None)


async def wait_for_login(account: BrowserAccount | BrowserTransport) -> Login:
    """The login in the Chrome on ``account.port`` once Qwen names it; else the last answer, after :data:`LOGIN_WAIT` s or when
    that Chrome was closed."""
    from .cdp import CDPPage, probe
    from .relogin import whose_login

    login, deadline = Login("none"), time.monotonic() + LOGIN_WAIT
    while True:
        tab = await _qwen_tab(account.port)
        if tab is not None:
            with contextlib.suppress(TransportError):  # the tab was closed or goes to another page
                page = await CDPPage.connect(tab["webSocketDebuggerUrl"], _target=tab)
                try:
                    login = await whose_login(page)
                finally:
                    await page.close()
        elif not await probe(account.port):
            return login
        if login.email or time.monotonic() > deadline:
            return login
        await asyncio.sleep(_LOOK_EVERY if login.state == "none" else _ASK_EVERY)
