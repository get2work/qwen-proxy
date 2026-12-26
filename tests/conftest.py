from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import FakeBackend, FakeTransport
from qwen_proxy import settings as settings_mod
from qwen_proxy.chat_log import CHATS  # imported before any fixture moves HOME: see chat_log._REAL_DIRS
from qwen_proxy.send_log import SENDS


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
    _reset_process_state()
    yield home
    # While HOME is still the temp one: write what the test left pending there, then forget it.
    CHATS.close()
    SENDS.flush()
    _reset_process_state()
    settings_mod.reset_settings()


def _reset_process_state() -> None:
    from qwen_proxy import account, account_runtime, captcha, client, concurrency, fallback, model_info, relogin, updates, usage
    from qwen_proxy.front_window import FRONT
    from qwen_proxy.signin import SIGNINS
    from qwen_proxy.tunnel import TUNNEL
    from qwen_proxy.code import router as code_router
    from qwen_proxy.code.login_flow import LOGIN as code_login
    from qwen_proxy.server import app, eventlog, moving

    # A hard block would answer every later test's requests with 503. A test's fake state (test_f_server's
    # FakeCaptcha) is still patched in at this teardown and has no block.
    if isinstance(captcha.CAPTCHA, captcha.CaptchaState):
        captcha.CAPTCHA.unblock()
        captcha.CAPTCHA.count = 0
        captcha.CAPTCHA.forget()
    usage.USAGE.clear()
    updates.UPDATES.clear()
    account.ACCOUNT.clear()
    fallback.FALLBACKS.clear()
    client.REFUSALS.clear()
    model_info.LIVE.clear()
    concurrency.TURNS.clear()
    concurrency.ACROSS.clear()
    account_runtime.RUNTIMES.clear()  # the default account's state is the singletons here
    SIGNINS.clear()
    eventlog._account_secrets.clear()
    app._left_noted.clear()
    moving.clear()
    relogin.RELOGIN.clear()
    code_router.CODE.clear()
    code_login.clear()
    FRONT.clear()
    TUNNEL.clear()


@pytest.fixture(autouse=True)
def no_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """The update checker never reaches GitHub from a test; tests that check it give it their own fetch."""
    from qwen_proxy import updates

    async def offline(url: str):
        raise ConnectionError(f"no network in tests: {url}")

    monkeypatch.setattr(updates.UPDATES, "_fetch", offline)


@pytest.fixture(autouse=True)
def no_real_tabs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Nothing opens a page in the user's Chrome (DevTools 9222) or default browser; tests of code.tab give it their
    own port and webbrowser.open. Returns the URLs webbrowser.open was asked for."""
    import webbrowser

    from qwen_proxy.code import tab

    asked: list[str] = []
    monkeypatch.setattr(tab, "devtools_port", lambda: None)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: (asked.append(url), False)[1])
    return asked


@pytest.fixture(autouse=True)
def no_chat_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Single-chat deletes are paced a second apart; tests that check the pacing set it themselves."""
    from qwen_proxy import chats

    monkeypatch.setattr(chats, "PAUSE", 0.0)


@pytest.fixture(autouse=True)
def no_turn_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sends to Qwen are spaced QWEN_PROXY_MIN_INTERVAL apart, new chats QWEN_PROXY_NEWCHAT_JITTER more; tests that
    check the pacing set it themselves. An added account's limiter is made at its first use, so it reads these too."""
    from qwen_proxy import account_runtime, concurrency

    class Unpaced(concurrency.TurnLimiter):
        def __init__(self) -> None:
            super().__init__(min_interval=0.0, newchat_jitter=0.0)

    monkeypatch.setattr(account_runtime, "new_limiter", Unpaced)
    monkeypatch.setattr(concurrency.ACROSS, "_fixed", 0.0)
    monkeypatch.setattr(concurrency.TURNS, "_fixed_interval", 0.0)
    monkeypatch.setattr(concurrency.TURNS, "_fixed_jitter", 0.0)


@pytest.fixture(autouse=True)
def no_disk_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test that sends a turn makes a new sends.db; waiting for the disk each time would take minutes."""
    from qwen_proxy import send_log

    monkeypatch.setattr(send_log, "_SYNCHRONOUS", "OFF")


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


@pytest.fixture
def fake_backend(fake_transport: FakeTransport) -> FakeBackend:
    return FakeBackend(fake_transport=fake_transport)
