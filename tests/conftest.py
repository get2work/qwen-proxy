from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import FakeBackend, FakeTransport
from qwen_proxy import settings as settings_mod


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep every test away from the real ~/.qwen-proxy, ~/.claude.json, .env files and QWEN_* env.

    HOME/USERPROFILE/APPDATA point into a temp folder, the cwd is an empty temp
    folder, QWEN_* variables are removed, QWEN_PROXY_CONFIG points at a missing
    file, and the process-wide Settings is reset.
    """
    home = tmp_path / "home"
    (home / "AppData" / "Roaming").mkdir(parents=True)
    (home / "AppData" / "Local").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    for name in list(os.environ):
        if name.startswith("QWEN_") or name == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(name)
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(home / ".qwen-proxy" / "missing-config.env"))
    monkeypatch.chdir(work)
    settings_mod.reset_settings()
    yield home
    settings_mod.reset_settings()


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def fake_backend(fake_transport: FakeTransport) -> FakeBackend:
    return FakeBackend(fake_transport=fake_transport)
