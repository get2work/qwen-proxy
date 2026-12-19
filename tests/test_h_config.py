from __future__ import annotations

import json
from pathlib import Path

import pytest

from qwen_proxy import settings as settings_mod
from qwen_proxy.errors import ConfigError
from qwen_proxy.mcp import config as cfg
from qwen_proxy.mcp.config import ServerEntry


def write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --- paths -----------------------------------------------------------------


def test_config_path_precedence(isolated_home, tmp_path):
    assert cfg.config_path() == isolated_home / ".qwen-proxy" / "mcp.json"
    settings_mod.set_settings(settings_mod.load_settings({"QWEN_PROXY_MCP_CONFIG": str(tmp_path / "s.json")}))
    assert cfg.config_path() == tmp_path / "s.json"
    assert cfg.config_path(tmp_path / "flag.json") == tmp_path / "flag.json"
    assert cfg.log_path_for(tmp_path / "x" / "mcp.json") == tmp_path / "x" / "mcp-servers.log"


# --- loading ---------------------------------------------------------------


def test_missing_or_empty_file_means_no_servers(tmp_path):
    assert cfg.load_servers(tmp_path / "none.json") == []
    (tmp_path / "empty.json").write_text("", encoding="utf-8")
    assert cfg.load_servers(tmp_path / "empty.json") == []


@pytest.mark.parametrize("text", ["{not json", "[]", '{"servers": {}}', '{"mcpServers": []}'])
def test_bad_file_is_config_error(tmp_path, text):
    path = tmp_path / "mcp.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        cfg.load_servers(path)


def test_entries_are_parsed_and_bad_ones_skipped(tmp_path):
    path = write(tmp_path / "mcp.json", {"mcpServers": {
        "fs": {"command": "npx", "args": ["-y", "fs"], "env": {"A": "1"}, "cwd": "/w",
               "allowedTools": ["read"], "autoApprove": ["read"], "timeout": 30, "note": "mine"},
        "web": {"url": "https://x/mcp", "headers": {"Authorization": "Bearer t"}},
        "legacy": {"type": "sse", "url": "https://x/sse"},
        "legacy2": {"transport": "sse", "url": "https://x/sse2"},
        "off": {"command": "x", "disabled": True},
        "broken": {"args": ["no command"]},
        "both": {"command": "x", "url": "https://x"},
        "badargs": {"command": "x", "args": "nope"},
    }})
    errors: list[str] = []
    entries = {e.name: e for e in cfg.load_servers(path, errors=errors)}
    assert set(entries) == {"fs", "web", "legacy", "legacy2", "off"}
    assert len(errors) == 3 and any("broken" in e for e in errors)
    fs = entries["fs"]
    assert (fs.transport, fs.command, fs.args, fs.env, fs.cwd) == ("stdio", "npx", ["-y", "fs"], {"A": "1"}, "/w")
    assert (fs.allowed_tools, fs.auto_approve, fs.timeout, fs.extra) == (["read"], ["read"], 30.0, {"note": "mine"})
    assert entries["web"].transport == "http" and entries["web"].headers == {"Authorization": "Bearer t"}
    assert entries["legacy"].transport == "sse" and entries["legacy2"].transport == "sse"
    assert entries["off"].disabled and entries["off"].timeout == 120


# --- validation ------------------------------------------------------------


@pytest.mark.parametrize("entry", [
    ServerEntry("x", "sse", command="python", args=["srv.py"]),  # `mcp add --sse -- cmd`
    ServerEntry("x", "http", command="python"),
    ServerEntry("x", "stdio", url="https://x"),
    ServerEntry("x", "stdio"),
    ServerEntry("x", "http", url="ftp://x"),
    ServerEntry("x", "stdio", command="c", headers={"A": "b"}),
    ServerEntry("bad name", "stdio", command="c"),
    ServerEntry("", "stdio", command="c"),
    ServerEntry("x", "stdio", command="c", timeout=0),
    ServerEntry("x", "grpc", command="c"),  # type: ignore[arg-type]
])
def test_validate_rejects(entry):
    with pytest.raises(ConfigError):
        cfg.validate(entry)


