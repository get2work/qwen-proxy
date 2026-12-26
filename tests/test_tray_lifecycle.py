"""The tray controller and its real worker must agree on readiness, failures and shutdown."""

import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from qwen_proxy import settings, tray_process as tray


def running(proxy):
    status = proxy.status()
    assert status.state == "running", status
    url = httpx.URL(status.url)
    assert url.port and url.port not in (8090, 9222)
    assert status.url == f"http://127.0.0.1:{url.port}/ui"
    with httpx.Client(trust_env=False) as client:
        health = client.get(url.join("/health")).raise_for_status()
        assert health.json()["service"] == "qwen-proxy"
        assert client.get(url).status_code == 200
    return proxy._proc, url.port


def configure(home, extra=""):
    Path(".env").touch()  # Stop dotenv lookup in the fixture's empty cwd, including in the child.
    config = settings.config_file_path()
    assert config.parent == settings.config_dir() == home / ".qwen-proxy"
    config.parent.mkdir(exist_ok=True)
    config.write_text("QWEN_HOST=127.0.0.1\nQWEN_PORT=0\nQWEN_PROXY_UI=1\nQWEN_BROWSER=0\n"
                      "QWEN_CODE_MODE=off\nQWEN_PROXY_MLX_MODE=off\nQWEN_PROXY_UPDATE_CHECK=0\n" + extra)
    probe = "import os, sys, qwen_proxy; sys.exit(not os.path.samefile(qwen_proxy.__path__[0], sys.argv[1]))"
    if subprocess.run([sys.executable, "-I", "-c", probe, Path(tray.__file__).parent], timeout=10).returncode:
        pytest.skip("isolated Python cannot import this qwen_proxy installation")
    command = tray._command()
    if not Path(command[0]).is_file():  # No pythonw.exe
        command[0] = sys.executable
    return command


def test_owned_worker_lifecycle(isolated_home):
    proxy = tray.ProxyProcess(command=configure(isolated_home))
    try:
        proxy.start()
        first, port = running(proxy)
        proxy.stop()
        assert first.returncode == 0 and tray._available("127.0.0.1", port)

        proxy.start()
        second, old_port = running(proxy)
        proxy.restart()
        assert second.returncode == 0  # A no-op restart or forced termination must not pass.
        last, port = running(proxy)
    finally:
        proxy.close()
    assert last.returncode == 0
    for released in {old_port, port}:
        assert tray._available("127.0.0.1", released)


@contextmanager
def failing(command, script=None):
    """One failed start of the real worker (after ``script``), then its status and the log."""
    if script:
        command = [*command[:3], "-c", script + "\nfrom qwen_proxy import tray_worker\nraise SystemExit(tray_worker.main())"]
    proxy = tray.ProxyProcess(command=command)
    log = settings.config_dir() / "tray-error.log"
    try:
        proxy.start()
        assert proxy._proc is None
        text = log.read_text() if log.exists() else ""
        for shown in (proxy.status().message, text):
            assert "PRIVATE" not in shown
        assert len(proxy.status().message) <= 72
        yield proxy, text
    finally:
        proxy.close()


def test_port_taken_after_the_check(isolated_home, monkeypatch):
    command = configure(isolated_home)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        monkeypatch.setenv("QWEN_PORT", str(port))
        with monkeypatch.context() as patch:
            patch.setattr(tray, "_available", lambda *a: True)
            with failing(command) as (proxy, log):
                assert not log and proxy.status() == tray.ProxyStatus(
                    "error", f"Port {port} is in use. Quit the other app or change QWEN_PORT.", retry=True)
                busy.close()
                proxy.start()  # The next attempt on the same controller
                assert running(proxy)[1] == port


def test_tunnel_address_that_is_not_local(isolated_home):
    with socket.socket() as sock, pytest.raises(OSError):
        sock.bind(("10.254.253.252", 0))
    proxy = tray.ProxyProcess(command=configure(isolated_home, "QWEN_PROXY_WIREGUARD=10.254.253.252/24\n"))
    try:
        proxy.start()
        first, port = running(proxy)  # on this computer, at once
        with httpx.Client(trust_env=False) as client:
            tunnel = client.get(f"http://127.0.0.1:{port}/ui/api/status").json()["server"]["wireguard"]
        assert (tunnel["address"], tunnel["state"]) == ("10.254.253.252", "waiting") and "Connect WireGuard" in tunnel["message"]
    finally:
        proxy.close()
    assert first.returncode == 0


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS has no second IPv4 loopback address")
def test_port_taken_on_the_tunnel_only(isolated_home, monkeypatch):
    command = configure(isolated_home)
    with socket.socket() as busy:
        busy.bind(("127.0.0.2", 0))
        busy.listen()
        port = busy.getsockname()[1]
        monkeypatch.setenv("QWEN_PORT", str(port))
        with failing(command, "from qwen_proxy import cli\ncli._wireguard_host = lambda s: '127.0.0.2'") as (proxy, log):
            assert not log and proxy.status() == tray.ProxyStatus(
                "error", f"Port {port} is in use on the WireGuard address. Change QWEN_PORT.", retry=True)


