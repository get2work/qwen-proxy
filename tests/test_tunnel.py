"""The WireGuard listener that is opened late, on a real uvicorn server. 127.0.0.2 plays the tunnel's address: it is always there,
so whether this computer "has" it is decided here. No network setting is touched."""

from __future__ import annotations

import asyncio
import errno
import logging
import socket
import sys
import threading
import time
from contextlib import ExitStack

import httpx
import pytest
import uvicorn

from qwen_proxy import cli, terminal, tunnel
from qwen_proxy.errors import BindError
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.tunnel import TUNNEL

ADDRESS = "127.0.0.2"
pytestmark = pytest.mark.skipif(sys.platform == "darwin", reason="macOS has no second IPv4 loopback address")


class Net:
    """What this computer's network answers."""

    def __init__(self, monkeypatch):
        self.up, self.error = False, None
        bound = cli._bound

        def bind(host, port):
            if host == ADDRESS and (self.error or not self.up):
                raise OSError(self.error or errno.EADDRNOTAVAIL, "no")
            return bound(host, port)

        monkeypatch.setattr(cli, "_bound", bind)
        monkeypatch.setattr(tunnel, "has_address", lambda address: self.up)
        monkeypatch.setattr(tunnel, "_CHECK_SECONDS", 0.02)


@pytest.fixture
def net(monkeypatch):
    return Net(monkeypatch)


async def app(scope, receive, send):
    if scope["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": scope["server"][0].encode()})


class Running:
    """``cli._serve``'s own steps, in this event loop."""

    def __init__(self, asgi=app, kind=uvicorn.Server):
        self.asgi, self.kind, self.stack = asgi, kind, ExitStack()

    async def __aenter__(self):
        self.settings = Settings(port=0, wireguard="10.77.0.5/24")
        self.sockets = cli._reserve_sockets(self.stack, self.settings, ADDRESS)
        set_settings(self.settings)
        config = uvicorn.Config(self.asgi, port=self.settings.port, log_config=None, lifespan="off", proxy_headers=False)
        self.server = tunnel.watched(self.kind)(config)
        self.task = asyncio.ensure_future(self.server.serve(sockets=self.sockets))
        await soon(lambda: self.server.started)
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.wait_for(self.task, 10)
        self.stack.close()

    async def get(self, host, **options):
        async with httpx.AsyncClient(trust_env=False) as http:
            return await http.get(f"http://{host}:{self.settings.port}/", **options)


async def soon(done, seconds=20):
    async def wait():
        while not done():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), seconds)


async def test_loopback_at_once_and_the_tunnel_once_it_is_up(net, caplog):
    caplog.set_level(logging.INFO, logger="qwen_proxy.tunnel")
    async with Running() as running:
        assert (await running.get("127.0.0.1")).text == "127.0.0.1" and len(running.sockets) == 1
        await soon(lambda: caplog.records)
        assert TUNNEL.state == "waiting" and f"address {ADDRESS} yet" in TUNNEL.message
        with pytest.raises(httpx.ConnectError):
            await running.get(ADDRESS)
        assert "(once the tunnel is up)" in terminal.banner(running.settings)
        net.up = True
        await soon(lambda: TUNNEL.state == "listening")
        assert (await running.get(ADDRESS)).text == ADDRESS and TUNNEL.message is None
        assert "once the tunnel" not in terminal.banner(running.settings)
        # Nothing wider than the two addresses and the one port.
        opened = [sock.getsockname() for listener in running.server.servers for sock in listener.sockets]
        assert opened == [("127.0.0.1", running.settings.port), (ADDRESS, running.settings.port)]
        listeners = len(running.server.servers)
        await asyncio.sleep(0.1)
        assert len(running.server.servers) == listeners
    assert [(r.levelname, r.getMessage().split(".")[0][:34]) for r in caplog.records] == [
        ("WARNING", "This computer does not have the Wi"), ("INFO", "the server answers on the WireGuar")]
    with socket.socket() as sock:  # the shutdown closed the late one, too
        assert sock.connect_ex((ADDRESS, running.settings.port)) != 0


