"""A restart the dashboard asks for: what the server and the app that runs it say to each other, and the way back.

Public API: AT_START, APP, App, RESTARTING, Failure, failure, request, reply, Saved, saved, changed, PutBack, put_back,
explained, hand_back, notes, forget_notes.

The server asks on the pipe it reports its start on, the app answers on the server's stdin. Only the server that the app itself
started has those two, so no file, port or other user can ask. With the request goes, for each setting the restart brings in,
what the server runs on now: when the start fails, the app gives config.env those back. For a start of its own it has what
config.env held at the last one that worked. If the start after that fails as well, they were not the cause and config.env gets
the person's values again. All of it is kept in the app's memory only. What was refused is noted in ``put-back.json`` for the
dashboard, as the settings page shows values: no secret.
"""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from dotenv import dotenv_values

from . import ending, settings, settings_store
from .errors import ConfigError

__all__ = ["AT_START", "APP", "App", "RESTARTING", "Failure", "failure", "request", "reply", "Saved", "saved", "changed",
           "PutBack", "put_back", "explained", "hand_back", "notes", "forget_notes"]

# Settings the running server cannot take over: it reads them only when it starts, or its browser does.
AT_START = frozenset({
    "QWEN_HOST", "QWEN_PORT", "QWEN_DEBUG", "QWEN_BROWSER", "QWEN_BROWSER_HEADLESS", "QWEN_PROXY_BROWSER_PATH",
    "QWEN_CHROME", "QWEN_BROWSER_PROFILE", "QWEN_PROXY_UI", "QWEN_PROXY_MCP_MODEL", "QWEN_PROXY_MCP_TIMEOUT",
    "QWEN_PROXY_WIREGUARD",
})

RESTARTING = "restarting"
_REFUSED = ("update", "stopping", "busy")  # the app's other answers
ANSWER_SECONDS = 10.0  # longer than tray._ASK_SECONDS, after which the app no longer does it
_WRITE_SECONDS = 2.0
_ACCEPTED_SECONDS = 30.0  # a server that still runs then was not restarted: the page may ask again

Waiting = dict[str, tuple[str | None, str | None]]
"""KEY: what the server runs on, and what config.env holds, both as stored there; None: no such line."""


# ---------------------------------------------------------------------------
# The server's side


