"""One owner of chats.json in the server, and a CLI beside it."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from account_fakes import local
from fakes import FAKE_OWNER, FakeBackend
from qwen_proxy import chat_cache, chat_log, chats
from qwen_proxy.chat_log import CHATS, ChatLog
from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_chat_accounts import turn
from test_chat_log import record
from test_chats_cli import nth
from test_integration_chat import FakeQwen, qwen_sse

A, B, C = map(nth, range(3))
LIST = "/ui/api/chats"


@pytest.fixture(autouse=True)
def quiet():
    set_settings(Settings(chat_title="", update_check=False))


@contextlib.contextmanager
def held(monkeypatch, name):
    """Only the worker may wait. A regression on the loop fails rather than hanging the test."""
    entered, release = threading.Event(), threading.Event()
    owner = threading.current_thread()
    real, workers = getattr(CHATS, name), []

    def slow(*args):
        workers.append(threading.current_thread())
        entered.set()
        if workers[-1] is not owner:
            assert release.wait(60)
        return real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(CHATS, name, slow)
        try:
            yield entered, release, workers
        finally:
            release.set()
    assert workers and owner not in workers and len(set(workers)) == 1
    assert workers[0].daemon


async def reached(event):
    assert await asyncio.to_thread(event.wait, 60)


async def headers(http):
    token = (await http.get("/ui/api/session")).json()["token"]
    return {"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"}


def seed(*ids, account=None):
    for key in ids:
        row = record(key, account=account, title="old")
        row.owner = FAKE_OWNER
        CHATS.add(row)
    CHATS.flush()


async def test_add_and_timer_never_write_on_the_loop(monkeypatch):
    monkeypatch.setattr(CHATS, "flush_every", 0.01)
    monkeypatch.setattr(CHATS, "_last_write", 0.0)
    with held(monkeypatch, "_write") as (entered, go, workers):
        CHATS.add(record(A))
        await reached(entered)
        CHATS.add(record(B))
        assert CHATS.get(B) and not CHATS.path.exists()
        go.set()
        async def twice():
            while len(workers) < 2:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(twice(), 60)
    await CHATS.save_apart()
    assert set(r.id for r in ChatLog(CHATS.path).records()) == {A, B}


async def test_startup_waits_for_the_owner_not_the_whole_server(monkeypatch):
    seed(A, account="browser-cccccccccccc")
    CHATS.close()
    app = create_app(backend_factory=FakeBackend)
    with held(monkeypatch, "_read") as (entered, go, workers):
        async with app.router.lifespan_context(app), local(app) as http:
            request = asyncio.create_task(http.post("/v1/chat/completions", json=turn(A)))
            try:
                await reached(entered)
                assert (await http.get("/ui/api/session")).status_code == 200
                async def marked():
                    while not CHATS.is_running(A) and not request.done():
                        await asyncio.sleep(0)
                await asyncio.wait_for(marked(), 60)
                assert CHATS.is_running(A) and not request.done() and len(workers) == 1
            finally:
                go.set()
                reply = await request
            assert reply.status_code == 400 and reply.json()["error"]["code"] == "unknown_account"
            assert CHATS.in_project("my-app")[0].id == A


@pytest.mark.parametrize("operation", ["list", "forget", "prune"])
async def test_dashboard_history_does_not_block(monkeypatch, operation):
    seed(A)
    qwen = FakeQwen(json_routes={("POST", chats.BATCH_DELETE_PATH): {"success": True}})
    async with local(create_app(backend_factory=lambda: QwenClient(qwen))) as http:
        page = await headers(http)
        with held(monkeypatch, "_write" if operation == "forget" else "_read") as (entered, go, _):
            call = http.get(LIST) if operation == "list" else http.post(
                LIST + "/" + operation, headers=page, json={"ids": [A], "confirm": "DELETE 1"})
            task = asyncio.create_task(call)
            try:
                await reached(entered)
                assert (await http.get("/ui/api/session")).status_code == 200 and not task.done()
            finally:
                go.set()
                reply = await task
            assert reply.status_code == 200, reply.text
            assert reply.json()[{"list": "total", "forget": "forgotten", "prune": "deleted"}[operation]] == 1


async def test_an_independent_turn_survives_unreadable_history_but_continuations_wait(monkeypatch):
    def broken(path):
        raise PermissionError("PRIVATE")

    monkeypatch.setattr(chat_cache, "CACHE", chat_cache.ChatCache())
    set_settings(Settings(chat_title="", update_check=False, project_header=True))
    seed(A, account="browser-cccccccccccc")
    CHATS.close()
    qwen = FakeQwen(qwen_sse("hello"), qwen_sse("again", rid="resp-2"))
    backend = QwenClient(qwen)
    app = create_app(backend_factory=lambda: backend)
    path = "/v1/chat/completions"
    async with local(app) as http:
        with monkeypatch.context() as bad:
            bad.setattr(CHATS, "_read", broken)
            assert (await http.get(LIST)).status_code == 503
            first = turn(None)
            first["messages"].insert(0, {"role": "system", "content": "be brief"})
            answer = await http.post(path, json=first)
            assert answer.status_code == 200, answer.text
            made = answer.json()["conversation_id"]
            follow = turn(None, messages=[*first["messages"], {"role": "assistant", "content": "hello"},
                                          {"role": "user", "content": "more"}])
            for body in (turn(None, conversation_id=A), turn(None, parent_id="resp-1"), follow, turn(None, model="qwen4-max@work")):
                refused = await http.post(path, json=body)
                assert refused.status_code == 503 and refused.json()["error"]["code"] == "chats_unavailable"
            assert len(qwen.called("stream")) == 1 and CHATS.get(made)
        await CHATS.save_apart()
        assert {r.id for r in await CHATS.records_apart()} == {A, made}
        assert (await http.post(path, json=turn(A))).json()["error"]["code"] == "unknown_account"
        assert (await http.post(path, json=follow)).json()["conversation_id"] == made
    assert len(qwen.called("create_chat")) == 1 and len(qwen.called("stream")) == 2


@pytest.mark.parametrize(("settings", "header", "fields", "status"), [
    ({}, "work", {}, 200),  # disabled, implicit model
    ({}, "work", {"model": "qwen4-max"}, 200),
    ({"project_header": True}, "  \t", {}, 200),
    ({"project_header": True}, " work ", {}, 503),
    ({"project_header": True}, "  ", {"model": "qwen4-max@work"}, 503),
    ({"project": "home"}, "work", {}, 503),
    ({"project_from_prompt": True}, "work", {}, 503),
    ({}, "work", {"conversation_id": A}, 503),
    ({}, "work", {"parent_id": "resp-1"}, 503),
    ({}, "work", {"messages": [{"role": "assistant", "content": "hello"}, *turn(None)["messages"]]}, 503),
])
async def test_ignored_project_header_with_unreadable_history(monkeypatch, settings, header, fields, status):
    def broken(path):
        raise PermissionError("PRIVATE")

    set_settings(Settings(chat_title="", update_check=False, **settings))
    monkeypatch.setattr(chat_cache, "CACHE", chat_cache.ChatCache())
    messages = [{"role": "system", "content": "Project directory: D:/code/work"}, *turn(None)["messages"]]
    qwen = FakeQwen(qwen_sse("hello"))
    backend = QwenClient(qwen)
    async with local(create_app(backend_factory=lambda: backend)) as http:
        with monkeypatch.context() as bad:
            bad.setattr(CHATS, "_read", broken)
            assert (await http.get(LIST)).status_code == 503
            reply = await http.post("/v1/chat/completions", headers={"X-Qwen-Project": header}, json={"messages": messages, **fields})
            assert reply.status_code == status, reply.text
            if status == 200:
                assert qwen.called("create_chat")[0]["project_id"] is None and len(qwen.called("stream")) == 1
            else:
                assert reply.json()["error"]["code"] == "chats_unavailable" and not qwen.calls


async def test_read_error_never_looks_like_an_empty_list_or_replaces_the_file(monkeypatch):
    seed(A, account="browser-cccccccccccc")
    CHATS.close()
    before = CHATS.path.read_bytes()
    read = Path.read_text

    def broken(path, *args, **kwargs):
        if path == CHATS.path:
            raise PermissionError("PRIVATE")
        return read(path, *args, **kwargs)

    async with local(create_app(backend_factory=FakeBackend)) as http:
        with monkeypatch.context() as bad:
            bad.setattr(Path, "read_text", broken)
            for answer in (await http.get(LIST), await http.post("/v1/chat/completions", json=turn(A))):
                assert answer.status_code == 503 and "PRIVATE" not in answer.text
            CHATS.add(record(B))
            with pytest.raises(OSError):
                await CHATS.save_apart()
            assert CHATS.path.read_bytes() == before
        await CHATS.save_apart()
        assert {r.id for r in await CHATS.records_apart()} == {A, B}


async def test_failed_forget_reports_503_and_stays_pending(monkeypatch, caplog):
    seed(A)

    def no_space(*args):
        raise OSError("PRIVATE")

    async with local(create_app(backend_factory=FakeBackend)) as http:
        with monkeypatch.context() as bad:
            bad.setattr(CHATS, "_write", no_space)
            answer = await http.post(LIST + "/forget", headers=await headers(http), json={"ids": [A]})
            assert answer.status_code == 503 and "PRIVATE" not in answer.text
            assert (await http.get(LIST)).json()["total"] == 0
            assert caplog.text.count("PRIVATE") == 1 and A in CHATS.path.read_text("utf-8")
        CHATS.add(record(B))
        await CHATS.save_apart()
        assert [r.id for r in ChatLog(CHATS.path).records()] == [B]


async def test_late_write_does_not_replace_changes_made_meanwhile(monkeypatch):
    seed(A, B)
    monkeypatch.setattr(CHATS, "flush_every", 0)
    with held(monkeypatch, "_write") as (entered, go, workers):
        CHATS.set_title(A, "first")
        await reached(entered)
        CHATS.touch(A)
        CHATS.set_title(A, "second")
        CHATS.add(record(C))
        removing = asyncio.create_task(CHATS.remove_apart([B]))
        await asyncio.sleep(0)
        assert CHATS.get(B) is None and CHATS.get(A).title == "second"
        assert not await CHATS.flush_apart(0.03) and len(workers) == 1
        go.set()
        assert await removing == 1 and await CHATS.flush_apart(60)
        assert len(workers) == 2
    stored = {r.id: r for r in ChatLog(CHATS.path).records()}
    assert set(stored) == {A, C} and stored[A].last_used > 1000 and stored[A].title == "second"
    assert not CHATS._dirty and not CHATS._removed


async def test_cancelled_forget_waiting_behind_a_write_still_runs(monkeypatch):
    seed(A, B)
    monkeypatch.setattr(CHATS, "flush_every", 0)
    with held(monkeypatch, "_write") as (entered, go, workers):
        CHATS.touch(A)
        await reached(entered)
        forgetting = asyncio.create_task(CHATS.remove_apart([B]))
        await asyncio.sleep(0)
        forgetting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await forgetting
        assert len(workers) == 1 and not CHATS.get(B)
        go.set()
        async def done():
            while CHATS._removed:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(done(), 60)
        assert len(workers) == 2
    assert B not in CHATS.path.read_text("utf-8")


async def test_cli_rename_survives_pending_touch_and_its_forget_reaches_memory(monkeypatch):
    seed(A, B)
    monkeypatch.setattr(CHATS, "flush_every", 3600)
    CHATS.touch(A)
    CHATS.touch(B)

    def command():
        other = ChatLog(CHATS.path, flush_every=0)
        other.set_title(A, "from the command line")
        other.remove([B])
        other.close()
        assert [(r.id, r.title) for r in ChatLog(CHATS.path).records()] == [(A, "from the command line")]

    await asyncio.to_thread(command)
    assert CHATS.get(A).title == "old" and CHATS.get(B)  # the server still has its own copy
    CHATS.flush()
    assert CHATS.get(A).title == "from the command line" and CHATS.get(B) is None
    assert [r.id for r in CHATS.in_project("my-app")] == [A]
    assert ChatLog(CHATS.path).records()[0].title == "from the command line"


_CHILD = """
import contextlib, io, sys
from qwen_proxy import cli
from qwen_proxy.code import auth

