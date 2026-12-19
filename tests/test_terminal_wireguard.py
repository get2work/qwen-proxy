"""The extra listener adds one row, not a second startup panel."""

import pytest

from qwen_proxy.settings import Settings
from qwen_proxy.terminal import banner


@pytest.mark.parametrize("ui, sdk, paths", [
    (True, True, "/ui  /v1  /mcp"),
    (True, False, "/ui  /v1"),
    (False, True, "/v1  /mcp"),
    (False, False, "/v1"),
])
def test_wireguard_adds_only_the_bound_address_and_enabled_paths(monkeypatch, ui, sdk, paths):
    monkeypatch.setattr("qwen_proxy.mcp.http._manager_class", lambda settings: object if sdk else None)
    settings = Settings(port=49152, ui=ui, public_url="https://proxy.example/team")
    local = banner(settings).splitlines()
    assert not any("WireGuard" in line for line in local)

    settings.wireguard = "10.77.0.5/24"
    lines = banner(settings).splitlines()
    lines.remove(f"  WireGuard       http://10.77.0.5:49152   {paths}")
    assert lines == local


@pytest.mark.parametrize("value", ["", "10.77.0.5/33", "10.77.0.5/24\n\x1b[31mSECRET", "https://proxy.example"])
def test_invalid_or_empty_wireguard_is_not_advertised(value):
    assert banner(Settings(wireguard=value)) == banner(Settings())
