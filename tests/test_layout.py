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
        "mcp.config", "mcp.manager", "mcp.agent", "mcp.server",
        "errors", "contracts",
    }
    assert {f"qwen_proxy.{m}" for m in expected} <= set(MODULES)


def test_entry_points_exist():
    from qwen_proxy import cli
    from qwen_proxy.mcp import server

    assert callable(cli.main) and callable(server.main)