def test_serve_itself_adds_the_tunnel(net, monkeypatch, capsys):
    servers = []

    class Server(uvicorn.Server):
        def __init__(self, config):
            super().__init__(config)
            servers.append(self)

    def wait(done):
        end = time.monotonic() + 30
        while not done():
            assert time.monotonic() < end
            time.sleep(0.01)

    monkeypatch.setattr(uvicorn, "Server", Server)
    monkeypatch.setattr(cli, "SERVER_APP", app)
    monkeypatch.setattr(cli, "_wireguard_host", lambda settings: ADDRESS)
    thread = threading.Thread(target=cli.main, args=(["serve", "--wireguard", "10.77.0.5/24", "--port", "0"],))
    thread.start()
    try:
        wait(lambda: servers and servers[0].started)
        assert TUNNEL.state == "waiting" and "(once the tunnel is up)" in capsys.readouterr().out
        net.up = True
        wait(lambda: TUNNEL.state == "listening")
        assert httpx.get(f"http://{ADDRESS}:{TUNNEL.port}/", trust_env=False).text == ADDRESS
    finally:
        servers[0].should_exit = True
        thread.join(30)
    assert not thread.is_alive() and TUNNEL.state == "off"


async def test_down_and_up_again_is_told_and_the_listener_stays(net):
    net.up = True
    async with Running() as running:
        assert TUNNEL.state == "listening" and len(running.sockets) == 2
        net.up = False
        await soon(lambda: TUNNEL.state == "away")
        assert "no longer has" in TUNNEL.message
        net.up = True
        await soon(lambda: TUNNEL.state == "listening")
        assert (await running.get(ADDRESS)).text == ADDRESS and len(running.server.servers) == 2


async def test_a_listener_that_the_system_closed_is_opened_again(net):
    net.up = True
    async with Running() as running:
        net.up = False
        running.server.servers[1].close()  # what Windows does to it when the address goes
        running.sockets[1].close()
        await soon(lambda: TUNNEL.state == "away")
        net.up = True
        await soon(lambda: TUNNEL.state == "listening")
        assert (await running.get(ADDRESS)).text == ADDRESS


async def test_a_port_that_is_taken_there_later_is_waited_for(net):
    async with Running() as running:
        net.up, net.error = True, errno.EADDRINUSE
        await soon(lambda: TUNNEL.state == "port")
        assert f"port {running.settings.port}" in TUNNEL.message
        net.error = None
        await soon(lambda: TUNNEL.state == "listening")


@pytest.mark.parametrize("code", [errno.EADDRINUSE, errno.EACCES])
def test_at_the_start_only_a_missing_address_is_waited_for(net, code):
    net.error = code
    with ExitStack() as stack, pytest.raises(BindError) as failed:
        cli._reserve_sockets(stack, Settings(port=0), ADDRESS)
    assert failed.value.wireguard and TUNNEL.state == "off"


def test_a_missing_loopback_address_is_a_failure(monkeypatch):
    def none(host, port):
        raise OSError(errno.EADDRNOTAVAIL, "no")

    monkeypatch.setattr(cli, "_bound", none)
    with ExitStack() as stack, pytest.raises(BindError):
        cli._reserve_sockets(stack, Settings(port=0), ADDRESS)


async def test_while_it_waits_nobody_gets_in_as_a_peer(net):
    """The real app and guard: on loopback the tunnel's Host is refused as ever, before and after the late listener."""
    async with Running(create_app(backend_factory=lambda: None)) as running:
        port = running.settings.port
        assert (await running.get("127.0.0.1", headers={"Host": f"10.77.0.5:{port}"})).status_code == 403
        net.up = True
        await soon(lambda: TUNNEL.state == "listening")
        async with httpx.AsyncClient(trust_env=False) as http:
            for host in (f"10.77.0.5:{port}", "evil.example"):
                answer = await http.get(f"http://127.0.0.1:{port}/ui/api/session", headers={"Host": host})
                assert answer.status_code == 403
            assert (await http.get(f"http://127.0.0.1:{port}/ui/api/session")).status_code == 200
        assert get_settings() is running.settings


async def test_the_tunnel_is_looked_after_only_while_the_app_is_ready(net):
    """A late listener must not take a request before the start is over, nor after the stop began."""
    order = []

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            await asyncio.sleep(0.1)
            order.append(("started", TUNNEL.state))

        async def shutdown(self, sockets=None):
            net.up = False
            order.append(("stopping", TUNNEL.state))
            await asyncio.sleep(0.1)
            order.append(("stopped", TUNNEL.state))
            await super().shutdown(sockets=sockets)

    async with Running(kind=Server):
        net.up = True
        await soon(lambda: TUNNEL.state == "listening")
    assert order == [("started", "waiting"), ("stopping", "listening"), ("stopped", "listening")]


def test_an_address_of_nobody_is_not_here():
    assert tunnel.has_address("127.0.0.1") and not tunnel.has_address("192.0.2.1")
