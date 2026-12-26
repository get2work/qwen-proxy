"""A restart from the dashboard: the real page routes, the real worker and pipes and the real tray, only without its icon."""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from qwen_proxy import ending, restarting, settings, settings_store, tray, tray_install, tray_process
from qwen_proxy.server import control_api, eventlog
from qwen_proxy.settings import Settings, get_settings, load_settings
from test_dashboard_api import BASE, serve as served, token_of
from test_tray_menu import RUNNING, Icon, Item, Menu

CONTROL = "/ui/api/control"
WORKER = [tray_process._command()[0] if Path(tray_process._command()[0]).is_file() else sys.executable, "-u"]
SECRET = "sk-very-secret-api-key-0123456789"


def serve(running=None):
    """The dashboard as a browser of this computer sees it."""
    return TestClient(served(running).app, base_url=BASE, client=("127.0.0.1", 5000), raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def fresh_app(monkeypatch):
    monkeypatch.setattr(restarting, "APP", restarting.App())


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def busy_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def config(**values):
    path = settings.config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fixed = dict(QWEN_PROXY_UI="1", QWEN_BROWSER="0", QWEN_CODE_MODE="off", QWEN_PROXY_MLX_MODE="off",
                 QWEN_PROXY_UPDATE_CHECK="0", QWEN_API_KEY=SECRET)
    path.write_text("# mine\n" + "".join(f"{k}='{v}'\n" for k, v in {**fixed, **values}.items()))
    return path


class Desktop:
    """The tray app over the real controller. ``script`` runs in each server before it starts."""

    def __init__(self, monkeypatch, script=None):
        Path(".env").touch()
        start = "from qwen_proxy import tray_worker\nraise SystemExit(tray_worker.main())"
        command = [*WORKER, "-c", f"{script}\n{start}"] if script else [*WORKER, "-m", "qwen_proxy.tray_worker"]
        self.servers, popen = [], tray_process.subprocess.Popen

        def launch(*args, **kwargs):
            self.servers.append(popen(*args, **kwargs))
            return self.servers[-1]

        monkeypatch.setattr(tray_process.subprocess, "Popen", launch)
        process = tray_process.ProxyProcess(command=command)
        monkeypatch.setattr(tray_process, "ProxyProcess", lambda: process)
        monkeypatch.setattr(tray_install, "login_enabled", lambda: False)
        monkeypatch.setattr(tray, "image", lambda state: state)
        monkeypatch.setattr(tray, "_POLL", 0.05)
        self.process = process
        self.app = tray._Tray(SimpleNamespace(Icon=Icon, Menu=Menu, MenuItem=Item))
        self.app.ready.set()

    def pump(self, done, seconds=60):
        """Turn the desktop's loop until ``done``."""
        end = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < end, (self.app.view, self.app.busy)
            self.app.tick()
            assert self.app.failure is None, self.app.failure
            time.sleep(0.01)

    def settle(self):
        self.pump(lambda: not self.app.busy)

    def during(self, work, *args):
        """``work`` on a thread, as a browser would ask."""
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(work, *args)
            self.pump(result.done)
            return result.result()

    def press(self, action):
        """The app's own button, in its window or menu."""
        self.app.last = ("", 0.0)
        self.app.submit(action)
        self.settle()

    def close(self):
        if self.app.worker.is_alive():
            self.app.commands.put(("shutdown", None))
            self.app._cancel_start()
            self.app.worker.join(40)
        self.process.close()
        assert all(server.poll() is not None for server in self.servers)


@pytest.fixture
def desktop(monkeypatch):
    made = []

    def start(script=None):
        made.append(Desktop(monkeypatch, script))
        made[-1].settle()
        return made[-1]

    yield start
    for one in made:
        one.close()


class Page:
    """The dashboard of the server on ``port``, with a session of its own."""

    def __init__(self, port):
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30)
        self.http.headers.update(token_of(self.http))

    def control(self):
        return self.http.get(CONTROL).raise_for_status().json()

    def save(self, key, value):
        return self.http.post("/ui/api/settings", json={"key": key, "value": value}).raise_for_status().json()

    def restart(self, **body):
        return self.http.post(CONTROL + "/restart", json=body or {"id": self.control()["id"]})


def test_the_page_restarts_the_server_once_for_all_who_ask(desktop):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop()
    page, other = Page(port), Page(port)
    before = page.control()
    assert before["restart"] == {"possible": True, "reason": None, "message": None, "under_way": False}
    assert before["waiting"] == [] == before["put_back"] and before["running_requests"] == 0
    assert before["after"] == {"url": f"http://127.0.0.1:{port}/ui", "moves": False, "message": None}
    # A port that the app passes on is a saved setting like others, not one of the environment.
    saved = page.save("QWEN_DEBUG", "1")
    assert saved["restart"] and page.save("QWEN_PORT", str(port)) == {
        "ok": True, "applied": False, "restart": True, "note": "takes effect the next time qwen-proxy starts"}
    assert [(row["key"], row["pending"]) for row in page.control()["waiting"]] == [("QWEN_DEBUG", "1")]

    began = time.monotonic()
    with httpx.stream("GET", f"http://127.0.0.1:{port}/ui/api/logs/stream", trust_env=False) as stream:  # an open answer
        assert stream.status_code == 200
        with ThreadPoolExecutor(2) as pool:
            asked = [pool.submit(p.restart, id=before["id"]) for p in (page, other)]
            app.pump(lambda: all(a.done() for a in asked))
    answers = [a.result() for a in asked]
    assert [a.status_code for a in answers] == [202, 202], [a.text for a in answers]
    assert answers[0].json() == {"id": before["id"], "after": before["after"]}
    app.settle()
    assert time.monotonic() - began < 20 and app.app.view.state == "running"
    assert [s.poll() for s in app.servers] == [0, None]  # one restart, and an orderly one
    now = Page(port)
    after = now.control()
    assert after["id"] != before["id"] and after["waiting"] == [] == after["put_back"] and not after["restart"]["under_way"]
    assert "QWEN_DEBUG='1'" in path.read_text()
    late = now.restart(id=before["id"])  # a tab that has slept through it
    assert late.status_code == 409 and late.json()["error"]["code"] == "other_start" and len(app.servers) == 2
    assert not list(settings.config_dir().glob("put-back*"))


