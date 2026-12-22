"""Real loopback Uvicorn child, offline and running under the fixture's empty home."""

import errno
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from qwen_proxy import errors, settings, tray_worker


@contextmanager
def worker(*, port=0, script=None, early_eof=False):
    # Fixtures and monkeypatches don't run in the new interpreter. Stop .env lookup here.
    Path(".env").touch()
    env = dict(os.environ, QWEN_HOST="127.0.0.1", QWEN_PORT=str(port), QWEN_BROWSER="0",
               QWEN_PROXY_UI="1", QWEN_CODE_MODE="off", QWEN_PROXY_MLX_MODE="off",
               QWEN_PROXY_UPDATE_CHECK="0", QWEN_DEBUG="1", QWEN_API_KEY="offline-PRIVATE",
               WEB_CONCURRENCY="3")
    executable = Path(sys.executable)
    if sys.platform == "win32" and executable.with_name("pythonw.exe").exists():
        executable = executable.with_name("pythonw.exe")
    args = ["-m", "qwen_proxy.tray_worker"] if script is None else ["-c", script]
    with ThreadPoolExecutor(1) as pool, subprocess.Popen(
        [executable, "-I", "-u", *args], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    ) as child:
        try:
            if early_eof:
                child.stdin.close()
            line = pool.submit(child.stdout.readline).result(timeout=30)
            assert line.endswith(b"\n") and b"PRIVATE" not in line
            yield child, json.loads(line)
            assert child.poll() is not None
            assert child.stdout.read() == child.stderr.read() == b""
        finally:
            if child.poll() is None:
                child.kill()


def test_ready_stop_rebind_and_eof_with_dashboard_stream():
    with worker() as (child, ready):
        port = ready["port"]
        assert ready == {"port": port, "ui": True, "wireguard": ""}
        assert type(port) is int and 0 < port <= 65535
        root = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=root, trust_env=False) as client:
            health = client.get("/health").json()
            assert health["status"] == "ok" and health["service"] == "qwen-proxy"
            assert health["mlx"]["mode"] == health["code"]["mode"] == "off"
            assert not health["update"]["enabled"]
            assert client.get("/ui/api/status").json()["server"]["base_url"] == root + "/v1"
        child.stdin.write(b"stop\n")
        child.stdin.flush()  # Leave the pipe open: EOF must not be necessary.
        assert child.wait(timeout=10) == 0

    with worker(port=port) as (child, ready):
        assert ready == {"port": port, "ui": True, "wireguard": ""}
        with httpx.stream("GET", root + "/ui/api/logs/stream", trust_env=False) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            assert next(lines).startswith("data: ")
            child.stdin.close()
            # A stream left waiting for lifespan shutdown would deadlock Uvicorn here.
            assert child.wait(timeout=10) == 0
            assert all(not line or line.startswith(("data:", ":")) for line in lines)


def test_ready_reports_bound_settings_not_a_reread():
    script = """
import os
from qwen_proxy import cli, tray_worker

reserve = cli._reserve_sockets

def loopback_only(stack, settings, tunnel):
    assert tunnel == '10.77.0.5'
    os.environ.update(QWEN_PROXY_WIREGUARD='10.77.0.9/24', QWEN_PROXY_UI='1')
    return reserve(stack, settings, None)

cli._reserve_sockets = loopback_only
os.environ.update(QWEN_PROXY_WIREGUARD='10.77.0.5/24', QWEN_PROXY_UI='0')
raise SystemExit(tray_worker.main())
"""
    with worker(script=script) as (child, reply):
        assert reply == {"port": reply["port"], "ui": False, "wireguard": "10.77.0.5/24"}
        child.stdin.close()
        assert child.wait(timeout=10) == 0


def test_parent_exit_during_startup_still_runs_lifespan_cleanup():
    script = """
from pathlib import Path
from qwen_proxy import tray_worker
from qwen_proxy.mlx_support import MLX

start, close = MLX.start, MLX.close

def on_start(settings):
    start(settings)
    print('login code PRIVATE', flush=True)
    Path('started').touch()

async def on_close():
    await close()
    Path('started').rename('closed')

MLX.start, MLX.close = on_start, on_close
raise SystemExit(tray_worker.main())
"""
    with worker(script=script, early_eof=True) as (child, reply):
        assert reply["port"] > 0
        assert child.wait(timeout=10) == 0
        assert Path("closed").exists()


def test_bad_configuration_is_not_echoed():
    with worker(port="PRIVATE") as (child, reply):
        assert reply == {"error": "setting", "key": "QWEN_PORT"}
        assert child.wait(timeout=10) != 0
    assert not log_file().exists()  # An expected failure needs no log.


def test_busy_port_never_reports_ready():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        with worker(port=port) as (child, reply):
            assert reply == {"error": "port", "port": port}
            assert child.wait(timeout=10) != 0