def test_setting_only_the_worker_checks(isolated_home):
    with failing(configure(isolated_home, "QWEN_PROXY_WIREGUARD=PRIVATE\n")) as (proxy, log):
        assert not log and proxy.status() == tray.ProxyStatus(
            "error", "QWEN_PROXY_WIREGUARD is invalid. Fix it, then choose Start.")


def test_missing_package(isolated_home):
    with failing(configure(isolated_home), "import sys\nsys.modules['fastapi'] = None") as (proxy, log):
        assert not log and proxy.status() == tray.ProxyStatus(
            "error", "Python package fastapi is missing. Reinstall Qwen Proxy.")


def test_silent_exit_reports_its_code(isolated_home):
    with failing(configure(isolated_home), "import os\nos._exit(7)") as (proxy, log):
        assert not log and proxy.status() == tray.ProxyStatus(
            "error", "Server exited with code 7. Run qwen-proxy serve in a terminal.")


@pytest.mark.parametrize("raised,name", [
    ("RuntimeError('PRIVATE')", "RuntimeError"), ("OSError(5, 'PRIVATE')", "OSError"),
    pytest.param("ExceptionGroup('PRIVATE', [KeyError('PRIVATE')])", "KeyError",
                 marks=pytest.mark.skipif(sys.version_info < (3, 11), reason="no ExceptionGroup")),
])
def test_crash_during_startup_is_logged_without_its_text(isolated_home, raised, name):
    script = f"""
from qwen_proxy.mlx_support import MLX

def broken(settings):
    raise {raised}

MLX.start = broken
"""
    with failing(configure(isolated_home, "QWEN_API_KEY=PRIVATE\n"), script) as (proxy, log):
        assert proxy.status() == tray.ProxyStatus("error", f"Startup failed ({name}). See ~/.qwen-proxy/tray-error.log")
        assert name in log and " in broken\n" in log and " in lifespan\n" in log


def test_cancel_while_the_real_worker_hangs(isolated_home, monkeypatch):
    script = """
import time
from pathlib import Path
from qwen_proxy import tray_worker
from qwen_proxy.mlx_support import MLX

MLX.start = lambda settings: (Path('hanging').touch(), time.sleep(60))
raise SystemExit(tray_worker.main())
"""
    proxy = tray.ProxyProcess(command=[*configure(isolated_home)[:3], "-c", script])
    thread = threading.Thread(target=proxy.start)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not Path("hanging").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        child = proxy._proc
        proxy.cancel()
        thread.join(timeout=10)  # Well under the 15 s an orderly stop may take
        assert not thread.is_alive() and child.returncode is not None
        assert proxy.status() == tray.ProxyStatus("stopped", "Stopped")
    finally:
        thread.join()
        proxy.close()


@pytest.mark.parametrize("end", [
    "kill", *(pytest.param(end, marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX")) for end in ("term", "exec")),
])
def test_worker_leaves_with_the_tray(isolated_home, end):
    script = """
import os, sys
from qwen_proxy import tray_process

proxy = tray_process.ProxyProcess(command=sys.argv[1:])
proxy.start()
print(proxy.status().origin, flush=True)
sys.stdin.readline()
# The pid stays, but the pipes must not.
os.execv(sys.executable, [sys.executable, "-c", "import time; time.sleep(60)"])
"""
    with subprocess.Popen([sys.executable, "-I", "-c", script, *configure(isolated_home)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        try:
            url = httpx.URL(process.stdout.readline().decode().strip())
            assert url.port and not tray._available("127.0.0.1", url.port)
            if end == "exec":
                process.stdin.write(b"\n")
                process.stdin.flush()
            else:
                process.send_signal(signal.SIGTERM if end == "term" else getattr(signal, "SIGKILL", signal.SIGTERM))
                process.wait(timeout=5)
            deadline = time.monotonic() + 10
            while not tray._available("127.0.0.1", url.port) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert tray._available("127.0.0.1", url.port)
            assert (process.poll() is None) == (end == "exec")
        finally:
            process.kill()
