"""A safe summary of the latest tray worker error. Never display a line from the log."""

from __future__ import annotations

import re
import stat
from datetime import datetime

from .settings import config_dir

__all__ = ["latest"]

_ERRORS = {
    "PermissionError": "The system refused access.",
    "FileNotFoundError": "A file was missing.",
    "TimeoutError": "An operation timed out.",
    "MemoryError": "The server ran out of memory.",
    "ImportError": "Python could not load a package.",
    "ValueError": "The server could not use a value.",
    "OSError": "The operating system reported an error.",
}


def latest() -> dict[str, str] | None:
    try:
        path = config_dir() / "tray-error.log"
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16384:
            return None
        with path.open("rb") as log:
            lines = log.read(512).decode("ascii").splitlines()
        if len(lines) < 4 or not lines[1].startswith("Error text is left out") or lines[2]:
            return None
        at, _, header = lines[0].partition(" ")
        if not header.startswith("qwen-proxy ") or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d", at):
            return None
        stamp = datetime.fromisoformat(at).isoformat(timespec="seconds")
        reason = _ERRORS.get(lines[3].partition(" [")[0], "The server encountered an unexpected error.")
        return {"at": stamp, "message": reason}
    except (OSError, ValueError):
        return None
