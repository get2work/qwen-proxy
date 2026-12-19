"""``qwen-proxy mcp ...`` against lane H's real mcp.config and McpManager.

Only the edges are faked: the MCP SDK connection (``manager.sdk_connect``) and the
Claude Code / Claude Desktop config files, written into the isolated home.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from qwen_proxy import cli
from qwen_proxy.mcp import config as mcp_config
from qwen_proxy.mcp import manager as manager_mod
from qwen_proxy.mcp.config import ServerEntry


@pytest.fixture
def mcp_file(isolated_home) -> Path:
    return isolated_home / ".qwen-proxy" / "mcp.json"


def servers(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


def test_path_and_explicit_config(mcp_file, tmp_path, capsys):
    assert cli.main(["mcp", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(mcp_file)
    other = tmp_path / "x.json"
    assert cli.main(["mcp", "--mcp-config", str(other), "path"]) == 0
    assert capsys.readouterr().out.strip() == str(other)


def test_env_var_picks_the_config(mcp_file, tmp_path, monkeypatch, capsys):
    other = tmp_path / "env.json"
    monkeypatch.setenv("QWEN_PROXY_MCP_CONFIG", str(other))
    assert cli.main(["mcp", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(other)


def test_add_stdio_keeps_server_flags_out_of_argparse(mcp_file, capsys):
    argv = ["mcp", "add", "fs", "--env", "TOKEN=a=b", "--timeout", "30", "--",
            "npx", "-y", "@scope/server", "--port", "1", "--help"]
    assert cli.main(argv) == 0
    assert "added fs (stdio)" in capsys.readouterr().out
    assert servers(mcp_file)["fs"] == {
        "command": "npx", "args": ["-y", "@scope/server", "--port", "1", "--help"],
        "env": {"TOKEN": "a=b"}, "timeout": 30,
    }
    assert cli.main(["mcp", "add", "fs", "--disabled", "--", "uvx", "tool"]) == 0
    assert "replaced fs" in capsys.readouterr().out
    assert servers(mcp_file)["fs"]["disabled"] is True


@pytest.mark.parametrize(("flags", "transport"), [([], "http"), (["--sse"], "sse")])
def test_add_url(mcp_file, flags, transport):
    assert cli.main(["mcp", "add", "web", "--url", "http://h/mcp", "--header", "Authorization=Bearer x", *flags]) == 0
    assert servers(mcp_file)["web"] == {"type": transport, "url": "http://h/mcp", "headers": {"Authorization": "Bearer x"}}


@pytest.mark.parametrize(
    "argv",
    [
        ["mcp", "add", "x"],
        ["mcp", "add", "x", "--url", "http://h", "--", "cmd"],
        ["mcp", "add", "x", "--header", "A=b", "--", "cmd"],
        ["mcp", "add", "x", "--env", "NOEQUALS", "--", "cmd"],
        ["mcp", "list", "--", "cmd"],
    ],
)
def test_add_usage_errors(mcp_file, argv, capsys):
    assert cli.main(argv) == 2
    assert capsys.readouterr().err
    assert not mcp_file.exists()


def test_add_rejects_the_local_mcp_url(mcp_file, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PORT", "18432")
    assert cli.main(["mcp", "add", "me", "--url", "http://localhost:18432/mcp"]) == 1
    assert "recursion guard" in capsys.readouterr().err and not mcp_file.exists()


def test_add_rejects_a_bad_name(mcp_file, capsys):
    assert cli.main(["mcp", "add", "bad name", "--", "npx"]) == 1
    assert "bad server name" in capsys.readouterr().err


def test_list_columns_and_masking(mcp_file, capsys):
    assert cli.main(["mcp", "list"]) == 0
    assert "no MCP servers" in capsys.readouterr().out
    mcp_config.save_server(mcp_file, ServerEntry(
        "fs", "stdio", command="npx", args=["-y", "srv", "--api-key", "sk-secretvalue12345"],
        allowed_tools=["a", "b"], auto_approve=["a"],
    ))
    mcp_config.save_server(mcp_file, ServerEntry("web", "sse", url="http://h/?token=abcdefghijklmnop", disabled=True))
    assert cli.main(["mcp", "list"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].split() == ["fs", "stdio", "on", "auto", "1", "2", "allowed", "npx", "-y", "srv", "--api-key", "***2345"]
    assert lines[1].split()[:6] == ["web", "sse", "off", "auto", "0", "all"]
    assert "sk-secret" not in out and "abcdefghijklmnop" not in out


def test_list_reports_a_bad_entry_and_keeps_the_rest(mcp_file, capsys):
    mcp_file.parent.mkdir(parents=True)
    mcp_file.write_text(json.dumps({"mcpServers": {"ok": {"command": "npx"}, "broken": {"args": []}}}), encoding="utf-8")
    assert cli.main(["mcp", "list"]) == 0
    captured = capsys.readouterr()
    assert captured.out.split()[0] == "ok" and "broken" in captured.err


def test_remove_enable_disable(mcp_file, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("fs", "stdio", command="npx"))
    assert cli.main(["mcp", "disable", "fs"]) == 0
    assert servers(mcp_file)["fs"]["disabled"] is True
    assert cli.main(["mcp", "enable", "fs"]) == 0
    assert "disabled" not in servers(mcp_file)["fs"]
    assert cli.main(["mcp", "remove", "fs"]) == 0
    assert servers(mcp_file) == {}
    capsys.readouterr()
    for action in ("remove", "enable", "disable"):
        assert cli.main(["mcp", action, "fs"]) == 1
    assert capsys.readouterr().err.count("no MCP server named 'fs'") == 3


def test_bad_mcp_file_is_reported(mcp_file, capsys):
    mcp_file.parent.mkdir(parents=True)
    mcp_file.write_text("[]", encoding="utf-8")
    assert cli.main(["mcp", "list"]) == 1
    assert "mcpServers" in capsys.readouterr().err


# --- mcp tools ---------------------------------------------------------------


class FakeSession:
    async def list_tools(self):
        return {"tools": [
            {"name": "read", "description": "Read a file.\nMore text.", "inputSchema": {"type": "object"}},
            {"name": "write", "description": "Write a file.", "inputSchema": {}},
            {"name": "rm", "description": ""},
        ]}

    async def call_tool(self, name, arguments):
        return {"content": [{"type": "text", "text": f"{name} ran"}]}


@pytest.fixture
def sdk(monkeypatch):
    seen = []

    @asynccontextmanager
    async def connect(entry, errlog):
        seen.append(entry)
        if entry.command == "broken":
            raise FileNotFoundError(entry.command)
        if entry.command == "hang":
            await asyncio.sleep(10)
        yield FakeSession()

    monkeypatch.setattr(manager_mod, "sdk_connect", connect)
    return seen


def test_tools_lists_and_flags(mcp_file, sdk, capsys):
    mcp_config.save_server(mcp_file, ServerEntry(
        "fs", "stdio", command="npx", disabled=True, allowed_tools=["read", "fs__write"], auto_approve=["read"],
    ))
    assert cli.main(["mcp", "tools", "fs"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["A", "read", "Read", "a", "file."]
    assert lines[1].split() == ["write", "Write", "a", "file."]
    assert lines[2].split() == ["-", "rm"]
    (entry,) = sdk
    assert entry.disabled is False  # a disabled server is still probed
    assert (mcp_file.parent / "mcp-servers.log").exists()


def test_tools_errors(mcp_file, sdk, capsys):
    assert cli.main(["mcp", "tools", "nope"]) == 1
    mcp_config.save_server(mcp_file, ServerEntry("bad", "stdio", command="broken"))
    assert cli.main(["mcp", "tools", "bad"]) == 1
    err = capsys.readouterr().err
    assert "command not found" in err and "broken" not in err


def test_tools_of_a_self_entry_are_not_started(mcp_file, sdk, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("me", "stdio", command="qwen-proxy-mcp"))
    assert cli.main(["mcp", "tools", "me"]) == 1
    assert "recursion guard" in capsys.readouterr().err and sdk == []


def test_tools_timeout(mcp_file, sdk, capsys):
    mcp_config.save_server(mcp_file, ServerEntry("fs", "stdio", command="hang"))
    assert cli.main(["mcp", "tools", "fs", "--timeout", "0.05"]) == 1
    assert "no answer within" in capsys.readouterr().err


# --- mcp import claude -------------------------------------------------------


@pytest.fixture
def claude(isolated_home, mcp_file):
    """fs and web (new) in ~/.claude.json, qwen (self) in ./.mcp.json, fs again (shadowed) in Claude Desktop."""
    (isolated_home / ".claude.json").write_text(json.dumps({"mcpServers": {
        "fs": {"command": "npx", "autoApprove": ["read"]},
        "web": {"type": "http", "url": "http://h"},
    }}), encoding="utf-8")
    (Path.cwd() / ".mcp.json").write_text(json.dumps({"mcpServers": {"qwen": {"command": "qwen-proxy-mcp"}}}),
                                          encoding="utf-8")
    desktop = mcp_config._desktop_paths()[0]
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(json.dumps({"mcpServers": {"fs": {"command": "other"}}}), encoding="utf-8")
    return mcp_file


def test_import_without_tty_needs_names(claude, capsys):
    assert cli.main(["mcp", "import", "claude"]) == 2
    captured = capsys.readouterr()
    assert "+ fs" in captured.out and "x qwen" in captured.out and "--all" in captured.err
    assert cli.main(["mcp", "import", "claude", "--dry-run"]) == 0
    assert not claude.exists()


def test_import_all_takes_new_only(claude, tmp_path, capsys):
    assert cli.main(["mcp", "import", "claude", "--all", "--project", str(tmp_path)]) == 0
    assert set(servers(claude)) == {"fs", "web"}
    assert servers(claude)["fs"] == {"command": "npx", "args": []}  # Claude's autoApprove is not copied
    assert "imported 2 server(s)" in capsys.readouterr().out


def test_import_named_and_dry_run(claude, capsys):
    assert cli.main(["mcp", "import", "claude", "web", "--dry-run"]) == 0
    assert "would import 1" in capsys.readouterr().out
    assert not claude.exists()
    assert cli.main(["mcp", "import", "claude", "missing"]) == 2
    assert "not found in any Claude config" in capsys.readouterr().err
    assert cli.main(["mcp", "import", "claude", "qwen"]) == 2
    assert "qwen: self" in capsys.readouterr().err


def test_import_named_picks_the_first_new_one(claude):
    assert cli.main(["mcp", "import", "claude", "fs"]) == 0
    assert servers(claude)["fs"]["command"] == "npx"  # not the shadowed Claude Desktop copy


def test_import_judges_against_the_chosen_config(claude, tmp_path, capsys):
    other = tmp_path / "other.json"
    mcp_config.save_server(other, ServerEntry("web", "http", url="http://h"))
    assert cli.main(["mcp", "--mcp-config", str(other), "import", "claude", "--all"]) == 0
    assert set(servers(other)) == {"web", "fs"} and not claude.exists()
    assert "web: duplicate" in capsys.readouterr().err


def test_import_reports_conflicts(claude, capsys):
    mcp_config.save_server(claude, ServerEntry("fs", "stdio", command="mine"))
    assert cli.main(["mcp", "import", "claude", "--all"]) == 0
    captured = capsys.readouterr()
    assert "fs: conflict" in captured.err and "imported 1" in captured.out
    assert servers(claude)["fs"]["command"] == "mine"


def test_import_interactive_pick(claude, monkeypatch):
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    assert cli.main(["mcp", "import", "claude"]) == 0
    assert set(servers(claude)) == {"web"}
    monkeypatch.setattr("builtins.input", lambda prompt: "all")
    assert cli.main(["mcp", "import", "claude"]) == 0
    assert set(servers(claude)) == {"web", "fs"}
    before = claude.read_text(encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    assert cli.main(["mcp", "import", "claude"]) == 0
    assert claude.read_text(encoding="utf-8") == before


def test_import_nothing_found(mcp_file, capsys):
    assert cli.main(["mcp", "import", "claude", "--all"]) == 0
    assert "no MCP servers found" in capsys.readouterr().out