def test_save_refuses_sse_with_command(tmp_path):
    path = tmp_path / "mcp.json"
    with pytest.raises(ConfigError, match="url"):
        cfg.save_server(path, ServerEntry("x", "sse", command="python", args=["s.py"]))
    assert not path.exists()


# --- writing ---------------------------------------------------------------


def test_round_trip_keeps_unknown_keys(tmp_path):
    path = write(tmp_path / "mcp.json", {
        "$schema": "x", "other": {"keep": True},
        "mcpServers": {
            "fs": {"command": "npx", "args": ["fs"], "custom": 1, "type": "stdio"},
            "keep": {"url": "https://k", "transport": "streamable-http", "z": [1]},
        },
    })
    entries = {e.name: e for e in cfg.load_servers(path)}
    for entry in entries.values():
        cfg.save_server(path, entry)
    doc = read(path)
    assert doc["$schema"] == "x" and doc["other"] == {"keep": True}
    assert doc["mcpServers"]["fs"] == {"command": "npx", "args": ["fs"], "custom": 1, "type": "stdio"}
    assert doc["mcpServers"]["keep"] == {"url": "https://k", "transport": "streamable-http", "z": [1]}
    assert {e.name: e for e in cfg.load_servers(path)} == entries


def test_readding_a_name_keeps_its_other_keys(tmp_path):
    path = write(tmp_path / "mcp.json", {"mcpServers": {
        "fs": {"command": "old", "args": ["a"], "url_note": "n", "x-team": {"owner": "me"}, "env": {"A": "1"}},
    }})
    cfg.save_server(path, ServerEntry("fs", "stdio", command="new", args=["b"]))
    raw = read(path)["mcpServers"]["fs"]
    assert raw == {"command": "new", "args": ["b"], "url_note": "n", "x-team": {"owner": "me"}}


def test_switching_transport_drops_keys_that_no_longer_apply(tmp_path):
    path = write(tmp_path / "mcp.json", {"mcpServers": {
        "s": {"url": "https://x", "type": "http", "headers": {"A": "b"}, "mine": 1},
    }})
    cfg.save_server(path, ServerEntry("s", "stdio", command="c"))
    assert read(path)["mcpServers"]["s"] == {"mine": 1, "command": "c", "args": []}
    cfg.save_server(path, ServerEntry("s", "sse", url="https://x/sse", timeout=5, disabled=True,
                                      allowed_tools=["t"], auto_approve=["t"]))
    assert read(path)["mcpServers"]["s"] == {
        "mine": 1, "type": "sse", "url": "https://x/sse", "allowedTools": ["t"], "autoApprove": ["t"],
        "disabled": True, "timeout": 5,
    }


def test_existing_transport_key_is_kept_when_it_still_matches(tmp_path):
    path = write(tmp_path / "mcp.json", {"mcpServers": {"s": {"transport": "sse", "url": "https://a"}}})
    cfg.save_server(path, ServerEntry("s", "sse", url="https://b"))
    assert read(path)["mcpServers"]["s"] == {"transport": "sse", "url": "https://b"}


