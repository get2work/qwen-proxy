"""Core request: `qwen-proxy mcp approve/unapprove` and `mcp add --auto-approve` edit autoApprove."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qwen_proxy import cli
from qwen_proxy.mcp import config as mcp_config
from qwen_proxy.mcp.config import ServerEntry
from test_g_mcp_cli import mcp_file, sdk  # noqa: F401  (fixtures)


def entry(path: Path, name: str) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"][name]


def test_add_with_auto_approve(mcp_file, capsys):
    assert cli.main(["mcp", "add", "fs", "--auto-approve", "read", "--auto-approve", "list", "--auto-approve", "read",
                     "--", "npx", "server"]) == 0
    assert entry(mcp_file, "fs")["autoApprove"] == ["read", "list"]
    assert cli.main(["mcp", "list"]) == 0
    assert "auto 2" in capsys.readouterr().out


def test_approve_and_unapprove_named_tools(mcp_file, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("fs", "stdio", command="npx", env={"K": "v"}))
    assert cli.main(["mcp", "approve", "fs", "read", "write"]) == 0
    assert entry(mcp_file, "fs")["autoApprove"] == ["read", "write"]
    assert cli.main(["mcp", "approve", "fs", "write", "stat"]) == 0
    assert entry(mcp_file, "fs")["autoApprove"] == ["read", "write", "stat"]
    assert cli.main(["mcp", "unapprove", "fs", "write"]) == 0
    assert entry(mcp_file, "fs")["autoApprove"] == ["read", "stat"]
    assert "auto-approved now: read, stat" in capsys.readouterr().out
    assert cli.main(["mcp", "unapprove", "fs", "--all"]) == 0
    assert "autoApprove" not in entry(mcp_file, "fs") and entry(mcp_file, "fs")["env"] == {"K": "v"}


def test_approve_all_takes_the_tools_the_server_reports(mcp_file, sdk, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("fs", "stdio", command="npx", allowed_tools=["read", "write"]))
    assert cli.main(["mcp", "approve", "fs", "--all"]) == 0
    assert entry(mcp_file, "fs")["autoApprove"] == ["read", "write"]  # rm is not in allowedTools


@pytest.mark.parametrize("argv", [["mcp", "approve", "fs"], ["mcp", "approve", "fs", "x", "--all"], ["mcp", "unapprove", "fs"]])
def test_approve_needs_tools_or_all(mcp_file, argv, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("fs", "stdio", command="npx"))
    assert cli.main(argv) == 2


def test_approve_unknown_server(mcp_file, capsys):
    assert cli.main(["mcp", "approve", "nope", "read"]) == 1
    assert "no MCP server named 'nope'" in capsys.readouterr().err


def test_help_texts_name_the_browser_not_chrome(capsys):
    assert cli.main(["warmup", "--help"]) == 0
    out = capsys.readouterr().out
    assert "open the browser" in out.lower() and "Chrome at" not in out
    assert cli.main(["serve", "--help"]) == 0
    assert "bring the browser to the front" in " ".join(capsys.readouterr().out.split())
