"""MCP client, agent loop and Streamable HTTP endpoint (spec §8–10).

``http`` serves the tools in ``server`` at ``/mcp``. ``agent`` and ``manager`` let Qwen
call servers listed in ``mcp.json`` over stdio, Streamable HTTP or SSE. The MCP SDK
(the ``mcp`` extra) is imported lazily, so ``config`` works without it. ``import mcp``
inside this package still loads the SDK.
"""
