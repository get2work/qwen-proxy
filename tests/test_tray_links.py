"""Tray URLs come from listeners, not public URLs, fresh settings or response bodies."""

import subprocess
import sys
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from qwen_proxy import tray_links, tray_process as tray
from qwen_proxy.tray_links import links_for
from test_tray_process import controller, local  # noqa: F401 (synthetic worker and local settings)


API = (("API base", "/v1"), ("Models", "/v1/models"), ("Chat", "/v1/chat/completions"))
ALL = (("Dashboard", "/ui"), *API, ("MCP", "/mcp"), ("Verification", "/ui#verify"))


def test_real_worker_without_dashboard_uses_selected_port(monkeypatch):
    for key, value in {"QWEN_BROWSER": "0", "QWEN_CODE_MODE": "off",
                       "QWEN_PROXY_MLX_MODE": "off", "QWEN_PROXY_UPDATE_CHECK": "0"}.items():
        monkeypatch.setenv(key, value)
    probe = "import os, sys, qwen_proxy; sys.exit(not os.path.samefile(qwen_proxy.__path__[0], sys.argv[1]))"
    if subprocess.run([sys.executable, "-I", "-c", probe, Path(tray.__file__).parent], timeout=10).returncode:
        pytest.skip("isolated Python cannot import this qwen_proxy installation")
    # Change the file after the parent read it but before the real worker launches.
    config = tray.settings.config_file_path()
    config.parent.mkdir(exist_ok=True)
    monkeypatch.delenv("QWEN_PROXY_UI")
    config.write_text("QWEN_PROXY_UI=1\nQWEN_PROXY_WIREGUARD=10.77.0.5/24\n")
    load = tray.settings.load_settings

    def preflight():
        settings = load()
        config.write_text("QWEN_PROXY_UI=0\nQWEN_PROXY_WIREGUARD=\n")
        return settings

    monkeypatch.setattr(tray.settings, "load_settings", preflight)
    server = tray.ProxyProcess(command=[sys.executable, *tray._command()[1:]])
    try:
        server.start()
        snapshot = server.status()
        assert snapshot.state == "running" and snapshot.url is None and snapshot.wireguard == ""
        assert snapshot.origin and httpx.URL(snapshot.origin).port not in (None, 0, 8090, 9222)
        with httpx.Client(base_url=snapshot.origin, trust_env=False) as client:
            health = client.get("/health").raise_for_status().json()
            assert health["service"] == "qwen-proxy"
            assert client.get("/ui").status_code == 404
        expected = tuple((name, snapshot.origin + path) for name, path in API)
        if health["mcp_url"]:
            expected += (("MCP", snapshot.origin + "/mcp"),)
        assert links_for(snapshot) == expected
    finally:
        server.close()
    assert links_for(server.status()) == ()


@pytest.mark.parametrize("ui,mcp", [(True, True), (False, False)])
def test_owned_tunnel_uses_launch_settings_and_actual_port(controller, monkeypatch, ui, mcp):
    monkeypatch.setenv("QWEN_PUBLIC_URL", "https://user:SECRET@public.invalid")
    monkeypatch.setenv("QWEN_PROXY_WIREGUARD", "10.77.0.5/24")
    monkeypatch.setenv("QWEN_PROXY_UI", str(int(ui)))
    controller.start()
    port = Path("actual").read_text()
    origin = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("QWEN_PROXY_WIREGUARD", "10.77.0.9/24")
    probe = AsyncMock(return_value=mcp)
    monkeypatch.setattr(tray_links, "_has_mcp", probe)
    paths = ALL if ui else API
    assert links_for(controller.status()) == (
        *((label, origin + path) for label, path in paths),
        *(("WireGuard " + label, f"http://10.77.0.5:{port}" + path) for label, path in paths),
    )
    probe.assert_awaited_once_with(origin)


@pytest.mark.parametrize("ui,mcp", [(200, 405), (200, 404), (302, 302), (404, 405)])
def test_external_checks_loopback_only_and_never_adopts_urls(controller, monkeypatch, ui, mcp):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.command, self.path, self.headers))
            self.send_response(200 if self.path == "/health" else ui)
            self.send_header("Location", "/redirected")
            self.end_headers()
            if self.path == "/health":
                self.wfile.write(b'{"service":"qwen-proxy","mcp_url":"https://SECRET.invalid/mcp",'
                                 b'"wireguard":"10.77.0.6/24","origin":"http://SECRET.invalid"}')

        def do_HEAD(self):
            requests.append((self.command, self.path, self.headers))
            self.send_response(mcp)
            self.send_header("Allow", "POST")
            self.send_header("Location", "/redirected")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            monkeypatch.setattr(tray, "_CHECK_INTERVAL", 30)
            monkeypatch.setenv("QWEN_PORT", str(server.server_port))
            monkeypatch.setenv("QWEN_API_KEY", "SECRET")
            monkeypatch.setenv("QWEN_PROXY_WIREGUARD", "10.77.0.5/24")
            monkeypatch.setenv("QWEN_PROXY_UI", "0" if ui == 200 else "1")
            monkeypatch.setenv("http_proxy", origin)
            monkeypatch.setenv("no_proxy", "")
            controller.start()
            status = controller.status()
            assert status.state == "external" and not status.wireguard
            paths = [(label, path) for label, path in ALL if ui == 200 or not path.startswith("/ui")]
            expected = tuple((label, origin + path) for label, path in paths if mcp == 405 or label != "MCP")
            assert links_for(replace(status, wireguard="10.77.0.5/24")) == expected
            assert [(method, path) for method, path, _ in requests] == [
                ("GET", "/health"), ("GET", "/ui"), ("HEAD", "/mcp")]
            assert all("SECRET" not in str(headers) for _, _, headers in requests)
        finally:
            controller.close()
            server.shutdown()
            thread.join(timeout=2)


def test_ipv6_dashboard_snapshot_and_unavailable_mcp(monkeypatch):
    origin = "http://[::1]:50123"
    probe = AsyncMock(return_value=False)
    monkeypatch.setattr(tray_links, "_has_mcp", probe)
    snapshot = tray.ProxyStatus("running", "", origin + "/ui", wireguard="public.invalid")
    assert links_for(snapshot) == tuple((label, origin + path) for label, path in ALL if label != "MCP")
    probe.assert_awaited_once_with(origin)


def test_inactive_or_untrusted_snapshots_never_probe(monkeypatch):
    monkeypatch.setattr(tray_links, "_has_mcp", lambda *_: pytest.fail("unexpected probe"))
    for state in ("stopped", "starting", "stopping", "error", "stop_failed", "unconfirmed"):
        assert links_for(tray.ProxyStatus(state, "", "http://127.0.0.1:50123/ui")) == ()
    for origin in ("", "http://127.0.0.1:0", "http://127.0.0.1:70000", "http://[::1%zone]:50123",
                   "http://user:SECRET@127.0.0.1:50123", "http://10.77.0.5:50123", "https://SECRET.invalid",
                   "http://127.0.0.1:50123?SECRET", "http://localhost.invalid:50123"):
        assert links_for(tray.ProxyStatus("external", "", origin + "/ui")) == ()