def test_a_port_that_is_taken_is_put_back_and_the_rest_stays(desktop, monkeypatch):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop()
    page = Page(port)
    assert page.save("QWEN_PROXY_MIN_INTERVAL", "7")["applied"]  # in use since: no part of the way back
    page.save("QWEN_DEBUG", "1")
    with busy_port() as taken:
        page.save("QWEN_PORT", str(taken))
        control = page.control()
        assert {row["key"]: row["pending"] for row in control["waiting"]} == {"QWEN_PORT": str(taken), "QWEN_DEBUG": "1"}
        url = f"http://127.0.0.1:{taken}/ui"
        assert control["after"] == {"url": url, "moves": True,
                                    "message": f"After a restart the dashboard is at {url}. This page cannot go there by itself."}
        answer = app.during(page.restart)
        assert answer.status_code == 202 and answer.json()["after"] == control["after"]
        app.settle()
    assert app.app.view.state == "running" and len(app.servers) == 2
    assert app.app.view.notice == f"QWEN_PORT put back. Port {taken} is in use by another program."
    back = Page(port)
    note, = back.control()["put_back"]
    assert note.pop("at")
    assert note == {"key": "QWEN_PORT", "label": "Port", "secret": False, "refused": str(taken), "back": str(port),
                    "why": f"Port {taken} is in use by another program."}
    stored = settings_store.stored_values(path)
    assert stored["QWEN_PORT"] == str(port) and stored["QWEN_DEBUG"] == "1" and stored["QWEN_PROXY_MIN_INTERVAL"] == "7.0"
    assert stored["QWEN_API_KEY"] == SECRET and path.read_text().startswith("# mine\n")
    assert back.control()["waiting"] == []  # QWEN_DEBUG did come with this start
    if os.name == "posix":
        assert {stat.S_IMODE(p.stat().st_mode) for p in (path, restarting._notes_path())} == {0o600}
    # It stays until he has seen it, over an ordinary restart too.
    app.press("restart")
    page = Page(port)
    assert len(page.control()["put_back"]) == 1 and len(app.servers) == 3
    assert page.http.post(CONTROL + "/put-back/seen", json={}).json()["put_back"] == []
    assert not restarting._notes_path().exists()


BREAKS = """
from qwen_proxy.mlx_support import MLX
start = MLX.start

def broken(settings):
    if settings.debug:
        raise RuntimeError('PRIVATE')
    start(settings)

MLX.start = broken
"""


def test_every_cause_is_found_one_after_the_other(desktop):
    """The port first, by its name; then a failure that names nothing: all that is still new goes."""
    port = free_port()
    path = config(QWEN_PORT=port, QWEN_PROXY_MCP_TIMEOUT="100")
    app = desktop(BREAKS)
    page = Page(port)
    settings_store.set_value("QWEN_API_KEY", "sk-other-secret-9876543210", path=path)  # by hand: the server does not know it
    page.save("QWEN_DEBUG", "1")
    page.save("QWEN_PROXY_MCP_TIMEOUT", None)
    with busy_port() as taken:
        page.save("QWEN_PORT", str(taken))
        assert {r["key"]: r["pending"] for r in page.control()["waiting"]} == {
            "QWEN_API_KEY": "set", "QWEN_PORT": str(taken), "QWEN_DEBUG": "1", "QWEN_PROXY_MCP_TIMEOUT": "300"}
        assert app.during(page.restart).status_code == 202
        app.settle()
    assert app.app.view.state == "running" and len(app.servers) == 3
    rows = {r["key"]: (r["refused"], r["back"], r["why"]) for r in Page(port).control()["put_back"]}
    crash = "The server stopped with an error while it started (RuntimeError)."
    assert rows == {"QWEN_PORT": (str(taken), str(port), f"Port {taken} is in use by another program."),
                    "QWEN_DEBUG": ("1", None, crash), "QWEN_API_KEY": ("set", "set", crash),
                    "QWEN_PROXY_MCP_TIMEOUT": (None, "100", crash)}
    stored = settings_store.stored_values(path)
    assert "QWEN_DEBUG" not in stored and stored["QWEN_API_KEY"] == SECRET and stored["QWEN_PROXY_MCP_TIMEOUT"] == "100"
    everywhere = restarting._notes_path().read_text() + app.app.view.notice + (settings.config_dir() / "tray-error.log").read_text()
    assert "secret" not in everywhere and "PRIVATE" not in everywhere


def test_a_start_that_hangs_is_ended_and_put_back(desktop, monkeypatch):
    port = free_port()
    config(QWEN_PORT=port)
    app = desktop(BREAKS.replace("raise RuntimeError('PRIVATE')", "import time; time.sleep(120)"))
    monkeypatch.setattr(tray_process, "_START_TIMEOUT", 8.0)
    monkeypatch.setattr(tray_process, "_STOP_TIMEOUT", 0.5)
    page = Page(port)
    page.save("QWEN_DEBUG", "1")
    assert app.during(page.restart).status_code == 202
    app.settle()
    assert app.app.view.state == "running"
    note, = Page(port).control()["put_back"]
    assert (note["key"], note["why"]) == ("QWEN_DEBUG", "The server was not ready in time.")


def test_a_failure_that_no_new_setting_can_cause_undoes_nothing(desktop, monkeypatch):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop()
    page = Page(port)
    page.save("QWEN_DEBUG", "1")
    monkeypatch.setattr(tray, "_START_RETRY", 0.1)
    available, asked = tray_process._available, []
    monkeypatch.setattr(tray_process, "_available", lambda *a: len(asked) > 1 and available(*a) or bool(asked.append(1)))
    assert app.during(page.restart).status_code == 202
    app.pump(lambda: len(app.servers) == 2 and not app.app.busy and app.app.view.state == "running")
    assert len(asked) == 2 and settings_store.stored_values(path)["QWEN_DEBUG"] == "1"  # the app's own retries brought it up
    assert Page(port).control()["put_back"] == []


def test_a_change_made_meanwhile_is_not_overwritten(desktop, monkeypatch):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop()
    page = Page(port)
    put_back, theirs = restarting.put_back, free_port()

    def edited(*args):
        settings_store.set_value("QWEN_PORT", str(theirs), path=path)
        return put_back(*args)

    monkeypatch.setattr(restarting, "put_back", edited)
    with busy_port() as taken:
        page.save("QWEN_PORT", str(taken))
        assert app.during(page.restart).status_code == 202
        app.pump(lambda: app.app.view.state == "error")
        assert settings_store.stored_values(path)["QWEN_PORT"] == str(theirs) and not restarting.notes()
    app.pump(lambda: app.app.view.state == "running" and not app.app.busy)  # the app tries again, with that one
    assert app.app.view.url == f"http://127.0.0.1:{theirs}/ui"


