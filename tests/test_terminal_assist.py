"""Local assistance in the startup banner, without starting a model or server."""

import pytest

from qwen_proxy.settings import Settings
from qwen_proxy.terminal import banner


def test_local_assist_off_is_silent():
    default = banner(Settings())
    assert "Local assist" not in default
    assert banner(Settings(mlx_mode="off", mlx_model="9b", mlx_model_id="custom")) == default


@pytest.mark.parametrize("mode, preset, alias, status", [
    ("managed", "auto", "", "Loading Qwen3.5 4B 4bit"),
    ("managed", "4b", "", "Loading Qwen3.5 4B 4bit"),
    ("managed", "9b", "ignored", "Loading Qwen3.5 9B 4bit"),
    ("external", "auto", "", "External configured (Qwen3.5 4B 4bit)"),
    ("external", "9b", "", "External configured (Qwen3.5 9B 4bit)"),
    ("external", "9b", "local-model", "External configured (custom model)"),
    ("external", "4b", "SECRET\n\x1b[31m", "External configured (custom model)"),
])
def test_local_assist_adds_one_safe_line(mode, preset, alias, status):
    settings = Settings(mlx_mode=mode, mlx_model=preset, mlx_model_id=alias,
                        mlx_url="http://user:SECRET@localhost:8888/v1?token=SECRET")
    expected = banner(Settings()).splitlines()
    index = next(i for i, line in enumerate(expected) if line.startswith("  Default model"))
    expected.insert(index + 1, f"  Local assist    {status}")
    assert banner(settings) == "\n".join(expected)
