"""Real pipes and OS locks, but only a synthetic worker and loopback HTTP servers."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, fields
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
    assert status == tray.ProxyStatus("error", "Cannot launch Python (OSError). Reinstall Qwen Proxy.")
    (command, options), = calls
    python = Path(sys.executable)
    if sys.platform == "win32":
        python = python.with_name("pythonw.exe")
        assert options["creationflags"] & subprocess.CREATE_NO_WINDOW
    else:
        assert options["start_new_session"]
    assert command == [str(python), "-I", "-u", "-m", "qwen_proxy.tray_worker", "--app", "--desktop", "QWEN_HOST=env"]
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
if mode in ("reply", "linger"):
    # One write: print() makes two, and a reader that leaves after 1025 bytes would break the second.
    sys.stdout.write(os.environ["REPLY"] + "\n")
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
if mode in ("stuck", "linger"):
    Path("lingering").touch()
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
    before = time.monotonic()
    with monkeypatch.context() as patch:
        if mode == "hang":
            patch.setattr(tray, "_START_TIMEOUT", 1.0)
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
        message = ("Server startup timed out. Choose Start to try again." if mode == "hang" else
                   "Server exited with code 1. Run qwen-proxy serve in a terminal.")
        assert controller.status() == tray.ProxyStatus("error", message, retry=mode == "hang")
    assert time.monotonic() - before < 6
    assert controller._proc is None
    monkeypatch.delenv("MODE")
    controller.start()
    assert controller.status().state == "running"


def test_retry_is_the_last_field_and_off_by_default():
    assert [field.name for field in fields(tray.ProxyStatus)] == ["state", "message", "url", "origin", "wireguard", "retry"]
    assert tray.ProxyStatus("error", "").retry is False


@pytest.mark.parametrize("reply,message,retry", [
    ('{"error":"port","port":65535}', "Port 65535 is in use. Quit the other app or change QWEN_PORT.", True),
    ('{"error":"wireguard_port","port":65535}', "Port 65535 is in use on the WireGuard address. Change QWEN_PORT.", True),
    ('{"error":"tunnel","address":"192.168.100.200"}',
     "WireGuard address 192.168.100.200 is not available. Connect the tunnel.", True),
    ('{"error":"permission","port":65535}', "Permission denied for port 65535. Choose another QWEN_PORT.", False),
    ('{"error":"setting","key":"QWEN_PROXY_FALLBACK_MODELS"}',
     "QWEN_PROXY_FALLBACK_MODELS is invalid. Fix it, then choose Start.", False),
    ('{"error":"package","name":"fastapi"}', "Python package fastapi is missing. Reinstall Qwen Proxy.", False),
    ('{"error":"crash","type":"RuntimeError"}', "Startup failed (RuntimeError). Run qwen-proxy serve in a terminal.", False),
    ('{"error":"crash_logged","type":"RuntimeError"}',
     "Startup failed (RuntimeError). See ~/.qwen-proxy/tray-error.log", False),
])
def test_reported_failures_become_our_own_sentences(controller, monkeypatch, reply, message, retry):
    monkeypatch.setenv("MODE", "reply")
    monkeypatch.setenv("REPLY", reply)
    controller.start()
    assert controller.status() == tray.ProxyStatus("error", message, retry=retry)
    assert len(message) <= 72  # tray._line cuts the rest.
    assert events() == ["start", "stop"]


def test_reported_port_must_be_the_one_we_pinned(controller, monkeypatch):
    port = free_port()
    monkeypatch.setenv("QWEN_PORT", str(port))
    monkeypatch.setenv("MODE", "reply")
    monkeypatch.setenv("REPLY", '{"error":"port","port":%d}' % (port - 1))
    controller.start()
    assert controller.status() == tray.ProxyStatus("error", tray._FALLBACK)
    monkeypatch.setenv("REPLY", '{"error":"port","port":%d}' % port)
    controller.start()
    assert str(port) in controller.status().message and controller.status().retry


@pytest.mark.parametrize("mode", ["eof", "reply", "hang"])
def test_repeated_failures_leave_no_child_pipe_or_thread(controller, monkeypatch, mode):
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("REPLY", '{"error":"port","port":12345}')
    monkeypatch.setattr(tray, "_STOP_TIMEOUT", 0.25 if mode == "hang" else 2.0)
    monkeypatch.setattr(tray, "_KILL_TIMEOUT", 2.0)
    children = []
    popen = subprocess.Popen

    def launch(*args, **kwargs):
        assert all(child.poll() is not None for child in children)
        children.append(popen(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", launch)
    before = threading.active_count()
    with monkeypatch.context() as patch:
        if mode == "hang":
            patch.setattr(tray, "_START_TIMEOUT", 1.0)
        for _ in range(3):
            controller.start()
            assert controller.status().state == "error" and controller._proc is None
            if mode == "hang":
                assert controller.status().retry and "timed out" in controller.status().message
    assert len(children) == 3 and all(child.returncode is not None for child in children)
    deadline = time.monotonic() + 2  # The reader closes stdout itself, on EOF.
    while threading.active_count() > before and time.monotonic() < deadline:
        time.sleep(0.02)
    assert threading.active_count() == before
    assert all(child.stdin.closed and child.stdout.closed for child in children)
    monkeypatch.delenv("MODE")
    controller.start()
    assert controller.status().state == "running"


@pytest.mark.parametrize("reply", [
    "SECRET", '{"error":"SECRET"}', '{"port":12345}',
    '{"error":["port"],"port":12345}', '{"error":"port"}', '{"port":12345,"error":"port","url":"http://SECRET.invalid"}',
    *(f'{{"error":"port","port":{port}}}' for port in ('true', '0', '65536', '"SECRET"', '1.5')),
    '{"error":"port","error":"tunnel","port":12345}', '{"error":"port","port":12345,"port":12346}',
    *(f'{{"error":"tunnel","address":"{address}"}}' for address in ('SECRET.invalid', '8.8.8.8', '10.70.0.5/24', '')),
    '{"error":"tunnel","address":5}', '{"error":"setting","key":"SECRET"}', '{"error":"setting","key":["QWEN_PORT"]}',
    *(f'{{"error":"package","name":"{name}"}}' for name in ('https://SECRET.invalid', 'SECRET token', 'SECRET\\n', '', 'S' * 65)),
    '{"error":"crash","type":"RuntimeError: SECRET"}', '{"error":"crash_logged","type":null}',
    '{"error":"crash","type":"RuntimeError","message":"SECRET"}', '{"error":"port","port":12345}' + ' ' * 1024,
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
    assert status == tray.ProxyStatus("error", tray._FALLBACK) and len(status.message) <= 72
    assert events() == ["start", "stop"]


def test_unconfirmed_shutdown_cannot_launch_second_child(controller, monkeypatch):
    controller.start()
    with monkeypatch.context() as patch:
        patch.setattr(tray, "_shutdown", lambda *args: False)
        controller.restart()
        controller.start()
        assert controller.status() == tray.ProxyStatus("stop_failed", "Server did not stop")
        assert events() == ["start"]
    controller.stop()
    assert controller.status().state == "stopped"
    assert events() == ["start", "stop"]


@pytest.fixture
def children(monkeypatch):
    """Real children, and timeouts that only cancel() can beat."""
    monkeypatch.setattr(tray, "_START_TIMEOUT", 30.0)
    monkeypatch.setattr(tray, "_STOP_TIMEOUT", 15.0)
    monkeypatch.setattr(tray, "_KILL_TIMEOUT", 0.5)
    started = []
    popen = subprocess.Popen

    def launch(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", launch)
    return started


def cancelled(controller, children, monkeypatch, *, launched=1):
    """Nothing is left of the cancelled start, and the next one is not affected."""
    assert controller.status() == tray.ProxyStatus("stopped", "Stopped")
    assert controller._proc is None and len(children) == launched
    deadline = time.monotonic() + 2  # The reader closes stdout itself, on EOF.
    while not all(child.stdout.closed for child in children) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert all(child.returncode is not None and child.stdin.closed and child.stdout.closed for child in children)
    monkeypatch.delenv("MODE", raising=False)
    controller.start()
    assert controller.status().state == "running"


@pytest.mark.parametrize("mode,ready", [("hang", "events"), ("linger", "lingering")])
def test_cancel_ends_a_hanging_start(controller, children, monkeypatch, mode, ready):
    # linger: the child has reported a failure, and start() is already waiting for it to leave.
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("REPLY", '{"error":"port","port":12345}')
    thread = threading.Thread(target=controller.start)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not Path(ready).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        before = time.monotonic()
        controller.cancel()
        controller.cancel()
        assert time.monotonic() - before < 0.25
    finally:
        thread.join(timeout=20)
    assert time.monotonic() - before < 5
    cancelled(controller, children, monkeypatch)


def test_worker_itself_is_the_child_we_can_stop(controller, children):
    # A Windows venv redirector could be killed between starting Python and assigning it to its job.
    controller._command[-1] = r'''
import os, sys
from pathlib import Path
Path("worker").write_text(f"{os.getpid()}\n{sys.executable}\n{sys.prefix}", encoding="utf-8")
''' + _HELPER
    controller.start()
    assert controller.status().state == "running"
    pid, executable, prefix = Path("worker").read_text(encoding="utf-8").splitlines()
    assert Path(executable) == Path(tray._command()[0]) and Path(prefix) == Path(sys.prefix)
    assert int(pid) == children[0].pid


def test_reader_start_failure_closes_both_pipes(controller, children, monkeypatch):
    def unavailable(thread):
        raise RuntimeError("no thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", unavailable)
        controller.start()
    assert controller.status().state == "error" and controller._proc is None
    child, = children
    assert child.returncode is not None and child.stdin.closed and child.stdout.closed


def test_interrupted_start_stops_the_worker(controller, children, monkeypatch):
    ready = tray._ready

    def interrupted(*args):
        ready(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(tray, "_ready", interrupted)
    with pytest.raises(KeyboardInterrupt):
        controller.start()
    child, = children
    assert controller._proc is None and child.returncode is not None and child.stdin.closed


def test_cancel_during_the_preflight_launches_nothing(controller, children, monkeypatch):
    monkeypatch.setenv("QWEN_PORT", str(free_port()))
    with monkeypatch.context() as patch:
        patch.setattr(tray, "_available", lambda *a: controller.cancel() or True)
        controller.start()
    cancelled(controller, children, monkeypatch, launched=0)


@pytest.mark.parametrize("when", ["before", "after"])
def test_cancel_around_popen(controller, children, monkeypatch, when):
    monkeypatch.setenv("MODE", "hang")
    popen = subprocess.Popen

    def launch(*args, **kwargs):
        if when == "before":
            controller.cancel()
        child = popen(*args, **kwargs)
        if when == "after":
            controller.cancel()
        return child

    before = time.monotonic()
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", launch)
        controller.start()
    assert time.monotonic() - before < 5
    cancelled(controller, children, monkeypatch)


def test_cancel_just_as_the_child_is_ready(controller, children, monkeypatch):
    ready = tray._ready

    def late(*args):
        reply = ready(*args)
        controller.cancel()
        return reply

    with monkeypatch.context() as patch:
        patch.setattr(tray, "_ready", late)
        controller.start()
    cancelled(controller, children, monkeypatch)


def test_cancel_hides_a_failure_it_overlaps(controller, children, monkeypatch):
    monkeypatch.setenv("QWEN_PORT", "-1")
    load = settings.load_settings
    with monkeypatch.context() as patch:
        patch.setattr(settings, "load_settings", lambda: controller.cancel() or load())
        controller.start()
    monkeypatch.setenv("QWEN_PORT", "0")
    cancelled(controller, children, monkeypatch, launched=0)


def test_cancel_is_a_no_op_without_a_start_in_progress(controller, monkeypatch):
    controller.cancel()
    controller.start()
    running, child = controller.status(), controller._proc
    assert running.state == "running"
    controller.cancel()
    controller.start()
    assert controller.status() == running and controller._proc is child and child.poll() is None
    controller.stop()
    controller.cancel()
    assert controller.status() == tray._STOPPED
    with listener() as (port, _):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
        controller.cancel()
        assert controller.status().state == "external"
    controller.close()
    controller.cancel()
    assert controller.status().state == "stopped"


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
    assert key in status.message and not status.retry
    assert not Path("events").exists()


def test_unreadable_settings_name_only_the_error_type(controller, monkeypatch):
    def unreadable():
        raise PermissionError("SECRET")

    monkeypatch.setattr(settings, "load_settings", unreadable)
    controller.start()
    assert controller.status() == tray.ProxyStatus("error", "Cannot read server settings (PermissionError). Check config.env.")
    assert not Path("events").exists()


def test_a_probe_that_raises_does_not_leave_the_tray_starting(controller, monkeypatch):
    async def broken(origin):
        raise ModuleNotFoundError("SECRET")

    monkeypatch.setattr(tray, "_health", broken)
    with listener() as (port, _):
        monkeypatch.setenv("QWEN_PORT", str(port))
        controller.start()
    assert controller.status() == tray.ProxyStatus("error", f"Port {port} is unavailable. Check QWEN_PORT.", retry=True)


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
        assert str(port) in status.message and "SECRET" not in status.message and status.retry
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
