"""The record of what went to Qwen and of every limit it met, per account: ``~/.qwen-proxy/sends.db`` (SQLite).

Public API: CALLER, WEB, CODE, sends_path, Send, SendLog, SENDS, recent_sends.

One row per send (every request that asks a model for an answer, re-sends included), per limit episode and per file
upload: ids, model names, counts, sizes and times, never text, titles, file names, URLs, emails, tokens or error bodies.
The account order ``least_used`` (:func:`recent_sends`) and the estimate of a chat model's limit (``chat_estimate``) read it;
``qwen-proxy usage history`` prints it.

Everything is written by one thread behind a queue, so a slow or full disk never delays a request; a row that cannot be
written is lost, with one WARNING until writing works again. Each write opens the file and puts all that waits into one
transaction: several processes can write at once, and a killed one leaves whole rows. Rows go after :data:`KEEP_DAYS`, sooner when the file
is over :data:`MAX_BYTES`. QWEN_PROXY_SEND_LOG=0 turns it all off.
"""

from __future__ import annotations

import asyncio
import atexit
import itertools
import logging
import os
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import chat_estimate, ending
from .accounts import DEFAULT
from .errors import (
    AuthError,
    CaptchaRequired,
    ConfigError,
    EmptyReply,
    ModelQuotaExhausted,
    ModelUnavailable,
    QuotaExhausted,
    QwenBlocked,
    RateLimited,
    UploadQuotaExhausted,
    UpstreamRejected,
    UpstreamStalled,
    WafBlocked,
    classify,
)
from .settings import config_file_path, get_settings

__all__ = ["CALLER", "WEB", "CODE", "KEEP_DAYS", "MAX_BYTES", "sends_path", "Send", "SendLog", "SENDS",
           "recent_sends"]

log = logging.getLogger(__name__)

CALLER = "api-key"  # every login a caller brought as an API key: which one it was is not kept
WEB, CODE = "web", "code"
KEEP_DAYS = 180
MAX_BYTES = 100_000_000
MAX_WAITING = 10_000  # rows waiting for a disk that hangs; more are lost
_BATCH = 500  # changes in one transaction
_BUSY_SECONDS = 30.0  # SQLite's lock is not fair: another busy process can keep it for long
_SYNCHRONOUS = "NORMAL"  # the tests turn it off: waiting for the disk makes a new file take up to a second
_PRUNE_EVERY = 3600.0
_DAY = 86400.0
_CLOCK_BACK = 60.0  # a refusal seen this far ahead of now: the clock was set back (a busy writer is 30 s late at most)
_LATE = 3600.0  # a refusal this long after the stated reset is still the same limit: Qwen rounds to whole hours
_VERSION = 1
_MODEL = re.compile(r"[a-z0-9][a-z0-9._:/-]{0,79}")
USE_HOURS = {WEB: 24.0, CODE: 7 * 24.0}  # what the account order ``least_used`` looks at: Qwen Code's limit is weekly
USE_WAIT = 1.0  # and how long a turn waits for that
_ESTIMATE_LIMITS = 13  # the latest ones an estimate reads: twice the periods it keeps, as some say nothing
_ANSWERED = ("ok", "refusal", "empty_reply")  # outcomes of a reply that came to its end
# The limits whose episodes bound a period, by (route, whether one model's).
_PERIODS = {(WEB, True): "model", (WEB, False): "chat", (CODE, False): "code_quota"}
_TAB_LIMITS = ("captcha", "block")
_SEND_LIMITS = {WEB: ("model", "chat", *_TAB_LIMITS), CODE: ("code_quota", "code_rate")}
_UPLOAD_LIMITS = ("upload", *_TAB_LIMITS)

_SCHEMA = (
    """CREATE TABLE sends (id TEXT PRIMARY KEY, t REAL NOT NULL, account TEXT NOT NULL, route TEXT NOT NULL,
       model TEXT, asked TEXT, kind TEXT NOT NULL, chat_type TEXT, new_chat INTEGER, accepted INTEGER, outcome TEXT,
       prompt INTEGER, completion INTEGER, cached INTEGER, reasoning INTEGER, chars INTEGER, project TEXT, request TEXT)""",
    "CREATE INDEX sends_t ON sends (t)",
    "CREATE INDEX sends_model ON sends (account, route, model, t)",
    """CREATE TABLE limits (id INTEGER PRIMARY KEY, t REAL NOT NULL, account TEXT NOT NULL, route TEXT NOT NULL,
       model TEXT, kind TEXT NOT NULL, recovers_at REAL, seen REAL NOT NULL, ended REAL)""",
    """CREATE TABLE uploads (id INTEGER PRIMARY KEY, t REAL NOT NULL, account TEXT NOT NULL, size INTEGER,
       accepted INTEGER, outcome TEXT)""",
    "CREATE INDEX uploads_t ON uploads (t)",
)
_COLUMNS = ("id", "t", "account", "route", "model", "asked", "kind", "chat_type", "new_chat", "accepted", "outcome",
            "prompt", "completion", "cached", "reasoning", "chars", "project", "request")