def test_another_proxy_on_the_new_port_is_not_taken_for_ours(desktop):
    with ThreadingProxy() as taken:
        port = free_port()
        config(QWEN_PORT=port)
        app = desktop()
        page = Page(port)
        page.save("QWEN_PORT", str(taken))
        assert app.during(page.restart).status_code == 202
        app.settle()
        assert app.app.view.state == "running" and app.app.view.url == f"http://127.0.0.1:{port}/ui"
        note, = Page(port).control()["put_back"]
        assert note["why"] == f"Another qwen-proxy already runs on port {taken}."


@contextmanager
def ThreadingProxy():
    from test_tray_process import listener

    with listener() as (port, _):
        yield port


def test_a_change_of_port_that_works(desktop, monkeypatch):
    port, new = free_port(), free_port()
    config(QWEN_PORT=port)
    app = desktop()
    page = Page(port)
    page.save("QWEN_PORT", str(new))
    answer = app.during(page.restart).json()
    app.settle()
    assert answer["after"]["url"] == app.app.view.url == f"http://127.0.0.1:{new}/ui"
    now = Page(new).control()
    assert now["id"] != answer["id"] and now["put_back"] == now["waiting"] == []
    assert tray_process._available("127.0.0.1", port)
    # That one works, so it is no part of a later way back.
    monkeypatch.setattr(tray_process, "_available", lambda *a: False)
    app.press("restart")
    assert app.app.view.state == "error" and settings_store.stored_values()["QWEN_PORT"] == str(new)
    assert restarting.notes() == [] and not app.app.view.notice


@pytest.mark.parametrize("stopped", [False, True])
def test_the_apps_own_restart_and_start_have_the_way_back(desktop, stopped):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop()
    page = Page(port)
    page.save("QWEN_PROXY_MIN_INTERVAL", "7")
    page.save("QWEN_DEBUG", "1")
    with busy_port() as taken:
        if stopped:
            app.press("stop")
            settings_store.set_value("QWEN_PORT", str(taken), path=path)
            app.press("start")
        else:
            page.save("QWEN_PORT", str(taken))
            app.press("restart")
        why = f"Port {taken} is in use by another program."
        assert app.app.view.state == "running" and app.app.view.notice == app.app.notice() == f"QWEN_PORT put back. {why}"
        # Again by hand, and after a start that worked: the same.
        settings_store.set_value("QWEN_PORT", str(taken), path=path)
        app.press("restart")
        assert app.app.view.state == "running"
    note, = Page(port).control()["put_back"]
    assert (note["key"], note["refused"], note["back"], note["why"]) == ("QWEN_PORT", str(taken), str(port), why)
    stored = settings_store.stored_values(path)
    assert (stored["QWEN_PORT"], stored["QWEN_DEBUG"], stored["QWEN_PROXY_MIN_INTERVAL"]) == (str(port), "1", "7.0")
    app.press("restart")
    assert app.app.view.state == "running" and not app.app.view.notice


def test_without_a_known_cause_only_what_is_read_at_a_start_goes_back(desktop, monkeypatch):
    """The server may have run on the others for weeks. The app does not know which."""
    port = free_port()
    path = config(QWEN_PORT=port, QWEN_PROXY_MCP_TIMEOUT="100")
    app = desktop(BREAKS)
    Page(port).save("QWEN_PROXY_MIN_INTERVAL", "7")
    settings_store.set_values({"QWEN_DEBUG": "1", "QWEN_PROXY_MCP_TIMEOUT": None}, path=path)
    monkeypatch.setattr(tray, "_START_RETRY", 0.1)
    available, asked = tray_process._available, []  # The crash is met by a retry of the app: he is told all the same.
    monkeypatch.setattr(tray_process, "_available", lambda *a: len(asked) > 1 and available(*a) or bool(asked.append(1)))
    app.press("restart")
    app.pump(lambda: app.app.view.state == "running" and not app.app.busy)
    crash = "The server stopped with an error while it started (RuntimeError)."
    assert app.app.view.notice == f"2 settings put back. {crash}"
    assert {n["key"]: n["back"] for n in Page(port).control()["put_back"]} == {"QWEN_DEBUG": None, "QWEN_PROXY_MCP_TIMEOUT": "100"}
    stored = settings_store.stored_values(path)
    assert "QWEN_DEBUG" not in stored and stored["QWEN_PROXY_MIN_INTERVAL"] == "7.0"


def test_settings_that_worked_are_not_blamed_for_a_new_version(desktop):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop(BREAKS.replace("settings.debug", "__import__('os').path.exists('new-version')"))
    page = Page(port)
    page.save("QWEN_PROXY_MIN_INTERVAL", "7")
    before = path.read_bytes()
    Path("new-version").touch()  # Installed in a terminal while the app runs.
    app.press("restart")
    assert app.app.view.state == "error" and "Startup failed (RuntimeError)" in app.app.view.message
    app.press("start")
    assert app.app.view.state == "error" and not app.app.view.notice
    assert path.read_bytes() == before and not restarting.notes()


def test_when_the_next_start_fails_too_the_settings_are_his_again(desktop):
    """The reviewer's case: two new settings, and a new version that does not start whatever they are."""
    port = free_port()
    path = config(QWEN_PORT=port, QWEN_BROWSER_PROFILE="~/my profile")
    app = desktop(BREAKS.replace("settings.debug", "__import__('os').path.exists('new-version')"))
    old = [{"key": "QWEN_DEBUG", "refused": "0", "back": None, "why": "x", "at": "y"}]  # of another day
    restarting._note(old)
    path.write_bytes(path.read_bytes() + b"export QWEN_DEBUG=1   # to look at it\r\n")
    settings_store.set_value("QWEN_BROWSER_PROFILE", "~/other profile", path=path)
    before = path.read_bytes()
    Path("new-version").touch()
    app.press("restart")
    assert len(app.servers) == 3 and app.app.view.state == "error" and not app.app.view.notice
    assert app.app.view.message == "Startup failed (RuntimeError). See ~/.qwen-proxy/tray-error.log"
    assert path.read_bytes() == before and restarting.notes() == old
    Path("new-version").unlink()
    app.press("start")
    assert app.app.view.state == "running" and path.read_bytes() == before and not app.app.view.notice


