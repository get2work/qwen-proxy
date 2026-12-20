"""Qwen Code login (code/auth.py) against a local fake auth.qwen.ai: device flow, rotation, the file, the CLI."""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import logging
import os
import pathlib
import sys
import threading
import time

import pytest

from code_fakes import FakeQwenCode, FakeTime
from qwen_proxy import cli
from qwen_proxy.code import auth as auth_module
from qwen_proxy.code.auth import (
    AuthBlocked,
    CodeAuthError,
    DeviceExpired,
    NotLoggedIn,
    PlanRequired,
    SessionExpired,
    credentials_path,
)
from qwen_proxy.settings import get_settings

PENDING = (400, {"error": "authorization_pending"})
APPROVE_URL = "https://chat.qwen.ai/authorize?user_code=ABCD-1234&client=cli&entry=qwen_code&paywallScene=cli"
SLOW_DOWN = (400, {"error": "slow_down"})


@pytest.fixture
async def fake():
    server = FakeQwenCode()
    await server.start()
    yield server
    await server.close()


@pytest.fixture
async def auth(fake):
    clock = FakeTime()
    login = fake.auth(clock=clock, sleep=clock.sleep)
    login.time = clock
    yield login
    await login.close()


def token_posts(fake, grant):
    return [r for r in fake.requests if r["path"] == "/api/oauth/token" and r["form"].get("grant_type") == grant]


