import json
from pathlib import Path

import pytest
from dotenv import dotenv_values

from qwen_proxy import cli, migrate
from qwen_proxy import settings as s
from qwen_proxy.mcp import config as mcp_config


@pytest.fixture
def portal(isolated_home) -> Path:
    folder = isolated_home / ".qwen-portal"
    folder.mkdir()
    return folder


@pytest.fixture
def target(isolated_home, monkeypatch) -> Path:
    monkeypatch.delenv("QWEN_PROXY_CONFIG")
    return isolated_home / ".qwen-proxy" / "config.env"


@pytest.fixture
def mcp_file(isolated_home) -> Path:
    return isolated_home / ".qwen-proxy" / "mcp.json"


def write_portal_config(portal: Path, text: str) -> None:
    (portal / "config.env").write_text(text, encoding="utf-8")


def test_config_keys_are_renamed_and_values_kept_verbatim(portal, target, mcp_file):
    write_portal_config(portal, (
        "QWEN_PORTAL_URL=http://127.0.0.1:9000\n"
        "QWEN_PORTAL_CAPTCHA_SOUND=0\n"
        "QWEN_PORTAL_CONFIG=/somewhere\n"
        "QWEN_CHROME='C:\\Chrome\\chrome.exe'\n"
        "QWEN_PROJECT=${NOT_EXPANDED}\n"
        "QWEN_BROWSER_PROFILE='D:\\profile\\\\'\n"
    ))
    before = (portal / "config.env").read_bytes()
    report = migrate.import_portal()
    assert report.copied == [
        "QWEN_PROXY_URL (was QWEN_PORTAL_URL)", "QWEN_PROXY_CAPTCHA_SOUND (was QWEN_PORTAL_CAPTCHA_SOUND)",
        "QWEN_CHROME", "QWEN_PROJECT", "QWEN_BROWSER_PROFILE",
    ]
    assert report.skipped == ["QWEN_PORTAL_CONFIG (not used in a config file)"]
    assert dotenv_values(target, interpolate=False) == {
        "QWEN_PROXY_URL": "http://127.0.0.1:9000",
        "QWEN_PROXY_CAPTCHA_SOUND": "0",
        "QWEN_CHROME": "C:\\Chrome\\chrome.exe",
        "QWEN_PROJECT": "${NOT_EXPANDED}",
        "QWEN_BROWSER_PROFILE": "D:\\profile\\",
    }
    settings = s.load_settings()
    assert settings.proxy_url == "http://127.0.0.1:9000" and settings.captcha_sound is False
    assert (portal / "config.env").read_bytes() == before


def test_existing_keys_are_skipped_unless_overwrite(portal, target, mcp_file):
    target.parent.mkdir(parents=True)
    target.write_text("QWEN_PORT='1'\n", encoding="utf-8")
    write_portal_config(portal, "QWEN_PORT=2\nQWEN_HOST=h\n")
    report = migrate.import_portal()
    assert report.copied == ["QWEN_HOST"] and report.skipped == ["QWEN_PORT (already set)"]
    assert dotenv_values(target)["QWEN_PORT"] == "1"
    migrate.import_portal(overwrite=True)
    assert dotenv_values(target)["QWEN_PORT"] == "2"


def test_dry_run_writes_nothing(portal, target, mcp_file):
    write_portal_config(portal, "QWEN_PORT=2\n")
    (portal / "mcp.json").write_text(json.dumps({"mcpServers": {"fs": {"command": "npx"}}}), encoding="utf-8")
    report = migrate.import_portal(dry_run=True)
    assert report.copied == ["QWEN_PORT"] and report.mcp == ["fs: copied"]
    assert not target.exists() and not mcp_file.exists()


def test_mcp_json_is_copied_verbatim_when_target_missing(portal, target, mcp_file):
    raw = json.dumps({"mcpServers": {"fs": {"command": "npx", "custom": 1}}, "other": True})
    (portal / "mcp.json").write_text(raw, encoding="utf-8")
    report = migrate.import_portal()
    assert report.mcp == ["fs: copied"]
    assert mcp_file.read_text(encoding="utf-8") == raw
    assert (portal / "mcp.json").read_text(encoding="utf-8") == raw


def test_mcp_json_is_merged_when_target_exists_and_self_is_flagged(portal, target, mcp_file):
    (portal / "mcp.json").write_text(json.dumps({"mcpServers": {
        "fs": {"command": "npx"},
        "qwen": {"command": "qwen-portal-mcp"},
        "web": {"url": "http://x"},
    }}), encoding="utf-8")
    mcp_config.save_server(mcp_file, mcp_config.load_servers(portal / "mcp.json")[2])
    report = migrate.import_portal()
    assert report.mcp == ["fs: new", "qwen: self", "web: duplicate"]
    assert {e.name for e in mcp_config.load_servers(mcp_file)} == {"fs", "web"}


@pytest.mark.parametrize("entry", [{"command": "qwen-portal-mcp.exe"}, {"url": "http://localhost:18432/mcp"}])
def test_self_entry_forces_merge_even_without_target(portal, target, mcp_file, monkeypatch, entry):
    monkeypatch.setenv("QWEN_PORT", "18432")
    (portal / "mcp.json").write_text(json.dumps({"mcpServers": {"qwen": entry}}), encoding="utf-8")
    assert migrate.import_portal().mcp == ["qwen: self"]
    assert mcp_config.load_servers(mcp_file) == []


def test_portal_hint(portal, target, mcp_file):
    assert migrate.portal_hint() is None  # empty ~/.qwen-portal
    write_portal_config(portal, "QWEN_PORT=2\n")
    hint = migrate.portal_hint()
    assert hint and "qwen-proxy config import-portal" in hint and "\n" not in hint
    (target.parent / "mcp-servers.log").parent.mkdir(parents=True)
    (target.parent / "mcp-servers.log").write_text("", encoding="utf-8")
    assert migrate.portal_hint() is not None  # a log file alone is not a configuration
    migrate.import_portal()
    assert migrate.portal_hint() is None


def test_cli_import_portal(portal, target, mcp_file, capsys):
    write_portal_config(portal, "QWEN_PORTAL_MCP_MODEL=qwen3\n")
    assert cli.main(["config", "import-portal", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would copy QWEN_PROXY_MCP_MODEL (was QWEN_PORTAL_MCP_MODEL)" in out and "dry run" in out
    assert not target.exists()
    assert cli.main(["config", "import-portal"]) == 0
    assert "copied QWEN_PROXY_MCP_MODEL" in capsys.readouterr().out
    assert s.load_settings().mcp_model == "qwen3"
    assert (portal / "config.env").exists()


def test_cli_import_portal_without_old_dir(isolated_home, capsys):
    assert cli.main(["config", "import-portal"]) == 1
    assert "does not exist" in capsys.readouterr().err
