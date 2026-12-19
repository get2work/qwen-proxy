import importlib
import pkgutil

import pytest

import qwen_proxy

MODULES = sorted(m.name for m in pkgutil.walk_packages(qwen_proxy.__path__, "qwen_proxy.") if m.name != "qwen_proxy.__main__")


@pytest.mark.parametrize("name", MODULES)
def test_module_imports_and_is_documented(name):
    module = importlib.import_module(name)
    assert (module.__doc__ or "").strip(), f"{name} needs a docstring naming its lane and public API"


def test_every_lane_module_exists():
    expected = {
        "waf.fingerprint", "waf.ssxmod", "waf.bxua", "waf.midtoken",
        "cdp", "browser", "captcha", "notify",
        "sse", "payload", "client", "upload", "tts", "http_transport",
        "tools", "apikey", "projects", "chat_cache", "models",
        "server.app", "server.errors",
        "settings", "settings_store", "cli", "migrate", "warmup",
        "mcp.config", "mcp.manager", "mcp.agent", "mcp.server", "mcp.http",
        "errors", "contracts",
    }
    assert {f"qwen_proxy.{m}" for m in expected} <= set(MODULES)


def test_entry_points_exist():
    from qwen_proxy import cli
    from qwen_proxy.mcp.http import McpEndpoint, endpoint_url

    assert callable(cli.main)
    endpoint = McpEndpoint()
    assert callable(endpoint.run) and callable(endpoint.middleware)
    assert callable(endpoint_url)


def test_mcp_endpoint_uses_the_proxy_port():
    pytest.importorskip("mcp")
    from qwen_proxy.mcp.http import endpoint_url
    from qwen_proxy.settings import Settings

    assert endpoint_url(Settings(host="127.0.0.1", port=8123)) == "http://127.0.0.1:8123/mcp"
