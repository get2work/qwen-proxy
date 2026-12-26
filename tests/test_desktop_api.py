"""The app controls: ASGI, both pipes and the tray thread. No sockets, OS login changes, GUI or installer."""

from __future__ import annotations

import asyncio
import io
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from qwen_proxy import restarting, settings, tray, tray_install, tray_process, tray_update, tray_worker
from qwen_proxy.server import eventlog
from test_dashboard_api import serve as dashboard, token_of
from test_restarting import CONTROL, serve
from test_tray_menu import RUNNING, STOPPED, Icon, Item, Menu
from test_tray_update import NEW, OLD, OTHER, SECRET, Mac

PATH = "/ui/api/desktop"


def test_unavailable_and_diagnostics(monkeypatch):
    app = restarting.App()
    monkeypatch.setattr(restarting, "APP", app)
    with serve() as http:
        response = http.get(PATH)
        assert response.status_code == 200
        state = response.json()
        assert not state["available"] and state["login"]["enabled"] is None and state["crash"] is None
        assert state["id"] == http.get(CONTROL).json()["id"]
        assert http.post(PATH + "/check", headers=token_of(http), json={"id": state["id"]}).status_code == 409
        app.started = True
        app.listen(io.BytesIO())  # A version that knows restart only.
        assert "again" in http.get(PATH).json()["message"]
        assert tray_worker._log(PermissionError(SECRET))
        crash = http.get(PATH).json()["crash"]
        assert crash["at"] and "access" in crash["message"]
        assert http.get(PATH, headers={"Via": "proxy"}).json()["crash"] is None
        log = settings.config_dir() / "tray-error.log"
        header = log.read_text().splitlines()[:3]
        log.write_text("\n".join([*header, SECRET, "  /private/a.py:8 in main"]))
        response = http.get(PATH)
        assert SECRET not in response.text and "private" not in response.text and "error" in response.json()["crash"]["message"]
        for bad in (SECRET, SECRET * 2000, "\n".join([SECRET + header[0], *header[1:], "OSError"])):
            log.write_text(bad)
            assert http.get(PATH).json()["crash"] is None


def pipe():
    read, write = os.pipe()
    return os.fdopen(read, "rb"), os.fdopen(write, "wb")


class Page:
    def __init__(self, monkeypatch, tmp_path):
        self.mac = Mac(tmp_path, monkeypatch)
        self.enabled = False
        self.changes = []
        self.process = process = tray_process.ProxyProcess(command=[])
        self.readers = []
        self.process.start = self.start
        self.process._stop = self.stop
        monkeypatch.setattr(tray_process, "ProxyProcess", lambda: process)
        monkeypatch.setattr(tray_install, "login_enabled", lambda: self.enabled)
        monkeypatch.setattr(tray_install, "set_login", self.change)
        monkeypatch.setattr(tray, "image", lambda mark: mark)
        monkeypatch.setattr(tray, "_POLL", 0.02)
        monkeypatch.setattr(restarting, "APP", restarting.App())
        self.tray = tray._Tray(SimpleNamespace(Icon=Icon, Menu=Menu, MenuItem=Item))
        self.tray.ready.set()
        self.settle()

    def change(self, enabled):
        self.changes.append((enabled, threading.current_thread()))
        self.enabled = enabled

    def start(self):
        proc = self.process._proc = SimpleNamespace(poll=lambda: None)
        self.process._status = RUNNING
        commands, proc.stdin = pipe()
        requests, self.out = pipe()
        app = restarting.APP = restarting.App()
        app.started = app.desktop = True
        app.listen(self.out)

        def read(lines, hear):
            with lines:
                for line in lines:
                    hear(line)

        for lines, hear in ((commands, app.hear), (requests, lambda line: self.process._hear(proc, line))):
            thread = threading.Thread(target=read, args=(lines, hear), daemon=True)
            self.readers.append(thread)
            thread.start()

    def stop(self):
        if self.mac.failure == "during stop":
            self.mac.checker.latest["sha"] = OTHER
        if self.process._proc:
            self.process._proc.stdin.close()
            self.out.close()
            self.process._proc = None
        self.process._status = STOPPED

    def pump(self, until):
        end = time.monotonic() + 30
        while not until():
            assert time.monotonic() < end, self.tray.busy
            self.tray.tick()
            assert self.tray.failure is None
            time.sleep(0.002)

    def settle(self):
        self.pump(lambda: not self.tray.busy or self.tray.icon.stopped)

    def request(self, method="GET", path=PATH, **kwargs):
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.http.request, method, path, **kwargs)
            self.pump(result.done)
            self.settle()
            response = result.result()
            assert SECRET not in response.text
            return response

    def post(self, action, **fields):
        return self.request("POST", PATH + "/" + action, headers=self.headers, json={"id": self.id, **fields})

    def offer(self):
        update = self.post("check").raise_for_status().json()["update"]
        offer = update["offer"]
        assert offer and offer["installed"] == OLD and offer["sha"] == NEW and offer["expires"] > time.time()
        return {"sha": NEW, "offer": offer["offer"], "confirm": True}

    def close(self):
        if self.tray.worker.is_alive():
            self.tray.commands.put(("shutdown", None))
        self.tray.worker.join(10)
        assert not self.tray.worker.is_alive()
        for thread in self.readers:
            thread.join(5)
            assert not thread.is_alive()


