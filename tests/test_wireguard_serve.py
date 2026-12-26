"""WireGuard startup with fake sockets (real loopback for port reuse); dashboard calls go through the ASGI app in process."""

import socket
import sys
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import httpx
import pytest
import uvicorn

from qwen_proxy import cli
from qwen_proxy.errors import ConfigError
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, config_file_path, get_settings, load_settings, set_settings

KEY = "QWEN_PROXY_WIREGUARD"
TUNNEL = "10.77.0.5/24"
LOCAL = "http://127.0.0.1:8156"
REMOTE = "http://10.77.0.5:8156"


@pytest.fixture
def listeners(monkeypatch):
    state = SimpleNamespace(sockets=[], runs=[], fail=None, interrupt=False)

    def make(family, kind):
        assert kind == socket.SOCK_STREAM
        sock = MagicMock(family=family)
        sock.__enter__.return_value = sock
        sock.__exit__.side_effect = lambda *args: sock.close()
        sock.close.return_value = None

        def bind(address):
            host, port = address
            sock.address = address
            if host == state.fail:
                raise OSError("address unavailable")
            sock.getsockname.return_value = (host, port or 49152)

        sock.bind.side_effect = bind
        state.sockets.append(sock)
        return sock

    def run(server, sockets):
        assert not any(sock.close.called for sock in sockets)
        assert server.config.port == get_settings().port > 0
        state.runs.append((server.config, sockets))
        if state.interrupt:
            raise KeyboardInterrupt
        server.started = True

    monkeypatch.setattr(cli, "socket", SimpleNamespace(socket=make, AF_INET=socket.AF_INET,
                                                      AF_INET6=socket.AF_INET6, SOCK_STREAM=socket.SOCK_STREAM,
                                                      SOL_SOCKET=socket.SOL_SOCKET, SO_REUSEADDR=socket.SO_REUSEADDR))
    monkeypatch.setattr(uvicorn.Server, "run", run)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("unexpected single-listener run"))
    yield state
    assert all(sock.close.called for sock in state.sockets)


@pytest.mark.parametrize("host, port, actual", [("127.0.0.1", 0, 49152), ("::1", 8156, 8156)])
def test_both_sockets_on_one_server(listeners, capsys, monkeypatch, host, port, actual):
    monkeypatch.setenv(KEY, "192.168.20.4/24")
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    assert cli.main(["serve", "--wireguard", TUNNEL, "--host", host, "--port", str(port)]) == 0
    [(config, sockets)] = listeners.runs
    assert config.app == cli.SERVER_APP and config.workers == 1 and config.proxy_headers is False
    assert get_settings().wireguard == TUNNEL and get_settings().source_of(KEY) == "flag"
    assert config.port == actual and config.host == host
    assert [s.address for s in sockets] == [(host, port), ("10.77.0.5", actual)]
    assert [s.family for s in sockets] == [socket.AF_INET6 if ":" in host else socket.AF_INET, socket.AF_INET]
    out = capsys.readouterr()
    assert not out.err and out.out.count("WireGuard") == 1
    local = "[::1]" if host == "::1" else host
    assert f"http://{local}:{actual}/v1" in out.out and f"http://10.77.0.5:{actual} " in out.out


def test_config_persists_and_uses_the_chosen_port(listeners, monkeypatch, capsys):
    assert Settings().wireguard == load_settings().wireguard == ""
    assert cli.main(["config", "set", KEY, TUNNEL]) == 0
    assert load_settings().wireguard == TUNNEL
    monkeypatch.setattr(cli, "_port_free", lambda host, port: port == 8093)
    listeners.interrupt = True
    assert cli.main([]) == 0
    [(config, sockets)] = listeners.runs
    assert config.port == 8093 and get_settings().source_of(KEY) == "config"
    assert [s.address for s in sockets] == [("127.0.0.1", 8093), ("10.77.0.5", 8093)]
    assert "http://10.77.0.5:8093" in capsys.readouterr().out
    assert cli.main(["config", "unset", KEY]) == 0 and load_settings().wireguard == ""


@pytest.mark.parametrize("stored", [False, True])
def test_no_tunnel_by_default_or_when_disabled(listeners, capsys, stored):
    if stored:
        assert cli.main(["config", "set", KEY, TUNNEL]) == 0
    assert cli.main(["--port", "0"] + (["--wireguard", ""] if stored else [])) == 0
    [(config, sockets)] = listeners.runs
    assert config.proxy_headers and [s.address for s in sockets] == [("127.0.0.1", 0)]
    assert not get_settings().wireguard and "WireGuard" not in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["0.0.0.0/0", "127.0.0.1/24", "10.77.0.5", "10.77.0.0/24", "bad"])
def test_invalid_config_or_flag_never_binds(listeners, monkeypatch, capsys, bad):
    assert cli.main(["config", "set", KEY, bad]) == 1 and not config_file_path().exists()
    assert cli.main(["--wireguard", bad]) == 1
    monkeypatch.setenv(KEY, bad)
    assert cli.main([]) == 1
    assert capsys.readouterr().err.count(KEY) == 3 and not listeners.sockets and not listeners.runs


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "localhost", "127.1", "10.77.0.5", "192.168.1.3"])
def test_non_loopback_or_name_conflicts_before_any_bind(listeners, host, capsys):
    assert cli.main(["--wireguard", TUNNEL, "--host", host]) == 1
    assert "QWEN_HOST" in capsys.readouterr().err and not listeners.sockets and not listeners.runs