def test_failed_lifespan_never_reports_ready_or_leaks_output():
    script = """
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from qwen_proxy import tray_worker
from qwen_proxy.server import app

@asynccontextmanager
async def failed(app):
    print('login code PRIVATE', flush=True)
    os.write(1, b'PRIVATE')
    os.write(2, b'PRIVATE')
    raise RuntimeError('startup PRIVATE')
    yield

app.app = FastAPI(lifespan=failed)
raise SystemExit(tray_worker.main())
"""
    with worker(script=script) as (child, reply):
        assert reply == {"error": "crash_logged", "type": "RuntimeError"}
        assert child.wait(timeout=10) != 0
    text = log_file().read_text()
    assert "\nRuntimeError\n" in text and " in failed\n" in text and "PRIVATE" not in text


def log_file():
    return settings.config_dir() / "tray-error.log"


def fail(kind, *args):
    try:
        raise kind(*args)
    except kind as exc:
        return exc


def bind_error(code, *, port=8156, wireguard=False):
    error = errors.BindError("PRIVATE", host="10.77.0.5", port=port, wireguard=wireguard)
    error.__cause__ = OSError(code, "PRIVATE")
    return error


@pytest.mark.parametrize("code,wireguard,reply", [
    (errno.EADDRINUSE, False, {"error": "port", "port": 8156}),
    (errno.EADDRINUSE, True, {"error": "wireguard_port", "port": 8156}),
    (errno.EADDRNOTAVAIL, True, {"error": "tunnel", "address": "10.77.0.5"}),
    (errno.EACCES, False, {"error": "permission", "port": 8156}),
    (errno.EPERM, True, {"error": "permission", "port": 8156}),
    (errno.EADDRNOTAVAIL, False, {"error": "crash_logged", "type": "OSError"}),
    (errno.ENETDOWN, True, {"error": "crash_logged", "type": "OSError"}),
])
def test_bind_failures_are_told_apart_by_errno(code, wireguard, reply):
    assert tray_worker._failure(bind_error(code, wireguard=wireguard)) == reply
    if reply["error"] == "crash_logged":
        text = log_file().read_text()
        assert f"OSError [{errno.errorcode[code]}]" in text and "PRIVATE" not in text
    else:
        assert not log_file().exists()


def test_log_is_private_capped_and_only_the_latest():
    first = fail(ValueError, "PRIVATE")
    assert tray_worker._failure(first) == {"error": "crash_logged", "type": "ValueError"}

    def deep(n):
        if n:
            deep(n - 1)
        raise KeyError("PRIVATE")

    chain = None
    for _ in range(50):
        error = fail(RuntimeError, "PRIVATE")
        error.__cause__ = chain
        chain = error
    try:
        deep(400)
    except KeyError as exc:
        exc.__cause__ = chain
        chain.__context__ = exc  # A cycle must end.
        assert tray_worker._failure(exc) == {"error": "crash_logged", "type": "KeyError"}
    text = log_file().read_text()
    assert "KeyError" in text and "RuntimeError" in text and "ValueError" not in text and "PRIVATE" not in text
    assert log_file().stat().st_size <= tray_worker._LOG_BYTES
    if os.name == "posix":
        assert log_file().stat().st_mode & 0o777 == 0o600
    assert [path.name for path in settings.config_dir().iterdir()] == ["tray-error.log"]


def test_a_log_that_cannot_be_written_does_not_hide_the_reason():
    log_file().mkdir(parents=True)
    assert tray_worker._failure(fail(ValueError, "PRIVATE")) == {"error": "crash", "type": "ValueError"}
    assert [path.name for path in settings.config_dir().iterdir()] == ["tray-error.log"]


@pytest.mark.parametrize("stage", ["start", "close"])
def test_a_stuck_worker_does_not_outlive_its_parent(stage):
    # Nobody is left to kill it: a SIGKILLed tray only closes the pipe.
    script = f"""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI
from qwen_proxy import tray_worker
from qwen_proxy.server import app

@asynccontextmanager
async def stuck(app):
    if {stage!r} == 'start':
        Path('stuck').touch()
        await asyncio.sleep(60)
    yield
    Path('stuck').touch()
    await asyncio.sleep(60)

app.app = FastAPI(lifespan=stuck)
tray_worker._ORPHAN_TIMEOUT = 0.5
raise SystemExit(tray_worker.main())
"""
    Path(".env").touch()
    env = dict(os.environ, QWEN_HOST="127.0.0.1", QWEN_PORT="0")
    with subprocess.Popen([sys.executable, "-I", "-u", "-c", script], env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as child:
        try:
            if stage == "start":
                deadline = time.monotonic() + 20
                while not Path("stuck").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
            else:
                assert b"port" in child.stdout.readline()
            child.stdin.close()
            assert child.wait(timeout=10) == 1 and Path("stuck").exists()
        finally:
            child.kill()


def test_orphan_timeout_leaves_the_parent_time_to_stop_it():
    from qwen_proxy import tray_process

    assert tray_worker._ORPHAN_TIMEOUT > tray_process._STOP_TIMEOUT + 2 * tray_process._KILL_TIMEOUT
