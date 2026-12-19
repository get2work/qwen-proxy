"""Serving terminal output, without starting a server."""

import sys

import pytest

from qwen_proxy import __version__
from qwen_proxy.contracts import DEFAULT_MODEL
from qwen_proxy.settings import Settings
from qwen_proxy.terminal import banner


@pytest.mark.parametrize("settings, base", [
    (Settings(), "http://127.0.0.1:8090"),
    (Settings(host="0.0.0.0", port=8199), "http://127.0.0.1:8199"),
    (Settings(host="::1", port=9100), "http://[::1]:9100"),
    (Settings(public_url="https://proxy.example/team/"), "https://proxy.example/team"),
])
def test_copyable_links(settings, base):
    text = banner(settings)
    assert text.isascii() and "\x1b" not in text
    assert f"qwen-proxy {__version__}" in text and "Chrome (DevTools) transport" in text
    assert DEFAULT_MODEL in text and "Ctrl+C" in text
    assert max(map(len, text.splitlines())) < 80
    assert "stdio" not in text and "qwen-proxy-mcp" not in text
    rows = [line for line in text.splitlines() if "://" in line and "MCP" not in line]
    values = [base + suffix for suffix in ("/ui", "/ui#logs", "/v1", "/v1/models", "/v1/chat/completions")]
    assert len(rows) == len(values)
    assert all(line.endswith(value) for line, value in zip(rows, values))
    assert len({line.index(value) for line, value in zip(rows, values)}) == 1


def test_http_without_dashboard():
    text = banner(Settings(ui=False, browser=False, project="alpha", port=8199))
    assert "HTTP (no browser) transport" in text and "alpha" in text
    assert "/ui" not in text and "Logs" not in text and "8090" not in text
    assert "MCP (HTTP)" in text


@pytest.mark.parametrize("host, authority", [("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")])
def test_mcp_uses_local_port_not_public_url(host, authority, monkeypatch):
    monkeypatch.setattr("qwen_proxy.mcp.http._manager_class", lambda settings: object)
    text = banner(Settings(host=host, port=8199, public_url="https://proxy.example/team"))
    assert "https://proxy.example/team/v1" in text
    assert f"  MCP (HTTP)      http://{authority}:8199/mcp" in text.splitlines()
    assert "https://proxy.example/team/mcp" not in text


def test_mcp_requires_local_bind():
    text = banner(Settings(host="0.0.0.0"))
    assert "  MCP (HTTP)      local binds only" in text.splitlines()
    assert "/mcp" not in text


def test_mcp_without_sdk(monkeypatch):
    monkeypatch.setitem(sys.modules, "mcp", None)
    text = banner(Settings())
    assert "  MCP (HTTP)      [mcp] extra required" in text.splitlines()
    assert "/mcp" not in text


def test_public_url_is_safe_to_copy():
    text = banner(Settings(public_url='https://user:SECRET@proxy.example/a b/%20&"x?key=SECRET#SECRET',
                           api_key="SECRET", project_id="SECRET"))
    base = "https://proxy.example/a%20b/%20%26%22x"
    assert f"{base}/ui" in text and f"{base}/v1" in text
    assert "SECRET" not in text and "user:" not in text and "Set by ID" in text


@pytest.mark.parametrize("url", ["https://[invalid", "http://bad&host", "http://example:bad", "not a URL"])
def test_bad_url_does_not_break_startup(url):
    text = banner(Settings(public_url=url, project="bad\n\x1b[31m"))
    assert "QWEN_PUBLIC_URL" in text and "Ctrl+C" in text
    assert url not in text and "--url" not in text and "\x1b" not in text
