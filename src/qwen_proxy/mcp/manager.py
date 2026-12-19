"""McpManager: one owner task per MCP server (spec §9).

Public API: ToolInfo, McpManager. Extra public names: ConnectFn, sdk_connect, tool_name,
format_result, allow_transport_log.

The SDK's transports are anyio context managers, which must be exited by the task that
entered them. So each server gets an owner task that enters the context, lists the
tools, parks until :meth:`McpManager.close`, then exits it. Calls use the session from
any task.

Supports MCP SDK v1 (>= 1.27, camelCase fields) and v2 (snake_case fields).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import shutil
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from ..errors import ConfigError
from .config import ServerEntry, expand_vars, self_reason

log = logging.getLogger(__name__)
_in_transport = ContextVar("mcp_transport", default=False)


def allow_transport_log(record: logging.LogRecord) -> bool:
    """The SDK and HTTP client log raw URLs. Keep only our summary from the owner task and its children."""
    return not _in_transport.get() or record.name == __name__


ConnectFn = Callable[[ServerEntry, TextIO], AbstractAsyncContextManager[Any]]
"""``connect(entry, errlog)`` -> async context yielding an initialized session
(``list_tools()``, ``call_tool(name, arguments)``)."""

CONNECT_TIMEOUT = 30.0
CLOSE_TIMEOUT = 10.0
MAX_NAME = 64


@dataclass
class ToolInfo:
    """One MCP tool as offered to Qwen. ``name`` is ``server__tool``, sanitized, at most 64 chars."""

    name: str
    server: str
    tool: str
    description: str
    schema: dict
    auto_approve: bool
    allowed: bool = True

    def to_openai(self) -> dict[str, Any]:
        """The OpenAI ``tools[]`` item."""
        schema = self.schema if isinstance(self.schema, dict) and self.schema else {"type": "object", "properties": {}}
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description or self.tool, "parameters": schema},
        }


def tool_name(server: str, tool: str) -> str:
    """``server__tool`` with ``[^A-Za-z0-9_-]`` replaced by ``_``, capped at 64 chars."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")[:MAX_NAME]