class App:
    """The app that started this server, as far as the server knows it."""

    def __init__(self) -> None:
        self.started = False  # by an app of whatever version
        self.gone = False
        self._pipe: BinaryIO | None = None
        self._asking: asyncio.Task[str | None] | None = None
        self._answer: asyncio.Future[str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._at = 0.0
        self.desktop = False  # The app also knows the dashboard's desktop commands.
        self._command: asyncio.Task[dict | None] | None = None
        self._tag = ""
        self._result: asyncio.Future[dict] | None = None

    def listen(self, pipe: BinaryIO) -> None:
        self._pipe = pipe

    @property
    def listens(self) -> bool:
        return self._pipe is not None

    @property
    def restarting(self) -> bool:
        """The app said yes a moment ago."""
        task = self._asking
        return (task is not None and task.done() and not task.cancelled() and task.result() == RESTARTING
                and time.monotonic() - self._at < _ACCEPTED_SECONDS)

    async def restart(self, waiting: Waiting) -> str | None:
        """Ask for a restart, once for all who ask at the same time. The app's answer; None: it gave none."""
        if self._command is not None and not self._command.done():
            return "busy"
        if self._asking is None or (self._asking.done() and not self.restarting):
            self._asking = asyncio.ensure_future(self._ask(waiting))
        return await asyncio.shield(self._asking)

    async def _ask(self, waiting: Waiting) -> str | None:
        self._loop = asyncio.get_running_loop()
        self._answer = self._loop.create_future()
        if not await ending.within(_WRITE_SECONDS, self._send, json.dumps({"restart": waiting}).encode("ascii") + b"\n"):
            return None
        try:
            answer = await asyncio.wait_for(self._answer, ANSWER_SECONDS)
        except asyncio.TimeoutError:
            return None
        self._at = time.monotonic()
        return answer

    async def command(self, action: str, fields: dict) -> dict | None:
        """One at a time on the same pipe as restart. A client going away does not free the pipe."""
        if (self.restarting or self._asking is not None and not self._asking.done()
                or self._command is not None and not self._command.done()):
            return {"error": "busy"}
        self._command = asyncio.create_task(self._exchange(action, fields))
        return await asyncio.shield(self._command)

    async def _exchange(self, action: str, fields: dict) -> dict | None:
        self._loop = asyncio.get_running_loop()
        self._tag = secrets.token_hex(16)
        self._result = self._loop.create_future()
        body = {"desktop": action, "tag": self._tag, "at": time.monotonic(), "fields": fields}
        if not await ending.within(_WRITE_SECONDS, self._send, json.dumps(body).encode("ascii") + b"\n"):
            return None
        try:
            return await asyncio.wait_for(self._result, 30 if action == "check" else ANSWER_SECONDS)
        except asyncio.TimeoutError:
            return None

    def _send(self, line: bytes) -> bool:
        pipe = self._pipe
        if pipe is None:
            return False
        try:
            pipe.write(line)
            pipe.flush()
        except (OSError, ValueError):  # this server ends soon, too
            self._pipe, self.gone = None, True
            with suppress(OSError, ValueError):
                pipe.close()
            return False
        return True

    def hear(self, line: bytes) -> None:
        """A line from the app, on the thread that reads stdin."""
        message = _message(line)
        answer = message.get("restart")
        if self._loop is None:
            return
        with suppress(RuntimeError):  # A late reply after shutdown must not end the stdin watcher.
            if isinstance(answer, str) and answer in (RESTARTING, *_REFUSED):
                self._loop.call_soon_threadsafe(self._heard, answer)
            elif isinstance(message.get("result"), dict):
                self._loop.call_soon_threadsafe(self._received, message.get("tag"), message["result"])

    def _received(self, tag: str, result: dict) -> None:
        if tag == self._tag and self._result is not None and not self._result.done():
            self._result.set_result(result)

    def _heard(self, answer: str) -> None:
        if self._answer is not None and not self._answer.done():
            self._answer.set_result(answer)


APP = App()


def _message(line: bytes) -> dict:
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return message if isinstance(message, dict) else {}


# ---------------------------------------------------------------------------
# The app's side


def request(line: bytes) -> Waiting | None:
    """What a line from the server asks to restart with; None: it asks for nothing."""
    waiting = _message(line).get("restart")
    if not isinstance(waiting, dict):
        return None
    for key, pair in waiting.items():
        if key not in settings.SPECS_BY_KEY or not isinstance(pair, list) or len(pair) != 2:
            return None
        if any(raw is not None and (not isinstance(raw, str) or "\n" in raw or "\r" in raw) for raw in pair):
            return None
    return {key: (runs, saved) for key, (runs, saved) in waiting.items()}


def reply(answer: str) -> bytes:
    return json.dumps({"restart": answer}).encode("ascii") + b"\n"


@dataclass(frozen=True)
class Failure:
    """Why a start failed, for the page, and the settings that can be the cause (None: any)."""

    why: str = "The server did not start."
    keys: frozenset[str] | None = None


_FAILED: dict[str, tuple[str, tuple[str, ...] | None]] = {
    "port": ("Port {port} is in use by another program.", ("QWEN_PORT", "QWEN_HOST")),
    "external": ("Another qwen-proxy already runs on port {port}.", ("QWEN_PORT", "QWEN_HOST")),
    "permission": ("This computer does not let qwen-proxy use port {port}.", ("QWEN_PORT", "QWEN_HOST")),
    "wireguard_port": ("Port {port} is in use on the WireGuard address.", ("QWEN_PORT", "QWEN_PROXY_WIREGUARD")),
    "tunnel": ("This computer does not have the WireGuard address {address} now.", ("QWEN_PROXY_WIREGUARD",)),
    "setting": ("qwen-proxy cannot use the saved value of {key}.", ()),
    "package": ("The Python package {name} is missing.", ()),
    "launch": ("Python could not be started.", ()),
    "crash": ("The server stopped with an error while it started ({type}).", None),
    "crash_logged": ("The server stopped with an error while it started ({type}).", None),
    "timeout": ("The server was not ready in time.", None),
    "exit": ("The server ended while it started.", None),
}


def failure(kind: str, **fields: Any) -> Failure:
    why, keys = _FAILED[kind]
    if kind == "setting":
        keys = (fields["key"],)
    return Failure(why.format(**fields), None if keys is None else frozenset(keys))


@dataclass(frozen=True)
class Saved:
    """What config.env held at a start: the values, and the lines they are written in."""

    values: dict[str, str]
    lines: dict[str, str]


@dataclass(frozen=True)
class PutBack:
    """One time that settings were put back, with what it takes to undo that."""

    keys: list[str]
    failed: Failure
    before: str  # config.env, with what the person had saved...
    after: str  # ...and as it was left
    earlier: list[dict[str, str | None]]


def saved() -> Saved:
    """The settings that config.env decides: no environment or .env file wins over it."""
    layers = settings.read_layers()
    text = _read()
    values = {key: raw for key, raw in _values(text).items()
              if key in settings.SPECS_BY_KEY and key not in layers.env and key not in layers.dotenv}
    return Saved(values, _lines(text, values))


def changed(worked: Mapping[str, str], tried: Mapping[str, str], failed: Failure) -> Waiting:
    """What a start of the app's own brought in since the last one that ``worked``. The server may have taken over some of it
    long ago, so a failure without a known cause counts only against what is read at a start."""
    keys = [key for key in {**worked, **tried} if worked.get(key) != tried.get(key)
            and (failed.keys is not None or key in AT_START)]
    return {key: (worked.get(key), tried.get(key)) for key in keys
            if "\n" not in worked.get(key, "") + tried.get(key, "")}  # config.env is rewritten line by line


def put_back(waiting: Waiting, failed: Failure, worked: Saved | None = None) -> PutBack | None:
    """Give config.env what the server last ran on, for the settings that can be the cause and that nobody changed since the
    request; None: there are none. A value that the last start that ``worked`` had gets its line of then. Raises OSError or
    ValueError when a file cannot be read or written."""
    before = _read()
    stored = _values(before)
    keys = [key for key, (_, tried) in waiting.items()
            if (failed.keys is None or key in failed.keys) and stored.get(key) == tried]
    if not keys:
        return None
    lines = {key: _line(key, waiting[key][0], worked) for key in keys}
    after = _with_lines(before, lines)
    back = _values(after)
    earlier = notes()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    fresh = [{"key": key, "refused": _shown(key, stored.get(key)), "back": _shown(key, back.get(key)), "why": failed.why,
              "at": now} for key in keys]
    _note([*(note for note in earlier if note["key"] not in keys), *fresh])  # first: then nothing is lost unseen
    try:
        settings_store._write_atomic(settings.config_file_path(), after)
    except BaseException:
        _note(earlier)
        raise
    return PutBack(keys, failed, before, after, earlier)


def explained(undone: PutBack, then: Failure) -> bool:
    """Whether the settings are to blame although the next start failed as well, ``then``. A port that is taken is, whatever
    comes next; the address of a tunnel is not when the one before is missing, too."""
    keys = undone.failed.keys
    return keys is not None and ("QWEN_PORT" in keys or keys != then.keys)


def hand_back(undone: PutBack) -> None:
    """The settings were not the cause: config.env gets the person's again, but for what somebody changed since, and no note
    blames them. Raises as :func:`put_back` does."""
    now = _read()
    if now == undone.after:
        text = undone.before
    else:
        stored, ours, theirs = _values(now), _values(undone.after), _values(undone.before)
        tried = Saved(theirs, _lines(undone.before, theirs))
        text = _with_lines(now, {key: _line(key, theirs.get(key), tried) for key in undone.keys
                                 if stored.get(key) == ours.get(key)})
    settings_store._write_atomic(settings.config_file_path(), text)
    _note([*(note for note in undone.earlier if note["key"] in undone.keys),
           *(note for note in notes() if note["key"] not in undone.keys)])


def _read() -> str:
    try:
        return settings.config_file_path().read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def _values(text: str) -> dict[str, str]:
    """As ``settings_store.stored_values`` reads them."""
    return {key: raw for key, raw in dotenv_values(stream=io.StringIO(text), interpolate=False).items() if raw is not None}


def _lines(text: str, values: Mapping[str, str]) -> dict[str, str]:
    """The line of each value, where one line is all of it."""
    found = {}
    for line in text.split("\n"):
        match = settings_store._ASSIGNMENT.match(line)
        if match and match[1] in values and _values(line).get(match[1]) == values[match[1]]:
            found[match[1]] = line.removesuffix("\r")
    return found


def _line(key: str, runs: str | None, kept: Saved | None) -> str | None:
    """The line that gives KEY what a server ``runs`` on, as it was ``kept`` if that is the same value."""
    line = kept.lines.get(key) if kept is not None else None
    if line is not None and _same(key, kept.values[key], runs):
        return line
    return None if runs is None else f"{key}={settings_store.quote_value(runs)}"


def _same(key: str, raw: str, runs: str | None) -> bool:
    if raw == runs or (runs is None and not raw.strip()):
        return True
    spec = settings.SPECS_BY_KEY[key]
    try:  # a server says what it made of the value: a path without ~, a list without spaces
        return settings.format_value(spec, settings.parse_value(spec, raw)) == runs
    except ConfigError:
        return False


def _with_lines(text: str, lines: Mapping[str, str | None]) -> str:
    """``text`` with these lines for these settings; None: without the setting."""
    out: list[str] = []
    done: set[str] = set()
    for line in text.split("\n"):
        match = settings_store._ASSIGNMENT.match(line)
        key = match[1] if match else ""
        if key not in lines:
            out.append(line)
            continue
        new = lines[key]
        if new is not None and key not in done:
            out.append(new + ("\r" if line.endswith("\r") else ""))
        done.add(key)
    if out[-1:] != [""]:
        out.append("")
    out[-1:-1] = [line for key, line in lines.items() if line is not None and key not in done]
    return "\n".join(out)


def _shown(key: str, raw: str | None) -> str | None:
    if raw is None:
        return None
    return "set" if settings_store.is_secret(key) else settings_store.mask(key, raw)


def _notes_path() -> Path:
    return settings.config_dir() / "put-back.json"


def _note(rows: list[dict[str, str | None]]) -> None:
    if rows:
        settings_store._write_atomic(_notes_path(), json.dumps(rows, indent=1) + "\n")
    else:
        forget_notes()


def notes() -> list[dict[str, str | None]]:
    """The settings that were put back and not yet acknowledged, oldest first."""
    try:
        rows = json.loads(_notes_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in rows if _is_note(row)] if isinstance(rows, list) else []


def _is_note(row: Any) -> bool:
    return (isinstance(row, Mapping) and row.keys() == {"key", "refused", "back", "why", "at"}
            and all(isinstance(row[name], str) for name in ("key", "why", "at")) and row["key"] in settings.SPECS_BY_KEY
            and all(row[name] is None or isinstance(row[name], str) for name in ("refused", "back")))


def forget_notes() -> None:
    _notes_path().unlink(missing_ok=True)
