"""The server's shutdown (app.lifespan): what was recorded is written first, everything is closed at once, and it ends well
before the tray would end the process. The real lifespan; what is closed is a fake that hangs or fails."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from fakes import FakeBackend
from qwen_proxy import cli, ending, phone_alert, settings_store, tray_process
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.code import auth as code_auth
from qwen_proxy.code import router
from qwen_proxy.mlx_support import MLX
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import app as app_module
from qwen_proxy.settings import Settings, set_settings

CHATS_MADE = [f"0000000{n}-0000-4000-8000-000000000000" for n in range(2)]  # the second one waits for the next write


@pytest.fixture(autouse=True)
def quiet():
    set_settings(Settings(chat_title="", update_check=False))


def written() -> bool:
    if not (CHATS.path.exists() and SENDS.path.exists()):
        return False
    with contextlib.closing(sqlite3.connect(SENDS.path)) as db:
        sends = db.execute("SELECT COUNT(*) FROM sends").fetchone()[0]
    text = CHATS.path.read_text(encoding="utf-8")
    return sends == 1 and all(chat in text for chat in CHATS_MADE)


async def serve_and_stop(backend) -> float:
    """Start, record a chat and a send, stop; how long stopping took."""
    app = app_module.create_app(backend_factory=lambda: backend)
    async with app.router.lifespan_context(app):
        app.state.backend = backend
        for chat in CHATS_MADE:
            CHATS.add(ChatRecord(chat, None, None, None, "t", "qwen4-max", 1.0, 1.0))
        SENDS.send(account="default", route="web", model="qwen4-max", asked="qwen4-max").begin()
        started = time.monotonic()
    return time.monotonic() - started


async def test_what_was_recorded_is_written_before_anything_is_closed(monkeypatch):
    monkeypatch.setattr(app_module, "RECORDS_SECONDS", 30, raising=False)  # a busy disk is not the matter here
    seen = {}

    def saw(what):
        async def close(*args) -> None:
            seen[what] = written()
        return close

    backend = FakeBackend()
    monkeypatch.setattr(backend, "close", saw("backend"), raising=False)
    monkeypatch.setattr(router.CODE, "close", saw("code"))
    monkeypatch.setattr(RUNTIMES, "close", saw("accounts"))
    monkeypatch.setattr(MLX, "close", saw("mlx"))
    monkeypatch.setattr(phone_alert, "close", saw("alerts"))
    await serve_and_stop(backend)
    assert seen == dict.fromkeys(("backend", "code", "accounts", "mlx", "alerts"), True)


@pytest.mark.parametrize("hung", ["backend", "code", "accounts", "mlx", "all"])
async def test_what_hangs_ends_with_the_process_and_holds_up_nothing_else(monkeypatch, caplog, hung):
    monkeypatch.setattr(app_module, "SHUTDOWN_SECONDS", 0.3)
    monkeypatch.setattr(app_module, "RECORDS_SECONDS", 30, raising=False)
    closed = []

    def closing(what):
        async def close(*args) -> None:
            if hung in (what, "all"):
                await asyncio.sleep(60)
            closed.append(what)
        return close

    backend = FakeBackend()
    monkeypatch.setattr(backend, "close", closing("backend"), raising=False)
    monkeypatch.setattr(router.CODE, "close", closing("code"))
    monkeypatch.setattr(RUNTIMES, "close", closing("accounts"))
    monkeypatch.setattr(MLX, "close", closing("mlx"))
    assert await serve_and_stop(backend) < 20                             # what hangs would take 60
    assert set(closed) == {"backend", "code", "accounts", "mlx"} - {hung} if hung != "all" else closed == []
    assert "took more than 0.3 s" in caplog.text and written()


async def test_what_fails_to_close_is_logged_and_the_rest_is_closed(monkeypatch, caplog):
    closed = []

    async def broken() -> None:
        raise RuntimeError("no page")

    async def close() -> None:
        closed.append(True)

    backend = FakeBackend()
    monkeypatch.setattr(backend, "close", broken, raising=False)
    monkeypatch.setattr(router.CODE, "close", close)
    await serve_and_stop(backend)
    assert closed == [True] and "closing the Qwen backend failed: no page" in caplog.text


async def test_added_accounts_are_closed_together(monkeypatch):
    class Slow:
        label = "slow"

        async def close(self) -> None:
            await asyncio.sleep(0.3)

    monkeypatch.setattr(RUNTIMES, "_web", {str(n): Slow() for n in range(5)})
    started = time.monotonic()
    await RUNTIMES.close()
    assert time.monotonic() - started < 1


def test_the_whole_shutdown_fits_in_the_trays_patience():
    records = app_module.RECORDS_SECONDS + app_module.LAST_RECORDS_SECONDS
    saving = sum(code_auth._REPLACE_WAITS)
    assert code_auth._CLOSE_SECONDS + saving < app_module.SHUTDOWN_SECONDS
    everything = cli.STOP_REPLIES_SECONDS + records + app_module.SHUTDOWN_SECONDS + 0.5 + app_module.END_SECONDS
    assert everything <= tray_process._STOP_TIMEOUT - 2


# -- a disk that does not answer --------------------------------------------------------------------------


def hang(monkeypatch, *, fails: bool = False) -> tuple[threading.Event, threading.Event, list]:
    """Every write of chats.json waits until the second event is set. Gives (one waits, go on, what was written)."""
    there, go_on, texts, real = threading.Event(), threading.Event(), [], settings_store._write_atomic

    def write(path, text) -> None:
        there.set()
        assert go_on.wait(30)
        if fails:
            raise OSError("the disk is gone")
        texts.append(text)
        real(path, text)

    monkeypatch.setattr(settings_store, "_write_atomic", write)
    return there, go_on, texts


@pytest.fixture
def quick(monkeypatch):
    for name, seconds in (("RECORDS_SECONDS", 0.3), ("LAST_RECORDS_SECONDS", 0.2), ("SHUTDOWN_SECONDS", 0.5)):
        monkeypatch.setattr(app_module, name, seconds, raising=False)


@pytest.mark.parametrize("what", ["chats", "sends"])
async def test_a_write_that_hangs_holds_up_no_closing(monkeypatch, caplog, quick, what):
    if what == "chats":
        _, go_on, _ = hang(monkeypatch)
    else:
        go_on, real = threading.Event(), SENDS._write
        monkeypatch.setattr(SENDS, "_write", lambda *args: (go_on.wait(30), real(*args)))
    monkeypatch.setattr(CHATS, "flush_every", 3600.0)                     # nothing is written while it serves...
    monkeypatch.setattr(CHATS, "_last_write", time.monotonic())
    closed, backend = {}, FakeBackend()

    async def close() -> None:
        closed["after"] = time.monotonic() - started

    monkeypatch.setattr(backend, "close", close, raising=False)
    app = app_module.create_app(backend_factory=lambda: backend)
    try:
        async with app.router.lifespan_context(app):
            app.state.backend = backend
            for chat in CHATS_MADE:
                CHATS.add(ChatRecord(chat, None, None, None, "t", "qwen4-max", 1.0, 1.0))
            SENDS.send(account="default", route="web", model="qwen4-max", asked="qwen4-max").begin()
            started = time.monotonic()
        assert time.monotonic() - started < 10 and 0.2 < closed["after"] < 5  # the write hangs for 30
        # On a busy disk the other one can be late too.
        assert re.search(rf"the last records of (chats and )?{what}( and sends)? are not on disk yet", caplog.text)
    finally:
        go_on.set()


async def test_a_late_write_never_replaces_a_newer_one_and_is_whole(monkeypatch, caplog):
    CHATS.add(ChatRecord(CHATS_MADE[0], None, None, None, "old", "m", 1.0, 1.0))
    CHATS.flush()
    there, go_on, texts = hang(monkeypatch)
    CHATS.touch(CHATS_MADE[0])
    assert await CHATS.flush_apart(0.05) is False and there.is_set()
    CHATS.set_title(CHATS_MADE[0], "new")                                 # what closing changed
    CHATS.add(ChatRecord(CHATS_MADE[1], None, None, None, "second", "m", 2.0, 2.0))
    started = time.monotonic()
    assert await CHATS.flush_apart(0.05) is False                         # waits for the first one: no second beside it
    assert time.monotonic() - started < 1 and texts == []
    assert [c["title"] for c in json.loads(CHATS.path.read_text(encoding="utf-8"))["chats"]] == ["old"]
    go_on.set()
    assert await CHATS.flush_apart(10) is True
    assert [c["title"] for c in json.loads(CHATS.path.read_text(encoding="utf-8"))["chats"]] == ["new", "second"]
    assert len(texts) == 2 and await CHATS.flush_apart(10) is True and len(texts) == 2   # nothing is left to write
    CHATS.flush_here()
    monkeypatch.setattr(CHATS, "flush_every", 0.0)
    CHATS.set_title(CHATS_MADE[0], "after")                               # a program that goes on writes as always
    await CHATS.save_apart()
    assert "after" in texts[-1] and not list(CHATS.path.parent.glob("*.tmp"))


async def test_a_write_that_fails_at_the_shutdown_is_logged_and_kept_for_the_next(monkeypatch, caplog):
    CHATS.add(ChatRecord(CHATS_MADE[0], None, None, None, "t", "m", 1.0, 1.0))
    await CHATS.save_apart()
    CHATS.touch(CHATS_MADE[0])
    with monkeypatch.context() as broken:
        _, go_on, _ = hang(broken, fails=True)
        go_on.set()
        assert await CHATS.flush_apart(10) is False and "the disk is gone" in caplog.text
    assert await CHATS.flush_apart(10) is True
    assert json.loads(CHATS.path.read_text("utf-8"))["chats"][0]["last_used"] > 1


async def test_a_chat_another_process_removed_does_not_come_back_or_keep_the_shutdown_busy(monkeypatch):
    CHATS.add(ChatRecord(CHATS_MADE[0], None, None, None, "t", "m", 1.0, 1.0))
    CHATS.flush()
    settings_store._write_atomic(CHATS.path, '{"version": 1, "chats": []}')
    CHATS.touch(CHATS_MADE[0])
    CHATS.records()
    assert await asyncio.wait_for(CHATS.flush_apart(5), 10) is True and CHATS_MADE[0] not in CHATS.path.read_text("utf-8")


_CHILD = """
import argparse, asyncio, sys, threading, time
import uvicorn
from qwen_proxy import cli, settings_store
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.code import auth
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import app as app_module

