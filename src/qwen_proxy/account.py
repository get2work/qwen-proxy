"""The Qwen account's memory, custom instructions and built-in tools: read for ``/health``, warnings and
``qwen-proxy doctor``, never changed.

Public API: SETTINGS_PATH, CONFIG_PATH, CHECK_EVERY, MEMORY_WARNING, TOOLS_WARNING, AccountState, ACCOUNT,
read_switches, read_tools, is_allowed_tool, Finding, findings.

chat.qwen.ai (FE 0.3.65) reads ``GET /api/v2/users/user/settings``. Its ``data.memory.enable_memory``
is "Reference saved memories" (``enable_history_memory``, "Reference chat history", only counts
while it is on), and ``data.personalization.enable_for_new_chat`` applies the custom instruction
(``personalization.instruction``) to new chats. The web app defaults all three to on; here a field
that is missing or not a boolean reads as ``unknown``. The built-in tools (Settings → Personalization
→ Advanced) are ``data.tools_enabled`` (key → bool); a key the user never touched takes
``enabled_by_default`` from ``GET /api/v2/configs/setting-config`` → ``data.tools_enabled{key: {label,
description, enabled_by_default}}``, which also gives the labels.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from .clocks import age_clock
from .contracts import Transport

__all__ = [
    "SETTINGS_PATH", "CONFIG_PATH", "CHECK_EVERY", "MEMORY_WARNING", "TOOLS_WARNING", "AccountState", "ACCOUNT",
    "read_switches", "read_tools", "is_allowed_tool", "Finding", "findings",
]

log = logging.getLogger(__name__)

SETTINGS_PATH = "/api/v2/users/user/settings"
CONFIG_PATH = "/api/v2/configs/setting-config"
CHECK_EVERY = 3600.0
MEMORY_WARNING = (
    "Qwen account memory is ON: Qwen may carry facts between unrelated chats. Turn it off at chat.qwen.ai "
    "→ Settings → Personalization → Memory, or keep chats in a Qwen project (QWEN_PROJECT), whose memory "
    "stays inside the project."
)
TOOLS_WARNING = ("Qwen built-in tools are ON ({names}): they can override the tools your client sends. "
                 "See README: Recommended Qwen account settings.")
# The built-in tools an agent may want: they do not compete with client tools.
_ALLOWED_TOOL = re.compile(r"image|web[\s_-]*search", re.IGNORECASE)


def _data(answer: Any) -> Mapping[str, Any] | None:
    data = answer.get("data") if isinstance(answer, Mapping) and answer.get("success") is not False else None
    return data if isinstance(data, Mapping) else None


def _switch(section: Any, name: str) -> str:
    value = section.get(name) if isinstance(section, Mapping) else None
    return ("on" if value else "off") if isinstance(value, bool) else "unknown"


def read_switches(answer: Any) -> dict[str, str]:
    """``{memory, custom_instruction}`` (``on``, ``off`` or ``unknown``) from a settings answer."""
    data = _data(answer)
    if data is None:
        return {"memory": "unknown", "custom_instruction": "unknown"}
    personalization = data.get("personalization")
    custom = _switch(personalization, "enable_for_new_chat")
    instruction = personalization.get("instruction") if isinstance(personalization, Mapping) else None
    if custom == "on" and isinstance(instruction, str) and not instruction.strip():
        custom = "off"  # switched on, but there is nothing to apply
    return {"memory": _switch(data.get("memory"), "enable_memory"), "custom_instruction": custom}


def read_tools(settings_answer: Any, config_answer: Any = None) -> list[tuple[str, str]] | None:
    """``(key, label)`` of each built-in tool that is on, or None when the settings do not say."""
    data = _data(settings_answer)
    if data is None:
        return None
    chosen = data.get("tools_enabled")
    chosen = chosen if isinstance(chosen, Mapping) else {}
    config = (_data(config_answer) or {}).get("tools_enabled")
    config = config if isinstance(config, Mapping) else {}
    if not chosen and not config:
        return None
    on: list[tuple[str, str]] = []
    for key in [*config, *(k for k in chosen if k not in config)]:
        meta = config.get(key)
        meta = meta if isinstance(meta, Mapping) else {}
        value = chosen.get(key)
        if not isinstance(value, bool):
            value = meta.get("enabled_by_default")  # as the web app does for an untouched switch
        if value is True:
            label = meta.get("label")
            on.append((str(key), label.strip() if isinstance(label, str) and label.strip() else str(key)))
    return on


def is_allowed_tool(key: str, label: str) -> bool:
    """Image generation and web search: built-in tools that do not compete with a client's tools."""
    return bool(_ALLOWED_TOOL.search(f"{key} {label}"))


