"""Real pipes and OS locks, but only a synthetic worker and loopback HTTP servers."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from qwen_proxy import settings, tray_process as tray


@pytest.fixture(autouse=True)
def local(monkeypatch):
    Path(".env").touch()
    monkeypatch.setenv("QWEN_HOST", "127.0.0.1")
    monkeypatch.setenv("QWEN_PORT", "0")
    monkeypatch.setenv("QWEN_PROXY_UI", "1")
    monkeypatch.delenv("MODE", raising=False)
    monkeypatch.setattr(tray, "_STOP_TIMEOUT", 2.0)
    monkeypatch.setattr(tray, "_CHECK_INTERVAL", 0.1)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(controller, state):
    deadline = time.monotonic() + 5
    while controller.status().state != state and time.monotonic() < deadline:
        time.sleep(0.02)
    assert controller.status().state == state


def test_single_instance_across_processes_and_after_exit(isolated_home):
    assert settings.config_dir().parent == isolated_home
    code = """
import os
from qwen_proxy.tray_process import single_instance
with single_instance() as acquired:
    os._exit(0 if acquired else 3)
"""

    def try_lock():
        return subprocess.run([sys.executable, "-I", "-c", code], timeout=10).returncode

    with tray.single_instance() as first:
        assert first is True
        with tray.single_instance() as second:
            assert second is False
        assert try_lock() == 3
    assert try_lock() == 0
    with tray.single_instance() as again:
        assert again is True


def test_default_command_and_launch_failure(monkeypatch):
    calls = []

    def unavailable(command, **kwargs):
        calls.append((command, kwargs))
        raise OSError("SECRET")

    monkeypatch.setattr(subprocess, "Popen", unavailable)
    controller = tray.ProxyProcess()
    controller.start()
    status = controller.status()
    assert status.state == "error" and not status.url and "SECRET" not in status.message
    (command, options), = calls
    python = Path(sys.executable)
    if sys.platform == "win32":
        python = python.with_name("pythonw.exe")
        assert options["creationflags"] & subprocess.CREATE_NO_WINDOW
    else:
        assert options["start_new_session"]
    assert command == [str(python), "-I", "-u", "-m", "qwen_proxy.tray_worker"]
    assert options["stdin"] == options["stdout"] == subprocess.PIPE
    assert options["stderr"] == subprocess.DEVNULL


_HELPER = r'''
import json, os, signal, socket, sys, time
from pathlib import Path

if not sys.flags.isolated:
    raise SystemExit(1)
with open("events", "a") as f:
    print("start", file=f)
mode = os.environ.get("MODE")
if mode == "hang":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print('{"port":', end='')
    time.sleep(12)
if mode == "eof":
    os._exit(1)
if mode == "reply":
    print(os.environ["REPLY"])
else:
    sock = socket.socket()
    sock.bind(("127.0.0.1", int(os.environ["QWEN_PORT"])))
    sock.listen()
    port = sock.getsockname()[1]
    Path("actual").write_text(str(port))
    from qwen_proxy.settings import load_settings
    config = load_settings()
    print(json.dumps({"port": port, "ui": config.ui, "wireguard": config.wireguard}))
if mode == "crash":
    while not Path("crash").exists():
        time.sleep(0.01)
    os._exit(4)
if mode == "stuck":
    time.sleep(12)
assert sys.stdin.buffer.readline() in (b"", b"stop\n")
time.sleep(0.06)
with open("events", "a") as f:
    print("stop", file=f)
'''


@pytest.fixture
def controller():
    command = tray._command()[:3] + ["-c", _HELPER]
    server = tray.ProxyProcess(command=command)
    try:
        yield server
    finally:
        server.close()


def events():
    return Path("events").read_text().splitlines()


def test_start_restart_reloads_saved_settings_and_close_is_final(controller, monkeypatch):
    config = settings.config_file_path()
    config.parent.mkdir(exist_ok=True)
    config.write_text("QWEN_PORT=0\nQWEN_PROXY_UI=1\n")
    monkeypatch.delenv("QWEN_PROXY_UI")
    monkeypatch.delenv("QWEN_PORT")
    monkeypatch.setenv("QWEN_PUBLIC_URL", "https://SECRET.invalid")
    monkeypatch.setenv("QWEN_PROXY_WIREGUARD", "10.70.0.5/24")
    assert controller.status().state == "stopped" and controller.status().url is None
    controller.start()
    started = controller.status()
    assert started.state == "running"
    assert started.url == f"http://127.0.0.1:{Path('actual').read_text()}/ui"
    with pytest.raises(FrozenInstanceError):
        started.message = "changed"
    controller.start()
    assert controller.status() == started and events() == ["start"]
    port = free_port()
    config.write_text(f"QWEN_PORT={port}\nQWEN_PROXY_UI=0\n")
    controller.restart()
    assert events() == ["start", "stop", "start"]
    assert Path("actual").read_text() == str(port)
    assert controller.status().state == "running" and controller.status().url is None
    controller.close()
    controller.restart()
    controller.start()
    assert controller.status().state == "stopped"
    assert events() == ["start", "stop"] * 2


def test_crash_recovery_and_repeated_stop(controller, monkeypatch):
    monkeypatch.setenv("MODE", "crash")
    controller.start()
    assert controller.status().state == "running"
    Path("crash").touch()
    wait_for(controller, "error")
    assert controller.status().url is None
    monkeypatch.delenv("MODE")
    controller.start()
    assert controller.status().state == "running"
    controller.stop()
    controller.stop()
    assert controller.status().state == "stopped"
    assert events() == ["start", "start", "stop"]


@pytest.mark.parametrize("mode", ["hang", "eof", "stuck"])
def test_dead_or_stuck_worker_is_reaped(controller, monkeypatch, mode):
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setattr(tray, "_STOP_TIMEOUT", 0.25)
    monkeypatch.setattr(tray, "_KILL_TIMEOUT", 0.5)
    if mode == "hang":
        monkeypatch.setattr(tray, "_START_TIMEOUT", 1.0)
    before = time.monotonic()
    controller.start()
    if mode == "stuck":
        assert controller.status().state == "running"
        port = int(Path("actual").read_text())
        child = controller._proc
        controller.stop()
        assert child.poll() is not None and controller.status().state == "stopped"
        if sys.platform == "win32":  # Socket release can lag TerminateProcess (WinError 10048).
            deadline = time.monotonic() + 1
            while not tray._available("127.0.0.1", port) and time.monotonic() < deadline:
                time.sleep(0.02)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    else:
        assert controller.status().state == "error" and controller.status().url is None
        if mode == "hang":
            assert "timed out" in controller.status().message
    assert time.monotonic() - before < 6
    assert controller._proc is None
    monkeypatch.delenv("MODE")
    controller.start()
    assert controller.status().state == "running"


@pytest.mark.parametrize("reply", [
    "SECRET", '{"error":"SECRET"}', '{"port":12345}',
    *(f'{{"port":{port},"ui":true,"wireguard":""}}' for port in ('true', '-1', '0', '65536', '"12345"')),
    '{"port":12345,"ui":1,"wireguard":""}', '{"port":12345,"ui":false,"wireguard":null}',
    '{"port":12345,"ui":true,"wireguard":"https://SECRET.invalid"}',
    '{"port":12345,"ui":true,"wireguard":"8.8.8.8/24"}',
    '{"port":12345,"ui":true,"wireguard":"","url":"http://SECRET.invalid"}',
    '{"port":12345,"ui":true,"wireguard":"","host":"SECRET"}',
    ' ' * 1024 + '{"port":12345,"ui":true,"wireguard":""}',
    '{"port":0,"port":12345,"ui":true,"wireguard":""}',
    '{"port":12345,"ui":true,"ui":false,"wireguard":""}',
])
def test_bad_handshake_is_safe_and_stops_child(controller, monkeypatch, reply):
    monkeypatch.setenv("MODE", "reply")
    monkeypatch.setenv("REPLY", reply)
    controller.start()
    status = controller.status()
    assert status.state == "error" and status.url is None and "SECRET" not in status.message
    assert events() == ["start", "stop"]


def test_unconfirmed_shutdown_cannot_launch_second_child(controller, monkeypatch):
    controller.start()
    with monkeypatch.context() as patch:
        patch.setattr(tray, "_shutdown", lambda proc: False)
        controller.restart()
        controller.start()
        assert controller.status() == tray.ProxyStatus("stop_failed", "Server did not stop")
        assert events() == ["start"]
    controller.stop()
    assert controller.status().state == "stopped"
    assert events() == ["start", "stop"]


def test_fixed_port_cannot_move(controller, monkeypatch):
    port = free_port()
    monkeypatch.setenv("QWEN_PORT", str(port))
    monkeypatch.setenv("MODE", "reply")
    monkeypatch.setenv("REPLY", '{"port":%d,"ui":true,"wireguard":""}' % (port - 1))
    controller.start()
    assert controller.status().state == "error" and controller.status().url is None
    assert events() == ["start", "stop"]


@pytest.mark.parametrize("key,value", [
    ("QWEN_HOST", "SECRET.invalid"), ("QWEN_HOST", "0.0.0.0"), ("QWEN_HOST", "::1%SECRET"),
    ("QWEN_PORT", "SECRET"), ("QWEN_PORT", "-1"), ("QWEN_PORT", "65536"), ("QWEN_PROXY_UI", "SECRET"),
])
def test_invalid_config_does_not_probe_or_launch(controller, monkeypatch, key, value):
    monkeypatch.setenv("QWEN_PORT", str(free_port()))
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(tray, "_available", lambda *a: pytest.fail("unexpected port check"))
    controller.start()
    status = controller.status()
    assert status.state == "error" and status.url is None and "SECRET" not in status.message
    assert not Path("events").exists()


@contextmanager
def listener(body=b'{"service":"qwen-proxy"}', *, redirect=None, ui_status=200):
    requests = []
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers))
            if self.path == "/ui":
                if ui_status is None:
                    done.wait(3)
                    return
                self.send_response(ui_status)
                if ui_status == 302:
                    self.send_header("Location", "/redirected")
                # Don't send the body: the tray must decide from the headers alone.
                self.send_header("Content-Length", "1")
                self.end_headers()
                return
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", redirect)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            done.set()
            server.shutdown()
            thread.join(timeout=2)


def test_external_uses_direct_health_never_owns_and_recovers(controller, monkeypatch):
    monkeypatch.setenv("QWEN_HOST", "localhost")
    monkeypatch.setenv("QWEN_PROXY_WIREGUARD", "10.70.0.5/24")
    monkeypatch.setenv("QWEN_PUBLIC_URL", "https://SECRET.invalid")
    monkeypatch.setenv("QWEN_API_KEY", "SECRET")
    with listener() as (proxy, forwarded), listener() as (port, requests):
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy}")
        monkeypatch.setenv("no_proxy", "")
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        status = controller.status()
        assert status.state == "external" and status.url == f"http://127.0.0.1:{port}/ui"
        controller.stop()
        controller.restart()
        assert controller.status() == status
        assert [path for path, _ in requests[:2]] == ["/health", "/ui"] and not forwarded
        for path, headers in requests:
            assert path in ("/health", "/ui") and "SECRET" not in str(headers)
        assert not Path("events").exists()
    wait_for(controller, "stopped")
    assert controller.status().url is None
    controller.start()
    assert controller.status().state == "running"
    assert controller.status().url == f"http://127.0.0.1:{port}/ui"


@pytest.mark.parametrize("recheck", ["watch", "restart"])
def test_external_health_loss_waits_for_original_port(controller, monkeypatch, recheck):
    if recheck == "restart":
        monkeypatch.setattr(tray, "_CHECK_INTERVAL", 30)
    with listener() as (port, _):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        confirmed = controller.status()
        assert confirmed.state == "external" and confirmed.url
        monkeypatch.setenv("QWEN_PORT", "0")  # A settings edit must not let us launch a second server.
        failed = threading.Event()

        async def unavailable(origin):
            failed.set()
            return None

        with monkeypatch.context() as patch:
            patch.setattr(tray, "_health", unavailable)
            if recheck == "restart":
                controller.restart()
            assert failed.wait(2)
            assert not Path("events").exists()
            wait_for(controller, "unconfirmed")
            status = controller.status()
            assert status.url is status.origin is None and not status.wireguard
            controller.stop()
            controller.start()
            controller.restart()
            assert controller.status() == status and controller._proc is None
            assert not Path("events").exists()
        if recheck == "restart":
            controller.start()
        wait_for(controller, "external")
        assert controller.status() == confirmed
    if recheck == "restart":
        controller.start()
        assert controller.status().state == "running" and events() == ["start"]
    else:
        wait_for(controller, "stopped")


def test_status_does_not_block_on_external_probe(controller, monkeypatch):
    with listener() as (port, _):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        checking = threading.Event()
        release = threading.Event()

        async def slow(origin):
            checking.set()
            release.wait(3)
            return tray.ProxyStatus("external", "Running outside the tray")

        monkeypatch.setattr(tray, "_health", slow)
        try:
            assert checking.wait(2)
            before = time.monotonic()
            assert controller.status().state == "external" and controller.status().url
            assert time.monotonic() - before < 0.25
            release.set()
            deadline = time.monotonic() + 2
            while controller.status().url and time.monotonic() < deadline:
                time.sleep(0.02)
            assert controller.status().state == "external" and controller.status().url is None
        finally:
            release.set()
            controller.close()


@pytest.mark.parametrize("ui_status", [200, 404, 302, None])
def test_external_ui_uses_server_not_settings_and_close_does_not_touch_it(controller, monkeypatch, ui_status):
    monkeypatch.setattr(tray, "_HEALTH_TIMEOUT", 0.3)
    monkeypatch.setattr(tray, "_CHECK_INTERVAL", 10)
    with listener(ui_status=ui_status) as (port, requests):
        monkeypatch.setenv("QWEN_PORT", str(port))
        monkeypatch.setenv("QWEN_PROXY_UI", "0" if ui_status == 200 else "1")
        before = time.monotonic()
        controller.start()
        assert time.monotonic() - before < 2
        status = controller.status()
        assert status.state == "external"
        assert status.url == (f"http://127.0.0.1:{port}/ui" if ui_status == 200 else None)
        assert [path for path, _ in requests] == ["/health", "/ui"]
        controller.close()
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
        assert not Path("events").exists()


@pytest.mark.parametrize("body", [b'{"status":"ok"}', b'SECRET', b'{"service":"other"}',
                                  b'{"service":"qwen-proxy"}' + b' ' * 65536])
def test_busy_port_is_not_a_proxy(controller, monkeypatch, body):
    with listener(body) as (port, requests):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        status = controller.status()
        assert status.state == "error" and status.url is None
        assert str(port) in status.message and "SECRET" not in status.message
        assert [path for path, _ in requests] == ["/health"] and not Path("events").exists()


def test_never_follow_health_redirect(controller, monkeypatch):
    with listener() as (other, redirected), listener(redirect=f"http://127.0.0.1:{other}/health") as (port, requests):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        assert controller.status().state == "error" and controller.status().url is None
        assert requests and not redirected and not Path("events").exists()


def test_unresponsive_port_is_not_free(controller, monkeypatch):
    monkeypatch.setattr(tray, "_HEALTH_TIMEOUT", 0.2)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        monkeypatch.setenv("QWEN_PORT", str(sock.getsockname()[1]))
        before = time.monotonic()
        controller.start()
        assert controller.status().state == "error" and time.monotonic() - before < 2
        assert not Path("events").exists()
