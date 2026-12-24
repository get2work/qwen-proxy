"""Qwen Code login (code/auth.py) against a local fake auth.qwen.ai: device flow, rotation, the file, the CLI."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import pathlib
import random
import sys
import threading
import time

import pytest

from code_fakes import FakeQwenCode, FakeTime
from qwen_proxy import cli
from qwen_proxy.code import auth as auth_module
from qwen_proxy.code.auth import (
    AuthBlocked,
    AuthUnavailable,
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


# -- a request that is cancelled, a proxy that stops ---------------------------------------------------------------


def hold_fsync(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """The next save hangs in its fsync (a busy disk) until told to go on: (it is there, let it go on)."""
    real, there, go_on, armed = os.fsync, threading.Event(), threading.Event(), [True]

    def fsync(fd):
        if armed[0]:
            armed[0] = False
            there.set()
            assert go_on.wait(20)
        return real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    return there, go_on


async def leave(waiting: asyncio.Future) -> None:
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting


async def soon(true) -> None:
    for _ in range(400):
        if true():
            return
        await asyncio.sleep(0.01)
    pytest.fail("it never happened")


def is_newest(fake, auth) -> bool:
    """The refresh token on disk is one the server still takes, and what this process uses."""
    return saved_refresh(auth) in fake.refresh_ok and saved_refresh(auth) == auth.load(fresh=True).refresh_token


@pytest.mark.parametrize("save", ["flush", "refresh"])
async def test_a_cancelled_request_leaves_the_lock_to_its_save(fake, auth, monkeypatch, save):
    """The next request must wait for the write: refreshed meanwhile, the pair would be written over by the older one."""
    fake.log_in(auth, expires_in=5)
    if save == "flush":
        refuse_replace(monkeypatch, 4)  # the rotated pair is only in memory: the next use saves it
        await auth.access_token()
    there, go_on = hold_fsync(monkeypatch)
    waiting = asyncio.ensure_future(auth.access_token())
    assert await asyncio.to_thread(there.wait, 10)
    await leave(waiting)
    token = auth.load().access_token
    following = asyncio.ensure_future(auth.access_token(rejected=token))
    await asyncio.sleep(0.2)
    assert not following.done() and fake.refreshes == 1
    go_on.set()
    assert await asyncio.wait_for(following, 10) != token
    await asyncio.sleep(0.1)
    assert is_newest(fake, auth)
    await auth.refresh()  # not logged out


async def test_a_request_cancelled_while_the_server_rotates_still_saves_the_new_pair(fake, auth):
    old = fake.log_in(auth, expires_in=5)
    fake.refresh_delay = 0.2
    waiting = asyncio.ensure_future(auth.access_token())
    await soon(lambda: token_posts(fake, "refresh_token"))
    await leave(waiting)
    await soon(lambda: saved_refresh(auth) != old.refresh_token)
    assert fake.refreshes == 1 and is_newest(fake, auth)


@pytest.mark.parametrize("what", ["login", "userinfo", "logout", "refused"])
async def test_every_other_write_or_delete_keeps_the_lock_when_its_caller_leaves(fake, auth, monkeypatch, what):
    there, go_on = threading.Event(), threading.Event()

    def held(real):
        def run(*args):
            there.set()
            assert go_on.wait(20)
            return real(*args)
        return run

    if what != "login":
        fake.log_in(auth, expires_in=5 if what == "refused" else 900, member_type=None)
    if what == "refused":
        fake.refresh_ok = set()
    name = "save" if what in ("login", "userinfo") else "clear"
    monkeypatch.setattr(auth, name, held(getattr(auth, name)))
    calls = {"login": lambda: auth.login(lambda device: None), "userinfo": auth.userinfo, "logout": auth.logout,
             "refused": auth.access_token}
    waiting = asyncio.ensure_future(calls[what]())
    assert await asyncio.to_thread(there.wait, 10)
    await leave(waiting)
    assert auth._lock().locked()
    lock = os.open(auth.path.with_name(auth.path.name + ".lock"), os.O_RDWR | os.O_CREAT)
    assert not auth_module._try_lock(lock)  # another process waits too
    os.close(lock)
    go_on.set()
    await soon(lambda: not auth._lock().locked())
    if name == "save":
        assert is_newest(fake, auth)
    else:
        assert not auth.path.exists()
    if what == "logout":
        await soon(lambda: fake.revoked)  # and the login is not left valid at the server


@pytest.mark.parametrize("where", ["server", "disk"])
async def test_shutdown_waits_for_a_rotation_that_is_under_way(fake, auth, monkeypatch, where):
    fake.log_in(auth, expires_in=5)
    fake.refresh_delay = 0.2 if where == "server" else 0
    there, go_on = hold_fsync(monkeypatch)
    waiting = asyncio.ensure_future(auth.access_token())
    if where == "server":
        go_on.set()
        await soon(lambda: token_posts(fake, "refresh_token"))
    else:
        assert await asyncio.to_thread(there.wait, 10)
    await leave(waiting)
    closing = asyncio.ensure_future(auth.close())
    await asyncio.sleep(0.05)
    assert not closing.done()
    go_on.set()
    await asyncio.wait_for(closing, 10)
    assert fake.refreshes == 1 and saved_refresh(auth) in fake.refresh_ok


async def test_shutdown_does_not_wait_for_another_process(fake, auth, monkeypatch):
    fake.log_in(auth, expires_in=5)
    held = os.open(auth.path.with_name(auth.path.name + ".lock"), os.O_RDWR | os.O_CREAT)
    assert auth_module._try_lock(held)
    try:
        waiting = asyncio.ensure_future(auth.access_token())
        await soon(lambda: auth._lock().locked())
        started = time.monotonic()
        await auth.close()
        assert time.monotonic() - started < 2 and fake.refreshes == 0
        with pytest.raises(AuthUnavailable, match="stopping"):
            await waiting
    finally:
        auth_module._unlock(held)
        os.close(held)


async def test_shutdown_gives_up_a_refresh_nobody_answers(fake, auth, monkeypatch, caplog):
    monkeypatch.setattr(auth_module, "_CLOSE_SECONDS", 0.2, raising=False)
    old = fake.log_in(auth, expires_in=5)
    fake.refresh_delay = 8
    waiting = asyncio.ensure_future(auth.access_token())
    await soon(lambda: token_posts(fake, "refresh_token"))
    started = time.monotonic()
    await auth.close()
    assert time.monotonic() - started < 2
    with pytest.raises(AuthUnavailable, match="stopping"):
        await waiting
    assert saved_refresh(auth) == old.refresh_token and not auth._lock().locked()
    assert "did not answer a token refresh before the shutdown" in caplog.text and "SECRET" not in caplog.text


async def test_shutdown_never_gives_up_a_pair_that_has_arrived(fake, auth, monkeypatch, caplog):
    monkeypatch.setattr(auth_module, "_CLOSE_SECONDS", 0.1, raising=False)
    fake.log_in(auth, expires_in=5)
    there, go_on = hold_fsync(monkeypatch)
    waiting = asyncio.ensure_future(auth.access_token())
    assert await asyncio.to_thread(there.wait, 10)
    closing = asyncio.ensure_future(auth.close())
    await asyncio.sleep(0.6)
    assert not closing.done()
    go_on.set()
    await asyncio.wait_for(closing, 10)
    assert await waiting and saved_refresh(auth) in fake.refresh_ok and "did not answer" not in caplog.text


@pytest.mark.parametrize("stays", [False, True])
async def test_a_failure_whose_caller_has_left_is_logged_without_secrets(fake, auth, monkeypatch, caplog, stays):
    fake.log_in(auth, expires_in=5)
    there = asyncio.Event()

    async def failing(path, what, **kwargs):
        there.set()
        await asyncio.sleep(0.05)
        raise AuthUnavailable("refresh: the server quoted SECRET-token", status=503, error="server_error")

    monkeypatch.setattr(auth, "_call", failing)
    waiting = asyncio.ensure_future(auth.access_token())
    await there.wait()
    if stays:
        with pytest.raises(AuthUnavailable):
            await waiting
    else:
        await leave(waiting)
        await soon(lambda: not auth._tasks)
    await asyncio.sleep(0.01)
    said = [r.message for r in caplog.records if "after its request had left" in r.message]
    assert len(said) == (0 if stays else 1) and "SECRET" not in caplog.text
    assert stays or "AuthUnavailable (server_error)" in said[0]


async def test_a_loop_that_ends_during_a_save_leaves_it_whole(fake, auth, monkeypatch):
    """asyncio.run cancels every task that is left, twice here: the lock is still not given away before the thread ends."""
    fake.log_in(auth, expires_in=5)
    there, go_on = hold_fsync(monkeypatch)
    waiting = asyncio.ensure_future(auth.access_token())
    assert await asyncio.to_thread(there.wait, 10)
    tasks = [waiting, *getattr(auth, "_tasks", ())]
    for _ in range(2):
        for task in tasks:
            task.cancel()
        await asyncio.sleep(0.05)
    assert auth._lock().locked()
    go_on.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert waiting.cancelled() and not auth._lock().locked() and saved_refresh(auth) in fake.refresh_ok


# -- two processes, one of them with a pair it could not save --------------------------------------------------------


@pytest.mark.parametrize("when", ["use", "refresh", "shutdown"])
async def test_an_unsaved_pair_never_replaces_another_process_newer_login(fake, auth, monkeypatch, when):
    fake.log_in(auth, expires_in=5)
    refuse_replace(monkeypatch, 4)
    token = await auth.access_token()  # rotated, and only in memory
    other = fake.auth(clock=auth.time, sleep=auth.time.sleep)
    newer = fake.log_in(other)  # the person logs in again elsewhere
    await other.close()
    if when == "use":
        assert await auth.access_token() == newer.access_token
    elif when == "refresh":
        assert await auth.access_token(rejected=token) == newer.access_token and fake.refreshes == 1
    else:
        await auth.close()
    assert saved_refresh(auth) == newer.refresh_token


async def test_an_unsaved_pair_is_saved_although_the_file_could_not_be_read_either(fake, auth, monkeypatch):
    """Held so that it can be neither replaced nor read: what is on disk later is the old pair, not a newer one."""
    fake.log_in(auth, expires_in=5)
    refuse_replace(monkeypatch, 4)
    real, blind = pathlib.Path.read_text, [False]

    def read_text(self, *args, **kwargs):
        if blind[0] and self == auth.path:
            raise PermissionError(13, "in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda *a: (blind.__setitem__(0, True), real_replace(*a))[1])
    token = await auth.access_token()
    blind[0] = False
    monkeypatch.setattr(os, "replace", real_replace)
    assert await auth.access_token() == token and is_newest(fake, auth)


@pytest.mark.parametrize("seed", range(6))
async def test_whatever_is_cancelled_or_fails_the_file_ends_with_a_pair_the_server_takes(fake, auth, monkeypatch, seed):
    """Three qwen-proxies (each a CodeAuth with its own locks in memory, and the real lock file between them), requests
    cancelled at any moment, and renames that fail now and then."""
    rng, real, failing = random.Random(seed), os.replace, [True]

    def replace(src, dst):
        if failing[0] and rng.random() < 0.3:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "fsync", lambda fd: time.sleep(rng.random() * 0.01))
    monkeypatch.setattr(auth_module, "_REPLACE_WAITS", ())
    fake.log_in(auth)
    await auth.access_token()
    fake.refresh_delay = 0.003
    others = [fake.auth(clock=auth.time, sleep=auth.time.sleep) for _ in range(2)]

    async def request(login) -> None:
        with contextlib.suppress(CodeAuthError):
            used = await login.access_token()
            if rng.random() < 0.5:
                await login.access_token(rejected=used)

    waiting = []
    for n in range(1000):
        if n >= 40 and fake.refreshes > 3:  # on a slow PC more of them are cancelled before they are done
            break
        waiting.append(asyncio.ensure_future(request(rng.choice([auth, *others]))))
        await asyncio.sleep(rng.random() * 0.02)
        if rng.random() < 0.5:
            rng.choice(waiting).cancel()
    await asyncio.gather(*waiting, return_exceptions=True)
    failing[0] = False
    for login in (auth, *others):
        await login.close()
    assert fake.refreshes > 3 and saved_refresh(auth) in fake.refresh_ok


async def test_a_full_disk_does_not_lose_the_rotated_pair(fake, auth, monkeypatch, caplog):
    fake.log_in(auth, expires_in=5)
    real = os.fsync

    def full(fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    token = await auth.access_token()
    assert await auth.access_token() == token and fake.refreshes == 1 and saved_refresh(auth) not in fake.refresh_ok
    monkeypatch.setattr(os, "fsync", real)
    assert await auth.access_token() == token and is_newest(fake, auth)
    assert "kept in memory" in caplog.text


async def test_a_logged_out_file_is_not_deleted_while_another_process_writes_a_login_there(fake, auth, monkeypatch):
    fake.log_in(auth)
    held = hold_file(monkeypatch, auth)
    await auth.logout()
    held[0] = False
    lock = os.open(auth.path.with_name(auth.path.name + ".lock"), os.O_RDWR | os.O_CREAT)
    assert auth_module._try_lock(lock)
    try:
        assert auth.load() is None and auth.path.exists()
    finally:
        auth_module._unlock(lock)
        os.close(lock)
    assert auth.load() is None and not auth.path.exists()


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


async def loop_goes_on(monkeypatch, action) -> tuple[int, bool]:
    """Run ``action()``, whose every blocking wait (a busy disk, the pause before the next try) lasts until the event loop did
    20 more rounds: how many waits there were, and whether one of them stopped the loop. No time is measured, so a busy PC
    decides nothing: a loop that stands still is given up on after 20 s."""
    rounds, waits, stuck, sleep = 0, [], [], time.sleep

    def wait(_) -> None:
        waits.append(1)
        until, over = rounds + 20, time.monotonic() + 20
        while rounds < until and not stuck:
            if time.monotonic() > over:
                stuck.append(1)
            sleep(0.001)

    async def go_round() -> None:
        nonlocal rounds
        while True:
            await asyncio.sleep(0.001)
            rounds += 1

    going = asyncio.create_task(go_round())
    try:
        with monkeypatch.context() as patch:  # not for the fixtures' own clean-up, when no rounds are counted any more
            patch.setattr(time, "sleep", wait)
            patch.setattr(os, "fsync", wait)
            await action()
    finally:
        going.cancel()
    return len(waits), bool(stuck)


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
    waited, stuck = await loop_goes_on(monkeypatch, action)
    assert waited >= 3 and not stuck  # the save, or the tries at the held file, did wait