def test_what_is_proven_stays_put_back_when_the_next_failure_has_another_cause(desktop):
    port = free_port()
    path = config(QWEN_PORT=port)
    app = desktop(BREAKS.replace("settings.debug", "__import__('os').path.exists('new-version')"))
    page = Page(port)
    page.save("QWEN_DEBUG", "1")
    Path("new-version").touch()
    with busy_port() as taken:
        page.save("QWEN_PORT", str(taken))
        assert app.during(page.restart).status_code == 202
        app.settle()
    assert app.app.view.state == "error" and "RuntimeError" in app.app.view.message
    why = f"Port {taken} is in use by another program."
    assert app.app.view.notice == f"QWEN_PORT put back. {why}"
    stored = settings_store.stored_values(path)
    assert (stored["QWEN_PORT"], stored["QWEN_DEBUG"]) == (str(port), "1")
    assert [(n["key"], n["why"]) for n in restarting.notes()] == [("QWEN_PORT", why)]


def failing(monkeypatch, *failures, between=lambda: None):
    """A controller whose starts fail one after the other; ``between``: what happens before the second one."""
    process, starts = tray_process.ProxyProcess(command=[]), []

    def start(attempt):
        starts.append(attempt)
        if len(starts) == 2:
            between()
        kind, fields = failures[min(len(starts), len(failures)) - 1]
        process._failure = restarting.failure(kind, **fields)
        process._status = tray_process.ProxyStatus("error", process._failure.why)

    monkeypatch.setattr(process, "_start", start)
    return process, starts


def test_the_error_shown_is_that_of_the_settings_he_has_again(monkeypatch):
    path = config(QWEN_DEBUG="1")
    process, starts = failing(monkeypatch, ("crash", dict(type="KeyError")), ("port", dict(port=1)))
    process._waiting = {"QWEN_DEBUG": (None, "1")}
    process.start()
    assert len(starts) == 2 and settings_store.stored_values(path)["QWEN_DEBUG"] == "1"
    assert "KeyError" in process.status().message and not process.notice


def test_a_value_saved_again_meanwhile_is_not_taken_away_twice(monkeypatch):
    path = config(QWEN_PORT="9000")
    process, starts = failing(monkeypatch, ("port", dict(port=9000)),
                              between=lambda: settings_store.set_value("QWEN_PORT", "9000", path=path))
    process._waiting = {"QWEN_PORT": ("8090", "9000")}
    process.start()
    assert len(starts) == 2 and settings_store.stored_values(path)["QWEN_PORT"] == "9000"


def test_a_change_between_the_two_starts_is_kept():
    path = config(QWEN_PORT="1", QWEN_DEBUG="1", QWEN_PROXY_MCP_TIMEOUT="200")
    failed = restarting.Failure()
    undone = restarting.put_back({"QWEN_DEBUG": (None, "1"), "QWEN_PROXY_MCP_TIMEOUT": ("100", "200")}, failed)
    settings_store.set_values({"QWEN_PROXY_MCP_TIMEOUT": "150", "QWEN_PROXY_UI": "0"}, path=path)
    restarting.hand_back(undone)
    stored = settings_store.stored_values(path)
    assert (stored["QWEN_DEBUG"], stored["QWEN_PROXY_MCP_TIMEOUT"], stored["QWEN_PROXY_UI"]) == ("1", "150", "0")
    assert not restarting.notes()


@pytest.mark.parametrize("first,then,stays", [
    (("port", dict(port=1)), ("crash", dict(type="x")), True), (("port", dict(port=1)), ("port", dict(port=2)), True),
    (("setting", dict(key="QWEN_BROWSER")), ("timeout", {}), True), (("tunnel", dict(address="x")), ("exit", {}), True),
    (("tunnel", dict(address="x")), ("tunnel", dict(address="y")), False), (("crash", dict(type="x")), ("port", dict(port=1)), False),
    (("timeout", {}), ("timeout", {}), False),
])
def test_what_a_second_failure_says_about_the_first(first, then, stays):
    first, then = (restarting.failure(kind, **fields) for kind, fields in (first, then))
    assert restarting.explained(restarting.PutBack([], first, "", "", []), then) is stays


def test_a_line_comes_back_as_it_was_written(desktop):
    """The reviewer's other case: the server only knows what it made of a value."""
    port = free_port()
    path = config(QWEN_PORT=port)
    first = path.read_bytes().replace(b"\r\n", b"\n") + b"""UNKNOWN_LINE=kept
export QWEN_PROXY_MCP_TIMEOUT=100
QWEN_BROWSER_PROFILE='~/my profile'   # mine too
QWEN_PROJECTS_ALLOWED='a, b'
QWEN_DEBUG=
"""
    path.write_bytes(first)
    app = desktop(BREAKS)
    page = Page(port)
    page.save("QWEN_PROXY_REASONING", "0")  # taken over since
    settings_store.set_values({"QWEN_DEBUG": "1", "QWEN_BROWSER_PROFILE": "~/other profile", "QWEN_PROJECTS_ALLOWED": "c",
                               "QWEN_PROXY_MCP_TIMEOUT": "200", "QWEN_PROXY_REASONING": "1"}, path=path)
    assert app.during(page.restart).status_code == 202
    app.settle()
    assert app.app.view.state == "running"
    assert path.read_bytes() == first + b"QWEN_PROXY_REASONING='0'\n"
    assert {n["key"]: n["back"] for n in restarting.notes()}["QWEN_BROWSER_PROFILE"] == "~/my profile"


def test_a_live_value_does_not_get_the_line_of_an_older_one():
    config(QWEN_PROXY_MCP_TIMEOUT="100")
    worked = restarting.saved()
    settings_store.set_value("QWEN_PROXY_MCP_TIMEOUT", "300")
    undone = restarting.put_back({"QWEN_PROXY_MCP_TIMEOUT": ("200", "300")}, restarting.Failure(), worked)
    assert undone.keys == ["QWEN_PROXY_MCP_TIMEOUT"] and settings_store.stored_values()["QWEN_PROXY_MCP_TIMEOUT"] == "200"


def test_before_anything_worked_nothing_is_undone(desktop):
    with busy_port() as taken:
        path = config(QWEN_PORT=taken)
        app = desktop()
        before = path.read_bytes()
        assert app.app.view.state == "error" and app.app.view.message == f"Port {taken} is unavailable. Check QWEN_PORT."
        app.press("start")
        assert app.app.view.state == "error" and path.read_bytes() == before and not restarting.notes()
        assert not app.app.view.notice
    app.press("start")  # The other program has quit.
    assert app.app.view.state == "running" and app.app.view.url == f"http://127.0.0.1:{taken}/ui"


