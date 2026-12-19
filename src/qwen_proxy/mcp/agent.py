"""The agent loop over /v1/chat/completions and MCP tools (spec §9).

Public API: AgentResult, Agent. Extra public names: DENIED, NOT_ALLOWED, MAX_RESULT_CHARS,
TOOL_WARNING_COUNT, HttpStatusError, truncate, api_base, post_json, request_json.

The loop talks to a running qwen-proxy over HTTP only; it never imports the client.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .manager import McpManager, ToolInfo

log = logging.getLogger(__name__)

MAX_RESULT_CHARS = 20_000
TOOL_WARNING_COUNT = 60
DEFAULT_HTTP_TIMEOUT = 300.0

DENIED = (
    "The user declined to run this tool call. Do not try it again; "
    "carry on without it, or explain what you would need."
)
NOT_ALLOWED = (
    "This tool needs the user's approval and nobody can approve it in this session, "
    "so it was not run. Carry on without it."
)

Approver = Callable[[ToolInfo, dict], Any]
"""``approver(tool, arguments)`` -> ``"run" | "deny" | "always"`` (may be async)."""
HttpPost = Callable[[str, dict], Awaitable[dict]]


@dataclass
class AgentResult:
    """How a run ended. ``stopped`` is ``final``, ``max_steps`` or ``error`` (see ``error``)."""

    answer: str
    calls: list[str]
    steps: int
    stopped: str
    error: str | None = None
    used_servers: set[str] = field(default_factory=set)


def truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    """Cut ``text`` to ``limit`` chars with a note saying how much was kept."""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[... truncated: showing {limit} of {len(text)} characters]"


def api_base(url: str) -> str:
    """``http://host:port`` or ``.../v1`` -> ``.../v1`` without a trailing slash."""
    base = url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


class HttpStatusError(Exception):
    """A non-2xx answer from qwen-proxy, with its OpenAI error message when there is one."""

    def __init__(self, status: int, message: str, code: str | None = None) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.code = code


async def post_json(url: str, payload: dict, *, timeout: float = DEFAULT_HTTP_TIMEOUT) -> dict:
    """POST JSON with aiohttp; raise :class:`HttpStatusError` on a non-2xx status."""
    return await request_json("POST", url, payload, timeout=timeout)


async def request_json(method: str, url: str, payload: dict | None = None, *,
                       timeout: float = DEFAULT_HTTP_TIMEOUT, allow_redirects: bool = True) -> dict:
    """Send a JSON request with aiohttp and return the JSON object answered.

    Raises :class:`HttpStatusError` on a non-2xx status, aiohttp/OS errors when the
    server is unreachable, ``asyncio.TimeoutError`` past ``timeout``.
    """
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.request(method, url, json=payload, allow_redirects=allow_redirects) as response:
            text = await response.text()
            try:
                body = json.loads(text) if text else {}
            except json.JSONDecodeError:
                body = {}
            if response.status >= 300:
                error = body.get("error") if isinstance(body, dict) else None
                message = error.get("message") if isinstance(error, dict) else None
                code = error.get("code") if isinstance(error, dict) else None
                raise HttpStatusError(response.status, message or text[:300] or response.reason or "", code)
            if not isinstance(body, dict):
                raise HttpStatusError(response.status, "answer is not a JSON object")
            return body


