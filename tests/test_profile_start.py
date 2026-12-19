"""Dedicated Chrome profile setup. Only the launcher and warmup are real, never Chrome."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from qwen_proxy import cdp, cli, warmup
from qwen_proxy.errors import TransportError
from qwen_proxy.settings import Settings, config_dir


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setattr(cdp, "find_browser", lambda choice: tmp_path / "fake-chrome")
    start = Mock()
    start.return_value.poll.return_value = None
    monkeypatch.setattr(cdp.subprocess, "Popen", start)
    monkeypatch.setattr(cdp, "probe", AsyncMock(return_value={"Browser": "Fake"}))
    monkeypatch.setattr(warmup, "_open_qwen_tab", AsyncMock())
    return start


async def launch(profile):
    return await cdp.launch_chrome(port=9333, profile=profile, headless=False, executable=None)


@pytest.mark.parametrize("kind", ["relative", "home", "absolute", "default"])
async def test_launch_path(kind, browser, isolated_home, tmp_path):
    path = Path("my proxy") / "profile"
    default = isolated_home / ".qwen" / "browser-profile"
    given, expected = {
        "relative": (path, config_dir() / path),
        "home": (Path("~") / path, isolated_home / path),
        "absolute": (tmp_path / path, tmp_path / path),
        "default": (Settings().browser_profile, default),
    }[kind]
    proc = await launch(given)
    assert proc is browser.return_value
    assert f"--user-data-dir={expected}" in browser.call_args.args[0]
    assert expected.is_dir() and not path.exists() and not Path("~").exists()


def test_warmup_from_two_working_directories(browser, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("QWEN_BROWSER_PROFILE", "dedicated")
    expected = config_dir() / "dedicated"
    for cwd in (Path.cwd(), tmp_path):
        monkeypatch.chdir(cwd)
        cdp.probe.side_effect = [None, {"Browser": "Fake"}, {"Browser": "Fake"}]
        assert cli.main(["warmup"]) == 0
        assert f"--user-data-dir={expected}" in browser.call_args.args[0]
        assert str(expected) in capsys.readouterr().out
        assert expected.is_dir()
        assert not (cwd / "dedicated").exists()


async def test_attach_does_not_assume_or_create_the_profile(browser, capsys):
    profile = config_dir() / "unused"
    assert await warmup.warmup(Settings(browser_profile=profile)) == 0
    browser.assert_not_called()
    assert not profile.exists()
    captured = capsys.readouterr()
    assert "already running" in captured.out
    assert "profile" in captured.err and "may" in captured.err


async def test_private_at_creation_no_chmod_on_reuse(browser, tmp_path, monkeypatch):
    profile = tmp_path / "private"
    mkdir = Path.mkdir
    modes = []

    def record(path, mode=0o777, parents=False, exist_ok=False):
        if path == profile and not path.exists():
            modes.append(mode)
        return mkdir(path, mode, parents, exist_ok)

    monkeypatch.setattr(Path, "mkdir", record)
    monkeypatch.setattr(os, "chmod", Mock(side_effect=AssertionError("unexpected chmod")))
    await launch(profile)
    assert modes == [0o700]
    if os.name == "posix":
        assert profile.stat().st_mode & 0o077 == 0
    await launch(profile)
    assert browser.call_count == 2


async def test_not_a_directory_is_a_profile_error(browser, tmp_path):
    profile = tmp_path / "not-a-dir"
    profile.touch()
    with pytest.raises(TransportError) as error:
        await launch(profile)
    assert str(profile) in str(error.value) and "not a directory" in str(error.value)
    browser.assert_not_called()


@pytest.mark.parametrize("exc", [PermissionError("denied"), OSError("disk full")])
async def test_mkdir_error_names_setting_and_path(browser, monkeypatch, tmp_path, exc):
    profile = tmp_path / "failed"
    monkeypatch.setattr(Path, "mkdir", Mock(side_effect=exc))
    with pytest.raises(TransportError) as error:
        await launch(profile)
    message = str(error.value)
    assert "QWEN_BROWSER_PROFILE" in message and str(profile) in message and str(exc) in message
    browser.assert_not_called()


async def test_unwritable_existing_directory(browser, tmp_path, monkeypatch):
    profile = tmp_path / "unwritable"
    profile.mkdir()
    access = os.access
    monkeypatch.setattr(os, "access", lambda path, mode: path != profile and access(path, mode))
    with pytest.raises(TransportError, match="QWEN_BROWSER_PROFILE.*writ"):
        await launch(profile)
    browser.assert_not_called()


@pytest.mark.parametrize("code", [0, 17])
async def test_early_exit_is_not_a_timeout_or_a_lock_diagnosis(browser, tmp_path, code):
    profile = tmp_path / "dedicated"
    profile.mkdir()
    lock = profile / "SingletonLock"
    lock.touch()
    browser.return_value.poll.return_value = code
    cdp.probe.return_value = None
    with pytest.raises(TransportError) as error:
        await launch(profile)
    message = str(error.value)
    assert "exited" in message and f"code {code}" in message and "within" not in message
    assert str(profile) in message and "may" in message and "close" in message.lower()
    assert lock.exists()


async def test_live_process_timeout_is_still_cleaned_up(browser, tmp_path, monkeypatch):
    monkeypatch.setattr(cdp, "_LAUNCH_WAIT", 0)
    cdp.probe.return_value = None
    with pytest.raises(TransportError, match="did not open DevTools.*within") as error:
        await launch(tmp_path / "profile")
    assert "exited" not in str(error.value)
    browser.return_value.terminate.assert_called_once()