what, tray = sys.argv[1], sys.argv[2] == "tray"

class Backend:
    async def close(self):
        print("closed", flush=True)

backend = Backend()
app = app_module.create_app(backend_factory=lambda: backend)
cli.SERVER_APP = app

def forever(*args, **kwargs):
    time.sleep(3600)

async def stop(server):
    while not server.started:
        await asyncio.sleep(0.01)
    app.state.backend = backend
    CHATS._ensure()
    CHATS._last_write = time.monotonic()
    CHATS.add(ChatRecord("00000000-0000-4000-8000-000000000000", None, None, None, "t", "m", 1.0, 1.0))
    if what == "chats":
        settings_store._write_atomic = forever
    elif what == "sends":
        SENDS._write = forever
    elif what == "login":
        server.stuck = asyncio.ensure_future(auth._in_thread(forever))
    elif what == "another thread":
        server.stuck = asyncio.ensure_future(asyncio.to_thread(forever))
    SENDS.send(account="default", route="web", model="m", asked="m").begin()
    await asyncio.sleep(0.1)
    print("stop", flush=True)
    server.should_exit = True

class Server(uvicorn.Server):
    async def main_loop(self):
        self.stopping = asyncio.ensure_future(stop(self))
        await super().main_loop()

if not tray:
    uvicorn.Server = Server