def test_a_proxy_the_user_runs_himself_is_still_shown(desktop):
    with ThreadingProxy() as theirs:
        path = config(QWEN_PORT=free_port())
        app = desktop()
        app.press("stop")
        settings_store.set_value("QWEN_PORT", str(theirs), path=path)
        app.press("start")
        assert app.app.view.state == "external" and app.app.view.url == f"http://127.0.0.1:{theirs}/ui"
        assert settings_store.stored_values(path)["QWEN_PORT"] == str(theirs) and not restarting.notes()


def test_what_changed_since_the_last_start(monkeypatch):
    config(QWEN_PORT="1", QWEN_DEBUG="1", UNKNOWN="x", QWEN_PROJECT="mine")
    monkeypatch.setenv("QWEN_DEBUG", "0")
    Path(".env").write_text("QWEN_PROJECT=other\n")
    tried = restarting.saved().values
    assert tried["QWEN_PORT"] == "1" and not {"QWEN_DEBUG", "UNKNOWN", "QWEN_PROJECT"} & tried.keys()
    worked = {"QWEN_PORT": "2", "QWEN_PROXY_MIN_INTERVAL": "3", "QWEN_PROXY_UI": "1"}
    now = {"QWEN_PORT": "1", "QWEN_PROXY_UI": "1", "QWEN_PROXY_BROWSER_PATH": "a\nb"}
    assert restarting.changed(worked, now, restarting.Failure()) == {"QWEN_PORT": ("2", "1")}
    named = restarting.failure("setting", key="QWEN_PROXY_MIN_INTERVAL")
    assert restarting.changed(worked, now, named) == {"QWEN_PORT": ("2", "1"), "QWEN_PROXY_MIN_INTERVAL": ("3", None)}


def test_what_the_app_writes_another_way_does_not_wait(isolated_home):
    """A free port that the system picked, and localhost as an address: the server runs on what the file means."""
    Path(".env").touch()
    config(QWEN_PORT="0", QWEN_HOST="localhost")
    process = tray_process.ProxyProcess(command=[*WORKER, "-m", "qwen_proxy.tray_worker"])
    try:
        process.start()
        control = Page(httpx.URL(process.status().url).port).control()
        assert control["restart"]["possible"] and control["waiting"] == []
        assert control["after"]["url"] is None and "new port" in control["after"]["message"]
    finally:
        process.close()


def test_a_request_of_an_earlier_server_counts_for_no_other(isolated_home):
    process = tray_process.ProxyProcess(command=[])
    process._hear(SimpleNamespace(), restarting.request.__doc__.encode())
    assert process._asked is None
    process._hear(SimpleNamespace(), b'{"restart": {}}')
    assert process._asked is not None and process.asked() is None


def test_a_port_of_the_apps_environment_stays_one(desktop, monkeypatch):
    port = free_port()
    config(QWEN_PORT=free_port())
    monkeypatch.setenv("QWEN_PORT", str(port))
    desktop()
    page = Page(port)
    assert page.control()["waiting"] == []  # it would not change with a restart
    saved = page.save("QWEN_PORT", "9000")
    assert not saved["restart"] and "environment" in saved["note"]


@pytest.mark.parametrize("args", [[], ["--app", "QWEN_PORT=default"]])
def test_an_app_of_an_older_version_is_named(args, monkeypatch):
    """The app that is still open after an update from a terminal starts the new server, but does not listen."""
    port = free_port()
    config(QWEN_PORT=port)
    Path(".env").touch()
    monkeypatch.setenv("QWEN_HOST", "127.0.0.1")
    monkeypatch.setenv("QWEN_PORT", str(port))
    with tray_process.subprocess.Popen([*WORKER, "-m", "qwen_proxy.tray_worker", *args], stdin=-1, stdout=-1) as server:
        try:
            assert json.loads(server.stdout.readline()) == {"port": port, "ui": True, "wireguard": ""}
            page = Page(port)
            state = page.control()["restart"]
            if args:
                assert state["possible"] and page.save("QWEN_PORT", "9000")["restart"]
                server.stdout.close()  # The app dies: this server ends soon, and nothing starts it again.
                answer = page.restart()
                assert answer.status_code == 409 and answer.json()["error"]["code"] == "no_app"
                assert page.control()["restart"]["reason"] == "no_app"
            else:
                assert not state["possible"] and state["reason"] == "old_app" and "open it again" in state["message"]
                assert "environment" in page.save("QWEN_PORT", "9000")["note"]
                answer = page.restart()
                assert answer.status_code == 409 and answer.json()["error"]["code"] == "old_app"
            server.stdin.write(b"SECRET\n[1]\n{\"restart\": 5}\nstop\n")  # what it does not know is no reason to stop
            server.stdin.flush()
            assert server.wait(timeout=15) == 0
        finally:
            if server.poll() is None:
                server.kill()


# ---------------------------------------------------------------------------
# The app: when it says no


class Process:
    """A controller whose server has just been asked."""

    def __init__(self, waited=0.0):
        self.waited, self.answers, self.calls = waited, [], []

    def asked(self):
        return None if self.answers else self.waited

    def answer(self, word):
        self.answers.append(word)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(tray, "image", lambda state: state)
    controller = tray._Tray(SimpleNamespace(Icon=Icon, Menu=Menu, MenuItem=Item))
    controller.busy, controller.view = "", tray._View(RUNNING)
    controller.process = Process()
    return controller


@pytest.mark.parametrize("busy,answer", [("install", "update"), ("stop", "stopping"), ("quit", "stopping"),
                                         ("", "restarting")])
def test_the_app_answers_for_what_it_is_doing(app, busy, answer):
    app.busy, app.closing = busy, busy == "quit"
    app.last = ("restart", time.monotonic())  # a click on its own button a moment ago
    app._answer_dashboard()
    app._answer_dashboard()
    assert app.process.answers == [answer]
    assert app.commands.qsize() == (not busy) and (busy or app.commands.get_nowait() == ("restart", app.view))


def test_the_app_finishes_what_is_short_and_forgets_what_waited_too_long(app):
    app.busy = "check"
    app._answer_dashboard()
    assert not app.process.answers and app.commands.empty()
    app.busy = ""
    app._answer_dashboard()
    assert app.process.answers == ["restarting"] and app.busy == "restart"
    # A menu that was open for a minute: the dashboard has long said that nothing happened.
    app.busy, app.process = "", Process(waited=60)
    app.commands.get_nowait()
    app._answer_dashboard()
    assert app.process.answers == ["busy"] and app.commands.empty()
    assert tray._ASK_SECONDS + 1 < restarting.ANSWER_SECONDS