@pytest.fixture
def page(monkeypatch, tmp_path):
    page = Page(monkeypatch, tmp_path)
    try:
        with serve() as page.http:
            page.headers = token_of(page.http)
            page.id = page.http.get(CONTROL).json()["id"]
            yield page
    finally:
        page.close()


def test_only_the_page_on_this_computer_or_a_peer(page):
    proxied = {"X-Forwarded-For": "127.0.0.1"}
    for action in ("check", "install", "login"):
        for headers in ({}, {"Sec-Fetch-Site": "same-origin"}, {**page.headers, **proxied},
                        {**page.headers, "Sec-Fetch-Site": "cross-site"}):
            assert page.http.post(PATH + "/" + action, json={"id": page.id}, headers=headers).status_code == 403
        assert page.post(action, id="earlier").status_code == 409
    assert page.http.get(PATH, headers=proxied).json()["available"] is False
    assert not page.mac.asked and not page.changes
    origin = "http://10.77.0.5:8090"
    app = dashboard(settings.Settings(wireguard="10.77.0.5/24")).app
    with TestClient(app, base_url=origin, client=("10.77.0.3", 5000)) as peer:
        page.http = peer
        page.headers = {"X-QP-Token": token_of(peer)["X-QP-Token"]}
        assert page.post("check").status_code == 403
        page.headers["Origin"] = origin
        assert page.request().json()["available"]
        page.offer()
        assert not page.mac.commands


def test_desired_login_is_rechecked_and_used_once(page, monkeypatch):
    first = page.request().json()["login"]
    assert first["enabled"] is False and not page.mac.asked
    change = dict(enabled=True, revision=first["revision"])
    for wrong in ({"enabled": 1}, {"enabled": "1"}, {"path": SECRET}, {"revision": None}):
        assert page.post("login", **{**change, **wrong}).status_code == 400
    page.enabled = True
    assert page.post("login", **change).status_code == 409 and not page.changes
    page.enabled = False
    assert page.post("login", **change).status_code == 409
    change["revision"] = page.request().json()["login"]["revision"]
    now = page.post("login", **change).json()["login"]
    assert now["enabled"] and page.tray.view.login
    assert page.post("login", **change).status_code == 409
    assert not page.post("login", revision=now["revision"], enabled=False).json()["login"]["enabled"]
    assert page.changes == [(True, page.tray.worker), (False, page.tray.worker)]
    monkeypatch.setattr(tray_install, "set_login", Mock(side_effect=OSError(SECRET)))
    change["revision"] = page.request().json()["login"]["revision"]
    assert page.post("login", **change).status_code == 409
    monkeypatch.setattr(tray_install, "login_enabled", Mock(side_effect=OSError(SECRET)))
    assert page.request().json()["login"]["enabled"] is None


def test_confirm_the_exact_fresh_offer_then_relaunch(page):
    old = page.offer()
    current = page.offer()
    assert not page.mac.commands and old != current
    for wrong in ({"confirm": 1}, {"confirm": False}, {"command": SECRET}, {"sha": "HEAD"}):
        assert page.post("install", **{**current, **wrong}).status_code == 400
    assert page.post("install", **old).status_code == 409
    assert page.post("install", **{**current, "sha": OTHER}).status_code == 409
    assert not page.mac.commands
    result = page.post("install", **current)
    assert result.status_code == 202 and result.json()["id"] == page.id and "after" in result.json()
    assert page.tray.relaunch and page.tray.icon.stopped
    assert page.mac.events == [("verify", OLD), "pip", ("verify", NEW)]
    pip = page.mac.commands[1][0]
    assert "--no-deps" in pip and pip[-1].endswith("get2work/qwen-proxy.git@" + NEW)