@pytest.mark.parametrize("host, opened", [("127.0.0.1", 1), ("10.77.0.5", 2)])
def test_bind_failure_never_publishes_or_advertises(listeners, capsys, host, opened):
    previous = Settings()
    set_settings(previous)
    listeners.fail = host
    assert cli.main(["--wireguard", TUNNEL, "--port", "0"]) == 1
    out = capsys.readouterr()
    assert not out.out and host in out.err and "address unavailable" in out.err
    assert len(listeners.sockets) == opened and not listeners.runs and get_settings() is previous


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_address_reuse_is_set_before_bind_and_only_on_macos(listeners, monkeypatch, platform):
    with ExitStack() as stack, monkeypatch.context() as patch:
        patch.setattr(sys, "platform", platform)
        cli._reserve_sockets(stack, Settings(port=8156), "10.77.0.5")
    assert [sock.address for sock in listeners.sockets] == [("127.0.0.1", 8156), ("10.77.0.5", 8156)]
    reuse = [call.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)] if platform == "darwin" else []
    for sock in listeners.sockets:
        assert [c for c in sock.method_calls if c != call.close()] == [*reuse, call.bind(sock.address)]


def reserve(stack, port):
    # Only the tunnel's address: macOS has no second IPv4 loopback address to bind.
    settings = Settings(host=None, port=port)
    [sock] = cli._reserve_sockets(stack, settings, "127.0.0.1")
    return sock, settings.port


def test_a_port_reserved_but_not_yet_listening_is_refused():
    # Uvicorn listens only after lifespan startup, so a second server can arrive before that.
    with ExitStack() as stack:
        _, port = reserve(stack, 0)
        with pytest.raises(ConfigError, match=f"cannot bind 127.0.0.1 on port {port}"):
            reserve(stack, port)


def test_a_live_listener_is_still_refused():
    # Same address only. Just macOS runs this with SO_REUSEADDR; elsewhere it is a plain bind.
    with ExitStack() as stack:
        sock, port = reserve(stack, 0)
        sock.listen()
        with pytest.raises(ConfigError, match=f"cannot bind 127.0.0.1 on port {port}"):
            reserve(stack, port)


@pytest.mark.skipif(sys.platform != "darwin", reason="only macOS sets SO_REUSEADDR")
def test_restart_rebinds_while_old_connections_are_in_time_wait():
    with ExitStack() as stack:
        sock, port = reserve(stack, 0)
        sock.listen()
        with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
            sock.accept()[0].close()  # The side that closes first keeps TIME_WAIT.
            assert client.recv(1) == b""
    with socket.socket() as plain, pytest.raises(OSError):
        plain.bind(("127.0.0.1", port))  # Without this the rebind below would prove nothing.
    with ExitStack() as stack:
        assert reserve(stack, port)[1] == port


def dashboard(base):
    client = ("10.77.0.7" if base == REMOTE else "127.0.0.1", 45678)
    transport = httpx.ASGITransport(app=create_app(backend_factory=lambda: None), client=client)
    return httpx.AsyncClient(transport=transport, base_url=base)


@pytest.mark.parametrize("sdk", [True, False])
async def test_only_the_peer_gets_tunnel_urls(monkeypatch, sdk):
    monkeypatch.setattr("qwen_proxy.mcp.http._manager_class", lambda settings: object if sdk else None)
    set_settings(Settings(wireguard=TUNNEL, port=8156, public_url="https://proxy.example"))
    async with dashboard(REMOTE) as peer, dashboard(LOCAL) as local:
        status = (await peer.get("/ui/api/status")).json()
        assert status["server"]["base_url"] == REMOTE + "/v1"
        assert status["server"]["mcp_url"] == status["health"]["mcp_url"] == (REMOTE + "/mcp" if sdk else None)
        status = (await local.get("/ui/api/status")).json()
        assert status["server"]["base_url"] == "https://proxy.example/v1" and "mcp_url" not in status["server"]
        assert status["health"]["mcp_url"] == (LOCAL + "/mcp" if sdk else None)


async def test_private_http_changes_need_token_and_exact_origin():
    set_settings(Settings(wireguard=TUNNEL, port=8156))
    path = "/ui/api/settings"
    async with dashboard(REMOTE) as peer:
        groups = (await peer.get(path)).json()["groups"]
        [row] = [r for group in groups if group["name"] == "Server" for r in group["settings"] if r["key"] == KEY]
        assert not row["locked"] and row["restart"] and row["value"] == TUNNEL
        token = {"X-QP-Token": (await peer.get("/ui/api/session")).json()["token"]}
        origin = {"Origin": REMOTE}
        valid = {**token, **origin}
        body = {"key": "QWEN_PROXY_REASONING", "value": "0"}
        for headers in (origin, token, {**token, "Sec-Fetch-Site": "same-origin"}, {**token, "Origin": LOCAL},
                        {**valid, "Sec-Fetch-Site": "cross-site"}, [*valid.items(), *origin.items()]):
            assert (await peer.post(path, headers=headers, json=body)).status_code == 403
        for name, value in ((KEY, None), ("QWEN_HOST", "0.0.0.0"), ("QWEN_PROXY_ALLOWED_HOSTS", "*")):
            refused = await peer.post(path, headers=valid, json={"key": name, "value": value})
            assert refused.json()["error"]["code"] == ("needs_confirmation" if name == KEY else "setting_locked")
        assert not config_file_path().exists()
        assert (await peer.post(path, headers=valid, json=body)).status_code == 200
        assert get_settings().reasoning is False
    async with dashboard(LOCAL) as local:
        token = (await local.get("/ui/api/session")).json()["token"]
        assert (await local.post(path, headers={"X-QP-Token": token, "Origin": LOCAL}, json=body)).status_code == 403