async def test_device_flow_polls_at_the_interval_and_slows_down(fake, auth):
    fake.device_answers = [PENDING, SLOW_DOWN, PENDING]
    shown = []
    assert await auth.login(shown.append) == "pro"
    assert shown[0].user_code == "ABCD-1234"
    assert shown[0].verification_uri_complete == "https://chat.qwen.ai/device?user_code=ABCD-1234"  # the server's, kept
    assert shown[0].authorization_url == APPROVE_URL  # Qwen Code's own link, as the CLI opens it
    # interval 5; slow_down adds 5 s for the rest of the flow
    assert auth.time.sleeps == [5, 5, 10, 10]
    assert len(token_posts(fake, "urn:ietf:params:oauth:grant-type:device_code")) == 4
    status = auth.status()
    assert status["logged_in"] and status["plan"] == "pro" and status["expires_in"] == 900
    device = fake.requests[0]
    assert device["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert device["headers"]["Accept"] == "application/json"
    assert device["headers"]["User-Agent"].startswith("qwen-proxy/") and "QwenCode-compatible" in device["headers"]["User-Agent"]
    assert "code_challenge" not in device["form"]  # no PKCE, as Qwen Code


def test_the_approval_link_encodes_the_code():
    device = auth_module.Device("d", "AB CD&x=1", "u", "u", 0.0, 5.0)
    assert device.authorization_url == ("https://chat.qwen.ai/authorize?user_code=AB+CD%26x%3D1&client=cli"
                                        "&entry=qwen_code&paywallScene=cli")


async def test_server_errors_double_the_wait(fake, auth):
    fake.device_answers = [(503, {"error": "server_error"}), (503, {"error": "server_error"}), PENDING]
    await auth.login(lambda device: None)
    assert auth.time.sleeps == [5, 10, 20, 5]


async def test_a_code_nobody_approves_expires(fake, auth):
    fake.device_answers = [PENDING] * 500
    with pytest.raises(DeviceExpired):
        await auth.login(lambda device: None)
    assert not auth.path.exists()
    assert sum(auth.time.sleeps) == pytest.approx(600)


async def test_two_requests_at_once_refresh_exactly_once(fake, auth):
    old = fake.log_in(auth, expires_in=20)  # inside the 30 s margin
    fake.refresh_delay = 0.05
    first, second = await asyncio.gather(auth.access_token(), auth.access_token())
    assert fake.refreshes == 1
    assert first == second != old.access_token
    saved = json.loads(auth.path.read_text(encoding="utf-8"))["tokens"]
    assert saved["access_token"] == first and saved["refresh_token"] in fake.refresh_ok
    assert old.refresh_token not in fake.refresh_ok  # rotated: the old one is dead


async def test_two_rejections_of_one_token_refresh_once(fake, auth):
    old = fake.log_in(auth)
    fake.refresh_delay = 0.05
    tokens = await asyncio.gather(*(auth.access_token(rejected=old.access_token) for _ in range(3)))
    assert fake.refreshes == 1 and len(set(tokens)) == 1 and tokens[0] != old.access_token


async def test_two_processes_sharing_the_file_refresh_once(fake, auth):
    """A second CodeAuth (another qwen-proxy) has its own asyncio lock: the lock file and the re-read keep it to
    one refresh, so neither uses a refresh token the other already spent."""
    fake.log_in(auth, expires_in=5)
    other = fake.auth(clock=auth.time, sleep=auth.time.sleep)
    fake.refresh_delay = 0.05
    try:
        first, second = await asyncio.gather(auth.access_token(), other.access_token())
    finally:
        await other.close()
    assert fake.refreshes == 1 and first == second


async def test_under_the_lock_the_file_is_read_again_whatever_its_timestamp(fake, auth):
    """A coarse file clock can leave mtime and size unchanged after another process's refresh: the cache must not
    hand out the spent refresh token then."""
    old = fake.log_in(auth)
    other = fake.auth(clock=auth.time, sleep=auth.time.sleep)
    assert other.load().access_token == old.access_token  # cached by mtime and size
    before = auth.path.stat()
    try:
        await auth.refresh()  # "another process" rotates the pair
        assert auth.path.stat().st_size == before.st_size
        os.utime(auth.path, ns=(before.st_atime_ns, before.st_mtime_ns))
        token = await other.access_token(rejected=old.access_token)
    finally:
        await other.close()
    assert fake.refreshes == 1 and token == auth.load().access_token != old.access_token


async def test_a_refused_refresh_token_logs_out(fake, auth):
    fake.log_in(auth, expires_in=5)
    fake.refresh_ok = set()
    with pytest.raises(SessionExpired):
        await auth.access_token()
    assert not auth.path.exists()
    with pytest.raises(NotLoggedIn):
        await auth.access_token()


async def test_the_file_is_ours_and_replaced_whole(fake, auth, isolated_home):
    assert auth.path == credentials_path() == isolated_home / ".qwen-proxy" / "code_credentials.json"
    fake.log_in(auth)
    await auth.refresh()
    # no temp file left; the lock file stays (an OS lock on it, never deleted)
    assert sorted(p.name for p in auth.path.parent.iterdir()) == ["code_credentials.json", "code_credentials.json.lock"]
    data = json.loads(auth.path.read_text(encoding="utf-8"))
    assert data["client_id"] == "qwen-code-cli" and data["tokens"]["refresh_token"] in fake.refresh_ok
    if sys.platform != "win32":
        assert auth.path.stat().st_mode & 0o777 == 0o600
    data["client_id"] = "someone-else"
    auth.path.write_text(json.dumps(data), encoding="utf-8")
    assert auth.load() is None  # another client's file is not ours


async def test_the_firewall_page_is_named(fake, auth):
    fake.firewall = True
    with pytest.raises(AuthBlocked, match="QWEN_CODE_USER_AGENT"):
        await auth.device_code()


async def test_the_user_agent_is_a_setting(fake, auth):
    get_settings().code_user_agent = "QwenCode/0.30.0 (win32; x64)"
    await auth.device_code()
    assert fake.requests[-1]["headers"]["User-Agent"] == "QwenCode/0.30.0 (win32; x64)"


async def test_a_plan_without_qwen_code_is_logged_out_again(fake, auth):
    fake.member_type = "free"
    with pytest.raises(PlanRequired, match="free"):
        await auth.login(lambda device: None)
    assert not auth.path.exists() and len(fake.revoked) == 1


async def test_userinfo_refreshes_once_on_401(fake, auth):
    old = fake.log_in(auth)
    fake.access.discard(old.access_token)
    assert (await auth.userinfo())["member_type"] == "pro"
    assert fake.refreshes == 1


async def test_logout_deletes_then_revokes(fake, auth):
    credentials = fake.log_in(auth)
    assert await auth.logout() is True
    assert not auth.path.exists() and fake.revoked == [credentials.refresh_token]
    assert await auth.logout() is False


async def test_the_cli_never_prints_a_token(fake, auth, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    assert await cli._code_run(argparse.Namespace(action="status"), auth) == 1
    assert "not logged in" in capsys.readouterr().out
    assert await cli._code_run(argparse.Namespace(action="login"), auth) == 0
    out = capsys.readouterr().out
    assert "ABCD-1234" in out and f"Open {APPROVE_URL}\n" in out and "plan pro" in out
    assert "/device?" not in out and "(expires in " in out
    assert "signed in to chat.qwen.ai" in out and "Plus or Pro" in out
    assert await cli._code_run(argparse.Namespace(action="status"), auth) == 0
    status = capsys.readouterr().out
    assert "plan pro" in status and "expires" in status
    assert await cli._code_run(argparse.Namespace(action="logout"), auth) == 0
    out += status + capsys.readouterr().out
    assert fake.issued and not any(token in out or token in caplog.text for token in fake.issued)
    assert "dev-SECRET-1" not in out + caplog.text


def test_the_command_is_wired(capsys):
    assert cli.main(["code", "status"]) == 1
    assert "not logged in to Qwen Code" in capsys.readouterr().out
    assert not os.path.exists(credentials_path())


# -- Windows: the credentials file held open by another program ----------------------------------


def refuse_replace(monkeypatch, times: int) -> list[str]:
    """``os.replace`` fails like Windows' WinError 5 for the first ``times`` calls (another program has the
    file open); returns the log of tries. ``refusing[0] = 0`` lets go of the file."""
    real = os.replace
    tries: list[str] = []
    refusing[0] = times

    def replace(src, dst):
        tries.append(str(dst))
        if len(tries) <= refusing[0]:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(auth_module, "_REPLACE_WAITS", (0.0, 0.0, 0.0))
    return tries


refusing = [0]


def saved_refresh(auth) -> str:
    return json.loads(auth.path.read_text(encoding="utf-8"))["tokens"]["refresh_token"]


async def test_a_held_file_is_replaced_once_it_is_let_go(fake, auth, monkeypatch):
    fake.log_in(auth, expires_in=5)
    tries = refuse_replace(monkeypatch, 2)
    token = await auth.access_token()
    assert len(tries) == 3 and saved_refresh(auth) in fake.refresh_ok and auth.load(fresh=True).access_token == token
    assert not [p for p in auth.path.parent.iterdir() if p.suffix == ".tmp"]


async def test_a_rotated_refresh_token_that_cannot_be_saved_is_kept_in_memory(fake, auth, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    old = fake.log_in(auth, expires_in=5)
    tries = refuse_replace(monkeypatch, 10_000)
    token = await auth.access_token()  # refreshed: the old refresh token is dead at the server now
    assert fake.refreshes == 1 and len(tries) == 4  # the first try and one per wait
    assert saved_refresh(auth) == old.refresh_token  # the file could not be replaced
    assert auth.load(fresh=True).access_token == token and auth.status()["logged_in"]
    assert not [p for p in auth.path.parent.iterdir() if p.suffix == ".tmp"]
    # The next refresh spends the NEW refresh token from memory, never the dead one in the file.
    again = await auth.access_token(rejected=token)
    assert fake.refreshes == 2 and again != token
    warned = [r for r in caplog.records if "kept in memory" in r.getMessage()]
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    assert not any(t in caplog.text for t in fake.issued)
    # Let go of the file: the next token use saves it.
    refusing[0] = 0
    assert await auth.access_token() == again
    assert saved_refresh(auth) in fake.refresh_ok and auth.load(fresh=True).access_token == again


async def test_an_unsaved_login_is_saved_at_shutdown(fake, auth, monkeypatch):
    fake.log_in(auth, expires_in=5)
    refuse_replace(monkeypatch, 4)  # the refresh's four tries fail; the one at close works
    token = await auth.access_token()
    assert saved_refresh(auth) not in fake.refresh_ok
    await auth.close()
    assert saved_refresh(auth) in fake.refresh_ok and json.loads(auth.path.read_text())["tokens"]["access_token"] == token


# -- the refresh lock across processes ------------------------------------------------------------


def run_in_own_loop(auth) -> str:
    """``auth.access_token()`` on its own thread and event loop, as another qwen-proxy process would."""

    async def go() -> str:
        try:
            return await auth.access_token()
        finally:
            await auth.close()

    return asyncio.run(go())


async def test_two_processes_and_a_stale_lock_refresh_exactly_once(fake, auth, monkeypatch):
    """A lock file left by a crashed process, and two waiters that each judge it stale. The second one's look at it
    is from before the first replaced it (the window a check-then-unlink break has): still one refresh."""
    fake.log_in(auth, expires_in=5)
    lock = auth.path.with_name(auth.path.name + ".lock")
    lock.write_text("4242\n")
    os.utime(lock, (time.time() - 3600, time.time() - 3600))
    real_stat = pathlib.Path.stat
    order = threading.Lock()
    first_look: list[os.stat_result] = []

    def stat(self, *args, **kwargs):
        if self.name != lock.name:
            return real_stat(self, *args, **kwargs)
        with order:
            mine = not first_look
            if mine:
                first_look.append(real_stat(self, *args, **kwargs))
        if not mine:  # wait until the first waiter has broken the stale lock and taken its own
            for _ in range(200):
                try:
                    if time.time() - os.stat(lock).st_mtime < 60:
                        break
                except FileNotFoundError:
                    pass
                time.sleep(0.01)
        return first_look[0]

    monkeypatch.setattr(pathlib.Path, "stat", stat)
    fake.refresh_delay = 0.2
    one, two = auth, fake.auth(clock=auth.time, sleep=auth.time.sleep)
    first, second = await asyncio.gather(asyncio.to_thread(run_in_own_loop, one),
                                         asyncio.to_thread(run_in_own_loop, two))
    assert fake.refreshes == 1 and first == second and saved_refresh(auth) in fake.refresh_ok


async def test_a_held_lock_is_waited_for_and_then_refused(fake, auth, monkeypatch):
    fake.log_in(auth, expires_in=5)
    lock = auth.path.with_name(auth.path.name + ".lock")
    held = os.open(lock, os.O_RDWR | os.O_CREAT)
    assert auth_module._try_lock(held)  # another live process holds it
    monkeypatch.setattr(auth_module, "_LOCK_WAIT", 0.3)
    try:
        with pytest.raises(CodeAuthError, match="holds"):
            await auth.access_token()
        assert fake.refreshes == 0
    finally:
        auth_module._unlock(held)
        os.close(held)
    await auth.access_token()
    assert fake.refreshes == 1


# -- Windows: the credentials file held open while logging out ----------------------------------------------------


def hold_file(monkeypatch, auth, *, replace: bool = True) -> list[bool]:
    """Another program holds the credentials file open, as on Windows: deleting it fails (WinError 32) and, with
    ``replace``, so does renaming over it. ``held[0] = False`` lets go."""
    held = [True]
    path = auth.path
    real_unlink, real_replace = pathlib.Path.unlink, os.replace

    def unlink(self, *args, **kwargs):
        if held[0] and self == path:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_unlink(self, *args, **kwargs)

    def replace_(src, dst):
        if held[0] and replace and pathlib.Path(dst) == path:
            raise PermissionError(13, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)
    monkeypatch.setattr(os, "replace", replace_)
    monkeypatch.setattr(auth_module, "_REPLACE_WAITS", (0.0, 0.0, 0.0))
    return held


async def test_a_refused_refresh_token_logs_out_while_the_file_is_held(fake, auth, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    fake.log_in(auth, expires_in=5)
    fake.refresh_ok = set()
    held = hold_file(monkeypatch, auth)
    with pytest.raises(SessionExpired):
        await auth.access_token()
    assert auth.path.exists()  # neither deleted nor overwritten
    assert auth.load() is None and auth.load(fresh=True) is None and not auth.status()["logged_in"]
    with pytest.raises(NotLoggedIn):
        await auth.access_token()
    warned = [r for r in caplog.records if r.levelno >= logging.WARNING and "could not delete" in r.getMessage()]
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    assert not any(t in caplog.text for t in fake.issued)
    held[0] = False
    assert auth.load() is None and not auth.path.exists()  # deleted at the next look


async def test_logout_revokes_while_the_file_is_held(fake, auth, monkeypatch):
    credentials = fake.log_in(auth)
    hold_file(monkeypatch, auth)
    assert await auth.logout() is True
    assert fake.revoked == [credentials.refresh_token]
    assert auth.load() is None and auth.load(fresh=True) is None and not auth.status()["logged_in"]
    assert await auth.logout() is False and len(fake.revoked) == 1


async def test_a_file_that_cannot_be_deleted_is_overwritten_logged_out(fake, auth, monkeypatch):
    credentials = fake.log_in(auth)
    hold_file(monkeypatch, auth, replace=False)
    assert await auth.logout() is True and fake.revoked == [credentials.refresh_token]
    text = auth.path.read_text(encoding="utf-8")
    assert credentials.refresh_token not in text and credentials.access_token not in text
    assert auth.load() is None and fake.auth().load() is None  # another qwen-proxy sees no login either


async def test_a_login_written_after_a_held_logout_is_not_ignored(fake, auth, monkeypatch):
    fake.log_in(auth)
    held = hold_file(monkeypatch, auth)
    await auth.logout()
    held[0] = False
    new = fake.log_in(fake.auth())  # another qwen-proxy logs in before this one looks again
    assert auth.load().access_token == new.access_token


# -- saves and deletes run off the event loop ----------------------------------------------------------------------


async def longest_stall(action) -> float:
    """Run ``action()`` beside a task ticking every 5 ms; the longest gap between ticks, in seconds."""
    stamps = [time.monotonic()]

    async def tick():
        while True:
            await asyncio.sleep(0.005)
            stamps.append(time.monotonic())

    ticker = asyncio.create_task(tick())
    try:
        await action()
    finally:
        ticker.cancel()
    stamps.append(time.monotonic())
    return max(b - a for a, b in zip(stamps, stamps[1:]))


@pytest.mark.parametrize("what", ["close", "userinfo", "login", "logout", "refused"])
async def test_a_held_file_never_blocks_the_loop(fake, auth, monkeypatch, what):
    if what == "close":
        fake.log_in(auth, expires_in=5)
        refuse_replace(monkeypatch, 10_000)
        await auth.access_token()  # the rotated pair stays unsaved
        action = auth.close
    elif what == "userinfo":
        fake.log_in(auth, member_type=None)  # userinfo stores the plan
        action = auth.userinfo
    elif what == "login":
        async def action():
            await auth.login(lambda device: None)
    elif what == "logout":
        fake.log_in(auth)
        action = auth.logout
    else:
        fake.log_in(auth, expires_in=5)
        fake.refresh_ok = set()

        async def action():
            with pytest.raises(SessionExpired):
                await auth.access_token()
    hold_file(monkeypatch, auth)
    monkeypatch.setattr(auth_module, "_REPLACE_WAITS", (0.1, 0.1, 0.1))  # each save or delete retries for 0.3 s
    gc.collect()  # Don't count collecting cycles left by earlier tests as a loop stall.
    started = time.monotonic()
    stall = await longest_stall(action)
    assert time.monotonic() - started >= 0.3  # the retries did run
    assert stall < 0.15