def test_a_yes_is_followed_by_a_restart_of_the_server_that_asked(app, isolated_home, monkeypatch):
    """The new server can ask before the worker has said that the last restart is done."""
    app.busy = "restart"
    app._answer_dashboard()
    assert not app.process.answers and app.commands.empty()
    app.busy = ""
    app._answer_dashboard()
    assert app.process.answers == ["restarting"] and app.commands.get_nowait() == ("restart", app.view)
    # The one that the restart under way stops had better be told before it is gone.
    process, said, pipe = tray_process.ProxyProcess(command=[]), [], io.BytesIO()
    old = SimpleNamespace(stdin=pipe, poll=lambda: None)
    monkeypatch.setattr(process, "_stop", lambda: said.append(pipe.getvalue()))
    monkeypatch.setattr(process, "start", lambda: said.append("start"))
    process._proc = old
    process._hear(old, b'{"restart": {"QWEN_DEBUG": [null, "1"]}}')
    process.restart()
    assert said == [restarting.reply("restarting"), "start"] and process._waiting == {"QWEN_DEBUG": (None, "1")}
    process.restart()
    assert said[2:] == said[:2]  # nobody asks: nothing more is written
    process._proc = None


def test_the_user_takes_over_with_stop(isolated_home):
    process = tray_process.ProxyProcess(command=[])
    process._waiting = {"QWEN_PORT": ("1", "2")}
    process.stop()
    assert process._waiting == {}


def test_quitting_ends_the_way_back(monkeypatch):
    process = tray_process.ProxyProcess(command=[])
    starts = []

    def failed(attempt):
        starts.append(attempt)
        process._status = tray_process.ProxyStatus("error", "")

    monkeypatch.setattr(process, "_start", failed)
    undone = iter([restarting.PutBack([key], restarting.Failure(), "", "", []) for key in ("QWEN_PORT", "QWEN_DEBUG")])
    monkeypatch.setattr(restarting, "put_back", lambda *a: process.cancel() or next(undone))
    monkeypatch.setattr(restarting, "hand_back", lambda *a: pytest.fail("a start that was cancelled shows nothing"))
    process._waiting = {"QWEN_PORT": ("1", "2"), "QWEN_DEBUG": (None, "1")}
    process.start()
    assert len(starts) == 2 and all(a.cancelled.is_set() for a in starts) and process.status().state == "stopped"


@pytest.mark.parametrize("line", [b"SECRET\n", b"[]\n", b"{}\n", b'{"restart": "restarting"}\n', b'{"restart": {"SECRET": ["1", "2"]}}\n',
                                  b'{"restart": {"QWEN_PORT": "1"}}\n', b'{"restart": {"QWEN_PORT": ["1"]}}\n',
                                  b'{"restart": {"QWEN_PORT": [1, 2]}}\n', b'{"restart": {"QWEN_PORT": ["1\\nQWEN_HOST=0.0.0.0", "2"]}}\n',
                                  b"[" * 100_000])
def test_the_app_ignores_what_is_no_request(line):
    assert restarting.request(line) is None
    assert restarting.request(b'{"restart": {"QWEN_PORT": [null, "2"]}}\n') == {"QWEN_PORT": (None, "2")}


# ---------------------------------------------------------------------------
# The server: asking


async def test_all_who_ask_at_once_share_one_answer_and_no_answer_is_no_end(monkeypatch):
    monkeypatch.setattr(restarting, "ANSWER_SECONDS", 0.3)
    read, write = os.pipe()
    app = restarting.APP
    with os.fdopen(read, "rb") as lines:
        app.listen(os.fdopen(write, "wb"))
        assert await asyncio.gather(app.restart({}), app.restart({})) == [None, None] and not app.restarting
        asking = [asyncio.ensure_future(app.restart({"QWEN_PORT": (None, "ü")})) for _ in range(3)]
        first, second = [await asyncio.to_thread(lines.readline) for _ in range(2)]
        assert restarting.request(first) == {} and restarting.request(second) == {"QWEN_PORT": (None, "ü")}
        for line in (b"SECRET", b'{"restart": "SECRET"}', restarting.reply("restarting"), restarting.reply("busy")):
            app.hear(line)
        assert [await a for a in asking] == ["restarting"] * 3 and app.restarting
        assert await app.restart({}) == "restarting"
        monkeypatch.setattr(restarting, "_ACCEPTED_SECONDS", 0)  # it still runs: the app did not do it after all
        assert not app.restarting and await app.restart({}) is None
        assert restarting.request(await asyncio.to_thread(lines.readline)) == {}
    assert await app.restart({}) is None and app.gone and not app.listens


@pytest.mark.parametrize("answer", ["update", "stopping", "busy", None])
def test_a_refusal_is_a_409_with_its_own_sentence(monkeypatch, answer):
    async def restart(self, waiting):
        return answer

    monkeypatch.setattr(restarting.App, "restart", restart)
    monkeypatch.setattr(restarting.App, "listens", True)
    with serve() as http:
        refused = http.post(CONTROL + "/restart", headers=token_of(http), json={"id": http.get(CONTROL).json()["id"]})
        old = http.post(CONTROL + "/restart", headers=token_of(http), json={})
    error = refused.json()["error"]
    assert refused.status_code == 409 and error["code"] == (answer or "no_answer")
    assert error["message"] == control_api._NOT_NOW[error["code"]]
    assert old.status_code == 409 and old.json()["error"]["code"] == "other_start"


def test_without_an_app_the_page_is_told_why(monkeypatch):
    with serve() as http:
        assert http.get(CONTROL).json()["restart"]["reason"] == "no_app"
        ending.arm(True)
        try:
            state = http.get(CONTROL).json()["restart"]
            refused = http.post(CONTROL + "/restart", headers=token_of(http), json={})
        finally:
            ending.arm(False)
    assert (state["possible"], state["reason"]) == (False, "terminal") and "started with a command" in state["message"]
    assert refused.status_code == 409 and refused.json()["error"]["message"] == state["message"]


def test_who_may_restart_is_one_rule(monkeypatch):
    monkeypatch.setattr(restarting.App, "listens", True)
    restarting._note([{"key": "QWEN_PORT", "refused": "1", "back": None, "why": "x", "at": "y"}])
    proxied = {"X-Forwarded-For": "203.0.113.5"}
    with serve() as http:
        headers = token_of(http)
        assert http.get(CONTROL).json()["restart"]["possible"]
        state = http.get(CONTROL, headers=proxied).json()
        assert state["restart"]["reason"] == "not_allowed" and state["after"] is None
        for path in ("/restart", "/put-back/seen"):
            refused = http.post(CONTROL + path, headers={**headers, **proxied}, json={"id": state["id"]})
            assert refused.status_code == 403 and refused.json()["error"]["code"] == "not_allowed"
            assert http.post(CONTROL + path, headers={"Sec-Fetch-Site": "same-origin"}, json={}).status_code == 403
        monkeypatch.setattr(control_api, "may_restart", lambda request: False)
        assert http.get(CONTROL).json()["restart"]["reason"] == "not_allowed"
        assert http.post(CONTROL + "/put-back/seen", headers=headers, json={}).status_code == 403
    assert len(restarting.notes()) == 1


