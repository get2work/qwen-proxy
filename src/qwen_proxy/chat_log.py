"""The record of Qwen chats this proxy created: ``~/.qwen-proxy/chats.json``.

Public API: ChatRecord, ChatLog, CHATS, chats_path, build_title, chat_title, title_source, needs_title, parse_age,
select.

Every chat the client creates is added here (id, login, project, model, times);
``last_used`` is touched when a later turn continues it. ``qwen-proxy chats``
lists and prunes ONLY chats in this record, so chats the user made in the web
app are never touched.

Writes are debounced (at most one every ``flush_every`` s, plus one at shutdown)
and merge with what is on disk, so a ``chats prune`` run next to a running
server is not undone by the server's next write: the server re-adds only the
chats it created itself, and a touch of a chat no longer on disk is dropped.
The file is replaced whole, so a write that is cut off leaves the old one.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import logging
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .contracts import is_chat_id, is_chat_uuid
from .settings import config_dir, config_file_path

__all__ = [
    "ChatRecord", "ChatLog", "CHATS", "chats_path", "build_title", "chat_title", "first_line", "title_source",
    "needs_title", "parse_age", "select", "TITLE_MAX", "SOURCE_MAX",
]

log = logging.getLogger(__name__)

TITLE_MAX = 100  # chat.qwen.ai's rename box allows 100 characters
SOURCE_MAX = 200  # the cleaned request kept per chat, so `chats retitle` can title it again
MAX_RECORDS = 5000
FLUSH_EVERY = 5.0
_FORMAT = 1
_PLACEHOLDER = re.compile(r"\{(project|first|model|date|time)\}")
_TITLE_OFF = ("", "0", "off", "false", "no", "none")
_AGE = re.compile(r"(\d+)\s*([dhm])")
_AGE_UNITS = {"d": 86400, "h": 3600, "m": 60}
_AGE_DIGITS = 9  # a float holds any sum of these; hundreds of digits overflowed


def chats_path() -> Path:
    """``chats.json`` next to the config file (``$QWEN_PROXY_CONFIG``'s folder, else ``~/.qwen-proxy``)."""
    return config_file_path().parent / "chats.json"


# pytest imports this module before any fixture moves HOME, so these are the user's real folders.
_REAL_DIRS: tuple[Path, ...] = (config_dir(), chats_path().parent) if "pytest" in sys.modules else ()


def _is_real(path: Path) -> bool:
    target = path.resolve()
    return any(target.is_relative_to(folder.resolve()) for folder in _REAL_DIRS)


@dataclass
class ChatRecord:
    """One chat qwen-proxy created. ``account`` is the login id (sha256 of the API key; None = the browser's login).

    ``title_source`` is ``{first}`` of its title as worked out when it was created ("" = nothing usable, so the
    title says when it was made; None = a record older than that field).
    """

    id: str
    account: str | None
    project_id: str | None
    project: str | None
    title: str | None
    model: str
    created: float
    last_used: float
    title_source: str | None = None

    @classmethod
    def from_json(cls, item: Any) -> ChatRecord | None:
        if not isinstance(item, dict) or not is_chat_id(item.get("id")):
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


@dataclass
class _Changes:
    """What a write adds to the file, apart from the live state, for a thread to write (:meth:`ChatLog.flush_apart`)."""

    target: Path
    mine: dict[str, ChatRecord]
    new: set[str]
    removed: set[str]
    done: threading.Event = field(default_factory=threading.Event)
    error: Exception | None = None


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
        self._warned: set[str] = set()
        self._running: Counter[str] = Counter()  # turns that run in a chat now
        self._last_write = 0.0
        self._timer: asyncio.TimerHandle | None = None
        self._apart = False  # the server is stopping: nothing is written on its event loop any more
        self._writing: _Changes | None = None  # what a thread writes for flush_apart()
        self._atexit = False
        self._under_test = "pytest" in sys.modules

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
        bad = [item["id"] for item in items if isinstance(item, dict) and "id" in item and not is_chat_id(item["id"])]
        if bad:
            log.warning("%s: ignoring %d record(s) whose id is not a Qwen chat id: %s",
                        path, len(bad), ", ".join(repr(i) for i in bad[:5]))
        records: dict[str, ChatRecord] = {}
        for item in items:
            record = ChatRecord.from_json(item)
            if record is not None:
                records[record.id] = record
        odd = [i for i in records if not is_chat_uuid(i) and i not in self._warned]
        if odd:
            self._warned.update(odd)
            log.warning("%s: %d recorded chat id(s) are not UUIDs, as real Qwen chat ids are; `chats prune` never "
                        "deletes them: %s", path, len(odd), ", ".join(repr(i) for i in odd[:5]))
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

    def in_project(self, name: str) -> list[ChatRecord]:
        """The chats recorded in the project ``name`` (any case), as last read."""
        return [r for r in self._ensure().values() if (r.project or "").casefold() == name.casefold()]

    @contextlib.contextmanager
    def running(self, chat_id: str | None) -> Iterator[None]:
        """A turn runs in ``chat_id`` (None: in a new one): :meth:`touch` says so only at its end."""
        if chat_id is None:
            yield
            return
        self._running[chat_id] += 1
        try:
            yield
        finally:
            self._running[chat_id] -= 1
            if not self._running[chat_id]:
                del self._running[chat_id]

    def is_running(self, chat_id: str) -> bool:
        return chat_id in self._running

    # -- changes -----------------------------------------------------------------

    def add(self, record: ChatRecord) -> None:
        """Record a chat this proxy just created."""
        if not is_chat_id(record.id):
            log.warning("not recording chat %r: not a Qwen chat id", record.id)
            return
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
            atexit.register(self._at_exit)
        if self._apart:
            return
        wait =  self._last_write + self.flush_every - time.monotonic()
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

    def _merge_disk(self, path: Path | None = None) -> dict[str, ChatRecord]:
        """Disk state with this process's changes applied; becomes the in-memory state."""
        mine = self._ensure()
        self._records = self._merged(path or self.path, {i: mine[i] for i in self._dirty if i in mine}, self._new, self._removed)
        return self._records

    def _merged(self, path: Path, mine: dict[str, ChatRecord], new: set[str], removed: set[str]) -> dict[str, ChatRecord]:
        merged = self._read(path)
        for chat_id, record in mine.items():
            on_disk = merged.get(chat_id)
            if on_disk is None and chat_id not in new:
                continue  # deleted by `chats prune`/`forget` meanwhile
            if on_disk is not None:
                record.last_used = max(record.last_used, on_disk.last_used)
                record.title = record.title or on_disk.title
                if record.title_source is None:
                    record.title_source = on_disk.title_source
            merged[chat_id] = record
        for chat_id in removed:
            merged.pop(chat_id, None)
        if len(merged) > self.max_records:
            for record in sorted(merged.values(), key=lambda r: r.last_used)[: len(merged) - self.max_records]:
                del merged[record.id]
        return merged

    def flush(self) -> None:
        """Write pending changes now (atomic) to the file they were loaded from. Raises OSError.

        Under pytest a write into the user's real ``~/.qwen-proxy`` raises RuntimeError instead.
        """
        target = self._to_write()
        if target is None:
            return
        self._write(target, self._merge_disk(target))
        self._new.clear()
        self._dirty.clear()
        self._removed.clear()
        self._last_write = time.monotonic()

    def _to_write(self) -> Path | None:
        """The file that has changes waiting for it."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        target = self._loaded_from
        if target is None or not (self._dirty or self._removed):
            return None
        if target != self.path:
            self._ensure()  # the file moved under us: the old changes belong to the old file
            return None
        if self._under_test and _is_real(target):
            raise RuntimeError(f"refusing to write {target} under pytest: a test leaked the real home")
        return target

    @staticmethod
    def _write(target: Path, records: dict[str, ChatRecord]) -> None:
        from .settings_store import _write_atomic

        items = [asdict(r) for r in sorted(records.values(), key=lambda r: r.created)]
        _write_atomic(target, json.dumps({"version": _FORMAT, "chats": items}, ensure_ascii=False, indent=1) + "\n")

    async def flush_apart(self, seconds: float) -> bool:
        """:meth:`flush` for the server's shutdown: on a daemon thread, so a disk that hangs stops neither the event loop
        nor the end of the process. Whether everything was written in ``seconds``; a write that takes longer goes on, and
        the next call waits for that one rather than start another, so an older state never replaces a newer one. Until
        :meth:`flush_here` no change is written on the event loop."""
        from .ending import ended

        until = time.monotonic() + seconds
        self._apart = True
        try:
            while True:
                if self._writing is None:
                    target = self._to_write()
                    if target is None:
                        return True
                    self._writing = changes = _Changes(
                        target, {i: replace(self._records[i]) for i in self._dirty if i in self._records}, set(self._new),
                        set(self._removed))
                    threading.Thread(target=self._write_apart, args=(changes,), name="chats", daemon=True).start()
                changes = self._writing
                if not await ended(changes.done, until - time.monotonic()):
                    return False
                self._writing = None
                if changes.error is not None:
                    raise changes.error
                self._written(changes)
        except (OSError, RuntimeError) as exc:
            log.warning("could not write %s: %s", self.path, exc)
            return False

    def _write_apart(self, changes: _Changes) -> None:
        try:
            self._write(changes.target, self._merged(changes.target, changes.mine, changes.new, changes.removed))
        except Exception as exc:
            changes.error = exc if isinstance(exc, OSError) else RuntimeError(f"{type(exc).__name__}: {exc}")
        finally:
            changes.done.set()

    def _written(self, changes: _Changes) -> None:
        """Forget what is on disk now. The thread worked on copies (and may have completed them from the disk)."""
        for chat_id in list(self._dirty):
            record, copy = self._records.get(chat_id), changes.mine.get(chat_id)
            if record is None or (copy is not None and record.last_used <= copy.last_used
                                  and record.title in (copy.title, None)):
                self._dirty.discard(chat_id)
        self._new -= changes.mine.keys()
        self._removed -= changes.removed
        self._last_write = time.monotonic()

    def flush_here(self) -> None:
        """The shutdown is over: changes are written as they always are (a program that goes on after the server)."""
        self._apart = False

    def flush_quietly(self) -> None:
        """:meth:`flush`, logging instead of raising: recording chats must never break serving."""
        try:
            self.flush()
        except (OSError, RuntimeError) as exc:  # RuntimeError: the pytest guard on the real home
            log.warning("could not write %s: %s", self.path, exc)

    def _at_exit(self) -> None:
        # At exit a test's HOME is restored and its temp folder may be gone: write nothing then.
        target = self._loaded_from
        if self._writing is not None or self._under_test or target is None or not target.parent.is_dir():
            return  # _writing: the disk hangs, and would hold up the exit
        self.flush_quietly()

    def close(self) -> None:
        """Write pending changes, then forget the file and every state (tests: while HOME is still theirs)."""
        try:
            self.flush_quietly()
        finally:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._atexit:
                atexit.unregister(self._at_exit)
                self._atexit = False
            self._loaded_from = self._writing = None
            self._apart = False
            self._records = {}
            for state in (self._new, self._dirty, self._removed, self._warned):
                state.clear()
            self._last_write = 0.0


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


def title_source(messages: list[dict[str, Any]], skip: tuple[re.Pattern[str], ...] = ()) -> str:
    """What the person asked in the newest user message with anything left once a harness's context is taken out
    (``context_blocks``), as one sentence of at most :data:`SOURCE_MAX` characters. Never a system prompt.

    "" when no user message has words of the person's own (the title then says when the chat was made).
    """
    from .context_blocks import request_sentence, split_text

    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            found = request_sentence(split_text(_text_of(message.get("content")), skip).request, SOURCE_MAX)
            if found:
                return found
    return ""


def needs_title(record: ChatRecord) -> bool:
    """No title of ours yet, Qwen's "Untitled chat", or one made of a harness's ``[header]`` (before 2026-12-17)."""
    title = (record.title or "").strip()
    return not title or title.lower() == "untitled chat" or title.startswith("[")


def chat_title(
    template: str | None, *, source: str, project: str | None, model: str, now: float | None = None,
) -> str | None:
    """:func:`build_title` with ``source`` as ``{first}``; without one, "<project>: chat at HH:MM" (never "Untitled")."""
    if not source:
        clock = time.strftime("%H:%M", time.localtime(time.time() if now is None else now))
        source = f"{'chat' if project else 'Chat'} at {clock}"
    return build_title(template, first=source, project=project, model=model, now=now)


def build_title(template: str | None, *, first: str, project: str | None, model: str, now: float | None = None) -> str | None:
    """The title from ``QWEN_PROXY_CHAT_TITLE``; None when renaming is off or the result is empty.

    ``{project}`` is the project name followed by ": " (empty without a project), so the
    default ``{project}{first}`` reads "my-app: fix the build". The result is cut at a word to 100 characters.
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
    from .context_blocks import cut_words

    return cut_words(title, TITLE_MAX)


def parse_age(text: str) -> float:
    """``7d``, ``12h``, ``30m`` (or a sum such as ``1d12h``) in seconds. Raises ValueError."""
    compact = text.strip().lower()
    parts = _AGE.findall(compact)
    if not parts or _AGE.sub("", compact).strip():
        raise ValueError(f"age {text[:40]!r}: use a number with d, h or m, e.g. 7d, 12h, 30m")
    if any(len(n) > _AGE_DIGITS for n, _ in parts):
        raise ValueError(f"age {text[:20]!r}...: a number has more than {_AGE_DIGITS} digits")
    return float(sum(int(n) * _AGE_UNITS[unit] for n, unit in parts))


def select(
    records: Iterable[ChatRecord], *, account: str | None, older_than: float | None = None, project: str | None = None,
    every: bool = False, now: float | None = None,
) -> list[ChatRecord]:
    """The records of login ``account`` (every login with ``every``), unused for ``older_than`` seconds or more,
    in ``project`` (name or id) when given."""
    now = time.time() if now is None else now
    return [
        r for r in records
        if (every or r.account == account)
        and (older_than is None or now - r.last_used >= older_than)
        and (not project or project in (r.project, r.project_id))
    ]