def test_save_is_atomic_and_leaves_no_temp_files(tmp_path, monkeypatch):
    path = write(tmp_path / "cfg" / "mcp.json", {"mcpServers": {"a": {"command": "a"}}})
    before = path.read_text(encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(cfg.os, "replace", broken_replace)
    with pytest.raises(OSError):
        cfg.save_server(path, ServerEntry("b", "stdio", command="b"))
    assert path.read_text(encoding="utf-8") == before
    assert [p.name for p in path.parent.iterdir()] == ["mcp.json"]


def test_remove_and_disable(tmp_path):
    path = tmp_path / "mcp.json"
    assert not cfg.remove_server(path, "x") and not cfg.set_disabled(path, "x", True)
    cfg.save_server(path, ServerEntry("x", "stdio", command="c"))
    assert cfg.set_disabled(path, "x", True) and read(path)["mcpServers"]["x"]["disabled"] is True
    assert cfg.set_disabled(path, "x", False) and "disabled" not in read(path)["mcpServers"]["x"]
    assert not cfg.set_disabled(path, "y", True)
    assert cfg.remove_server(path, "x") and read(path) == {"mcpServers": {}}
    assert not cfg.remove_server(path, "x")


# --- ${VAR} ----------------------------------------------------------------


def test_expand_vars(caplog):
    entry = ServerEntry("e", "stdio", command="${BIN}/run", args=["--k=${KEY}", "${NOPE}", "${D:-dflt}"],
                        env={"T": "${KEY}"}, cwd="${HOME_DIR:-/h}")
    out = cfg.expand_vars(entry, {"BIN": "/b", "KEY": "k1"})
    assert out.command == "/b/run" and out.args == ["--k=k1", "${NOPE}", "dflt"]
    assert out.env == {"T": "k1"} and out.cwd == "/h"
    assert entry.command == "${BIN}/run"
    assert "NOPE" in caplog.text
    web = cfg.expand_vars(ServerEntry("w", "http", url="https://${H}/m", headers={"A": "Bearer ${T}"}), {"H": "h", "T": "t"})
    assert web.url == "https://h/m" and web.headers == {"A": "Bearer t"}


# --- recursion guard -------------------------------------------------------


@pytest.mark.parametrize("command,args", [
    ("qwen-proxy-mcp", []),
    ("qwen-portal-mcp", ["--start-server"]),
    (r"C:\Users\me\.venv\Scripts\qwen-proxy-mcp.exe", []),
    ("/usr/local/bin/qwen-portal-mcp", []),
    ("qwen-proxy-mcp.cmd", []),
    ("uvx", ["qwen-proxy-mcp"]),
    ("uvx", ["--from", "qwen-proxy[mcp]", "qwen-proxy-mcp"]),
    ("uvx", ["qwen-proxy-mcp==0.2", "--url", "x"]),
    ("pipx", ["run", "--spec", "qwen-proxy", "qwen-proxy-mcp"]),
    ("uv", ["tool", "run", "qwen-portal-mcp"]),
    ("uv", ["run", "python", "-m", "qwen_proxy.mcp.server"]),
    ("npx", ["-y", "qwen-proxy-mcp@latest"]),
    ("python", ["-m", "qwen_proxy.mcp.server"]),
    ("python3.12", ["-X", "utf8", "-m", "qwen_portal.mcp_server"]),
    ("py", ["-3", "-m", "qwen_proxy.mcp_server"]),
    (r"C:\Python\python.exe", [r"D:\src\qwen_proxy\mcp\server.py"]),
    ("python", ["/src/qwen_portal/mcp_server.py", "--x"]),
])
def test_recursion_guard_matches_what_runs(command, args):
    assert cfg.is_self_command(command, args)


@pytest.mark.parametrize("command,args", [
    ("npx", ["-y", "@modelcontextprotocol/server-filesystem", "qwen-proxy-mcp"]),
    ("node", ["server.js", "--name", "qwen-proxy-mcp"]),
    ("python", ["-c", "import qwen_proxy.mcp.server"]),
    ("python", ["other.py", "-m", "qwen_proxy.mcp.server"]),
    ("python", ["-m", "my_server", "--wrap", "qwen-portal-mcp"]),
    ("uvx", ["--from", "qwen-proxy-mcp", "something-else"]),
    ("uvx", ["qwen-proxy"]),
    ("docker", ["run", "qwen-proxy-mcp"]),
    ("qwen-proxy", ["mcp", "list"]),
    ("", []),
])
def test_recursion_guard_ignores_argument_values(command, args):
    assert not cfg.is_self_command(command, args)


@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:18432/mcp", "self"),
    ("http://LOCALHOST.:18432/mcp/?key=private", "self"),
    ("http://[::1]:18432/mcp?key=private", "self"),
    ("http://127.0.0.1:18432/./mcp", "self"),
    ("http://localhost:18432/a/.././m%63p/?key=private", "self"),
    ("http://[::1]:18432/../../mcp", "self"),
    ("http://localhost:18432/a%2Fb/../mcp", "self"),
    ("http://127.0.0.1:18433/mcp", "new"),
    ("http://127.0.0.1:18433/./mcp", "new"),
    ("http://localhost:18432/./mcp/../other", "new"),
    ("http://localhost:18432/other/./mcp", "new"),
    ("http://localhost:18432/other//../mcp", "new"),
    ("http://localhost.example:18432/a/../mcp", "new"),
    ("http://localhost:18432/mcp/tools", "new"),
    ("http://localhost:18432/sse?path=/mcp", "new"),
    ("http://localhost.example:18432/mcp", "new"),
    ("https://localhost:18432/mcp", "new"),
    ("http://localhost:bad/mcp", "new"),
])
def test_import_recursion_guard_for_local_mcp(tmp_path, url, expected):
    settings_mod.set_settings(settings_mod.Settings(port=18432))
    entry = ServerEntry("web", "http", url=url)
    path = tmp_path / "mcp.json"
    result, = cfg.merge_candidates(path, [cfg.ImportCandidate(entry, "test")])
    assert result.status == expected and "private" not in result.reason
    assert path.exists() == (expected == "new")


