"""MCP client, agent loop and the qwen-proxy-mcp server (spec §8 mcp, §9, §10).

Modules: ``config`` (mcp.json, import from Claude), ``manager`` (McpManager), ``agent`` (Agent),
``server`` (``qwen-proxy-mcp``). The MCP SDK (the ``mcp`` extra) is imported lazily, so
``config`` works without it. ``import mcp`` inside this package still loads the SDK.
"""