def _field(obj: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(obj, dict):
            if name in obj:
                return obj[name]
        elif hasattr(obj, name):
            return getattr(obj, name)
    return default


def format_result(result: Any) -> str:
    """Tool result as text: text parts joined; resources by text or ``[resource uri]``;
    other parts ``[type content mime]``; no parts -> structured content as JSON."""
    parts: list[str] = []
    for part in _field(result, "content", default=None) or []:
        kind = _field(part, "type", default="?")
        if kind == "text":
            parts.append(_field(part, "text", default="") or "")
        elif kind == "resource":
            resource = _field(part, "resource")
            text = _field(resource, "text")
            parts.append(text if isinstance(text, str) else f"[resource {_field(resource, 'uri', default='')}]")
        elif kind == "resource_link":
            parts.append(f"[resource {_field(part, 'uri', default='')}]")
        else:
            mime = _field(part, "mime_type", "mimeType")
            parts.append(f"[{kind} content{' ' + mime if mime else ''}]")
    text = "\n".join(parts)
    if not parts:
        structured = _field(result, "structured_content", "structuredContent")
        if structured is not None:
            text = json.dumps(structured, ensure_ascii=False)
    if _field(result, "is_error", "isError", default=False):
        text = "Error: " + (text or "the tool reported an error")
    return text


def _leaf(exc: BaseException) -> BaseException:
    while isinstance(getattr(exc, "exceptions", None), (list, tuple)) and exc.exceptions:  # type: ignore[attr-defined]
        exc = exc.exceptions[0]  # type: ignore[attr-defined]
    return exc


def _describe(exc: BaseException, entry: ServerEntry) -> str:
    # Shared with MCP callers and the dashboard. Even a nested SDK message can contain the full URL.
    leaf = _leaf(exc)
    if isinstance(leaf, FileNotFoundError) and entry.transport == "stdio":
        return "command not found"
    if isinstance(leaf, (TimeoutError, asyncio.TimeoutError)):
        return "timed out"
    name = type(leaf).__name__
    if name == "HTTPStatusError":  # httpx or httpx2, both optional
        status = getattr(getattr(leaf, "response", None), "status_code", None)
        return f"HTTP {status}" if type(status) is int and 100 <= status <= 599 else "HTTP error"
    if name in {"ConfigError", "ConnectError", "ConnectTimeout", "ConnectionError", "InvalidURL", "McpError",
                "OSError", "PermissionError", "ReadTimeout", "RuntimeError", "TypeError", "ValueError"}:
        return name
    return "connection failed"


def _resolve_command(entry: ServerEntry) -> str:
    command = entry.command or ""
    if os.path.dirname(command):
        path = Path(command)
        if not path.is_absolute() and entry.cwd:
            path = Path(entry.cwd) / path
        if path.exists():
            return str(path)
        raise FileNotFoundError(command)
    found = shutil.which(command, path=entry.env.get("PATH") or os.environ.get("PATH"))
    if found is None:
        raise FileNotFoundError(command)
    return found


@asynccontextmanager
async def sdk_connect(entry: ServerEntry, errlog: TextIO) -> AsyncIterator[Any]:
    """The real connection, through the MCP SDK (stdio, streamable HTTP or SSE)."""
    try:
        from mcp import ClientSession
    except ImportError:
        raise ConfigError("MCP support needs the mcp extra: pip install 'qwen-proxy[mcp]'") from None
    async with AsyncExitStack() as stack:
        if entry.transport == "stdio":
            from mcp.client.stdio import StdioServerParameters, stdio_client

            params = StdioServerParameters(
                command=_resolve_command(entry), args=list(entry.args), env=dict(entry.env) or None,
                cwd=entry.cwd or None,
            )
            streams = await stack.enter_async_context(stdio_client(params, errlog=errlog))
        elif entry.transport == "sse":
            from mcp.client.sse import sse_client

            streams = await stack.enter_async_context(sse_client(entry.url, headers=dict(entry.headers) or None))
        else:
            streams = await stack.enter_async_context(await _streamable_http(entry, stack))
        session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
        await session.initialize()
        yield session


async def _streamable_http(entry: ServerEntry, stack: AsyncExitStack) -> AbstractAsyncContextManager[Any]:
    import mcp.client.streamable_http as sh

    v2 = getattr(sh, "streamable_http_client", None)
    if v2 is not None and "http_client" in inspect.signature(v2).parameters:
        from mcp.shared._httpx_utils import create_mcp_http_client

        client = await stack.enter_async_context(create_mcp_http_client(headers=dict(entry.headers) or None))
        return v2(entry.url, http_client=client)
    return sh.streamablehttp_client(entry.url, headers=dict(entry.headers) or None)  # SDK v1


async def _list_all_tools(session: Any) -> list[Any]:
    result = await session.list_tools()
    tools = list(_field(result, "tools", default=[]) or [])
    for _ in range(50):
        cursor = _field(result, "next_cursor", "nextCursor")
        if not cursor:
            break
        try:
            from mcp.types import PaginatedRequestParams

            result = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        except (ImportError, TypeError):
            result = await session.list_tools(cursor=cursor)  # SDK v1
        tools.extend(_field(result, "tools", default=[]) or [])
    return tools


@dataclass
class _Server:
    entry: ServerEntry
    state: str = "connecting"
    tools: list[ToolInfo] = field(default_factory=list)
    session: Any = None
    task: asyncio.Task | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)