def test_no_self_url_when_the_proxy_does_not_serve_mcp():
    settings_mod.set_settings(settings_mod.Settings(host="0.0.0.0", port=18432))
    write(Path.cwd() / ".mcp.json", {"mcpServers": {"web": {"url": "http://localhost:18432/mcp"}}})
    candidate, = cfg.claude_candidates()
    assert candidate.status == "new"


# --- masking ---------------------------------------------------------------


def test_listing_masks_secret_args_and_url_tokens():
    entry = ServerEntry("s", "stdio", command="srv", args=[
        "--api-key", "abcdefghijklmnop", "--token=supersecretvalue1", "TOKEN=xyz", "sk-1234567890abcdef",
        "https://h/x?token=abcdef1234567890&page=2", "--port", "8080", "plain",
    ])
    text = cfg.describe_target(entry)
    for secret in ("abcdefghijklmnop", "supersecretvalue1", "xyz", "sk-1234567890abcdef", "abcdef1234567890"):
        assert secret not in text
    assert "--port 8080 plain" in text and "mnop" in text
    web = ServerEntry("w", "http", url="https://user:pw@h/mcp?key=k&x=1", headers={"Authorization": "Bearer t"})
    masked = cfg.describe_target(web)
    assert "pw" not in masked and "key=k" not in masked and "user:***@h" in masked
    line = cfg.list_lines([entry, web])
    assert len(line) == 2 and "abcdefghijklmnop" not in line[0] and "Bearer" not in line[1]
    assert "stdio" in line[0] and "on" in line[0] and "all tools" in line[0]


# --- import ----------------------------------------------------------------


@pytest.fixture
def claude_files(isolated_home, tmp_path):
    proj = tmp_path / "proj"
    write(isolated_home / ".claude.json", {
        "mcpServers": {
            "fs": {"command": "npx", "args": ["fs", "/home"]},
            "self": {"command": "qwen-portal-mcp", "args": []},
            "token-in-arg": {"command": "srv", "args": ["--api-key", "abcdefghijklmnopq"], "autoApprove": ["x"],
                             "alwaysAllow": ["y"]},
        },
        "projects": {
            str(proj): {"mcpServers": {"fs": {"command": "npx", "args": ["fs", str(proj)]},
                                       "web": {"type": "http", "url": "https://w/mcp"}}},
            "/other": {"mcpServers": {"same": {"command": "known", "args": ["1"]}}},
        },
    })
    write(Path.cwd() / ".mcp.json", {"mcpServers": {"cwdserver": {"command": "c"}}})
    write(proj / ".mcp.json", {"mcpServers": {"projserver": {"url": "https://p/sse", "type": "sse"}}})
    write(isolated_home / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json",
          {"mcpServers": {"desk": {"command": "d"}}})
    write(isolated_home / ".config" / "Claude" / "claude_desktop_config.json",
          {"mcpServers": {"desk": {"command": "d"}}})
    write(isolated_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
          {"mcpServers": {"desk": {"command": "d"}}})
    ours = cfg.config_path()
    cfg.save_server(ours, ServerEntry("mine", "stdio", command="known", args=["1"]))
    cfg.save_server(ours, ServerEntry("web", "stdio", command="different"))
    return proj