_KNOWN = f"accepted IS NOT 0 AND prompt IS NOT NULL AND completion IS NOT NULL AND outcome IN {_ANSWERED}"
_TOTALS = f"""SELECT COALESCE(SUM(accepted IS NOT 0), 0) AS sends, COALESCE(SUM(accepted IS 0), 0) AS refused,
    COALESCE(SUM(accepted IS NULL), 0) AS unsure, SUM(prompt) AS prompt_tokens, SUM(completion) AS completion_tokens,
    SUM(cached) AS cached_tokens, SUM(reasoning) AS reasoning_tokens, SUM(chars) AS chars,
    COALESCE(SUM(accepted IS NOT 0 AND NOT ({_KNOWN})), 0) AS tokens_unknown, MIN(t) AS first, MAX(t) AS last FROM sends"""


def sends_path() -> Path:
    """``sends.db`` next to the config file, like ``chats.json``."""
    return config_file_path().parent / "sends.db"


def _model(name: str | None) -> str | None:
    """A model id as it is recorded. A client can send anything as one, so what is not shaped like an id is not kept."""
    from .usage import model_key

    key = model_key(name)
    return (key if _MODEL.fullmatch(key) else "(other)") if key else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**53 else None


def _tokens(usage: Mapping[str, Any] | None) -> dict[str, int | None]:
    """The counts in a ``usage`` object of either route; None for each one Qwen did not report."""
    usage = usage or {}

    def first(*values: Any) -> int | None:
        return next((n for n in map(_count, values) if n is not None), None)

    def detail(side: tuple[str, ...], key: str) -> int | None:
        return first(*(usage[f"{name}_tokens_details"].get(key) for name in side
                       if isinstance(usage.get(f"{name}_tokens_details"), Mapping)))

    return {"prompt": first(usage.get("input_tokens"), usage.get("prompt_tokens")),
            "completion": first(usage.get("output_tokens"), usage.get("completion_tokens")),
            "cached": detail(("input", "prompt"), "cached_tokens"),
            "reasoning": detail(("output", "completion"), "reasoning_tokens")}


def _outcome(exc: BaseException) -> str:
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "cancelled"
    if isinstance(exc, (EmptyReply, UpstreamStalled)):
        return "empty_reply" if isinstance(exc, EmptyReply) else "stalled"
    return classify(exc).code


def _refused(exc: BaseException) -> bool:
    """Qwen (or its firewall) said no, rather than nothing known to have been heard."""
    return isinstance(exc, (AuthError, CaptchaRequired, ModelUnavailable, RateLimited, UpstreamRejected, WafBlocked)) \
        or isinstance(getattr(exc, "status", None), int)


def _limit(exc: BaseException | None, route: str, now: float) -> tuple[str, float | None] | None:
    """The limit ``exc`` tells of and when Qwen said it ends. A web 429 without more is no limit, only an outcome; the end
    of a hard block is the proxy's own guess, so it is not kept."""
    if route == CODE:
        if isinstance(exc, QuotaExhausted):
            return "code_quota", exc.recovers_at
        if isinstance(exc, RateLimited):
            wait = getattr(exc, "retry_after", None)
            return "code_rate", now + wait if wait else None
        return None
    for kind, error in (("model", ModelQuotaExhausted), ("chat", QuotaExhausted), ("upload", UploadQuotaExhausted)):
        if isinstance(exc, error):
            return kind, exc.recovers_at
    if isinstance(exc, (CaptchaRequired, WafBlocked)):
        return "block" if isinstance(exc, QwenBlocked) else "captcha", None
    return None


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