class McpManager:
    """Connects to the configured MCP servers and runs their tools.

    Disabled entries and entries that would call the proxy itself are not started.
    One failing server only marks its own state. Server stderr goes to ``log_path``.
    """

    def __init__(
        self,
        entries: Sequence[ServerEntry],
        *,
        log_path: Path | None = None,
        connect: ConnectFn | None = None,
        connect_timeout: float = CONNECT_TIMEOUT,
        close_timeout: float = CLOSE_TIMEOUT,
    ) -> None:
        self._entries = list(entries)
        self._log_path = log_path
        self._connect: ConnectFn = connect or sdk_connect
        self._connect_timeout = connect_timeout
        self._close_timeout = close_timeout
        self._servers: dict[str, _Server] = {}
        self._states: dict[str, str] = {}
        self._errlog: TextIO | None = None
        self._started = False

    async def start(self) -> None:
        """Connect every runnable server (each within the connect timeout). Idempotent.

        If this is cancelled, the servers already started are closed before it re-raises.
        """
        if self._started:
            return
        self._started = True
        runnable: list[_Server] = []
        for entry in self._entries:
            if entry.disabled:
                self._states[entry.name] = "disabled"
                continue
            expanded = expand_vars(entry)
            if reason := self_reason(expanded):
                self._states[entry.name] = f"skipped: {reason} (recursion guard)"
                log.warning("mcp server %s not started: it %s", entry.name, reason)
            else:
                runnable.append(_Server(expanded))
        if not runnable:
            return
        self._errlog = self._open_log(runnable)
        try:
            for server in runnable:
                self._servers[server.entry.name] = server
                server.task = asyncio.ensure_future(self._own(server))
            await asyncio.gather(*(self._wait_ready(s) for s in runnable))
        except BaseException:
            await self.close()
            raise

    def _open_log(self, servers: Sequence[_Server]) -> TextIO:
        if self._log_path is None:
            return open(os.devnull, "w", encoding="utf-8")
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self._log_path, "a", encoding="utf-8", errors="replace")
        fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting {', '.join(s.entry.name for s in servers)}\n")
        fh.flush()
        return fh

    async def _wait_ready(self, server: _Server) -> None:
        try:
            await asyncio.wait_for(server.ready.wait(), self._connect_timeout)
        except asyncio.TimeoutError:
            server.state = f"error: no answer within {self._connect_timeout:g} s"
            if server.task is not None:
                server.task.cancel()
                await asyncio.gather(server.task, return_exceptions=True)

    async def _own(self, server: _Server) -> None:
        entry = server.entry
        token = _in_transport.set(True)
        try:
            async with self._connect(entry, self._errlog) as session:  # type: ignore[arg-type]
                raw_tools = await _list_all_tools(session)
                server.tools = self._tool_infos(entry, raw_tools)
                server.session = session
                server.state = f"ready ({sum(t.allowed for t in server.tools)} tools)"
                server.ready.set()
                await server.stop.wait()
            server.state = "closed"
        except asyncio.CancelledError:
            if not server.ready.is_set() and server.state == "connecting":
                server.state = "error: cancelled while connecting"
            raise
        except Exception as exc:
            server.state = "error: " + _describe(exc, entry)
            log.warning("mcp server %s: %s", entry.name, server.state)
        finally:
            _in_transport.reset(token)
            server.session = None
            server.ready.set()

    def _tool_infos(self, entry: ServerEntry, raw_tools: Sequence[Any]) -> list[ToolInfo]:
        taken = {t.name for s in self._servers.values() for t in s.tools}
        allowed = None if entry.allowed_tools is None else set(entry.allowed_tools)
        auto = set(entry.auto_approve)
        infos = []
        for raw in raw_tools:
            tool = str(_field(raw, "name", default=""))
            if not tool:
                continue
            name = tool_name(entry.name, tool)
            if name in taken:
                for n in range(2, 100):
                    suffix = f"_{n}"
                    candidate = name[: MAX_NAME - len(suffix)] + suffix
                    if candidate not in taken:
                        name = candidate
                        break
            taken.add(name)
            schema = _field(raw, "input_schema", "inputSchema", default=None)
            infos.append(ToolInfo(
                name=name,
                server=entry.name,
                tool=tool,
                description=str(_field(raw, "description", default="") or ""),
                schema=dict(schema) if isinstance(schema, dict) else {},
                auto_approve=tool in auto or name in auto,
                allowed=allowed is None or tool in allowed or name in allowed,
            ))
        return infos

    def tools(self, *, include_blocked: bool = False) -> list[ToolInfo]:
        """Tools of connected servers; those outside allowedTools only with ``include_blocked``."""
        return [
            t for s in self._servers.values() if s.session is not None
            for t in s.tools if include_blocked or t.allowed
        ]

    def report(self) -> dict[str, str]:
        """State per configured server: ``ready (N tools)``, ``disabled``, ``skipped: ...`` or ``error: ...``."""
        states = dict(self._states)
        states.update({name: s.state for name, s in self._servers.items()})
        return {e.name: states.get(e.name, "not started") for e in self._entries}

    async def call(self, name: str, arguments: dict) -> str:
        """Run tool ``name`` (``server__tool``) within its server's timeout and return the result text.

        Raises LookupError for an unknown tool, ConnectionError when its server is down,
        TimeoutError past the timeout.
        """
        for server in self._servers.values():
            for info in server.tools:
                if info.name == name and info.allowed:
                    break
            else:
                continue
            session = server.session
            if session is None:
                raise ConnectionError(f"MCP server {server.entry.name} is not connected ({server.state})")
            try:
                result = await asyncio.wait_for(session.call_tool(info.tool, arguments), server.entry.timeout)
            except asyncio.TimeoutError:
                raise TimeoutError(f"{name} did not finish within {server.entry.timeout:g} s") from None
            return format_result(result)
        raise LookupError(f"unknown tool {name}")

    async def close(self) -> None:
        """Ask every owner task to exit, wait up to the close timeout, then cancel. Idempotent."""
        for server in self._servers.values():
            server.stop.set()
            if not server.ready.is_set() and server.task is not None:
                server.task.cancel()  # still connecting: it never sees the stop event
        tasks = [s.task for s in self._servers.values() if s.task is not None and not s.task.done()]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=self._close_timeout)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._errlog is not None:
            self._errlog.close()
            self._errlog = None
