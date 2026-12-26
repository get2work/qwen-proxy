"""Private tray child: serve until stop or EOF on stdin, reporting startup or its failure once on stdout."""

from __future__ import annotations

import argparse
import errno
import json
import os
import platform
import sys
import threading
import time
import traceback
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from typing import BinaryIO

from . import __version__
from .errors import BindError, ConfigError

_ORPHAN_TIMEOUT = 20.0  # Longer than tray_process._shutdown waits before it kills us.
_LOG_BYTES = 16384


def _report(reply: BinaryIO, **message: int | str) -> None:
    # Closing the pipe also prevents a second report if shutdown fails.
    with reply:
        reply.write((json.dumps(message, separators=(",", ":")) + "\n").encode("ascii"))


def setting_key(exc: BaseException) -> str | None:
    """The known setting a ConfigError starts with. The rest of its text can quote the value."""
    if not isinstance(exc, ConfigError):
        return None
    from .settings import KEY_PATTERN, SPECS_BY_KEY

    match = KEY_PATTERN.match(str(exc))
    return match[0] if match and match[0] in SPECS_BY_KEY else None


def _log(exc: BaseException) -> bool:
    """Keep the latest unexpected failure. Masking only knows some secrets, so no exception text at all."""
    try:
        from .settings import config_dir
        from .settings_store import _write_atomic

        lines = [f"{datetime.now().astimezone().isoformat(timespec='seconds')} qwen-proxy {__version__}, "
                 f"Python {platform.python_version()}, {sys.platform}",
                 "Error text is left out because it can contain credentials. Newest error and call first."]
        todo, seen = [exc], []
        while todo and len(seen) < 10:
            exc = todo.pop(0)
            if exc is None or any(exc is old for old in seen):
                continue
            seen.append(exc)
            code = errno.errorcode.get(exc.errno) if isinstance(exc, OSError) else None
            lines += ["", type(exc).__name__ + (f" [{code}]" if code else "")]
            calls = [(frame.f_code, line) for frame, line in traceback.walk_tb(exc.__traceback__)]
            lines += [f"  {code.co_filename}:{line} in {code.co_name}" for code, line in calls[:-30:-1]]
            todo += [exc.__cause__ or exc.__context__, *_group(exc)]
        root = config_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = "\n".join(lines).encode("ascii", "backslashreplace")[:_LOG_BYTES - 1].decode("ascii")
        _write_atomic(root / "tray-error.log", text + "\n")
        return True
    except Exception:
        return False


def _group(exc: BaseException) -> tuple[BaseException, ...]:
    # Python 3.10 has no built-in ExceptionGroup, only anyio's.
    inner = getattr(exc, "exceptions", None)
    return inner if isinstance(inner, tuple) and all(isinstance(e, BaseException) for e in inner) else ()


def _failure(exc: BaseException) -> dict[str, int | str]:
    """What the parent may show: a known kind and checked fields, never exception text."""
    whole = exc
    while True:
        if isinstance(exc, SystemExit) and exc.__context__ is not None:  # Uvicorn logs the reason, then exits.
            exc = exc.__context__
        elif len(_group(exc)) == 1:
            exc, = _group(exc)
        else:
            break
    if isinstance(exc, BindError):
        cause = exc.__cause__
        if isinstance(cause, PermissionError):
            return {"error": "permission", "port": exc.port}
        if cause.errno == errno.EADDRINUSE:
            return {"error": "wireguard_port" if exc.wireguard else "port", "port": exc.port}
        exc = cause
    if key := setting_key(exc):
        return {"error": "setting", "key": key}
    if isinstance(exc, ModuleNotFoundError) and exc.name:
        return {"error": "package", "name": exc.name.partition(".")[0]}
    return {"error": "crash_logged" if _log(whole) else "crash", "type": type(exc).__name__}


def _app(argv: Sequence[str]) -> dict[str, str] | None:
    """What the app says after ``--app``: where the host and port that it puts into the environment come from. None: an app of
    a version that does not listen for a restart."""
    from .settings import SOURCES

    if argv[:1] != ["--app"]:
        return None
    sources = dict(word.split("=", 1) for word in argv[1:] if "=" in word)
    return {key: source for key, source in sources.items() if key in ("QWEN_HOST", "QWEN_PORT") and source in SOURCES}


def _serve(reply: BinaryIO) -> int:
    import uvicorn

    from . import cli, restarting
    from .settings import get_settings

    stopping = threading.Event()
    sources = _app(sys.argv[1:])
    restarting.APP.started = True

    def watch_parent() -> None:
        # A separate reader avoids holding sys.stdin's lock at interpreter shutdown.
        try:
            with open(0, "rb", closefd=False) as commands:
                for line in commands:
                    if line.rstrip(b"\r\n") == b"stop":
                        break
                    restarting.APP.hear(line)
        except OSError:
            pass
        stopping.set()
        # A killed tray cannot kill us. Don't keep the port if startup or shutdown hangs.
        time.sleep(_ORPHAN_TIMEOUT)
        os._exit(1)

    class TrayServer(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            threading.Thread(target=watch_parent, daemon=True).start()
            app = self.config.loaded_app
            failures = []

            async def watched(scope, receive, send) -> None:
                try:
                    await app(scope, receive, send)
                except Exception as exc:  # Uvicorn keeps only its text.
                    failures.append(exc)
                    raise

            self.config.loaded_app = watched
            ended = None
            try:
                await super().startup(sockets=sockets)
            except (OSError, SystemExit) as exc:
                ended = exc
            finally:
                self.config.loaded_app = app
            bind = ended.__context__ if isinstance(ended, SystemExit) else ended
            if isinstance(bind, OSError):
                raise BindError("cannot listen", host=self.config.host, port=self.config.port) from bind
            if failures and (ended or self.lifespan.should_exit):  # Older uvicorn returns.
                raise failures[0]
            if ended:
                raise ended

        async def main_loop(self) -> None:
            # Uvicorn enters this only after lifespan startup and *all* listeners are ready.
            try:
                settings = get_settings()  # Installed by cli._serve after reserving the sockets.
                for key, source in (sources or {}).items():
                    if source != "env":  # Only pinned by the app: a saved value does count at the next start.
                        settings.sources[key] = source
                        os.environ.pop(key, None)
                if sources is not None:
                    restarting.APP.desktop = "--desktop" in sys.argv[2:]
                    restarting.APP.listen(os.fdopen(os.dup(reply.fileno()), "wb"))
                _report(reply, port=self.config.port, ui=settings.ui, wireguard=settings.wireguard)
            except OSError:  # Parent disappeared during startup. Still run lifespan shutdown.
                self.should_exit = True
            await super().main_loop()

        async def on_tick(self, counter: int) -> bool:
            # Not while starting: uvicorn would then skip main_loop and the report.
            if stopping.is_set():
                self.should_exit = True
            return await super().on_tick(counter)

    return cli._serve(argparse.Namespace(log_level=None), server_type=TrayServer)


def main() -> int:
    """Keep login prompts, logs and even native writes off the protocol pipe."""
    try:
        with os.fdopen(os.dup(1), "wb", buffering=0) as reply, open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            with redirect_stdout(sink), redirect_stderr(sink):
                try:
                    status = _serve(reply)
                    if reply.closed:
                        return status
                except (Exception, SystemExit, KeyboardInterrupt) as exc:
                    if not reply.closed:
                        _report(reply, **_failure(exc))
                    elif isinstance(exc, Exception):
                        _log(exc)
    except OSError:  # No parent pipe.
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