class Send:
    """One send: :meth:`begin` when the request goes out, :meth:`end` with how it went, once. The row exists from
    :meth:`begin` on, so one whose process died is still counted (outcome null). Another :meth:`begin` after
    :meth:`end` is a transport posting the same turn again: a row of its own."""

    def __init__(self, record: SendLog, fields: dict[str, Any]) -> None:
        self._record = record
        self.fields = fields
        self._row: dict[str, Any] | None = None
        self._begun = False

    def begin(self) -> None:
        if self._begun:
            self.fields = {**self.fields, "kind": "resend"}
        self._begun = True
        self._row = {**self.fields, "id": uuid.uuid4().hex, "t": self._record.clock()}
        self._record._put("send", {**self._row}, None)

    def end(self, how: str | BaseException = "ok", *, usage: Mapping[str, Any] | None = None, began: bool = False) -> None:
        """``how``: an outcome, or the error. ``began``: part of the reply came. A block that kept the request from being
        sent (``QwenBlocked.sent``) takes the row back."""
        row, self._row = self._row, None
        error = how if isinstance(how, BaseException) else None
        now = self._record.clock()
        limit = _limit(error, self.fields["route"], now)
        if row is not None and not getattr(error, "sent", True):
            self._record._put("unsent", row["id"])
        elif row is not None:
            accepted = True if error is None or began else False if _refused(error) else None
            row |= {"accepted": accepted, "outcome": how if error is None else _outcome(error), **_tokens(usage)}
            self._record._put("send", row, now if accepted and limit is None else None)
        if limit is not None and (row is not None or not self._begun):
            self._record._put_limit(limit, self.fields["account"], self.fields["route"], self.fields["model"], now)

    def repeat(self) -> Send:
        """The same turn asked again, as a new send."""
        return Send(self._record, {**self.fields, "kind": "retry"})