def _short(arguments: Any, limit: int = 120) -> str:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Agent:
    """Runs a task: ask Qwen, run the tool calls it makes, feed results back, repeat.

    Each tool call is decided as ``always`` (approved for the session), ``auto``
    (``allow_all``, an ``allowed`` grant, or the server's autoApprove), ``not_allowed``
    (no approver), or whatever the approver answers. Without an approver only auto
    tools are offered to Qwen.
    """

    def __init__(
        self,
        manager: McpManager,
        *,
        base_url: str,
        model: str,
        approver: Approver | None = None,
        allow_all: bool = False,
        allowed: Sequence[str] = (),
        max_steps: int = 10,
        on_event: Callable[[str, dict], None] | None = None,
        http: HttpPost | None = None,
    ) -> None:
        self.manager = manager
        self.url = api_base(base_url) + "/chat/completions"
        self.model = model
        self.approver = approver
        self.allow_all = allow_all
        self.allowed = set(allowed)
        self.max_steps = max(1, int(max_steps))
        self.on_event = on_event
        self._http: HttpPost = http or post_json
        self._always: set[str] = set()

    def is_auto(self, tool: ToolInfo) -> bool:
        """Runs without asking."""
        return self.allow_all or tool.name in self.allowed or tool.auto_approve

    def offered(self) -> list[ToolInfo]:
        """Tools Qwen sees: all runnable ones with an approver, else only auto ones."""
        tools = self.manager.tools()
        return tools if self.approver is not None else [t for t in tools if self.is_auto(t)]

    def _emit(self, kind: str, data: dict) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, data)
            except Exception:
                log.exception("agent event handler failed")

    async def _decide(self, tool: ToolInfo, arguments: dict) -> str:
        if tool.name in self._always:
            return "always"
        if self.is_auto(tool):
            return "auto"
        if self.approver is None:
            return "not_allowed"
        answer = self.approver(tool, arguments)
        if inspect.isawaitable(answer):
            answer = await answer
        answer = str(answer or "deny").lower()
        if answer == "always":
            self._always.add(tool.name)
            return "always"
        return "run" if answer == "run" else "deny"

    async def run(self, task: str, *, system: str | None = None) -> AgentResult:
        """Loop until Qwen answers without tool calls, ``max_steps`` is reached, or the LLM call fails."""
        offered = self.offered()
        by_name = {t.name: t for t in self.manager.tools()}
        if len(offered) > TOOL_WARNING_COUNT:
            log.warning("%d tools offered to Qwen; more than %d makes tool choice unreliable",
                        len(offered), TOOL_WARNING_COUNT)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": task})
        payload_tools = [t.to_openai() for t in offered]
        calls: list[str] = []
        used: set[str] = set()
        last_text = ""

        for step in range(1, self.max_steps + 1):
            self._emit("llm", {"step": step})
            payload: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False}
            if payload_tools:
                payload["tools"] = payload_tools
            try:
                body = await self._http(self.url, payload)
                message = body["choices"][0]["message"]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = str(exc) if not isinstance(exc, (KeyError, IndexError, TypeError)) else "malformed answer"
                return AgentResult(last_text, calls, step, "error", error or type(exc).__name__, used)
            content = message.get("content") or ""
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                if not content.strip():
                    return AgentResult("", calls, step, "error", "Qwen returned an empty answer", used)
                self._emit("final", {"answer": content})
                return AgentResult(content, calls, step, "final", None, used)
            if content.strip():
                last_text = content
                self._emit("text", {"text": content})
            messages.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})
            for call in tool_calls:
                result, line, server = await self._run_call(call, by_name, offered)
                calls.append(line)
                if server:
                    used.add(server)
                messages.append({"role": "tool", "tool_call_id": call.get("id") or "", "content": result})
        return AgentResult(last_text, calls, self.max_steps, "max_steps", None, used)

    async def _run_call(
        self, call: dict, by_name: dict[str, ToolInfo], offered: Sequence[ToolInfo]
    ) -> tuple[str, str, str | None]:
        function = call.get("function") or {}
        name = str(function.get("name") or "")
        raw_args = function.get("arguments")
        error = False
        server: str | None = None
        started = time.monotonic()
        try:
            arguments = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be a JSON object")
        except (ValueError, TypeError) as exc:
            decision, arguments = "bad_arguments", {}
            result = f"Error: the arguments are not a valid JSON object ({exc}). Call the tool again with valid JSON."
            error = True
        else:
            tool = by_name.get(name)
            if tool is None:
                decision = "unknown"
                available = ", ".join(t.name for t in offered) or "none"
                result = f"Error: there is no tool named {name!r}. Available tools: {available}"
                error = True
            else:
                decision = await self._decide(tool, arguments)
                self._emit("call", {"name": name, "arguments": arguments, "decision": decision})
                if decision == "deny":
                    result = DENIED
                elif decision == "not_allowed":
                    result = NOT_ALLOWED
                else:
                    server = tool.server
                    try:
                        result = await self.manager.call(name, arguments)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        result = f"Error: {exc or type(exc).__name__}"
                        error = True
                    else:
                        error = result.startswith("Error: ")
        result = truncate(result)
        seconds = time.monotonic() - started
        self._emit("result", {"name": name, "chars": len(result), "seconds": seconds, "error": error})
        line = f"{name}({_short(raw_args if raw_args is not None else arguments)}) - {decision}, " \
               f"{len(result)} chars, {seconds:.1f} s" + (", error" if error else "")
        return result, line, server
