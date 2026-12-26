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
import contextvars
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
from queue import SimpleQueue
from typing import Any

from .contracts import is_chat_id, is_chat_uuid
from .settings import config_dir, config_file_path

__all__ = [
    "HistoryError", "ChatRecord", "ChatLog", "CHATS", "CREATOR", "chats_path", "build_title", "chat_title", "first_line", "title_source",
    "needs_title", "parse_age", "select", "TITLE_MAX", "SOURCE_MAX", "OWNER_WAIT",
]

log = logging.getLogger(__name__)

TITLE_MAX = 100  # chat.qwen.ai's rename box allows 100 characters
SOURCE_MAX = 200  # the cleaned request kept per chat, so `chats retitle` can title it again
MAX_RECORDS = 5000
FLUSH_EVERY = 5.0
OWNER_WAIT = 3.0  # never hold a new chat for a full login timeout just for the record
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


# The login of this task's actual chats/new send, not the one in the tab when the answer arrives.
CREATOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("chat_creator", default=None)


@dataclass
class ChatRecord:
    """One chat qwen-proxy created. ``account`` is the account id, API key hash, or None for the default browser.
    ``owner`` is the account-scoped login fingerprint at creation. Without it a chat can only be forgotten.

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
    owner: str | None = field(default=None, repr=False)

    def same_title(self, before: ChatRecord | None) -> bool:
        """A turn may have touched the chat while Qwen answered. Never title a replacement or undo another rename."""
        return before is None or (self.id, self.account, self.owner, self.created, self.title) == (
            before.id, before.account, before.owner, before.created, before.title)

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
        if not isinstance(record.owner, str) or not re.fullmatch("[0-9a-f]{64}", record.owner):
            record.owner = None
        return record


class HistoryError(OSError):
    """The chat list could not be read or saved in time."""


@dataclass
class _Changes:
    mine: dict[str, ChatRecord]
    new: set[str]
    titles: dict[str, ChatRecord | None]
    removed: set[str]

    def apply(self, records: dict[str, ChatRecord]) -> None:
        for key, record in self.mine.items():
            if key in self.new:
                records[key] = record
            elif key in records:  # a CLI may have forgotten it, or changed another field
                other = records[key]
                other.last_used = max(record.last_used, other.last_used)
                # A CLI may have renamed the chat between the final read and this locked write.
                if key in self.titles and other.same_title(self.titles[key]):
                    other.title = record.title
        for key in self.removed:
            records.pop(key, None)


@dataclass
class _Job:
    target: Path
    revision: int
    changes: _Changes | None  # None: read only
    loop: asyncio.AbstractEventLoop | None
    exiting: bool = False
    done: threading.Event = field(default_factory=threading.Event)
    taken: asyncio.Event = field(default_factory=asyncio.Event)
    records: dict[str, ChatRecord] = field(default_factory=dict)
    error: OSError | None = None


_WAIT = 5.0
_EXIT_WAIT = 2.0


def _loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


class ChatLog:
    """One owner of the live records (the server loop or the command), one disk job at a time.

    Every job is taken over before the next can start, even when its caller went away or its loop closed.
    Only a successful write clears changes, and only through the revision it copied.
    """

    def __init__(
        self, path: Path | None = None, *, clock: Callable[[], float] = time.time,
        flush_every: float = FLUSH_EVERY, max_records: int = MAX_RECORDS,
    ) -> None:
        self._path = path
        self._clock = clock
        self.flush_every = flush_every
        self.max_records = max_records
        self._loaded_from: Path | None = None
        self._ready = False
        self._records: dict[str, ChatRecord] = {}
        self._revision = 0
        self._new: dict[str, int] = {}
        self._dirty: dict[str, int] = {}
        self._titles: dict[str, tuple[int, ChatRecord | None]] = {}
        self._removed: dict[str, int] = {}
        self._warned: set[str] = set()
        self._running: Counter[str] = Counter()
        self._last_write = 0.0
        self._timer: asyncio.TimerHandle | None = None
        self._timer_loop: asyncio.AbstractEventLoop | None = None
        self._due = False
        self._apart = False
        self._saving = 0
        self._job: _Job | None = None
        self._queue: SimpleQueue[_Job | None] | None = None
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
                log.warning("%s is unreadable (%s) and could not be moved aside (%s)", path, exc, move_error)
                raise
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

    def _use_path(self) -> None:
        target = self.path
        if target != self._loaded_from:
            self._cancel_timer()
            self._loaded_from, self._ready = target, False
            self._due = False
            self._records = {}
            for changes in (self._new, self._dirty, self._titles, self._removed):
                changes.clear()
        if self._job is not None and self._job.done.is_set():
            self._finish(self._job)

    def _ensure(self) -> dict[str, ChatRecord]:
        self._use_path()
        if not self._ready and _loop() is None:
            self.records()
        return self._records

    def current(self) -> Iterable[ChatRecord]:
        """As last read. On the server call ready() or records_apart() before relying on it."""
        return self._ensure().values()

    def records(self) -> list[ChatRecord]:
        """Command line: refresh from disk, keeping pending changes."""
        self._use_path()
        self._join()
        self._sync(write=False)
        return sorted(self._records.values(), key=lambda r: r.last_used)

    def start(self) -> None:
        """Begin loading without delaying the server's startup."""
        self._use_path()
        if not self._ready and self._job is None:
            self._submit(write=False)

    async def ready(self) -> None:
        """Before account selection: never mistake an unread file for an unknown chat."""
        self._use_path()
        until = time.monotonic() + _WAIT
        while not self._ready:
            job = self._job or self._submit(write=False)
            await self._wait(job, until)

    async def records_apart(self) -> list[ChatRecord]:
        """Refresh after any earlier operation, including one whose caller timed out."""
        self._use_path()
        until = time.monotonic() + _WAIT
        while self._job is not None:
            await self._wait(self._job, until, check=False)
        await self._wait(self._submit(write=False), until)
        return sorted(self._records.values(), key=lambda r: r.last_used)

    def get(self, chat_id: str) -> ChatRecord | None:
        return self._ensure().get(chat_id)

    def in_project(self, name: str) -> list[ChatRecord]:
        """The chats recorded in the project ``name`` (any case), as last read."""
        return [r for r in self.current() if (r.project or "").casefold() == name.casefold()]

    @contextlib.contextmanager
    def running(self, chat_id: str | None) -> Iterator[Callable[[str], None]]:
        """A turn runs in ``chat_id`` (None: in a new one): :meth:`touch` says so only at its end. Gives a function for
        the chats that the turn makes meanwhile."""
        held: list[str] = []

        def hold(more: str) -> None:
            held.append(more)
            self._running[more] += 1

        if chat_id is not None:
            hold(chat_id)
        try:
            yield hold
        finally:
            for mine in held:
                self._running[mine] -= 1
                if not self._running[mine]:
                    del self._running[mine]

    def is_running(self, chat_id: str) -> bool:
        return chat_id in self._running

    # -- changes -----------------------------------------------------------------

    def add(self, record: ChatRecord) -> None:
        """Record a chat this proxy just created."""
        if not is_chat_id(record.id):
            log.warning("not recording chat %r: not a Qwen chat id", record.id)
            return
        self._use_path()
        self._records[record.id] = record
        self._removed.pop(record.id, None)
        self._revision += 1
        self._new[record.id] = self._dirty[record.id] = self._revision
        self._changed()

    def touch(self, chat_id: str) -> None:
        record = self._ensure().get(chat_id)
        if record is not None:
            record.last_used = self._clock()
            self._revision += 1
            self._dirty[chat_id] = self._revision
            self._changed()

    def set_title(self, chat_id: str, title: str, *, before: ChatRecord | None = None) -> None:
        record = self._ensure().get(chat_id)
        if record is not None and record.same_title(before):
            record.title = title
            self._revision += 1
            self._dirty[chat_id] = self._revision
            self._titles[chat_id] = self._revision, before
            self._changed()

    def _drop(self, chat_ids: Iterable[str]) -> int:
        count = 0
        for chat_id in chat_ids:
            if self._records.pop(chat_id, None) is not None:
                count += 1
            self._revision += 1
            self._removed[chat_id] = self._revision
            for changes in (self._new, self._dirty, self._titles):
                changes.pop(chat_id, None)
        if self._removed:
            self._register()
        return count

    def remove(self, chat_ids: Iterable[str]) -> int:
        """Command line: forget the ids and write at once."""
        self.records()
        count = self._drop(chat_ids)
        self.flush()
        return count

    async def remove_apart(self, chat_ids: Iterable[str]) -> int:
        """Forget in memory first. Even cancellation while waiting leaves the removal due."""
        await self.ready()
        count = self._drop(chat_ids)
        self._due = True
        await self.save_apart()
        return count

    # -- writing -----------------------------------------------------------------

    def _register(self) -> None:
        if not self._atexit:
            # Python cannot start a thread in an exit hook. Have one even for a CLI's deferred write.
            self._worker()
            self._atexit = True
            atexit.register(self._at_exit)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = self._timer_loop = None

    def _changed(self) -> None:
        if not (self._dirty or self._removed):
            return
        self._register()
        if self._apart:
            return
        if self._job is not None or self._saving:
            self._due = True
            return
        loop = _loop()
        wait = self._last_write + self.flush_every - time.monotonic()
        if wait <= 0 or self._removed or not self._last_write:
            self._cancel_timer()
            if loop is None:
                self.flush_quietly()
            elif self.path == self._loaded_from:
                try:
                    self._submit(write=True)
                except RuntimeError as exc:
                    log.warning("could not write %s: %s", self.path, exc)
        elif loop is not None and (self._timer is None or self._timer_loop is not loop):
            self._cancel_timer()
            self._timer_loop = loop
            self._timer = loop.call_later(wait, self._timer_fired)

    def _timer_fired(self) -> None:
        self._timer = self._timer_loop = None
        self._changed()

    def _changes(self) -> _Changes:
        return _Changes({i: replace(self._records[i]) for i in self._dirty if i in self._records},
                        set(self._new), {i: before for i, (_, before) in self._titles.items()}, set(self._removed))

    def _make(self, write: bool, loop: asyncio.AbstractEventLoop | None, exiting: bool = False) -> _Job:
        target = self.path
        if self._under_test and _is_real(target):  # even a read may move a damaged file aside
            raise RuntimeError(f"refusing to write {target} under pytest: a test leaked the real home")
        if write:
            self._due = False
            self._cancel_timer()
        return _Job(target, self._revision, self._changes() if write else None, loop, exiting)

    def _disk(self, job: _Job) -> None:
        from .accounts import _locked
        from .errors import ConfigError

        path = job.target
        try:
            if job.exiting and not path.parent.is_dir():
                raise OSError("the folder is gone")
            with _locked(path.with_name(path.name + ".lock"), _WAIT, "chat list busy; try again"):
                records = self._read(path)
                if job.changes is not None:
                    job.changes.apply(records)
                    if len(records) > self.max_records:
                        for row in sorted(records.values(), key=lambda r: r.last_used)[: len(records) - self.max_records]:
                            del records[row.id]
                    self._write(path, records)
                job.records = records
        except Exception as exc:
            job.error = exc if isinstance(exc, OSError) else OSError(str(exc) if isinstance(exc, ConfigError) else type(exc).__name__)
            log.warning("could not %s %s: %s", "write" if job.changes else "read", path, job.error)
        finally:
            job.done.set()

    def _worker(self) -> SimpleQueue[_Job | None]:
        if self._queue is None:
            queue: SimpleQueue[_Job | None] = SimpleQueue()
            threading.Thread(target=self._work, args=(queue,), name="chats", daemon=True).start()
            self._queue = queue
        return self._queue

    def _work(self, queue: SimpleQueue[_Job | None]) -> None:
        while (job := queue.get()) is not None:
            self._disk(job)
            if job.loop is not None:
                with contextlib.suppress(RuntimeError):  # the loop closed: taken over on the next use
                    job.loop.call_soon_threadsafe(self._finish, job)
            del job

    def _submit(self, write: bool, *, exiting: bool = False) -> _Job:
        assert self._job is None
        job = self._make(write, _loop(), exiting)
        queue = self._worker()
        self._job = job
        queue.put(job)
        return job

    def _finish(self, job: _Job) -> None:
        if job is not self._job:
            return
        self._job = None
        if job.loop is _loop():
            job.taken.set()
        elif job.loop is not None:
            with contextlib.suppress(RuntimeError):
                job.loop.call_soon_threadsafe(job.taken.set)
        if job.target == self._loaded_from and job.error is None:
            if job.changes is not None:
                self._titles = {i: entry for i, entry in self._titles.items() if entry[0] > job.revision}
                for changes in (self._new, self._dirty, self._removed):
                    for key in [i for i, stamp in changes.items() if stamp <= job.revision]:
                        del changes[key]
                self._last_write = time.monotonic()
            self._changes().apply(job.records)
            self._records, self._ready = job.records, True
        # A failed write retries on a change, not in a tight loop. A read can also have held up the timer.
        if self._due and not self._saving and (self._dirty or self._removed):
            if (loop := _loop()) is not None and not self._apart:
                self._due = False
                loop.call_soon(self._changed)

    async def _wait(self, job: _Job, until: float, *, check: bool = True) -> None:
        from .ending import ended

        if not job.done.is_set():
            try:
                if job.loop is _loop():
                    await asyncio.wait_for(job.taken.wait(), max(0, until - time.monotonic()))
                elif not await ended(job.done, until - time.monotonic()):
                    raise asyncio.TimeoutError
            except asyncio.TimeoutError:
                raise HistoryError("chat list busy; try again") from None
        self._finish(job)
        if check and job.error is not None:
            raise HistoryError("could not read or save the chat list; try again") from job.error

    async def save_apart(self, seconds: float | None = None) -> None:
        """Write through the last pending change, including changes made during the write."""
        self._saving += 1
        try:
            self._use_path()
            self._cancel_timer()
            until = time.monotonic() + (_WAIT if seconds is None else seconds)
            while self._job is not None or self._dirty or self._removed:
                if time.monotonic() >= until:
                    raise HistoryError("chat list busy; try again")
                job = self._job or self._submit(write=True)
                await self._wait(job, until, check=job.changes is not None and job.revision == self._revision)
        finally:
            self._saving -= 1
            if not self._saving and self._due and self._job is None:
                self._changed()

    async def flush_apart(self, seconds: float) -> bool:
        """Bounded shutdown drain. A late operation goes on; there is never a second beside it."""
        self._apart = True
        try:
            await self.save_apart(seconds)
            return True
        except (OSError, RuntimeError):
            return False

    def flush_here(self) -> None:
        self._apart = False

    def _join(self, seconds: float | None = None) -> None:
        if (job := self._job) is not None:
            if not job.done.wait(seconds):
                raise TimeoutError
            self._finish(job)

    def _sync(self, write: bool) -> None:
        self._job = job = self._make(write, None)
        self._disk(job)
        self._finish(job)
        if job.error is not None:
            raise job.error

    def flush(self) -> None:
        """Command line: finish any previous write, then write pending changes or raise OSError."""
        self._use_path()
        self._cancel_timer()
        self._join()
        if self._dirty or self._removed:
            self._sync(write=True)

    def flush_quietly(self) -> None:
        try:
            self.flush()
        except OSError:
            pass  # logged by _disk
        except RuntimeError as exc:
            log.warning("could not write %s: %s", self.path, exc)

    def _at_exit(self) -> None:
        if self._under_test or self._loaded_from != self.path:
            return
        until = time.monotonic() + _EXIT_WAIT
        try:
            self._join(_EXIT_WAIT)
            if self._dirty or self._removed:
                self._submit(write=True, exiting=True)
                self._join(max(0, until - time.monotonic()))
        except TimeoutError:
            log.warning("the last chats are not on disk yet")

    def close(self) -> None:
        """Write pending changes, then forget the file and every state (tests: while HOME is still theirs)."""
        self.flush_quietly()
        if self._atexit:
            atexit.unregister(self._at_exit)
            self._atexit = False
        if self._queue is not None:
            self._queue.put(None)
            self._queue = None
        self._loaded_from = None
        self._ready = self._apart = self._due = False
        self._records = {}
        for state in (self._new, self._dirty, self._titles, self._removed, self._warned):
            state.clear()
        self._last_write = 0.0

    @staticmethod
    def _write(target: Path, records: dict[str, ChatRecord]) -> None:
        from .settings_store import _write_atomic

        items = [asdict(r) for r in sorted(records.values(), key=lambda r: r.created)]
        _write_atomic(target, json.dumps({"version": _FORMAT, "chats": items}, ensure_ascii=False, indent=1) + "\n")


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
