"""Real loopback Uvicorn child, offline and running under the fixture's empty home."""

import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx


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
        assert list(reply) == ["error"] and "settings" in reply["error"]
        assert child.wait(timeout=10) != 0


def test_busy_port_never_reports_ready():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        with worker(port=busy.getsockname()[1]) as (child, reply):
            assert list(reply) == ["error"] and "port" in reply["error"]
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
        assert list(reply) == ["error"] and 0 < len(reply["error"]) < 120
        assert child.wait(timeout=10) != 0
