"""How the Qwen tab looked when we sent or were challenged: shown or hidden, focused, how long since an input.

Public API: TAB_JS, read, window_state, is_hidden, describe.

Chrome throttles a hidden tab's timers, and baxia's collectors run on timers, so a send from a hidden tab is the
leading suspect for captchas (``_scratch/research_captcha/REPORT.md`` 1a). ``TAB_JS`` is evaluated inside
``browser.BAXIA_READY_JS`` (the readiness gate every send already runs) and on its own at a captcha and before
an activity tick. Its first run in a page load adds passive listeners that note the last trusted input, ours
(CDP) or a person's, under a non-enumerable ``Symbol.for`` key, so no named global is added.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .cdp import CDPPage

__all__ = ["TAB_JS", "read", "window_state", "is_hidden", "describe"]

TAB_JS = ("(() => { try { const k = Symbol.for('input-seen'); let b = window[k]; "
          "if (!b) { b = {t: null}; Object.defineProperty(window, k, {value: b}); "
          "const on = (e) => { if (e.isTrusted) b.t = performance.now(); }; "
          "for (const n of ['pointermove', 'pointerdown', 'keydown', 'wheel', 'touchstart']) "
          "addEventListener(n, on, {capture: true, passive: true}); } "
          "return {state: document.visibilityState, hidden: document.hidden, focus: document.hasFocus(), "
          "input_s: b.t === null ? null : Math.round((performance.now() - b.t) / 100) / 10}; "
          "} catch (e) { return null; } })()")


async def window_state(page: CDPPage) -> str | None:
    """``normal``, ``minimized``, ``maximized`` or ``fullscreen`` of the tab's window; None when unknown."""
    with contextlib.suppress(Exception):  # best-effort, like notify.focus_chrome
        info = await page.send("Browser.getWindowForTarget", timeout=5)
        state = (info.get("bounds") or {}).get("windowState")
        return state if isinstance(state, str) else None
    return None


async def read(page: CDPPage) -> dict[str, Any] | None:
    """:data:`TAB_JS` plus the window state (``window``); None when neither could be read. Never raises."""
    tab: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        value = await page.evaluate(TAB_JS, await_promise=False, timeout=5)
        tab = dict(value) if isinstance(value, dict) else None
    window = await window_state(page)
    if window is not None:
        tab = {**(tab or {}), "window": window}
    return tab


def is_hidden(tab: dict[str, Any] | None) -> bool | None:
    """True when the page says it is hidden or its window is minimised; None when nothing is known.

    The window state is checked too because focus emulation (``Emulation.setFocusEmulationEnabled``) changes what
    the page reports about focus, and a minimised window is hidden whatever the page says.
    """
    if not tab:
        return None
    if tab.get("window") == "minimized" or tab.get("hidden") is True or tab.get("state") == "hidden":
        return True
    if tab.get("hidden") is False or tab.get("state") == "visible":
        return False
    return None


def describe(tab: dict[str, Any] | None) -> str:
    """One log phrase: ``tab hidden (hidden, window minimized), focus no, last input 75.2 s ago, last tick 75.2 s ago``."""
    if not tab:
        return "tab state unknown"
    hidden = is_hidden(tab)
    why = ", ".join(str(x) for x in (tab.get("state"), tab.get("window") and f"window {tab['window']}") if x)
    parts = [f"tab {'unknown' if hidden is None else 'hidden' if hidden else 'visible'}" + (f" ({why})" if why else "")]
    if isinstance(tab.get("focus"), bool):
        parts.append(f"focus {'yes' if tab['focus'] else 'no'}")
    for key, label in (("input_s", "last input"), ("tick_s", "last tick")):
        if key in tab:
            parts.append(f"{label} {tab[key]} s ago" if tab[key] is not None else f"no {label} seen")
    return ", ".join(parts)