def test_waiting_is_what_the_settings_page_calls_pending(monkeypatch):
    monkeypatch.setenv("QWEN_PROJECT", "from-env")
    path = config(QWEN_PROJECT="mine", QWEN_DEBUG="0")
    with serve(load_settings()) as http:
        settings_store.set_value("QWEN_PROXY_ROTATE", "0", path=path)  # in a terminal: a restart brings this one too
        settings_store.set_value("QWEN_DEBUG", "1", path=path)
        settings_store.set_value("QWEN_API_KEY", "sk-other-secret-9876543210", path=path)
        rows = [r for g in http.get("/ui/api/settings").json()["groups"] for r in g["settings"]]
        response = http.get(CONTROL)
    waiting = {r["key"]: r["pending"] for r in response.json()["waiting"]}
    assert waiting == {r["key"]: r["pending"] for r in rows if r["pending"] is not None and not r["overridden"]}
    assert waiting == {"QWEN_PROXY_ROTATE": "0", "QWEN_DEBUG": "1", "QWEN_API_KEY": "set"} and "secret" not in response.text.replace(
        '"secret":', "")


TUNNEL = "10.77.0.5/24"


@pytest.mark.parametrize("saved,peer,url,says", [
    ({}, False, "http://localhost:8090/ui", None),
    ({"QWEN_PORT": "9000"}, False, "http://localhost:9000/ui", "localhost:9000"),
    ({"QWEN_PORT": "nonsense"}, False, "http://localhost:8090/ui", None),  # it is put back
    ({"QWEN_PORT": "0"}, False, None, "new port"),
    ({"QWEN_HOST": "::1"}, False, "http://[::1]:8090/ui", "[::1]"),
    ({"QWEN_PROXY_UI": "0"}, False, None, "switch the dashboard off"),
    ({"QWEN_PORT": "9000"}, True, "http://10.77.0.5:9000/ui", "10.77.0.5:9000"),
    ({"QWEN_PROXY_WIREGUARD": "10.77.0.9/24"}, True, "http://10.77.0.9:8090/ui", "10.77.0.9"),
    ({"QWEN_PROXY_WIREGUARD": "nonsense"}, True, "http://10.77.0.5:8090/ui", None),
    ({"QWEN_PROXY_WIREGUARD": ""}, True, None, "WireGuard address off"),
    ({"QWEN_PROXY_WIREGUARD": ""}, False, "http://localhost:8090/ui", None),
])
def test_the_page_is_told_where_it_goes_on(saved, peer, url, says):
    from starlette.requests import Request

    path = config(QWEN_PROXY_WIREGUARD=TUNNEL)
    running = load_settings()
    settings.set_settings(running)
    for key, value in saved.items():
        settings_store._rewrite(path, {key: value})
    host = "10.77.0.5" if peer else "localhost"
    request = Request({"type": "http", "method": "GET", "scheme": "http", "path": CONTROL, "query_string": b"",
                       "headers": [(b"host", f"{host}:8090".encode())], "server": (host if peer else "127.0.0.1", 8090),
                       "client": ("10.77.0.2" if peer else "127.0.0.1", 5000)})
    after = control_api._after(request, running, control_api._waiting(running))
    assert after["url"] == url and after["moves"] == (says is not None)
    assert (says in after["message"]) if says else after["message"] is None


def test_a_port_that_the_system_picks_has_no_next_address(monkeypatch):
    monkeypatch.setenv("QWEN_PORT", "0")  # as the app passes it on
    with serve(Settings(port=8090, sources={"QWEN_PORT": "env"})) as http:
        after = http.get(CONTROL).json()["after"]
    assert after["url"] is None and "new port" in after["message"]


def test_a_sign_in_that_a_restart_would_end_is_named(monkeypatch):
    from qwen_proxy.code.login_flow import LOGIN
    from qwen_proxy.signin import SIGNINS, SignIn

    work, done = SignIn("work"), SignIn("done")
    work.task = done.task = SimpleNamespace(done=lambda: True)  # nothing for the shutdown to end
    done.end()
    monkeypatch.setattr(SIGNINS, "_all", {"a": work, "b": done})
    with serve() as http:
        assert http.get(CONTROL).json()["signing_in"] == ["work"]
        monkeypatch.setattr(LOGIN, "_state", "pending")
        assert http.get(CONTROL).json()["signing_in"] == ["Qwen Code", "work"]
        assert http.get(CONTROL, headers={"X-Forwarded-For": "203.0.113.5"}).json()["signing_in"] == []
        assert http.post(CONTROL + "/put-back/seen", headers=token_of(http), json={}).json()["signing_in"] == ["Qwen Code", "work"]
        monkeypatch.setattr(LOGIN, "_state", "ok")
        work.end("cancelled")
        assert http.get(CONTROL).json()["signing_in"] == []


async def test_running_requests_are_counted(monkeypatch):
    seen, go = [], asyncio.Event()

    async def app(scope, receive, send):
        seen.append(eventlog.REQUESTS.running)
        await go.wait()
        if scope["path"] == "/v1/bad":
            raise RuntimeError

    async def send(message):
        pass

    recorder = eventlog.RequestRecorder(app)
    calls = [asyncio.ensure_future(recorder({"type": "http", "path": path}, None, send))
             for path in ("/v1/chat/completions", "/v1/bad", "/ui/api/control")]
    await asyncio.sleep(0)
    assert seen == [1, 2, 2]
    calls[0].cancel()
    go.set()
    await asyncio.gather(*calls, return_exceptions=True)
    assert eventlog.REQUESTS.running == 0


# ---------------------------------------------------------------------------
# config.env and the note


def test_a_failed_write_keeps_the_note_of_before(monkeypatch):
    config(QWEN_PORT="9000")
    old = [{"key": "QWEN_DEBUG", "refused": "1", "back": None, "why": "x", "at": "y"}]
    restarting._note(old)
    write = settings_store._write_atomic

    def denied(path, text):
        if path == settings.config_file_path():
            raise PermissionError
        write(path, text)

    monkeypatch.setattr(settings_store, "_write_atomic", denied)
    with pytest.raises(PermissionError):
        restarting.put_back({"QWEN_PORT": ("8090", "9000")}, restarting.failure("port", port=9000))
    assert restarting.notes() == old
    process = tray_process.ProxyProcess(command=[])
    process._waiting, process._status = {"QWEN_PORT": ("8090", "9000")}, tray_process.ProxyStatus("error", "")
    assert process._put_back() is False


