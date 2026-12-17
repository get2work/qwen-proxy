"""The record of Qwen chats this proxy created: ``~/.qwen-proxy/chats.json``.

Public API: ChatRecord, ChatLog, CHATS, chats_path, build_title, title_source, parse_age.

Every chat the client creates is added here (id, login, project, model, times);
``last_used`` is touched when a later turn continues it. ``qwen-proxy chats``
lists and prunes ONLY chats in this record, so chats the user made in the web
app are never touched.

Writes are debounced (at most one every ``flush_every`` s, plus one at shutdown)
and merge with what is on disk, so a ``chats prune`` run next to a running
server is not undone by the server's next write: the server re-adds only the
chats it created itself, and a touch of a chat no longer on disk is dropped.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from .settings import config_file_path

__all__ = [
    "ChatRecord", "ChatLog", "CHATS", "chats_path", "build_title", "first_line", "title_source", "parse_age", "TITLE_MAX",
]

log = logging.getLogger(__name__)

TITLE_MAX = 100  # chat.qwen.ai's rename box allows 100 characters
MAX_RECORDS = 5000
FLUSH_EVERY = 5.0
_FORMAT = 1
_PLACEHOLDER = re.compile(r"\{(project|first|model|date|time)\}")
_TITLE_OFF = ("", "0", "off", "false", "no", "none")
_AGE = re.compile(r"(\d+)\s*([dhm])")
_AGE_UNITS = {"d": 86400, "h": 3600, "m": 60}


def chats_path() -> Path:
    """``chats.json`` next to the config file (``$QWEN_PROXY_CONFIG``'s folder, else ``~/.qwen-proxy``)."""
    return config_file_path().parent / "chats.json"


@dataclass
class ChatRecord:
    """One chat qwen-proxy created. ``account`` is the login id (sha256 of the API key; None = the browser's login)."""

    id: str
    account: str | None
    project_id: str | None
    project: str | None
    title: str | None
    model: str
    created: float
    last_used: float

    @classmethod
    def from_json(cls, item: Any) -> ChatRecord | None:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            return None
        names = {f.name for f in fields(cls)}
        values = {k: v for k, v in item.items() if k in names}
        try:
            record = cls(**{"account": None, "project_id": None, "project": None, "title": None, "model": "",
                            "created": 0.0, "last_used": 0.0, **values})
            record.created, record.last_used = float(record.created), float(record.last_used)
        except (TypeError, ValueError):
            return None
        return record


class ChatLog:
    """The chats.json store. ``path=None`` follows :func:`chats_path` (so tests that move HOME see the move)."""

    def __init__(
        self, path: Path | None = None, *, clock: Callable[[], float] = time.time,
        flush_every: float = FLUSH_EVERY, max_records: int = MAX_RECORDS,
    ) -> None:
        self._path = path
        self._clock = clock
        self.flush_every = flush_every
        self.max_records = max_records
        self._loaded_from: Path | None = None
        self._records: dict[str, ChatRecord] = {}
        self._new: set[str] = set()       # created here and not yet on disk
        self._dirty: set[str] = set()     # changed here since the last write
        self._removed: set[str] = set()
        self._last_write = 0.0
        self._timer: asyncio.TimerHandle | None = None
        self._atexit = False

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else chats_path()

    # -- reading -----------------------------------------------------------------

    def _read(self, path: Path) -> dict[str, ChatRecord]:
        """The records on disk. A corrupt file is moved aside (WARNING) and counts as empty."""
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            log.warning("cannot read %s (%s); chats are recorded in memory only until it is readable", path, exc)
            return {}
        try:
            data = json.loads(text)
            items = data["chats"] if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise ValueError("no 'chats' list")
        except (ValueError, KeyError, TypeError) as exc:
            aside = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
            try:
                os.replace(path, aside)
                log.warning("%s is unreadable (%s); moved it to %s and started a new record", path, exc, aside.name)
            except OSError as move_error:
                log.warning("%s is unreadable (%s) and could not be moved aside (%s); starting a new record",
                            path, exc, move_error)
            return {}
        records: dict[str, ChatRecord] = {}
        for item in items:
            record = ChatRecord.from_json(item)
            if record is not None:
                records[record.id] = record
        return records

    def _ensure(self) -> dict[str, ChatRecord]:
        path = self.path
        if self._loaded_from != path:
            # A new file (first use, or a test moved HOME): state kept for the old one is dropped.
            self._records = self._read(path)
            self._new.clear()
            self._dirty.clear()
            self._removed.clear()
            self._loaded_from = path
        return self._records

    def records(self) -> list[ChatRecord]:
        """Every record, oldest use first (re-read from disk, merged with unsaved changes)."""
        self._merge_disk()
        return sorted(self._records.values(), key=lambda r: r.last_used)

    def get(self, chat_id: str) -> ChatRecord | None:
        return self._ensure().get(chat_id)

    # -- changes -----------------------------------------------------------------

    def add(self, record: ChatRecord) -> None:
        """Record a chat this proxy just created."""
        self._ensure()[record.id] = record
        self._new.add(record.id)
        self._dirty.add(record.id)
        self._removed.discard(record.id)
        self._changed()

    def touch(self, chat_id: str) -> None:
        """A turn continued ``chat_id``: update its last use. Unknown ids (the user's own chats) are ignored."""
        record = self._ensure().get(chat_id)
        if record is None:
            return
        record.last_used = self._clock()
        self._dirty.add(chat_id)
        self._changed()

    def set_title(self, chat_id: str, title: str) -> None:
        record = self._ensure().get(chat_id)
        if record is None:
            return
        record.title = title
        self._dirty.add(chat_id)
        self._changed()

    def remove(self, chat_ids: Iterable[str]) -> int:
        """Drop ids from the record (not from Qwen) and write at once. Returns how many were recorded."""
        records = self._ensure()
        count = 0
        for chat_id in chat_ids:
            if records.pop(chat_id, None) is not None:
                count += 1
            self._removed.add(chat_id)
            self._new.discard(chat_id)
            self._dirty.discard(chat_id)
        self.flush()
        return count

    # -- writing -----------------------------------------------------------------

    def _changed(self) -> None:
        if not self._atexit:
            self._atexit = True
            atexit.register(self.flush_quietly)
        wait = self._last_write + self.flush_every - time.monotonic()
        if wait <= 0:
            self.flush_quietly()
            return
        if self._timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop: the next change, or the exit hook, writes it
        self._timer = loop.call_later(wait, self._timer_fired)

    def _timer_fired(self) -> None:
        self._timer = None
        self.flush_quietly()

    def _merge_disk(self) -> dict[str, ChatRecord]:
        """Disk state with this process's changes applied; becomes the in-memory state."""
        mine = self._ensure()
        merged = self._read(self.path)
        for chat_id in self._dirty:
            record = mine.get(chat_id)
            if record is None:
                continue
            on_disk = merged.get(chat_id)
            if on_disk is None and chat_id not in self._new:
                continue  # deleted by `chats prune`/`forget` meanwhile
            if on_disk is not None:
                record.last_used = max(record.last_used, on_disk.last_used)
                record.title = record.title or on_disk.title
            merged[chat_id] = record
        for chat_id in self._removed:
            merged.pop(chat_id, None)
        if len(merged) > self.max_records:
            for record in sorted(merged.values(), key=lambda r: r.last_used)[: len(merged) - self.max_records]:
                del merged[record.id]
        self._records = merged
        return merged

    def flush(self) -> None:
        """Write pending changes now (atomic). Raises OSError."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._loaded_from is None or not (self._dirty or self._removed):
            return
        if self._loaded_from != self.path:
            self._ensure()  # the file moved under us: the old changes belong to the old file
            return
        from .settings_store import _write_atomic

        merged = self._merge_disk()
        items = [asdict(r) for r in sorted(merged.values(), key=lambda r: r.created)]
        _write_atomic(self.path, json.dumps({"version": _FORMAT, "chats": items}, ensure_ascii=False, indent=1) + "\n")
        self._new.clear()
        self._dirty.clear()
        self._removed.clear()
        self._last_write = time.monotonic()

    def flush_quietly(self) -> None:
        """:meth:`flush`, logging instead of raising: recording chats must never break serving."""
        try:
            self.flush()
        except OSError as exc:
            log.warning("could not write %s: %s", self.path, exc)


CHATS = ChatLog()


# ---------------------------------------------------------------------------
# Titles


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "") for part in content
            if isinstance(part, dict) and part.get("type") in ("text", "input_text")
        )
    return ""


def first_line(text: str) -> str | None:
    """The first non-empty line of ``text``, whitespace collapsed."""
    return next((_collapse(line) for line in text.splitlines() if line.strip()), None)


def title_source(messages: list[dict[str, Any]]) -> str | None:
    """The first non-empty line of the first user message (never a system prompt), whitespace collapsed.

    None when the turn answers tool results: that is a follow-up, not a new conversation.
    """
    turns = [m for m in messages if isinstance(m, dict) and m.get("role") not in ("system", "developer")]
    if turns and turns[-1].get("role") in ("tool", "function"):
        return None
    first = next((m for m in turns if m.get("role") == "user"), None)
    return first_line(_text_of(first.get("content"))) if first is not None else None


def build_title(template: str | None, *, first: str, project: str | None, model: str, now: float | None = None) -> str | None:
    """The title from ``QWEN_PROXY_CHAT_TITLE``; None when renaming is off or the result is empty.

    ``{project}`` is the project name followed by ": " (empty without a project), so the
    default ``{project}{first}`` reads "my-app: fix the build". The result is cut to 100 characters.
    """
    if template is None or template.strip().lower() in _TITLE_OFF:
        return None
    stamp = time.localtime(time.time() if now is None else now)
    values = {
        "project": f"{project}: " if project else "",
        "first": first,
        "model": model,
        "date": time.strftime("%Y-%m-%d", stamp),
        "time": time.strftime("%H:%M", stamp),
    }
    title = _collapse(_PLACEHOLDER.sub(lambda m: values[m.group(1)], template))
    if not title:
        return None
    return title if len(title) <= TITLE_MAX else title[: TITLE_MAX - 1].rstrip() + "…"


def parse_age(text: str) -> float:
    """``7d``, ``12h``, ``30m`` (or a sum such as ``1d12h``) in seconds. Raises ValueError."""
    compact = text.strip().lower()
    parts = _AGE.findall(compact)
    if not parts or _AGE.sub("", compact).strip():
        raise ValueError(f"age {text!r}: use a number with d, h or m, e.g. 7d, 12h, 30m")
    return float(sum(int(n) * _AGE_UNITS[unit] for n, unit in parts))
