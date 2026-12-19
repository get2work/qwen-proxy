"""The tools served to MCP clients at /mcp (spec §10).

Public API: QwenTools, ToolError, TOOL_SPECS,
build_model_id, base_model, explain, build_server.

Exposes ``ask_qwen``, ``list_qwen_models`` and ``qwen_agent`` to an MCP client (Claude
Code, Cursor...). Every Qwen call goes over HTTP to a running qwen-proxy.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from ..contracts import DEFAULT_MODEL
from ..errors import ConfigError
from ..models import parse_model_id
from .agent import Agent, HttpStatusError, api_base, request_json
from .config import config_path, load_servers, log_path_for
from .manager import McpManager

log = logging.getLogger("qwen_proxy.mcp.server")

CATALOG_TTL = 60.0
CATALOG_TIMEOUT = 20.0
MAX_AGENT_STEPS = 50

HttpFn = Callable[[str, str, "dict | None", float], Awaitable[dict]]
"""``http(method, url, payload, timeout)`` -> decoded JSON object."""


class ToolError(Exception):
    """A tool failure, returned to the MCP client as an error result with this text."""


# ---------------------------------------------------------------------------
# Model ids


def _split_project(model: str) -> tuple[str, str | None]:
    base, sep, project = model.partition("@")
    return base, (project if sep else None)


def base_model(model: str) -> str:
    """The base id of ``model`` (suffixes and ``@project`` removed)."""
    return parse_model_id(model).base


def build_model_id(model: str, *, thinking: bool = False, search: bool = False) -> str:
    """``model`` plus ``-search`` and/or ``-thinking``, never doubled; ``@project`` stays last."""
    base, project = _split_project(model.strip())
    while True:
        low = base.lower()
        if low.endswith("-thinking"):
            base, thinking = base[: -len("-thinking")], True
        elif low.endswith("-search"):
            base, search = base[: -len("-search")], True
        else:
            break
    model_id = base + ("-search" if search else "") + ("-thinking" if thinking else "")
    return model_id + (f"@{project}" if project else "")


# ---------------------------------------------------------------------------
# Errors for the calling agent


def _is_unreachable(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, OSError)):
        return True
    return any(c.__module__.startswith("aiohttp") and "Connect" in c.__name__ for c in type(exc).__mro__)


def explain(exc: BaseException, *, root: str, timeout: float) -> str:
    """A message the calling agent can act on."""
    if isinstance(exc, ToolError):
        return str(exc)
    if isinstance(exc, HttpStatusError):
        message = exc.message or ""
        if exc.code == "qwen_blocked":
            return ("Qwen is blocking requests from qwen-proxy's browser for now (a hard block on its captcha). "
                    "Retry this call later; qwen-proxy answers at once until the block ends.")
        if exc.status == 503 or exc.code == "captcha_required" or "captcha" in message.lower():
            return ("Qwen is showing a captcha. A human must solve it in the Chrome window qwen-proxy uses "
                    "(or run `qwen-proxy warmup`), then retry this call.")
        if exc.status == 401:
            return ("Qwen refused the login (401). Log in to chat.qwen.ai in qwen-proxy's Chrome window, "
                    "or set a fresh QWEN_API_KEY and restart qwen-proxy.")
        if exc.status == 429:
            return "Qwen is rate limiting requests (429). Wait a minute, then retry."
        if exc.status == 504:
            return ("Qwen did not answer in time (504). Retry; if it keeps happening, check qwen-proxy's "
                    "Chrome window for a captcha.")
        return f"qwen-proxy answered HTTP {exc.status}: {message or 'no details'}"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return (f"qwen-proxy did not answer within {timeout:g} s. If a captcha is showing in its Chrome "
                "window, solve it; otherwise retry or raise QWEN_PROXY_MCP_TIMEOUT.")
    if _is_unreachable(exc):
        return f"qwen-proxy is not running at {root}; start it with `qwen-proxy`."
    return f"{type(exc).__name__}: {exc}"


async def _default_http(method: str, url: str, payload: dict | None, timeout: float) -> dict:
    return await request_json(method, url, payload, timeout=timeout, allow_redirects=False)


# ---------------------------------------------------------------------------
# The tools


class QwenTools:
    """The three MCP tools, independent of the MCP wire (tests call them directly)."""

    def __init__(
        self,
        *,
        url: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 300,
        mcp_config: Path | None = None,
        http: HttpFn | None = None,
        manager_factory: Callable[..., McpManager] = McpManager,
    ) -> None:
        self.api = api_base(url)
        self.root = self.api[: -len("/v1")]
        self.model = model
        self.timeout = float(timeout)
        self.mcp_config = mcp_config
        self._http: HttpFn = http or _default_http
        self._manager_factory = manager_factory
        self._catalog: tuple[float, list[str]] | None = None

    async def _call(self, method: str, path: str, payload: dict | None, timeout: float) -> dict:
        try:
            return await self._http(method, self.api + path, payload, timeout)
        except (asyncio.CancelledError, ToolError):
            raise
        except Exception as exc:
            raise ToolError(explain(exc, root=self.root, timeout=timeout)) from exc

    async def catalog(self) -> list[str]:
        """Live model ids from ``/v1/models``, cached 60 s. Raises ToolError."""
        now = time.monotonic()
        if self._catalog is not None and now - self._catalog[0] < CATALOG_TTL:
            return self._catalog[1]
        body = await self._call("GET", "/models", None, CATALOG_TIMEOUT)
        ids = [str(m.get("id")) for m in body.get("data") or [] if isinstance(m, dict) and m.get("id")]
        self._catalog = (now, ids)
        return ids

    async def base_models(self) -> list[str]:
        bases: list[str] = []
        for model_id in await self.catalog():
            base = base_model(model_id)
            if base not in bases:
                bases.append(base)
        return bases

    async def ask_qwen(
        self, prompt: str, system: str | None = None, model: str | None = None, thinking: bool = False,
        search: bool = False, include_reasoning: bool = False,
    ) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ToolError("prompt is required")
        model_id = build_model_id(model or self.model, thinking=bool(thinking), search=bool(search))
        try:
            bases = await self.base_models()
        except ToolError as exc:
            log.info("model catalog unavailable, sending unchecked: %s", exc)
            bases = []
        if bases and base_model(model_id) not in bases:
            raise ToolError(f"unknown model {base_model(model_id)!r}. Base models: {', '.join(bases)}")
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = await self._call("POST", "/chat/completions",
                                {"model": model_id, "messages": messages, "stream": False}, self.timeout)
        try:
            message = body["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ToolError("qwen-proxy returned a malformed answer") from None
        answer = (message.get("content") or "").strip()
        reasoning = (message.get("reasoning_content") or "").strip()
        if not answer:
            raise ToolError("Qwen returned an empty answer")
        if include_reasoning and reasoning:
            return f"## Qwen reasoning\n\n{reasoning}\n\n## Qwen answer\n\n{answer}"
        return answer

    async def list_qwen_models(self) -> str:
        bases = await self.base_models()
        default = base_model(self.model)
        lines = [f"- {b}" + (" (default)" if b == default else "") for b in bases]
        text = "Qwen base models:\n" + "\n".join(lines)
        if default not in bases:
            text += (f"\n\nThe default model {default} is not in the list: qwen-proxy is probably not logged in "
                     "to Qwen (guests get fewer models).")
        return text + "\n\nUse ask_qwen's thinking=true and search=true flags instead of -thinking/-search model ids."

    async def qwen_agent(
        self, task: str, system: str | None = None, model: str | None = None, max_steps: int = 10,
        servers: Sequence[str] | None = None,
    ) -> str:
        from anyio import CancelScope

        if not isinstance(task, str) or not task.strip():
            raise ToolError("task is required")
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or not 1 <= max_steps <= MAX_AGENT_STEPS:
            raise ToolError(f"max_steps must be an integer from 1 to {MAX_AGENT_STEPS}")
        path = config_path(self.mcp_config)
        if not path.exists():
            raise ToolError(f"no MCP servers are configured ({path} does not exist). "
                            "Add one with `qwen-proxy mcp add NAME -- COMMAND ARGS`.")
        errors: list[str] = []
        try:
            entries = load_servers(path, errors=errors)
        except ConfigError as exc:
            raise ToolError(f"invalid MCP config: {exc}") from None
        if servers:
            names = [e.name for e in entries]
            unknown = [s for s in servers if s not in names]
            if unknown:
                raise ToolError(f"unknown MCP server(s): {', '.join(unknown)}. Configured: {', '.join(names) or 'none'}")
            entries = [e for e in entries if e.name in servers]
        manager = self._manager_factory(entries, log_path=log_path_for(path))
        try:
            await manager.start()
            agent = Agent(
                manager, base_url=self.api, model=build_model_id(model or self.model), approver=None,
                max_steps=max_steps, http=self._agent_post,
            )
            offered = agent.offered()
            report = manager.report()
            hidden = [t.name for t in manager.tools() if not agent.is_auto(t)]
            if not offered:
                lines = [f"  {name}: {state}" for name, state in report.items()] + [f"  {e}" for e in errors]
                raise ToolError(
                    "no MCP tool can run without approval. Set autoApprove in the MCP config.\nServers:\n"
                    + "\n".join(lines)
                )
            result = await agent.run(task, system=system)
        finally:
            # The SDK's disconnect scope otherwise cancels each await in close() too.
            with CancelScope(shield=True):
                await manager.close()
        log_text = "\n".join(result.calls) or "(none)"
        if result.stopped == "error":
            raise ToolError(f"the agent stopped: {result.error}\n\n## Tool calls\n{log_text}")
        if result.stopped != "final":
            raise ToolError(f"the agent stopped after {result.steps} step(s) without a final answer; "
                            f"raise max_steps or narrow the task.\n\n## Tool calls\n{log_text}")
        out = [result.answer, "", f"## Tool calls ({len(result.calls)}, {result.steps} step(s))", log_text,
               "Tools Qwen could run: " + ", ".join(t.name for t in offered)]
        if hidden:
            out.append("Not allowed without approval (hidden from Qwen): " + ", ".join(hidden))
        unused = [f"{name} ({state})" if not state.startswith("ready") else name
                  for name, state in report.items() if name not in result.used_servers]
        if unused:
            out.append("Servers not used: " + ", ".join(unused))
        return "\n".join(out)

    async def _agent_post(self, url: str, payload: dict) -> dict:
        try:
            return await self._http("POST", url, payload, self.timeout)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise RuntimeError(explain(exc, root=self.root, timeout=self.timeout)) from exc

    async def dispatch(self, name: str, arguments: dict | None) -> tuple[str, bool]:
        """Run tool ``name``; returns ``(text, is_error)``."""
        handler = {"ask_qwen": self.ask_qwen, "list_qwen_models": self.list_qwen_models,
                   "qwen_agent": self.qwen_agent}.get(name)
        if handler is None:
            return f"unknown tool {name}", True
        args = dict(arguments or {})
        accepted = set(inspect.signature(handler).parameters)
        extra = sorted(set(args) - accepted)
        if extra:
            return f"{name}: unknown argument(s) {', '.join(extra)}", True
        try:
            return await handler(**args), False
        except ToolError as exc:
            return str(exc), True
        except TypeError as exc:
            return f"{name}: {exc}", True


_STR = {"type": "string"}
TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "ask_qwen",
        "description": "Ask Qwen (chat.qwen.ai, through a local qwen-proxy) one question and return its answer.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "The question or task."},
                "system": {"type": "string", "description": "Optional system prompt."},
                "model": {"type": "string", "description": "Base model id; see list_qwen_models."},
                "thinking": {"type": "boolean", "default": False, "description": "Deep reasoning."},
                "search": {"type": "boolean", "default": False, "description": "Let Qwen search the web."},
                "include_reasoning": {"type": "boolean", "default": False,
                                      "description": "Also return Qwen's reasoning."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "list_qwen_models",
        "description": "List the Qwen base models qwen-proxy can use.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "qwen_agent",
        "description": ("Let Qwen work on a task with the MCP tools configured for qwen-proxy; only tools "
                        "allowed without approval are offered. Returns the answer and a log of tool calls."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "What Qwen should do."},
                "system": {"type": "string", "description": "Optional system prompt."},
                "model": {"type": "string", "description": "Base model id."},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": MAX_AGENT_STEPS, "default": 10},
                "servers": {"type": "array", "items": _STR, "description": "Only these MCP servers."},
            },
            "required": ["task"],
        },
    },
]


# ---------------------------------------------------------------------------
# MCP wire


def build_server(tools: QwenTools) -> Any:
    """A lowlevel MCP Server exposing :data:`TOOL_SPECS` (SDK v2 callbacks or v1 decorators)."""
    import mcp.types as types
    from mcp.server.lowlevel import Server

    from .. import __version__

    def specs() -> list[Any]:
        return [types.Tool.model_validate(spec) for spec in TOOL_SPECS]

    if "on_call_tool" in inspect.signature(Server.__init__).parameters:
        async def on_list(ctx: Any, params: Any) -> Any:
            return types.ListToolsResult(tools=specs())

        async def on_call(ctx: Any, params: Any) -> Any:
            text, is_error = await tools.dispatch(params.name, params.arguments)
            return types.CallToolResult.model_validate(
                {"content": [{"type": "text", "text": text}], "isError": is_error})

        return Server("qwen-proxy", version=__version__, on_list_tools=on_list, on_call_tool=on_call)

    server = Server("qwen-proxy", version=__version__)  # SDK v1

    @server.list_tools()
    async def _list() -> list[Any]:
        return specs()

    @server.call_tool()
    async def _call(name: str, arguments: dict) -> list[Any]:
        text, is_error = await tools.dispatch(name, arguments)
        if is_error:
            raise ToolError(text)
        return [types.TextContent(type="text", text=text)]

    return server