@pytest.mark.parametrize("text", ["", "{", "{}", "[1]", '[{"key": ["QWEN_PORT"], "refused": "1", "back": "2", "why": "x", "at": "y"}]',
                                  '[{"key": "SECRET", "refused": "1", "back": "2", "why": "x", "at": "y"}]',
                                  '[{"key": "QWEN_PORT", "refused": 1, "back": "2", "why": "x", "at": "y"}]'])
def test_a_damaged_note_is_none(text):
    settings.config_dir().mkdir(exist_ok=True)
    restarting._notes_path().write_text(text)
    with serve() as http:
        assert http.get(CONTROL).json()["put_back"] == []


def test_every_failure_of_the_worker_has_a_cause_to_put_back():
    fields = dict(port=1, address="10.0.0.1", key="QWEN_DEBUG", name="x", type="x")
    for kind in tray_process._FAILURES:
        failed = restarting.failure(kind, **fields)
        assert failed.why and "{" not in failed.why
    keys = {kind: restarting.failure(kind, **fields).keys for kind in restarting._FAILED}
    assert keys["tunnel"] == {"QWEN_PROXY_WIREGUARD"} and keys["setting"] == {"QWEN_DEBUG"}
    assert "QWEN_PORT" in keys["port"] & keys["wireguard_port"] & keys["permission"] & keys["external"]
    assert not keys["package"] and not keys["launch"]  # no setting's fault
    assert keys["crash"] is keys["crash_logged"] is keys["timeout"] is keys["exit"] is None


@pytest.mark.parametrize("key,value,blamed", [
    ("QWEN_HOST", "SECRET.invalid", "QWEN_HOST"), ("QWEN_PORT", "99999", "QWEN_PORT"), ("QWEN_PROXY_REFUSAL_RETRIES", "x", None),
    ("QWEN_BROWSER", "SECRET", "QWEN_BROWSER"), ("QWEN_PROXY_WIREGUARD", "SECRET", "QWEN_PROXY_WIREGUARD"),
    ("QWEN_PROXY_WIREGUARD", "10.254.253.252/24", None),  # the server waits for the first address there is
])
def test_a_value_nobody_can_use_is_put_back(key, value, blamed):
    """As edited by hand; the page refuses most of these. Without a desktop: the same controller."""
    Path(".env").touch()
    port = free_port()
    path = config(QWEN_PORT=port)
    process = tray_process.ProxyProcess(command=[*WORKER, "-m", "qwen_proxy.tray_worker"])
    try:
        process.start()
        assert process.status().state == "running"
        before = settings_store.stored_values(path)
        settings_store._rewrite(path, {key: value, "QWEN_DEBUG": "1"})
        page = Page(port)
        with ThreadPoolExecutor(1) as pool:
            answer = pool.submit(page.restart)
            deadline = time.monotonic() + 10
            while process.asked() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            process.answer(restarting.RESTARTING)
            assert answer.result().status_code == 202
        process.restart()
        assert process.status().state == "running"
    finally:
        process.close()
    assert [n["key"] for n in restarting.notes()] == ([blamed] if blamed else [])
    if blamed:
        assert settings_store.stored_values(path) == {**before, "QWEN_DEBUG": "1"}  # which is not to blame


# ---------------------------------------------------------------------------
# Which settings wait


@pytest.mark.parametrize("here,back", [
    ({"10.77.0.5"}, True), (set(), False), ({"10.77.0.5", "10.77.0.9"}, False), ({"10.77.0.9"}, False)])
@pytest.mark.parametrize("by_the_page", [True, False])
def test_a_new_tunnel_address_does_not_cut_the_phone_off(monkeypatch, here, back, by_the_page):
    """The one before is there and the new one is not: it goes back. Otherwise the server waits for the new one."""
    key, old, new = "QWEN_PROXY_WIREGUARD", "10.77.0.5/24", "10.77.0.9/24"
    path = config(QWEN_PORT="0", QWEN_PROXY_WIREGUARD=new)
    launched = []
    monkeypatch.setattr(tray_process, "_available", lambda host, port: host in here)

    def launch(command, **options):
        launched.append(settings_store.stored_values(path)[key])
        raise OSError

    monkeypatch.setattr(tray_process.subprocess, "Popen", launch)
    process = tray_process.ProxyProcess(command=[])
    if by_the_page:
        process._waiting = {key: (old, new)}
    else:
        process._worked = restarting.Saved({**restarting.saved().values, key: old}, {})
    process.start()
    assert launched == [old if back else new]
    why = "This computer does not have the WireGuard address 10.77.0.9 now."
    assert [(n["refused"], n["back"], n["why"]) for n in restarting.notes()] == ([(new, old, why)] if back else [])


def test_a_restart_is_asked_for_exactly_when_a_change_needs_one():
    """Of a locked setting only config.env can be changed, which the running server does not read again. One that the page may
    change it takes over at once, unless it is read at the start only."""
    from qwen_proxy.server import dashboard

    path = config()
    rows = lambda http: {r["key"]: r for g in http.get("/ui/api/settings").json()["groups"] for r in g["settings"]}  # noqa: E731
    with serve(load_settings()) as http:
        settings_store.set_value("QWEN_PROXY_ALLOW_API_RESET", "1", path=path)
        settings_store.set_value("QWEN_PROXY_URL", "http://127.0.0.1:1", path=path)  # nothing reads it: nothing waits
        shown = rows(http)
        assert shown["QWEN_PROXY_ALLOW_API_RESET"]["pending"] == "1" and not get_settings().allow_api_reset
        assert {key for key, row in shown.items() if row["restart"]} == (dashboard._RESTART | dashboard.LOCKED) - {"QWEN_PROXY_URL"}
        assert not shown["QWEN_PROXY_MCP_LOG_LEVEL"]["restart"]  # nothing reads it
        assert [row["key"] for row in http.get(CONTROL).json()["waiting"]] == ["QWEN_PROXY_ALLOW_API_RESET"]
        saved = http.post("/ui/api/settings", headers=token_of(http), json={"key": "QWEN_PROXY_NTFY_TARGET", "value": "jump"}).json()
        assert saved["applied"] and get_settings().ntfy_target == "jump"