status = cli._serve(argparse.Namespace(log_level=None), server_type=Server if tray else None)
print("returned", flush=True)
sys.exit(status)
"""


@pytest.mark.parametrize("how", ["tray", "serve"])
@pytest.mark.parametrize("what", ["nothing", "chats", "sends", "login", "another thread"])
def test_the_process_ends_in_time_whatever_is_stuck(what, how):
    """A real process: the interpreter would wait for a stuck thread for minutes."""
    Path(".env").touch()
    env = dict(os.environ, QWEN_HOST="127.0.0.1", QWEN_PORT="0", QWEN_BROWSER="0", QWEN_PROXY_UI="0", QWEN_CODE_MODE="off",
               QWEN_PROXY_MLX_MODE="off", QWEN_PROXY_UPDATE_CHECK="0", QWEN_API_KEY="offline")
    limit = tray_process._STOP_TIMEOUT - cli.STOP_REPLIES_SECONDS         # then the tray ends it
    with subprocess.Popen([sys.executable, "-u", "-c", _CHILD, what, how], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as child:
        try:
            lines = iter(child.stdout.readline, "")
            assert any(line == "stop\n" for line in lines), child.stderr.read()
            started = time.monotonic()
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(limit + 5)
            took = time.monotonic() - started
        finally:
            if child.poll() is None:
                child.kill()
        rest = child.stdout.read()
    assert took < limit and "closed" in rest
    assert child.returncode == (1 if what in ("login", "another thread") else 0)
    if what == "nothing":
        assert "00000000-0000" in CHATS.path.read_text(encoding="utf-8")


async def test_work_that_gave_up_in_time_has_not_been_done():
    assert await ending.within(10, lambda: False) is False                # SENDS.flush has a deadline of its own
    assert await ending.within(10, lambda: True) is True
    assert await ending.within(0.05, lambda: time.sleep(0.5) or True) is False


def test_only_a_process_that_is_the_servers_own_is_ended(monkeypatch):
    ends = []
    monkeypatch.setattr(ending.os, "_exit", ends.append)
    ending.process_ends(0.0)                                              # the app in somebody else's program
    ending.arm(True)
    ending.process_ends(0.1)
    ending.arm(False)                                                     # serve returned, and the program goes on
    ending.arm(True)                                                      # with another one
    time.sleep(0.3)
    assert ends == []
    ending.process_ends(0.0)
    time.sleep(0.1)
    ending.arm(False)
    assert ends == [1]


def test_only_the_trays_server_cuts_running_replies_short(monkeypatch):
    seen = []

    class Server:
        started = True

        def __init__(self, config) -> None:
            seen.append(config.timeout_graceful_shutdown)

        def run(self, sockets=None) -> None:
            pass

    import uvicorn

    monkeypatch.setattr(cli, "pick_port", lambda host, port, **kwargs: port)
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.append(options.get("timeout_graceful_shutdown")))
    args = argparse.Namespace(log_level=None)
    assert cli._serve(args, server_type=Server) == 0 and cli._serve(args) == 0
    assert seen == [cli.STOP_REPLIES_SECONDS, None]
