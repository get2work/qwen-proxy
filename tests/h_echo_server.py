"""A tiny MCP server for lane H tests (not a test module).

python h_echo_server.py [--http PORT | --sse PORT] [--pid-file F] [--hang] [--junk]

--hang sleeps forever before serving (a server stuck while connecting); --junk prints
to stderr at start. Tools: echo(text), big(n), fail(), slow(seconds), env(name).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

try:
    from mcp.server import MCPServer
except ImportError:  # SDK v1
    from mcp.server.fastmcp import FastMCP as MCPServer


def build() -> MCPServer:
    app = MCPServer("echo")

    @app.tool()
    def echo(text: str) -> str:
        """Echo the text back."""
        return f"echo: {text}"

    @app.tool()
    def big(n: int) -> str:
        """Return n characters."""
        return "x" * n

    @app.tool()
    def fail() -> str:
        """Always fails."""
        raise RuntimeError("boom")

    @app.tool()
    async def slow(seconds: float) -> str:
        """Sleep, then answer."""
        await asyncio.sleep(seconds)
        return "done"

    @app.tool()
    def env(name: str) -> str:
        """Read an environment variable."""
        return os.environ.get(name, "<unset>")

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", type=int)
    parser.add_argument("--sse", type=int)
    parser.add_argument("--pid-file")
    parser.add_argument("--hang", action="store_true")
    parser.add_argument("--junk", action="store_true")
    args = parser.parse_args()
    if args.pid_file:
        with open(args.pid_file, "w") as fh:
            fh.write(str(os.getpid()))
    if args.junk:
        print("echo server starting", file=sys.stderr, flush=True)
    if args.hang:
        while True:
            time.sleep(1)
    app = build()
    if args.http:
        app.run("streamable-http", port=args.http)
    elif args.sse:
        app.run("sse", port=args.sse)
    else:
        app.run()


if __name__ == "__main__":
    main()