class SendLog:
    """The record. ``path=None`` follows :func:`sends_path` at every write (so tests that move HOME see the move)."""

    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self.clock = clock
        self._waiting: queue.Queue[Any] = queue.Queue(MAX_WAITING)
        self._thread: threading.Thread | None = None
        self._failing = False
        self._behind = False  # the last flush() was given up
        self._next_prune: dict[Path, float] = {}

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else sends_path()

    # -- recording (on the caller's thread: nothing here waits) -----------------------

    def send(self, *, account: str, route: str, model: str | None, asked: str | None, kind: str = "turn",
             after: Send | None = None, chat_type: str | None = None, new_chat: bool | None = None,
             chars: int | None = None) -> Send:
        """A send about to go out. ``after``: the one this request made before, which makes a ``turn`` a ``retry``, on
        another account a ``move`` or, on another model or route, a ``backup``."""
        from .server.eventlog import current

        fields = {"account": account, "route": route, "model": _model(model), "asked": _model(asked), "kind": kind,
                  "chat_type": chat_type, "new_chat": new_chat, "chars": chars}
        if kind == "turn" and after is not None:
            same = all(after.fields[name] == fields[name] for name in ("route", "model"))
            fields["kind"] = "backup" if not same else "retry" if after.fields["account"] == account else "move"
        request = current()
        fields |= {"project": request.project if request else None, "request": request.id if request else None}
        return Send(self, fields)

    def limit(self, exc: BaseException, *, account: str, route: str = WEB, model: str | None = None) -> None:
        """A limit met outside a send (creating a chat, parsing a file). Any other error is ignored."""
        now = self.clock()
        limit = _limit(exc, route, now)
        if limit is not None:
            self._put_limit(limit, account, route, _model(model), now)

    def upload(self, account: str, started: float, size: int, exc: BaseException | None = None) -> None:
        """One file Qwen was asked to take, and how that ended."""
        now = self.clock()
        limit = _limit(exc, WEB, now)
        if getattr(exc, "sent", True):
            accepted = True if exc is None else False if _refused(exc) else None
            self._put("upload", {"t": started, "account": account, "size": size, "accepted": accepted,
                                 "outcome": "ok" if exc is None else _outcome(exc)}, now)
        if limit is not None:
            self._put_limit(limit, account, WEB, None, now)

    def _put_limit(self, limit: tuple[str, float | None], account: str, route: str, model: str | None, now: float) -> None:
        if account == CALLER:
            return  # many logins under one name: one caller's answer says nothing about another's limit
        kind, recovers_at = limit
        self._put("limit", {"t": now, "account": account, "route": route, "model": model if kind == "model" else None,
                            "kind": kind, "recovers_at": recovers_at})

    def _put(self, what: str, *args: Any) -> None:
        """Hand a change to the writing thread. Never raises: the record is bookkeeping."""
        try:
            if not getattr(get_settings(), "send_log", True):
                return
            if self._thread is None:
                self._thread = threading.Thread(target=self._write_all, name="send-log", daemon=True)
                self._thread.start()
                atexit.register(self._at_exit)
            self._waiting.put_nowait((self.path, what, args))
        except queue.Full:
            self._failed("the disk is too slow")
        except Exception as exc:
            self._failed(type(exc).__name__)

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until what was recorded so far is written; False after ``timeout`` seconds. Not on the event loop."""
        if self._thread is None:
            return True
        until = time.monotonic() + timeout
        done = threading.Event()
        try:
            self._waiting.put(done, timeout=timeout)
            self._behind = not done.wait(max(0.0, until - time.monotonic()))
        except queue.Full:
            self._behind = True
        return not self._behind

    def _at_exit(self) -> None:
        if not self._behind:  # the shutdown has waited for this disk already
            self.flush(2.0)

    # -- writing (one thread) -------------------------------------------------------------

    def _write_all(self) -> None:
        while True:
            items = [self._waiting.get()]
            while len(items) < _BATCH and not self._waiting.empty():  # only this thread takes from it
                items.append(self._waiting.get())
            changes = [item for item in items if not isinstance(item, threading.Event)]
            for path, group in itertools.groupby(changes, key=lambda item: item[0]):
                try:
                    self._write(path, [item[1:] for item in group])
                    self._failing = False
                except Exception as exc:
                    self._failed(str(exc) if isinstance(exc, (OSError, sqlite3.Error, RuntimeError, ConfigError))
                                 else type(exc).__name__)
            for item in items:
                if isinstance(item, threading.Event):
                    item.set()

    def _failed(self, why: str) -> None:
        if not self._failing:
            self._failing = True
            log.warning("could not write %s (%s); what goes to Qwen is not recorded until that works", self.path, why)

    def _write(self, path: Path, changes: list[tuple[str, tuple[Any, ...]]]) -> None:
        from .chat_log import _is_real

        if "pytest" in sys.modules and _is_real(path):
            raise RuntimeError(f"refusing to write {path} under pytest: a test leaked the real home")
        try:
            self._apply(path, changes)
        except (sqlite3.DatabaseError, _OldFormat) as exc:
            if not _damaged(exc):
                raise
            _set_aside(path, exc)
            self._apply(path, changes)

    def _apply(self, path: Path, changes: list[tuple[str, tuple[Any, ...]]]) -> None:
        now, pruned = self.clock(), False
        with closing(_open(path)) as db:
            try:
                for what, args in changes:
                    getattr(self, f"_do_{what}")(db, *args)
                if now >= self._next_prune.get(path, 0.0):
                    pruned = _prune(db, now)
                    self._next_prune = {path: now + _PRUNE_EVERY}
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            if pruned:
                db.execute("PRAGMA incremental_vacuum").fetchall()

    def _do_send(self, db: sqlite3.Connection, row: dict[str, Any], through: float | None) -> None:
        """``through``: when it was seen to have got past every limit."""
        db.execute(f"INSERT OR REPLACE INTO sends ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})",
                   [row.get(name) for name in _COLUMNS])
        if through is not None:
            # The audio of a reply is not a chat turn: it says only that the tab gets through.
            kinds = _TAB_LIMITS if row["chat_type"] == "tts" else _SEND_LIMITS[row["route"]]
            self._over(db, kinds, row["account"], row["route"], row["model"], row["t"], through)

    def _do_unsent(self, db: sqlite3.Connection, send_id: str) -> None:
        db.execute("DELETE FROM sends WHERE id = ?", (send_id,))

    def _do_upload(self, db: sqlite3.Connection, row: dict[str, Any], now: float) -> None:
        db.execute("INSERT INTO uploads (t, account, size, accepted, outcome) VALUES (:t, :account, :size, :accepted, :outcome)",
                   row)
        if row["accepted"]:
            self._over(db, _UPLOAD_LIMITS, row["account"], WEB, None, row["t"], now)

    def _do_limit(self, db: sqlite3.Connection, met: dict[str, Any]) -> None:
        """A new row, unless the latest one of its kind is still the same limit: nothing got through since, and it was not
        due to be over long ago (a day after the last refusal when Qwen gave no time)."""
        last = db.execute("SELECT id, seen, recovers_at, ended FROM limits WHERE account = :account AND route = :route "
                          "AND kind = :kind AND model IS :model ORDER BY id DESC LIMIT 1", met).fetchone()
        if (last is not None and last["ended"] is None
                and met["t"] <= (last["recovers_at"] or last["seen"] + _DAY) + _LATE):
            seen = met["t"] if last["seen"] > met["t"] + _CLOCK_BACK else max(last["seen"], met["t"])
            db.execute("UPDATE limits SET seen = ?, recovers_at = COALESCE(?, recovers_at) WHERE id = ?",
                       (seen, met["recovers_at"], last["id"]))
            return
        db.execute("INSERT INTO limits (t, account, route, model, kind, recovers_at, seen) "
                   "VALUES (:t, :account, :route, :model, :kind, :recovers_at, :t)", met)

    def _over(self, db: sqlite3.Connection, kinds: tuple[str, ...], account: str, route: str, model: str | None,
              started: float, now: float) -> None:
        """Something got through: the open limits it was subject to are over. Only those last met before it ``started``,
        or a turn already running when the limit came would end it; only the latest of each kind, since what came after
        an older one says nothing about when that ended. One last met in the future was met before the clock was set
        back: nothing could start after it for as long as that was, so anything ends it."""
        db.execute(
            f"UPDATE limits SET ended = ?, seen = MIN(seen, ?) WHERE ended IS NULL AND account = ? AND route = ? "
            f"AND (seen <= ? OR seen > ?) "
            f"AND kind IN ({', '.join('?' * len(kinds))}) AND (model IS NULL OR model = ?) AND NOT EXISTS (SELECT 1 "
            f"FROM limits AS later WHERE later.id > limits.id AND later.account = limits.account AND "
            f"later.route = limits.route AND later.kind = limits.kind AND later.model IS limits.model)",
            (now, started, account, route, started, now + _CLOCK_BACK, *kinds, model))

    # -- reading (blocking: from a thread, or the command line) ----------------------------

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection | None]:
        """The file, or None when there is none. ConfigError when it cannot be read."""
        self.flush()
        path = self.path
        if not path.is_file() or not path.stat().st_size:
            yield None
            return
        try:
            with closing(_connect(path)) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and not db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
                    yield None  # it is just being made: _open's first PRAGMA writes a page before there is a table
                    return
                if version != _VERSION:
                    raise ConfigError(f"{path} was written by another version of qwen-proxy (format {version})")
                yield db
        except sqlite3.Error as exc:
            raise ConfigError(f"{path} cannot be read ({exc})") from None

    def totals(self, account: str, route: str, model: str | None = None, *, since: float = 0.0) -> dict[str, Any]:
        """What went out since ``since`` (epoch s), for one model or all: ``sends`` (Qwen took them, ``unsure`` ones
        included: it is not known), ``refused``, the tokens Qwen reported (None: none reported), ``tokens_unknown`` (sends
        whose tokens are missing or partial) and ``tokens_complete``."""
        with self._reading() as db:
            return _totals(db, account, route, _model(model), since)

    def periods(self, account: str, route: str, model: str | None = None) -> list[dict[str, Any]]:
        """The completed periods between two limits, oldest first: of ``model`` on the web, of the account's chat limit
        without one, of the weekly quota on the Qwen Code route. ``start`` is when the first limit was over:
        ``start_seen`` by a send that got through, else as Qwen had said, else its last refusal. With :meth:`totals`'s
        fields. Use outside this record, or while it was off, is not in it."""
        with self._reading() as db:
            return _periods(db, account, route, _model(model))

    def report(self, days: float) -> dict[str, Any]:
        """Everything ``qwen-proxy usage history`` and the dashboard show: per account its models and uploads over the last
        ``days``, and its limits with their periods as far back as the record goes."""
        now = self.clock()
        since = now - days * _DAY
        with self._reading() as db:
            found = [] if db is None else [row[0] for row in db.execute(
                "SELECT account FROM sends WHERE t >= ? UNION SELECT account FROM uploads WHERE t >= ? "
                "UNION SELECT account FROM limits", (since, since))]
            holes = [] if db is None else _holes(db, now)
            accounts = [_account(db, name, since, now, holes) for name in sorted(found, key=lambda a: (a != DEFAULT, a == CALLER, a))]
        return {"since": _iso(since), "days": days, "path": str(self.path), "accounts": accounts,
                "recording": bool(getattr(get_settings(), "send_log", True))}

    def estimates(self) -> dict[str, Any]:
        """For every web chat model used in the last 30 days, per account: what was sent in the running period and which part of
        its limit that may be (``chat_estimate``). Times are epoch s. Callers' own logins are left out: they are many."""
        now = self.clock()
        with self._reading() as db:
            first = None if db is None else db.execute("SELECT MIN(t) FROM sends").fetchone()[0]
            found = [] if db is None else db.execute(
                "SELECT DISTINCT account, model FROM sends WHERE route = ? AND t >= ? AND account != ? AND model NOT NULL "
                "AND model != '(other)' ORDER BY account != ?, account, model", (WEB, now - 30 * _DAY, CALLER, DEFAULT)).fetchall()
            holes = _holes(db, now) if found else []
            rows = [{"account": row["account"], "route": WEB, "model": row["model"],
                     **_estimate(db, row["account"], row["model"], now, holes)} for row in found]
        return {"recording": bool(getattr(get_settings(), "send_log", True)), "since": first, "rows": rows}

    def recent(self, accounts: Iterable[str], route: str, model: str) -> dict[str, int] | None:
        """How many sends of ``model`` (Qwen Code: of any, as its limit is the account's) each account took in the last
        :data:`USE_HOURS`, or since its last limit when that is over: what came before it no longer counts. None when that is
        not known: nothing is recorded, or it cannot be read."""
        if not getattr(get_settings(), "send_log", True):
            return None
        now, name = self.clock(), None if route == CODE else _model(model)
        try:
            with self._reading() as db:
                return {account: 0 if db is None else _recent(db, account, route, name, now) for account in accounts}
        except (ConfigError, OSError):
            return None