real = auth._try_lock
def lock(fd):
    global told
    got = real(fd)
    if not got and not told:
        print('waiting', file=sys.__stdout__, flush=True)
        told = True
    return got

auth._try_lock = lock
for key in sys.stdin:
    told = False
    with contextlib.redirect_stdout(io.StringIO()):
        status = cli.main(['chats', 'forget', key.strip()])
    print('done', status, flush=True)
"""


def test_two_processes_cannot_replace_each_others_edits(monkeypatch):
    """Release each write only once the CLI has tried to take the lock (or already replaced our file)."""
    rounds = 25
    monkeypatch.setattr(CHATS, "flush_every", 3600)
    seed(A, *(nth(n + 1) for n in range(rounds)))
    before = CHATS._write
    env = dict(os.environ, PYTHONPATH=str(Path(chat_log.__file__).parents[1]))
    with subprocess.Popen([sys.executable, "-B", "-u", "-c", _CHILD], env=env, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            for n in range(rounds):
                key, title = nth(n + 1), f"title {n}"
                seen = []

                def write(path, records):
                    print(key, file=child.stdin, flush=True)
                    seen.append(child.stdout.readline().strip())
                    before(path, records)

                with monkeypatch.context() as patch:
                    patch.setattr(CHATS, "_write", write)
                    CHATS.set_title(A, title)
                    CHATS.flush()
                if seen == ["waiting"]:
                    seen.append(child.stdout.readline().strip())
                assert seen[-1] == "done 0"
                saved = {r.id: r for r in CHATS.records()}
                assert key not in saved and saved[A].title == title and seen[0] == "waiting"
        finally:
            child.stdin.close()
            try:
                child.wait(60)
            except subprocess.TimeoutExpired:
                child.kill()
                raise
    assert child.returncode == 0


async def test_first_read_and_dashboard_wait_are_bounded_and_recover(monkeypatch):
    seed(A)
    CHATS.close()
    monkeypatch.setattr(chat_log, "_WAIT", 0.1)
    async with local(create_app(backend_factory=FakeBackend)) as http:
        with held(monkeypatch, "_read") as (entered, go, workers):
            reply = await http.post("/v1/chat/completions", json=turn(A))
            assert reply.status_code == 503 and entered.is_set() and not CHATS.is_running(A)
            assert (await http.get(LIST)).status_code == 503 and len(workers) == 1
            go.set()
            monkeypatch.setattr(chat_log, "_WAIT", 60)
            assert (await http.get(LIST)).json()["total"] == 1


async def test_real_home_guard_runs_before_sending_to_the_worker(monkeypatch, caplog):
    monkeypatch.setattr(chat_log, "_REAL_DIRS", (CHATS.path.parent,))
    CHATS.add(record(A))
    assert "under pytest" in caplog.text and not CHATS.path.exists()
    with pytest.raises(RuntimeError, match="under pytest"):
        await CHATS.save_apart()
    CHATS.close()


def test_an_embedded_program_drains_after_the_loop_has_closed(monkeypatch):
    seed(A)
    monkeypatch.setattr(CHATS, "_under_test", False)
    monkeypatch.setattr(CHATS, "flush_every", 0)
    with held(monkeypatch, "_write") as (entered, go, workers):
        async def run():
            CHATS.touch(A)
            await reached(entered)
            CHATS.set_title(A, "late")
        asyncio.run(run())
        go.set()
        CHATS._at_exit()
        assert len(workers) == 2
    assert "late" in CHATS.path.read_text("utf-8") and not CHATS._dirty


async def test_exit_gives_up_on_a_stalled_disk(monkeypatch):
    seed(A)
    monkeypatch.setattr(chat_log, "_EXIT_WAIT", 0.05)
    monkeypatch.setattr(CHATS, "_under_test", False)
    monkeypatch.setattr(CHATS, "flush_every", 0)
    with held(monkeypatch, "_write") as (entered, go, _):
        CHATS.touch(A)
        await reached(entered)
        await asyncio.wait_for(asyncio.to_thread(CHATS._at_exit), 10)
        assert CHATS._dirty
        go.set()
        await CHATS.save_apart()


async def test_newer_refresh_wins_even_when_an_old_callback_runs_last(monkeypatch):
    seed(A)
    monkeypatch.setattr(CHATS, "flush_every", 0)
    loop, callbacks = asyncio.get_running_loop(), []
    dispatch = loop.call_soon_threadsafe

    def hold(callback, *args, **kwargs):
        if callback == CHATS._finish:
            callbacks.append((callback, args))
            return
        return dispatch(callback, *args, **kwargs)

    with monkeypatch.context() as delayed:
        delayed.setattr(loop, "call_soon_threadsafe", hold)
        CHATS.touch(A)
        async def sent():
            while not callbacks:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(sent(), 60)
    other = ChatLog(CHATS.path)
    other.remove([A])
    other.close()
    assert await CHATS.records_apart() == []
    for callback, args in callbacks:
        callback(*args)
    assert CHATS.get(A) is None and not CHATS.in_project("my-app")


async def test_running_mark_set_during_the_final_refresh_stops_the_send(monkeypatch):
    seed(A)
    qwen = FakeQwen(json_routes={("POST", chats.BATCH_DELETE_PATH): {"success": True}})
    original = qwen.fetch_json
    with contextlib.ExitStack() as stack:
        async def send(*args, **kwargs):
            with held(monkeypatch, "_read") as (entered, go, _):
                sending = asyncio.create_task(original(*args, **kwargs))
                await reached(entered)
                stack.enter_context(CHATS.running(A))
                go.set()
                return await sending

        monkeypatch.setattr(qwen, "fetch_json", send)
        async with local(create_app(backend_factory=lambda: QwenClient(qwen))) as http:
            response = await http.post(LIST + "/prune", headers=await headers(http),
                                       json={"account": "default", "ids": [A], "confirm": "DELETE 1"})
            assert response.json()["kept"] == 1 and not qwen.called("fetch_json") and CHATS.get(A)


async def test_forget_checks_again_after_the_disk_wait(monkeypatch):
    seed(A, B, C)
    async with local(create_app(backend_factory=FakeBackend)) as http:
        page = await headers(http)
        with held(monkeypatch, "_read") as (entered, go, _):
            with CHATS.running(A):
                forgetting = asyncio.create_task(http.post(LIST + "/forget", headers=page, json={"ids": [A, B, C]}))
                await reached(entered)
            with CHATS.running(B):
                go.set()
                assert (await forgetting).json() == {"kept": 2, "forgotten": 1}
    assert {r.id for r in await CHATS.records_apart()} == {A, B}


async def test_an_unreadable_list_after_a_delete_keeps_the_rest(monkeypatch):
    seed(A, B)
    monkeypatch.setattr(chats, "BATCH_LIMIT", 1)
    original = CHATS._read
    fail = []

    def once(path):
        if fail:
            fail.pop()
            raise OSError("PRIVATE")
        return original(path)

    def deleted(payload, token):
        fail.append(True)
        return {"success": True}

    monkeypatch.setattr(CHATS, "_read", once)
    qwen = FakeQwen(json_routes={("POST", chats.BATCH_DELETE_PATH): deleted})
    async with local(create_app(backend_factory=lambda: QwenClient(qwen))) as http:
        reply = await http.post(LIST + "/prune", headers=await headers(http),
                                json={"account": "default", "ids": [A, B], "confirm": "DELETE 2"})
        assert reply.json()["deleted"] == 1 and reply.json()["stopped"]["reason"] == "unreadable"
        assert "PRIVATE" not in reply.text and len(qwen.called("fetch_json")) == 1
    assert [r.id for r in await CHATS.records_apart()] == [B]
