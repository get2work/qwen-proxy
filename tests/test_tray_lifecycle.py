"""The tray controller and its real worker must agree on readiness and shutdown."""

import subprocess
import sys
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


def test_owned_worker_lifecycle(isolated_home):
    Path(".env").touch()  # Stop dotenv lookup in the fixture's empty cwd, including in the child.
    config = settings.config_file_path()
    assert config.parent == settings.config_dir() == isolated_home / ".qwen-proxy"
    config.parent.mkdir(exist_ok=True)
    config.write_text("QWEN_HOST=127.0.0.1\nQWEN_PORT=0\nQWEN_PROXY_UI=1\nQWEN_BROWSER=0\n"
                      "QWEN_CODE_MODE=off\nQWEN_PROXY_MLX_MODE=off\nQWEN_PROXY_UPDATE_CHECK=0\n")
    probe = "import os, sys, qwen_proxy; sys.exit(not os.path.samefile(qwen_proxy.__path__[0], sys.argv[1]))"
    if subprocess.run([sys.executable, "-I", "-c", probe, Path(tray.__file__).parent], timeout=10).returncode:
        pytest.skip("isolated Python cannot import this qwen_proxy installation")
    command = None
    if sys.platform == "win32" and not Path(sys.executable).with_name("pythonw.exe").is_file():
        command = [sys.executable, *tray._command()[1:]]
    proxy = tray.ProxyProcess(command=command)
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