class AccountState:
    """The last read of the account; :meth:`check` reads it at most every :data:`CHECK_EVERY` s."""

    def __init__(self, *, clock: Callable[[], float] = age_clock) -> None:
        self._clock = clock
        self.clear()

    @property
    def risky_tools(self) -> list[str]:
        """Labels of the built-in tools that are on, image generation and web search left out."""
        return [label for key, label in self._tools or () if not is_allowed_tool(key, label)]

    @property
    def tools_on(self) -> list[str] | None:
        return None if self._tools is None else [label for _, label in self._tools]

    async def check(self, transport: Transport, token: str | None = None, *, force: bool = False) -> None:
        """Read the settings (GETs only) unless a read is recent; logs, never raises."""
        now = self._clock()
        if not force and self.checked is not None and now - self.checked < CHECK_EVERY:
            return
        self.checked = now
        try:
            answer = await transport.fetch_json(SETTINGS_PATH, method="GET", token=token)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("Could not read the Qwen account settings: %s", getattr(exc, "message", None) or exc)
            return
        config: Any = None
        if _data(answer) is not None:
            try:
                config = await transport.fetch_json(CONFIG_PATH, method="GET", token=token)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the labels are a nicety; the switches still count
                log.info("Could not read Qwen's setting config: %s", getattr(exc, "message", None) or exc)
        switches = read_switches(answer)
        if switches["memory"] == "unknown":
            # Not the body: it holds the user's own instruction text.
            log.info("The Qwen account settings did not say whether memory is on (success=%s, status=%s)",
                     answer.get("success"), answer.get("status"))
        if switches["memory"] == "on" and self.memory != "on":
            log.warning(MEMORY_WARNING)
        if switches["custom_instruction"] == "on" and self.custom_instruction != "on":
            log.info("Qwen custom instructions are on: they apply to every new chat, qwen-proxy's included")
        self.memory, self.custom_instruction = switches["memory"], switches["custom_instruction"]
        self._tools = read_tools(answer, config)
        risky = self.risky_tools
        if risky and risky != self._warned_tools:
            log.warning(TOOLS_WARNING.format(names=", ".join(risky)))
        self._warned_tools = risky

    def health(self) -> dict[str, Any]:
        """``/health.account``."""
        return {"memory": self.memory, "custom_instruction": self.custom_instruction, "tools_on": self.tools_on}

    def clear(self) -> None:
        self.memory = self.custom_instruction = "unknown"
        self.logged_in: bool | None = None  # the server's own login, as last seen (None = not checked)
        self.login_problem: str | None = None  # why the last check of whose login it is gave none (contracts.Login.problem)
        self.checked: float | None = None
        self._tools: list[tuple[str, str]] | None = None
        self._warned_tools: list[str] = []


ACCOUNT = AccountState()


FindingState = Literal["ok", "warn", "bad", "unknown"]
_WHERE = "chat.qwen.ai → Settings → Personalization"
_VERDICT: dict[str, FindingState] = {"on": "bad", "off": "ok", "unknown": "unknown"}


@dataclass(frozen=True)
class Finding:
    """One row of ``qwen-proxy doctor`` and of the dashboard's status. ``text`` is the doctor line."""

    id: str
    label: str
    state: FindingState
    detail: str
    fix: str | None
    text: str

    def as_dict(self) -> dict[str, Any]:
        row = asdict(self)
        del row["text"]
        return row


def findings(account: AccountState) -> list[Finding]:
    """The account settings qwen-proxy recommends, as read last: memory, custom instruction, built-in tools."""
    memory_fix = f"turn off Memory at {_WHERE}"
    custom_fix = f"turn off 'Enable in new chat' at {_WHERE} → Customize Qwen"
    rows = [
        Finding("memory", "Account memory", _VERDICT[account.memory], account.memory,
                memory_fix if account.memory == "on" else None,
                f"account memory: {account.memory}" + (f" ({memory_fix})" if account.memory == "on" else "")),
        Finding("custom_instruction", "Custom instruction for new chats", _VERDICT[account.custom_instruction],
                account.custom_instruction, custom_fix if account.custom_instruction == "on" else None,
                f"custom instruction for new chats: {account.custom_instruction}"
                + (f" ({custom_fix})" if account.custom_instruction == "on" else "")),
    ]
    tools, risky = account.tools_on, account.risky_tools
    if tools is None:
        rows.append(Finding("tools", "Built-in tools", "unknown", "unknown", None, "built-in tools: unknown"))
    elif risky:
        fix = f"turn them off at {_WHERE} → Advanced"
        rows.append(Finding("tools", "Built-in tools", "bad", "on: " + ", ".join(risky), fix,
                            f"built-in tools on: {', '.join(risky)} ({fix})"))
    else:
        detail = ", ".join(tools) + " (allowed)" if tools else "off"
        rows.append(Finding("tools", "Built-in tools", "ok", detail, None, f"built-in tools: {detail}"))
    return rows
