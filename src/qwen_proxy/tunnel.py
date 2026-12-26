"""The listener on the WireGuard address, for as long as the server runs: opened as soon as this computer has the address.

Public API: TUNNEL, Tunnel, has_address, watched.

It binds that one address and the server's own port, nothing wider, and what comes in there passes the same guard as ever
(``server/guard.py``). An open listener stays open when the tunnel goes down: the system accepts on it again once the address
is back. A new one is opened only where the system has closed it.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import socket
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import uvicorn

__all__ = ["TUNNEL", "Tunnel", "has_address", "watched"]

log = logging.getLogger(__name__)

_CHECK_SECONDS = 3.0
_SAYS = {
    "waiting": "This computer does not have the WireGuard address {address} yet. Connect WireGuard on it: qwen-proxy then answers "
               "there by itself.",
    "away": "This computer no longer has the WireGuard address {address}. Connect WireGuard on it again: qwen-proxy then answers "
            "there by itself.",
    "port": "Another program uses port {port} on the WireGuard address {address}. qwen-proxy answers there by itself once it is free.",
}


def has_address(address: str) -> bool:
    """Whether this computer has the IPv4 ``address`` now."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((address, 0))
        return True
    except OSError:
        return False


class Tunnel:
    """``state``: off, listening, waiting (never had the address since the start), away (had it), port (taken there)."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.state = "off"
        self.address, self.port = "", 0
        self._sock: socket.socket | None = None
        self._bind: Callable[[str, int], socket.socket] | None = None

    def begin(self, address: str, port: int, sock: socket.socket | None, bind: Callable[[str, int], socket.socket]) -> None:
        """The server starts, with ``sock`` for the tunnel, or None when this computer does not have the address yet."""
        self.address, self.port, self._sock, self._bind = address, port, sock, bind
        self.state = "waiting" if sock is None else "listening"

    @property
    def message(self) -> str | None:
        """Why nobody gets in there now; None: they do, or there is no tunnel."""
        says = _SAYS.get(self.state)
        return says and says.format(address=self.address, port=self.port)

    async def watch(self, server: uvicorn.Server) -> None:
        if self.message:
            log.warning("%s", self.message)
        while self._bind is not None:
            before, self.state = self.state, await self._look(server)
            if self.message and self.state != before:
                log.warning("%s", self.message)
            elif self.state != before:
                log.info("the server answers on the WireGuard address %s", self.address)
            await asyncio.sleep(_CHECK_SECONDS)

    async def _look(self, server: uvicorn.Server) -> str:
        if self._sock is not None and self._sock.fileno() != -1:
            return "listening" if has_address(self.address) else "away"
        sock = None
        try:
            sock = self._bind(self.address, self.port)  # type: ignore[misc]
            await _listen(server, sock)
        except BaseException as exc:
            if sock is not None:
                sock.close()
            if not isinstance(exc, OSError):
                raise
            if exc.errno == errno.EADDRINUSE:
                return "port"
            return "waiting" if self._sock is None else "away"
        self._sock = sock
        return "listening"


async def _listen(server: uvicorn.Server, sock: socket.socket) -> None:
    """As ``uvicorn.Server.startup`` does for each socket it is given; its shutdown closes this one too."""
    config = server.config

    def protocol(_loop: asyncio.AbstractEventLoop | None = None) -> Any:
        return config.http_protocol_class(config=config, server_state=server.server_state, app_state=server.lifespan.state,
                                          _loop=_loop)  # type: ignore[call-arg]

    server.servers.append(await asyncio.get_running_loop().create_server(protocol, sock=sock, backlog=config.backlog))


TUNNEL = Tunnel()


def watched(kind: type[uvicorn.Server]) -> type[uvicorn.Server]:
    """``kind``, looking after the tunnel while it serves: its main loop begins when the app is ready."""

    class Watched(kind):  # type: ignore[misc, valid-type]
        async def main_loop(self) -> None:
            watching = asyncio.create_task(TUNNEL.watch(self))
            try:
                await super().main_loop()
            finally:  # before the shutdown closes the listeners
                watching.cancel()
                await asyncio.gather(watching, return_exceptions=True)

    return Watched