# ---------------------------------------------------------------------------
# The file


class _OldFormat(Exception):
    """An SQLite file, but not one of this format."""


def _damaged(exc: BaseException) -> bool:
    # Only corruption is a plain DatabaseError: a full disk, a lock or a read-only file is an OperationalError.
    return type(exc) is sqlite3.DatabaseError or isinstance(exc, _OldFormat)


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=rw", timeout=_BUSY_SECONDS, isolation_level=None, uri=True)
    db.row_factory = sqlite3.Row
    return db


def _open(path: Path) -> sqlite3.Connection:
    """The file with a write transaction begun, made (for its owner only) when it is not there."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():  # closing any handle on a file drops all of this process's locks on it (POSIX), a reader's too
        try:
            # O_BINARY: in text mode Windows cuts a last byte of 0x1A off the file, which damages the database.
            os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600))
        except FileExistsError:  # another process made it meanwhile
            pass
    db = _connect(path)
    try:
        if not path.stat().st_size:
            db.execute("PRAGMA auto_vacuum = INCREMENTAL")  # so that dropped rows can make the file smaller
        db.execute(f"PRAGMA synchronous = {_SYNCHRONOUS}")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and not db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {_VERSION}")
        elif version > _VERSION:
            raise RuntimeError(f"a newer qwen-proxy wrote it, format {version}")
        elif version != _VERSION:
            raise _OldFormat(f"format {version}, not {_VERSION}")
        elif not _whole(db, path):
            raise _OldFormat("cut short")
    except BaseException:
        db.close()
        raise
    return db


def _whole(db: sqlite3.Connection, path: Path) -> bool:
    """Whether the file ends with a full page, which SQLite does not check. Only after a read inside a transaction: nobody
    writes to the file then, and what a killed process left is undone."""
    return path.stat().st_size % db.execute("PRAGMA page_size").fetchone()[0] == 0


def _set_aside(path: Path, why: BaseException) -> None:
    """Move a file that cannot be used out of the way, unless it can be mended or another process has done so meanwhile."""
    from .accounts import _locked

    with _locked(path.with_name(path.name + ".lock"), _BUSY_SECONDS, f"{path} is being replaced by another process"):
        if _sound(path):
            return
        aside = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        journal = path.with_name(path.name + "-journal")
        if not journal.exists() and _mended(path, aside):
            log.warning("%s lacked its last byte, which an earlier version had cut off on Windows; put it back, nothing is lost "
                        "(the file as it was: %s)", path, aside.name)
            return
        os.replace(path, aside)
        if journal.exists():  # it belongs to the old file and would be played back into the new one
            os.replace(journal, aside.with_name(aside.name + "-journal"))
        log.warning("%s is unreadable (%s); moved it to %s and started a new record", path, why, aside.name)


def _mended(path: Path, aside: Path) -> bool:
    """Put back the last byte when that is all the file lacks, and keep the file as it was as ``aside``. The byte is known:
    opening the file in text mode cut a 0x1A off, and SQLite writes only whole pages. The check compares the indexes, where
    it mostly is, with their tables."""
    if (path.stat().st_size + 1) % 512:  # the smallest page there is; _sound knows the file's own
        return False
    new = path.with_name(path.name + ".mended")
    try:
        shutil.copy(path, aside)
        shutil.copy(path, new)
        with open(new, "ab") as file:
            file.write(b"\x1a")
            file.flush()
            os.fsync(file.fileno())
        if not _sound(new):
            return False
        os.replace(new, path)  # never a moment without a file: another process would start a new one
        return True
    except (OSError, sqlite3.Error):
        aside.unlink(missing_ok=True)  # the next write tries again
        raise
    finally:
        new.unlink(missing_ok=True)


def _sound(path: Path) -> bool:
    if not path.exists() or not path.stat().st_size:
        return True
    try:
        with closing(_connect(path)) as db:
            db.execute("BEGIN")
            return (db.execute("PRAGMA user_version").fetchone()[0] == _VERSION and _whole(db, path)
                    and db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok")
    except sqlite3.DatabaseError as exc:
        if not _damaged(exc):
            raise
        return False


def _prune(db: sqlite3.Connection, now: float) -> bool:
    """Drop what is older than KEEP_DAYS and, over MAX_BYTES, the oldest quarter. All three tables lose the same time:
    a limit that is kept has every send after it. The size never drops a limit that still holds, or the next refusal
    would begin a new one; nothing got through since, so no send that counts is missing after it."""
    oldest_kept = cutoff = now - KEEP_DAYS * _DAY
    pages, free, size = (db.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count", "page_size"))
    if (pages - free) * size > MAX_BYTES:
        oldest = db.execute("SELECT t FROM sends ORDER BY t LIMIT 1 OFFSET (SELECT COUNT(*) / 4 FROM sends)").fetchone()
        cutoff = max(cutoff, oldest[0] if oldest else 0.0)
    dropped = sum(db.execute(f"DELETE FROM {table} WHERE t < ?", (cutoff,)).rowcount for table in ("sends", "uploads"))
    return dropped + db.execute(
        "DELETE FROM limits WHERE t < ? AND (seen < ? OR ended IS NOT NULL OR EXISTS (SELECT 1 FROM limits AS later WHERE "
        "later.id > limits.id AND later.account = limits.account AND later.route = limits.route AND "
        "later.kind = limits.kind AND later.model IS limits.model))", (cutoff, oldest_kept)).rowcount > 0


# ---------------------------------------------------------------------------
# Reading


def _totals(db: sqlite3.Connection | None, account: str, route: str, model: str | None, since: float,
            until: float = 1e12) -> dict[str, Any]:
    names = ("sends", "refused", "unsure", "prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "chars",
             "tokens_unknown", "first", "last")
    row = None if db is None else db.execute(
        f"{_TOTALS} WHERE account = ? AND route = ? AND t >= ? AND t <= ?" + (" AND model = ?" if model else ""),
        (account, route, since, until, *([model] if model else []))).fetchone()
    found = {name: None if row is None else row[name] for name in names}
    found |= {name: found[name] or 0 for name in ("sends", "refused", "unsure", "tokens_unknown")}
    found |= {name: _iso(found[name]) for name in ("first", "last")}
    return {**found, "tokens_complete": found["tokens_unknown"] == 0}


def _periods(db: sqlite3.Connection | None, account: str, route: str, model: str | None) -> list[dict[str, Any]]:
    kind = _PERIODS.get((route, model is not None and route == WEB))
    rows = [] if db is None else db.execute(
        "SELECT t, seen, recovers_at, ended FROM limits WHERE account = ? AND route = ? AND kind = ? AND model IS ? ORDER BY id",
        (account, route, kind, model if route == WEB else None)).fetchall()
    return [{"start": _iso(before["ended"] or before["recovers_at"] or before["seen"]), "end": _iso(limit["t"]),
             "start_seen": before["ended"] is not None,
             **_totals(db, account, route, model, before["seen"], limit["t"])}
            for before, limit in zip(rows, rows[1:])]


def _limits(db: sqlite3.Connection, account: str, kind: str, model: str | None) -> list[chat_estimate.Limit]:
    """The latest limits of a kind on the web, oldest first."""
    rows = db.execute("SELECT t, seen, recovers_at, ended FROM limits WHERE account = ? AND route = ? AND kind = ? AND model IS ? "
                      "ORDER BY id DESC LIMIT ?", (account, WEB, kind, model, _ESTIMATE_LIMITS)).fetchall()
    return [chat_estimate.Limit(*row) for row in reversed(rows)]


def _holes(db: sqlite3.Connection, now: float) -> list[chat_estimate.Hole]:
    """Where the record says nothing sure (``chat_estimate.Hole``). A row of any account shows that it was kept then. Rows are in
    the order they were written in, so one that began long before an earlier one is from after the clock was set back."""
    quiet = db.execute("SELECT before, t FROM (SELECT t, LAG(t) OVER (ORDER BY t) AS before FROM sends) WHERE t - before >= ?",
                       (chat_estimate.QUIET,)).fetchall()
    back = db.execute("SELECT MIN(t), before FROM (SELECT t, MAX(t) OVER (ORDER BY rowid ROWS BETWEEN UNBOUNDED PRECEDING AND "
                      "1 PRECEDING) AS before FROM sends) WHERE before - t >= ? GROUP BY before", (_LATE,)).fetchall()
    holes = [chat_estimate.Hole(*row) for row in quiet] + [chat_estimate.Hole(*row, clock=True) for row in back]
    last = db.execute("SELECT MAX(t) FROM sends").fetchone()[0]
    if last is not None and now - last >= chat_estimate.QUIET:
        holes.append(chat_estimate.Hole(last, now))
    elif last is not None and last > now + _CLOCK_BACK:
        holes.append(chat_estimate.Hole(now, last, clock=True))
    return holes


def _estimate(db: sqlite3.Connection, account: str, model: str, now: float, holes: list[chat_estimate.Hole]) -> dict[str, Any]:
    limits = _limits(db, account, "model", model)
    since = min([now - chat_estimate.LONGEST * 8, *(limit.seen for limit in limits[:1])])  # a wait of a week fits in
    sends = db.execute("SELECT t, accepted, prompt, chat_type FROM sends WHERE account = ? AND route = ? AND model = ? AND t >= ?",
                       (account, WEB, model, since))
    return chat_estimate.estimate(
        [chat_estimate.Sent(row["t"], None if row["accepted"] is None else bool(row["accepted"]), row["prompt"], row["chat_type"])
         for row in sends], limits, now, _limits(db, account, "chat", None), holes, bool(getattr(get_settings(), "send_log", True)))


def _recent(db: sqlite3.Connection, account: str, route: str, model: str | None, now: float) -> int:
    over = db.execute("SELECT MAX(seen) FROM limits WHERE account = ? AND route = ? AND kind IN ('model', 'chat', 'code_quota') "
                      "AND (model IS NULL OR model = ?) AND (ended NOT NULL OR recovers_at <= ?)",
                      (account, route, model, now)).fetchone()[0]
    return _totals(db, account, route, model, max(now - USE_HOURS[route] * 3600, over or 0.0))["sends"]


def _account(db: sqlite3.Connection, account: str, since: float, now: float, holes: list[chat_estimate.Hole]) -> dict[str, Any]:
    models = [{"route": row["route"], "model": row["model"], **_totals(db, account, row["route"], row["model"], since),
               **({"estimate": _shown(_estimate(db, account, row["model"], now, holes))}
                  if row["route"] == WEB and account != CALLER else {})}
              for row in db.execute("SELECT DISTINCT route, model FROM sends WHERE account = ? AND t >= ? AND model NOT NULL "
                                    "ORDER BY route DESC, model", (account, since)).fetchall()]
    limits = []
    for row in db.execute("SELECT route, kind, model, COUNT(*) AS times, MAX(id) AS last FROM limits WHERE account = ? "
                          "GROUP BY route, kind, model ORDER BY route DESC, kind, model", (account,)).fetchall():
        last = db.execute("SELECT t, seen, recovers_at, ended FROM limits WHERE id = ?", (row["last"],)).fetchone()
        limit = {"route": row["route"], "kind": row["kind"], "model": row["model"], "times": row["times"],
                 "last_met": _iso(last["t"]), "recovers_at": _iso(last["recovers_at"]), "ended": _iso(last["ended"])}
        if row["kind"] in _PERIODS.values():
            limit |= {"since_then": _totals(db, account, row["route"], row["model"], last["seen"]),
                      "periods": _periods(db, account, row["route"], row["model"])}
        limits.append(limit)
    files = db.execute("SELECT COALESCE(SUM(accepted IS 1), 0) AS accepted, COALESCE(SUM(accepted IS 0), 0) AS refused, "
                       "COALESCE(SUM(accepted IS NULL), 0) AS unsure, COALESCE(SUM(CASE WHEN accepted THEN size END), 0) "
                       "AS bytes FROM uploads WHERE account = ? AND t >= ?", (account, since)).fetchone()
    return {"account": account, "label": _label(account), "models": models, "limits": limits, "uploads": dict(files)}


def _shown(estimate: dict[str, Any]) -> dict[str, Any]:
    return {**estimate, "period_start": _iso(estimate["period_start"])}


def _label(account: str) -> str | None:
    from . import accounts

    try:
        found = accounts.load().find(account)
    except ConfigError:
        return None
    return found.label if found is not None else None


SENDS = SendLog()


async def recent_sends(accounts: Iterable[str], route: str, model: str) -> dict[str, int] | None:
    """:meth:`SendLog.recent` for a turn that waits for it: None too when the disk takes longer than :data:`USE_WAIT`."""
    ids, found = list(accounts), []

    def read() -> bool:
        found.append(SENDS.recent(ids, route, model))
        return True

    return found[0] if await ending.within(USE_WAIT, read) else None