def test_candidates_order_and_statuses(claude_files):
    found = cfg.claude_candidates(projects=[claude_files])
    summary = [(c.entry.name, c.status) for c in found]
    assert summary[:7] == [
        ("fs", "new"), ("self", "self"), ("token-in-arg", "new"),
        ("fs", "shadowed"), ("web", "conflict"), ("same", "duplicate"),
        ("cwdserver", "new"),
    ]
    assert ("projserver", "new") in summary and summary[-1] == ("desk", "new")
    assert ".claude.json (user)" in found[0].source and "project" in found[3].source
    token = found[2].entry
    assert token.auto_approve == [] and "alwaysAllow" not in token.extra
    assert "already configured as mine" in found[5].reason


def test_same_name_in_our_config_is_duplicate_when_same_server(claude_files):
    cfg.save_server(cfg.config_path(), ServerEntry("fs", "stdio", command="npx", args=["fs", "/home"]))
    found = cfg.claude_candidates(projects=[claude_files])
    first = [c for c in found if c.entry.name == "fs"]
    assert [c.status for c in first] == ["duplicate", "conflict"]


def test_select_picks_candidate_objects_not_names(claude_files):
    found = cfg.claude_candidates(projects=[claude_files])
    chosen, problems = cfg.select_candidates(found, ["fs", "self", "web", "nope"])
    assert len(chosen) == 1 and chosen[0] is found[0] and chosen[0].entry.args == ["fs", "/home"]
    assert len(problems) == 3 and problems[0].startswith("self: self")
    every, _ = cfg.select_candidates(found, all_new=True)
    assert all(c.status == "new" for c in every) and len({id(c) for c in every}) == len(every)


def test_merge_imports_the_selected_object_verbatim(claude_files):
    found = cfg.claude_candidates(projects=[claude_files])
    project_fs = found[3]
    project_fs.status = "new"  # chosen explicitly (e.g. by number) although shadowed by name
    path = cfg.config_path()
    result = cfg.merge_candidates(path, [project_fs], dry_run=True)
    assert result[0].status == "new" and "fs" not in read(path)["mcpServers"]
    result = cfg.merge_candidates(path, [project_fs])
    assert read(path)["mcpServers"]["fs"]["args"] == ["fs", str(claude_files)]
    again = cfg.merge_candidates(path, [found[0]])
    assert again[0].status == "conflict" and read(path)["mcpServers"]["fs"]["args"] == ["fs", str(claude_files)]


def test_merge_rechecks_within_the_batch_and_against_the_file(claude_files, tmp_path):
    found = cfg.claude_candidates(projects=[claude_files])
    target = tmp_path / "new" / "mcp.json"
    a = cfg.ImportCandidate(ServerEntry("x", "stdio", command="${BIN}", args=["$HOME"]), "s1")
    b = cfg.ImportCandidate(ServerEntry("x", "stdio", command="other"), "s2")
    c = cfg.ImportCandidate(ServerEntry("y", "stdio", command="${BIN}", args=["$HOME"]), "s3")
    result = cfg.merge_candidates(target, [a, b, c, found[1]])
    assert [r.status for r in result] == ["new", "conflict", "duplicate", "self"]
    assert read(target)["mcpServers"] == {"x": {"command": "${BIN}", "args": ["$HOME"]}}


def test_candidate_line_masks(claude_files):
    found = cfg.claude_candidates(projects=[claude_files])
    line = cfg.candidate_line(3, found[2])
    assert line.lstrip().startswith("3 + token-in-arg") and "abcdefghijklmnopq" not in line
    assert cfg.candidate_line(2, found[1]).split()[1] == "x"


def test_claude_config_dir_override(isolated_home, tmp_path, monkeypatch):
    other = tmp_path / "cc"
    write(other / ".claude.json", {"mcpServers": {"alt": {"command": "a"}}})
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
    assert [c.entry.name for c in cfg.claude_candidates()][0] == "alt"


def test_tool_lines_flags():
    from qwen_proxy.mcp.manager import ToolInfo

    lines = cfg.tool_lines([
        ToolInfo("s__a", "s", "a", "Reads.\nMore", {}, True),
        ToolInfo("s__b", "s", "b", "", {}, False),
        ToolInfo("s__c", "s", "c", "blocked", {}, False, allowed=False),
    ])
    assert lines == ["A a  Reads.", "  b", "- c  blocked"]
