"""Private tray child: serve until stop or EOF on stdin, reporting startup once on stdout."""

from __future__ import annotations

import argparse
import json
import os
import threading
from contextlib import redirect_stderr, redirect_stdout
from typing import BinaryIO

from .errors import ConfigError


def _report(reply: BinaryIO, **message: int | str) -> None:
    # Closing the pipe also prevents a second report if shutdown fails.
    with reply:
        reply.write((json.dumps(message, separators=(",", ":")) + "\n").encode("ascii"))


def _serve(reply: BinaryIO) -> int:
    import uvicorn

    from . import cli
    from .settings import get_settings

    class TrayServer(uvicorn.Server):
        async def main_loop(self) -> None:
            # Uvicorn enters this only after lifespan startup and *all* listeners are ready.
            threading.Thread(target=self._watch_parent, daemon=True).start()
            try:
                settings = get_settings()  # Installed by cli._serve after reserving the sockets.
                _report(reply, port=self.config.port, ui=settings.ui, wireguard=settings.wireguard)
            except OSError:  # Parent disappeared during startup. Still run lifespan shutdown.
                self.should_exit = True
            await super().main_loop()

        def _watch_parent(self) -> None:
            # A separate reader avoids holding sys.stdin's lock at interpreter shutdown.
            try:
                with open(0, "rb", closefd=False) as commands:
                    for line in commands:
                        if line.rstrip(b"\r\n") == b"stop":
                            break
            except OSError:
                pass
            self.should_exit = True

    return cli._serve(argparse.Namespace(log_level=None), server_type=TrayServer)


def main() -> int:
    """Keep login prompts, logs and even native writes off the protocol pipe."""
    try:
        with os.fdopen(os.dup(1), "wb", buffering=0) as reply, open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            with redirect_stdout(sink), redirect_stderr(sink):
                reason = "Could not start the proxy. Check the listen address and port."
                try:
                    status = _serve(reply)
                    if reply.closed:
                        return status
                except ConfigError as exc:
                    if not isinstance(exc.__cause__, OSError):
                        reason = "Invalid proxy settings. Check the configuration."
                except (Exception, SystemExit, KeyboardInterrupt):
                    pass  # Exception text and uvicorn diagnostics may include credentials.
                if not reply.closed:
                    _report(reply, error=reason)
    except OSError:  # No parent pipe.
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