@pytest.mark.parametrize("failure", ["preflight", "pip", "during stop", "wrong commit"])
def test_install_failure_does_not_relaunch_or_repeat(page, failure):
    first = page.process._proc
    offer = page.offer()
    page.mac.failure = failure
    assert page.post("install", **offer).status_code == 202
    assert not page.tray.relaunch and not page.tray.icon.stopped
    if failure == "wrong commit":
        assert page.process.status() == STOPPED  # Cannot verify either version.
        return
    assert (page.process._proc is first) == (failure == "preflight")
    status = page.request().json()["update"]
    assert status["offer"] is None and "failed" in status["message"]
    before = list(page.mac.commands)
    assert page.post("install", **offer).status_code == 409
    assert page.mac.commands == before


@pytest.mark.parametrize("reason", ["new check", "settings", "time", "restart", "diverged", "stopping"])
def test_no_install_after_a_change(page, reason, monkeypatch):
    offer = page.offer()
    if reason == "new check":
        page.mac.failure = "github"
        assert page.post("check").json()["update"]["offer"] is None
    elif reason == "settings":
        page.mac.config.update_repo = "other/repo"
    elif reason == "time":
        page.mac.checker.checked_at -= 301
    elif reason == "restart":
        old = page.process._proc
        assert page.request("POST", CONTROL + "/restart", headers=page.headers, json={"id": page.id}).status_code == 202
        assert page.process._proc is not old
    elif reason == "diverged":
        page.mac.checker.ahead = 1
    else:
        monkeypatch.setattr(eventlog, "stopping", lambda: True)
    assert page.post("install", **offer).status_code == 409
    assert not page.mac.commands


def test_no_action_left_in_a_menu_or_at_quit(page, monkeypatch):
    offer = page.offer()
    monkeypatch.setattr(restarting, "ANSWER_SECONDS", 0.1)
    path = PATH + "/install"
    assert page.http.post(path, headers=page.headers, json={"id": page.id, **offer}).status_code == 409
    assert page.process._desktop
    question = page.process._desktop[0]
    object.__setattr__(question, "at", time.monotonic() - 60)
    page.tray.tick()
    assert not page.tray.busy and not page.process._desktop
    page.process._desktop.append(question)
    page.tray.submit("quit")
    page.settle()
    assert not page.tray.relaunch and page.tray.icon.stopped and not page.mac.commands


def test_second_install_and_quit_cannot_overtake_verification(page, monkeypatch):
    offer = page.offer()
    release, entered = threading.Event(), threading.Event()
    install = tray_update.install

    def wait(*args):
        entered.set()
        assert release.wait(30)
        install(*args)

    monkeypatch.setattr(tray_update, "install", wait)
    try:
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(page.http.post, PATH + "/install", headers=page.headers, json={"id": page.id, **offer})
            page.pump(first.done)
            assert first.result().status_code == 202 and entered.wait(5)
        page.tray.submit("quit")
        assert page.tray.busy == "install" and not page.tray.closing
        monkeypatch.setattr(restarting, "ANSWER_SECONDS", 0.1)
        assert page.http.post(PATH + "/install", headers=page.headers, json={"id": page.id, **offer}).status_code == 409
    finally:
        release.set()
    page.settle()
    assert page.tray.relaunch and page.mac.events.count("pip") == 1


async def test_late_answers_and_a_cancelled_client(monkeypatch):
    app = restarting.App()
    pipe = io.BytesIO()
    app.listen(pipe)
    monkeypatch.setattr(restarting, "ANSWER_SECONDS", 0.1)
    assert await app.command("status", {}) is None
    first = json.loads(pipe.getvalue())
    task = asyncio.create_task(app.command("check", {}))
    while len(pipe.getvalue().splitlines()) < 2:
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    app.hear(json.dumps({"tag": first["tag"], "result": {"accepted": True}}).encode())
    await asyncio.sleep(0)
    assert await app.restart({}) == "busy" and await app.command("check", {}) == {"error": "busy"}
    app.hear(json.dumps({"tag": json.loads(pipe.getvalue().splitlines()[1])["tag"], "result": {"ok": True}}).encode())
    assert await asyncio.wait_for(app._command, 2) == {"ok": True}
