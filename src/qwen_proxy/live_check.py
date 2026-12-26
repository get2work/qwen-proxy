"""Checks of a running qwen-proxy with two real Qwen accounts, for the person at its computer (docs/LIVE_TEST.md).

Public API: main, harmless, HARMLESS, OTHER, CHECKS, TERMS, from_page. Started from the dashboard (server/live_api.py),
``qwen-proxy live-check CHECK`` or ``python -m qwen_proxy.live_check CHECK``.

It asks the running proxy over HTTP, as any program does, and asks the person before every step that sends something to Qwen. It
changes no setting itself: it says what to click on the dashboard, looks whether that worked, and has it put back.

**Two texts come out.** The one that is sent to the developers is made of the sentences in this file, filled only with what
:func:`harmless` lets through: numbers, times and the words in :data:`HARMLESS`. No text from the proxy, Qwen, a page, a path or the
person can get in, so nothing has to be cleaned. The command also writes a second file that is for the person only.

**Whose login answered** is never taken from the proxy alone: the person looks in the Chrome of each account (``Kit.in_chrome``).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import http.client
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from . import accounts, chrome_process, errors, notify, rotation, updates
from .cdp import DEFAULT_PORT, CDPPage
from .contracts import is_chat_id
from .errors import ConfigError, QwenError
from .fallback import MAX_SENDS
from .models import FALLBACK_MODELS
from .settings import SETTINGS
from .settings_store import _write_atomic

__all__ = ["main", "harmless", "HARMLESS", "OTHER", "CHECKS", "TERMS", "from_page"]

CHAT = "/v1/chat/completions"
MODEL = "qwen3.8-max"
QUICK, OPENS_CHROME, ANSWER = 20, 240, 420  # seconds to wait for the proxy
MARK = "qwen-proxy live check"  # a hint for the person, never proof of which chats are ours
PROJECT = "live-check"
PLAN = ("look", "accounts", "side-by-side", "followup")  # what `all` does
WINDOWS, MAC = sys.platform == "win32", sys.platform == "darwin"
TERMS = ("Using several Qwen accounts to get past limits may break Qwen's terms. Qwen could restrict or close any of them, your main one "
         "included. Use a second account that you can afford to lose.")

PASSED, FAILED, NOT_PROVEN, NOT_RUN, STOPPED = "PASSED", "FAILED", "NOT PROVEN", "NOT RUN", "STOPPED"

ONE, TWO, OTHERS, NOBODY = "account 1", "account 2", "another account", "the request"
CODE_ONE, CODE_TWO, CODE_OTHER = "Qwen Code account 1", "Qwen Code account 2", "another Qwen Code account"
OTHER = "something else (it is in your own file)"
# The only words a result can hold besides the sentences below.
HARMLESS = frozenset({
    ONE, TWO, OTHERS, NOBODY, CODE_ONE, CODE_TWO, CODE_OTHER, MODEL, *FALLBACK_MODELS, *(spec.key for spec in SETTINGS),
    *(kind.code for kind in vars(errors).values() if isinstance(kind, type) and issubclass(kind, QwenError)),
    *rotation.EVENTS, *rotation.ORDERS, *rotation.CAPTCHA_MODES, rotation.CAPTCHA, rotation.RESERVE, "return",
    "chat", "model", "upload", "reserve", "web", "code", "on", "off",
    "solved", "auto-solved", "timeout", "blocked", "cancelled", "error", "left", "no_model", "signed_out", "wrong_login", "disabled",
})

LIMITS = {
    "quota_exhausted": "{who} has reached Qwen's chat limit. Stopped, so that nothing more is used",
    "model_quota_exhausted": "{who} has reached Qwen's limit for this model. Stopped, so that nothing more is used",
    "upload_quota_exhausted": "{who} has reached Qwen's daily upload limit. Stopped",
    "rate_limit_exceeded": "{who} is sending too fast for Qwen. Stopped",
}
CAPTCHAS = {
    "captcha_required": "{who} needs a captcha solved in its Chrome window. Stopped: wait a while before you try again",
    "qwen_blocked": "{who} is blocked by Qwen's captcha for a while. Stopped: wait before you try again",
}
PROBLEMS = {
    "account_not_signed_in": "{who} is not signed in. `qwen-proxy accounts login NAME` opens its Chrome: sign in there",
    "account_login_unchecked": "Qwen gave no usable answer to the question who is signed in on {who}; this is not your sign-in",
    "account_wrong_login": "{who} is signed in with a Qwen login that belongs to another account. Each account needs a login of its own",
    "account_disabled": "{who} is switched off. `qwen-proxy accounts enable NAME` switches it on",
    "unknown_account": "{who} is not known to the proxy. `qwen-proxy accounts list` shows the names",
    "account_forbidden": "{who} may only be chosen from the computer that runs the proxy. Start this check there",
    "accounts_unreadable": "{who} cannot be used: the proxy cannot read its accounts file. `qwen-proxy accounts list` says why",
    "invalid_api_key": "{who} was refused by Qwen: the login has expired. Sign in again in its Chrome window",
    "model_not_found": "{who} does not have this model, or is not signed in. Another model can be named with --model",
    "upstream_timeout": "{who} got no answer in time. Qwen may still have received the message",
}
LOG = re.compile(r"Qwen's (?:chat limit|limit for|daily file-upload limit is|file-upload limit)|the (?:Qwen Code )?turn (?:goes from|stays on)|"
                 r"captcha|the captcha in|accounts .* met a captcha|Handoff:|Chat rollover: |no browser on DevTools port|Qwen Code account ")

# The program itself on a Mac, not one of its helpers (".../MacOS/Google Chrome Helper --type=...") and not Chrome Canary.
MAIN_CHROME = re.compile(r"/Contents/MacOS/Google Chrome(?: (?:-|/|\w+:).*)?$")

WORDS = """apple bank basket bell bird blanket boat bottle branch bread bridge brush bucket button candle carpet castle chair cherry clock
cloud coffee copper cotton cradle curtain desk door drum eagle engine feather fence field finger flag flour forest garden glass hammer
harbor hill honey horse island jacket kettle ladder lamp leaf lemon letter lion market meadow mirror mountain needle ocean onion orange
paper pencil piano pillow pocket potato rabbit rain ribbon river rocket saddle salt school shadow silver spoon station stone sugar table
ticket tiger tower train tunnel valley violin wagon water wheel window winter yellow""".split()
ROOMS = ("harbor", "garden", "winter", "copper", "river", "silver", "orange", "forest", "marble", "north", "paper", "cotton")


# ---------------------------------------------------------------------------
# What may be sent


def harmless(value: Any) -> str:
    """``value`` as a result may show it; :data:`OTHER` for everything that is not known to be harmless."""
    if value is None:
        return "not known"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):  # a longer one could be a phone number or an id
        return f"{value:,.1f}".removesuffix(".0") if abs(value) < 10_000_000 else OTHER
    if isinstance(value, datetime):
        return f"{value.astimezone():%Y-%m-%d %H:%M}"
    if isinstance(value, (list, tuple)):
        return ", ".join(map(harmless, value[:12])) or "none"
    return value if isinstance(value, str) and value in HARMLESS else OTHER


def moment(text: Any) -> datetime | None:
    """A time as the proxy writes it."""
    try:
        found = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if 2020 <= found.year < 2100 else None


def short(commit: Any) -> str:
    """A git commit in 7 digits; nothing else gets through."""
    return commit[:7] if isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) else "not known"


class Stop(Exception):
    """A check cannot go on. ``text`` is a sentence of this file, as for :meth:`Check.add`; ``mine`` is for the person only.
    ``kind``: ``down`` (no proxy), ``limit``, ``captcha``, ``setup`` or ``no`` (the person said no)."""

    def __init__(self, text: str, kind: str = "setup", mine: str = "", **values: Any) -> None:
        super().__init__(text)
        self.text, self.kind, self.mine, self.values = text, kind, mine, values

    def __str__(self) -> str:
        told = self.text.format(**{name: harmless(value) for name, value in self.values.items()})
        return told + (f" ({self.mine})" if self.mine else "")


class Check:
    """What one check found. ``eyes``: it is about whose login answered, which needs what the person saw to pass."""

    def __init__(self, name: str, title: str, eyes: bool = False) -> None:
        self.name, self.title, self.eyes = name, title, eyes
        self.lines: list[tuple[str, str]] = []
        self.own: list[str] = []
        self.sent = 0
        self.seen = False
        self.verdict: str | None = None

    def add(self, sign: str, text: str, **values: Any) -> None:
        """One line of the result. ``text`` is always written out in this file, never put together from something read: what
        changes goes through ``values`` (test_live_check.py looks at every call)."""
        shown = {name: harmless(value) for name, value in values.items()}
        line = text.format(**shown)
        self.lines.append((sign, line))
        self.own.append(f"{sign} {line}")
        say(f"   {sign} {line}")
        for name, value in values.items():
            if OTHER in shown[name]:
                self.mine(f"{name}: {value}")

    def good(self, text: str, **values: Any) -> None:
        self.add("+", text, **values)

    def bad(self, text: str, **values: Any) -> None:
        self.add("-", text, **values)

    def unsure(self, text: str, **values: Any) -> None:
        self.add("?", text, **values)

    def note(self, text: str, **values: Any) -> None:
        self.add("i", text, **values)

    def either(self, right: bool, good: str, bad: str, **values: Any) -> None:
        self.add("+" if right else "-", good if right else bad, **values)

    def asked(self, said: bool | None, good: str, bad: str, **values: Any) -> None:
        """What the person answered."""
        if said is None:
            self.unsure("not known, as you could not say it: " + good, **values)
        else:
            self.either(said, good, bad, **values)

    def mine(self, text: str) -> None:
        """For the person's own file and screen only."""
        text = "".join(c if c.isprintable() else " " for c in str(text))[:700]
        self.own.append(f"      {text}")
        if _page.get() is None:
            say(f"       (only for you: {text})")

    @property
    def result(self) -> str:
        signs = {sign for sign, _ in self.lines}
        if "-" in signs:
            return FAILED
        if self.verdict:
            return self.verdict
        return NOT_PROVEN if "?" in signs or "+" not in signs or self.eyes and not self.seen else PASSED


# ---------------------------------------------------------------------------
# The person


# Only the kit's worker talks to the page. Never replace input, stdout or the CLI's answers in the process.
_page: ContextVar[Any] = ContextVar("live_page", default=None)


def say(text: str = "") -> None:
    if page := _page.get():
        page.show(text.strip())
    else:
        print(text, flush=True)


def _pause(seconds: float = 0) -> None:
    if page := _page.get():
        page.pause(seconds)
    elif seconds:
        time.sleep(seconds)


def _typed(prompt: str) -> str | None:
    if _page.get():
        raise Stop("this question needs a terminal")
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return None


def told(question: str) -> bool | None:
    if page := _page.get():
        said = page.ask(question.replace("Enter if", "I cannot say if"), yes="Yes", no="No", unknown="I cannot say")
        return {"yes": True, "no": False, "unknown": None}[said]
    said = _typed(f"   {question} [y/n, Enter = I cannot say] ")
    return True if said in ("y", "yes") else False if said in ("n", "no") else None


def by_hand(what: str) -> bool:
    if page := _page.get():
        say(what.replace("press Enter", "continue").replace("After Enter", "After you continue"))
        return page.ask("Ready?", done="Continue", skip="Skip") == "done"
    say(f"\n   Please do this: {what}")
    said = _typed("   Press Enter when it is done, or type s and Enter to skip it: ")
    return said is not None and said != "s"


def allow(what: str, cost: str, most: int) -> None:
    say(f"\n   Next: {what}\n   Cost: {cost}\n   Never more than {most} messages: when Qwen is busy or answers badly, qwen-proxy may ask again by itself.")
    if page := _page.get():
        said = page.ask("Send these messages to Qwen? This can open the accounts' Chrome windows and use their logins.",
                        yes="Send messages", no="No")
    else:
        said = _typed("   Go on? [y/N] ")
    if said not in ("y", "yes"):
        raise Stop("you said no. Nothing was sent for this step", "no")


def _test_lengths(value: str) -> dict[str, str]:
    return {m.lower(): n for m, n in re.findall(r"(?:^|[;,\n])\s*([a-zA-Z0-9.-]+)\s*=\s*([0-9]+)\s*(?=[;,\n]|$)", value)}


def _test_word(word: Any) -> bool:
    return isinstance(word, str) and re.fullmatch(r"(?:[bdfgklmnprstvz][aeiou]){5}", word) is not None


def made_up_word() -> str:
    """Nothing a model could guess."""
    pick = random.SystemRandom().choice
    return "".join(pick("bdfgklmnprstvz") + pick("aeiou") for _ in range(5))


# ---------------------------------------------------------------------------
# The proxy


def _browser_id(value: Any) -> bool:
    return value == "default" or accounts.is_account_id(value) and value.startswith("browser-")


@dataclass
class Reply:
    status: int
    headers: Any
    data: Any

    @property
    def error(self) -> dict[str, Any]:
        found = self.data.get("error") if isinstance(self.data, dict) else None
        return found if isinstance(found, dict) else {}

    @property
    def code(self) -> str:
        return str(self.error.get("code") or "")


class Call(threading.Thread):
    """One request in a thread of its own, so that Ctrl+C works while it waits."""

    def __init__(self, proxy: Proxy, method: str, path: str, body: Any, timeout: float, headers: dict[str, str]) -> None:
        super().__init__(daemon=True)
        self.proxy, self.method, self.path, self.body, self.timeout = proxy, method, path, body, timeout
        self.headers = {"Accept": "application/json", **headers}
        self.reply: Reply | None = None
        self.failure: Stop | None = None
        self.began = self.ended = 0.0
        self._socket: socket.socket | None = None
        self._unwanted = False

    def run(self) -> None:
        self.began = time.monotonic()
        try:
            self.reply = self._ask()
        except Stop as exc:
            self.failure = exc
        except Exception as exc:  # a thread's error would only be printed
            self.failure = Stop("the request to the proxy failed", "down", type(exc).__name__)
        finally:
            self.ended = time.monotonic()

    def _ask(self) -> Reply:
        kind = http.client.HTTPSConnection if self.proxy.secure else http.client.HTTPConnection
        connection = kind(self.proxy.host, self.proxy.port, timeout=self.timeout)
        data = None if self.body is None else json.dumps(self.body).encode()
        headers = self.headers | ({} if data is None else {"Content-Type": "application/json"})
        broke = Stop("the connection to the proxy broke. Is it still running?", "down")
        try:
            try:
                connection.connect()
            except OSError:
                raise Stop("nothing answers at the proxy's address. Start qwen-proxy first and look at the address it prints: if it is "
                           "another one, add --url", "down", self.proxy.url) from None
            self._socket = connection.sock
            if self._unwanted:
                raise Stop("stopped before it was sent")
            try:
                connection.request(self.method, self.proxy.prefix + self.path, body=data, headers=headers)
                answer = connection.getresponse()
                raw = answer.read()
            except socket.timeout:
                raise Stop("the proxy did not answer within {seconds} seconds", "down", seconds=self.timeout) from None
            except (http.client.RemoteDisconnected, http.client.IncompleteRead):
                raise broke from None
            except http.client.HTTPException:
                raise self.proxy.stranger() from None
            except OSError:
                raise broke from None
        finally:
            connection.close()
        try:
            return Reply(answer.status, answer.headers, json.loads(raw))
        except ValueError:
            return Reply(answer.status, answer.headers, None)

    def give_up(self) -> None:
        """The proxy sees that nobody waits any more, and stops the turn."""
        self._unwanted = True
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.shutdown(socket.SHUT_RDWR)


class Proxy:
    def __init__(self, url: str) -> None:
        try:
            parts = urlsplit(url if "//" in url else f"http://{url}")
            port = parts.port
        except ValueError:
            parts, port = urlsplit(""), None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Stop("what stands after --url is not an address like http://127.0.0.1:8090")
        self.secure, self.host = parts.scheme == "https", parts.hostname
        self.port = port or (443 if self.secure else 80)
        self.prefix = re.sub(r"/v1$", "", parts.path.rstrip("/"))
        self.url = f"{parts.scheme}://{self.host}:{self.port}{self.prefix}"

    def stranger(self) -> Stop:
        return Stop("something answers at the proxy's address, but it is not qwen-proxy. Look at the address qwen-proxy prints and use "
                    "--url", "down", self.url)

    def get(self, path: str, *, timeout: float = QUICK, headers: dict[str, str] | None = None) -> Reply:
        return self.wait([Call(self, "GET", path, None, timeout, headers or {})])[0]

    def wait(self, calls: list[Call], watch: Callable[[float], None] | None = None) -> list[Reply]:
        """Run ``calls`` side by side; their replies. ``watch(seconds)`` is called every few seconds meanwhile."""
        began = seen = time.monotonic()
        try:
            for call in calls:
                _pause()
                call.start()
            while any(call.is_alive() for call in calls):
                _pause()
                for call in calls:
                    call.join(0.1)
                if watch is not None and time.monotonic() - seen >= 4:
                    watch(time.monotonic() - began)
                    seen = time.monotonic()
        except BaseException:
            for call in calls:
                call.give_up()
            if _page.get():
                for call in calls:
                    if call.is_alive():
                        call.join()
            raise
        for call in calls:
            if call.failure is not None:
                raise call.failure
        return [call.reply for call in calls if call.reply is not None]

    def health(self) -> dict[str, Any]:
        reply = self.get("/health")
        if reply.code == "forbidden_host":
            raise Stop("the proxy refuses this address. Use --url http://127.0.0.1:PORT on the computer that runs it")
        if reply.status != 200 or not isinstance(reply.data, dict) or reply.data.get("service") != "qwen-proxy":
            raise self.stranger()
        return reply.data

    def requests(self) -> list[dict[str, Any]]:
        """The proxy's list of its last requests, newest first; empty when its dashboard is off."""
        found = self.get("/ui/api/requests").data
        rows = found.get("requests") if isinstance(found, dict) else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


# ---------------------------------------------------------------------------
# The Chromes on this computer


def ran(*command: str) -> str | None:
    """What a command of the system printed, or None when it failed."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def process_on(port: int) -> int | None:
    """The Chrome behind a DevTools port, as the proxy finds it."""
    page: Any = SimpleNamespace(process=None, ws_url=f"ws://127.0.0.1:{port}/")
    return chrome_process.process_of(page, time.monotonic() + 10)


def in_front() -> int | None:
    """The process whose window is in front, on a Mac. lsappinfo needs no permission, System Events would."""
    name = (ran("lsappinfo", "front") or "").strip() if MAC else ""
    found = re.search(r"\bpid\"?\s*=\s*(\d+)", ran("lsappinfo", "info", "-only", "pid", name) or "") if name else None
    return int(found[1]) if found else None


def answers_on(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError:
        return False
    return True


def on_the_tab(port: int, work: Callable[[CDPPage], Any]) -> Any:
    """``work`` on the chat.qwen.ai tab of the Chrome on ``port``, with the proxy's own code."""
    async def run() -> Any:
        page = await CDPPage.attach(port)
        try:
            return await work(page)
        finally:
            await page.close()

    try:
        return asyncio.run(run())
    except QwenError as exc:
        raise Stop("the Chrome of account 2 did not answer", mine=str(exc)) from None


# ---------------------------------------------------------------------------
# Asking Qwen


@dataclass
class Account:
    number: int
    name: str  # its id
    label: str
    health: dict[str, Any]

    @property
    def who(self) -> str:
        return ONE if self.number == 1 else TWO

    def part(self, *names: str) -> dict[str, Any]:
        found: Any = self.health
        for name in names:
            found = found.get(name) if isinstance(found, dict) else None
        return found if isinstance(found, dict) else {}


@dataclass
class Ask:
    """One request. Without ``account`` the group decides who answers, as for any program."""

    messages: list[dict[str, Any]]
    account: Account | None = None
    model: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    more: dict[str, Any] = field(default_factory=dict)
    code: bool = False            # Qwen Code is to answer
    expects: str | None = None    # the error that is the right answer


@dataclass
class Answer:
    text: str = ""
    chat: str = ""
    parent: str = ""
    account: str = ""             # the id of the account that answered, as the proxy says
    row: dict[str, Any] = field(default_factory=dict)
    began: float = 0.0
    ended: float = 0.0
    refused: bool = False         # with the error that was expected

    def has(self, word: str) -> bool:
        return word in re.sub(r"[^a-z]", "", self.text.lower())

    def shows(self, number: str) -> bool:
        return number in re.sub(r"\D", "", self.text)

    @property
    def move(self) -> dict[str, Any]:
        return next((m for m in self.row.get("moves") or [] if isinstance(m, dict)), {})


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": f"{MARK}: {text}"}


def one_word(word: str) -> list[dict[str, Any]]:
    return [user(f"reply with this one word and nothing else: {word}")]


def remember(word: str) -> list[dict[str, Any]]:
    return [user(f"remember this made-up word: {word}. Reply with just: OK")]


WHICH_WORD = "which made-up word did I ask you to remember? Reply with just that word."


# ---------------------------------------------------------------------------
# The checks


class Kit:
    def __init__(self, options: argparse.Namespace) -> None:
        self.options = options
        self.proxy = Proxy(options.url)
        self.out = Path(options.out).expanduser()
        self.checks: list[Check] = []
        self.health: dict[str, Any] = {}
        self.model: str = options.model
        self.whose_id: dict[str, str] = {"default": OTHERS}  # account id -> what a result calls it
        self.pids: dict[int, int | None] = {}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if _page.get():
            stamp += f"-{time.time_ns()}"
        self.to_send, self.to_keep = self.out / f"send-this-{stamp}.txt", self.out / f"only-for-you-{stamp}.txt"
        self.state_file = self.out / "only-for-you-state.json"
        self.state: dict[str, Any] = {}
        self.began, self.own_version = time.strftime("%Y-%m-%d %H:%M"), short(updates.installed().commit)

    # -- what is kept between two starts ----------------------------------------------

    def load(self) -> None:
        try:
            self.out.mkdir(mode=0o700, parents=True, exist_ok=True)
            found = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
        except (OSError, ValueError) as exc:
            raise Stop("the folder for the results, or the kit's own file in it, cannot be used. Another folder can be named with --out",
                       mine=f"{self.state_file}: {exc}") from None
        self.state = found if isinstance(found, dict) else {}
        if _page.get():
            if "rule" in self.state and not _test_word(self.state["rule"]):
                raise Stop("the saved word for the test project is not usable")
            allowed = {"QWEN_CODE_MODE", "QWEN_CODE_RESERVE", "QWEN_PROJECT_HEADER", "QWEN_PROJECTS_ALLOWED", "QWEN_REUSE_CHATS",
                       "QWEN_PROXY_CONTEXT_LENGTH", "QWEN_PROXY_HANDOFF", "QWEN_PROXY_ROTATE", "QWEN_PROXY_ROTATE_RESERVE",
                       "QWEN_PROXY_ROTATE_ORDER", "QWEN_PROXY_ROTATE_RETURN"}
            if set(self.state.get("settings", {})) - allowed:
                raise Stop("the saved settings include one these checks never change. Check the live test folder")

    def keep(self, **changes: Any) -> None:
        self.state.update(changes)
        _write_atomic(self.state_file, json.dumps(self.state, indent=1))

    def logins(self) -> str | None:
        """Which two accounts these are, and which Qwen logins they have now. That they are two logins was seen for these only."""
        try:
            pair = sorted((a.name, accounts.known_login(a.name)) for a in (self.account(1), self.account(2)))
        except (ConfigError, Stop):
            return None
        return hashlib.sha256(json.dumps(pair).encode()).hexdigest()

    # -- what is known about the proxy ------------------------------------------------

    def look(self) -> None:
        self.health = self.proxy.health()

    @property
    def version(self) -> str:
        """Of the running proxy, which an update does not change before a restart."""
        found: Any = self.health
        for name in ("update", "installed", "commit"):
            found = found.get(name) if isinstance(found, dict) else None
        return short(found)

    @property
    def head(self) -> str:
        return (f"qwen-proxy live check, {self.began}, {'Windows' if WINDOWS else 'Mac' if MAC else 'another system'}, "
                f"Python {sys.version_info[0]}.{sys.version_info[1]}, version {self.version}"
                + (f", these checks are from {self.own_version}" if self.own_version != self.version else ""))

    def added(self) -> list[dict[str, Any]]:
        found = self.health.get("accounts")
        if isinstance(found, dict) and found.get("error"):
            raise Stop("the proxy cannot read its accounts file. `qwen-proxy accounts list` says why")
        rows = found.get("browser") if isinstance(found, dict) else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    def account(self, number: int) -> Account:
        """Account 1 (--first) or 2 (--second, else the only one that was added)."""
        wanted = self.options.first if number == 1 else self.options.second
        if wanted is None:
            first = self.options.first.strip().casefold()
            rest = [row for row in self.added() if row.get("enabled") is not False
                    and first not in (str(row.get("id")).casefold(), str(row.get("label")).casefold())]
            if not rest:
                raise Stop("this check needs a second account, and the proxy has none that is switched on. Part 2 of the guide says how to "
                           "add one. Nothing was sent")
            if len(rest) > 1:
                raise Stop("the proxy has several added accounts. Say which one is account 2 with --second NAME (`qwen-proxy accounts "
                           "list` shows the names)")
            wanted = str(rest[0].get("id"))
        found = self.find(number, str(wanted))
        if number == 2 and found.name == self.account(1).name:
            raise Stop("--first and --second name the same account")
        self.whose_id[found.name] = found.who
        if self.state.get("whose", {}).get(found.name) != found.who:
            self.keep(whose={**self.state.get("whose", {}), found.name: found.who})
        return found

    def find(self, number: int, wanted: str) -> Account:
        key = wanted.strip().casefold()
        if key == "default":
            return Account(number, "default", "default", self.health)
        for row in self.added():
            if key in (str(row.get("id")).casefold(), str(row.get("label")).casefold()):
                return Account(number, str(row.get("id")), str(row.get("label")), row)
        raise Stop("the proxy has no browser account with the name you gave. `qwen-proxy accounts list` shows the names. Nothing was sent")

    def whose(self, name: Any, code: bool = False) -> str:
        """An account id as the results call it."""
        return self.whose_id.get(f"code {name}" if code else str(name), CODE_OTHER if code else OTHERS)

    def ready(self, *found: Account, code_route: bool = True) -> None:
        """Stop before anything is sent when a limit, a captcha or a setting is in the way; say how the chats will be named."""
        self.look()
        for old in found:
            account = self.find(old.number, old.name)
            who = account.who
            if account.health.get("enabled") is False:
                raise Stop(PROBLEMS["account_disabled"], who=who)
            captcha = account.part("captcha")
            if captcha.get("state") == "blocked" or captcha.get("pending"):
                raise Stop("{who} has a captcha or a block open now. Solve it in its Chrome window, or wait, and start again. Nothing was sent",
                           "captcha", who=who)
            chat, models = account.part("usage", "chat"), account.part("usage").get("models")
            if chat.get("exhausted"):
                raise Stop("{who} is already at Qwen's chat limit, until {until}. Nothing was sent", "limit", who=who,
                           until=moment(chat.get("recovers_at")))
            for limit in models if isinstance(models, list) else []:
                if isinstance(limit, dict) and limit.get("model") == self.model.lower() and limit.get("exhausted"):
                    raise Stop("{who} is already at Qwen's limit for {model}, until {until}. Nothing was sent. Another model may still work: "
                               "--model NAME", "limit", who=who, model=self.model.lower(), until=moment(limit.get("recovers_at")))
        if code_route and (self.health.get("code") or {}).get("mode") == "prefer":
            raise Stop("the proxy sends turns to Qwen Code first, and this check is about the web chat. For the time of the check set "
                       "QWEN_CODE_MODE to \"Only code/... models\" on the dashboard's Settings page. Nothing was sent")
        status = self.proxy.get("/ui/api/status").data
        doctor = status.get("doctor") if isinstance(status, dict) else None
        if any(a.name == "default" for a in found) and any(
                isinstance(d, dict) and d.get("id") == "login" and d.get("state") == "bad" for d in doctor or []):
            raise Stop("the default account is not signed in. Run `qwen-proxy warmup`, sign in to chat.qwen.ai in that window, restart the "
                       "proxy and start again. Nothing was sent")
        title = "{first}"
        with contextlib.suppress(Stop):
            title = str((self.settings().get("QWEN_PROXY_CHAT_TITLE") or {}).get("value"))
        say("\n   `qwen-proxy live-check undo` lists the chat addresses returned in test replies for you to review." + (
            f' Their names have "{MARK}" in them.' if "{first}" in title else
            " Your setting QWEN_PROXY_CHAT_TITLE gives them names that do not show where they come from."))

    # -- asking Qwen ------------------------------------------------------------------

    def watcher(self, watched: tuple[Account, ...]) -> Callable[[float], None]:
        waiting, minutes = set(), [0]

        def watch(seconds: float) -> None:
            try:
                self.look()
                for account in watched:
                    if account.number not in waiting and self.find(account.number, account.name).part("captcha").get("pending"):
                        waiting.add(account.number)
                        say(f"   ! {account.who} shows a captcha: please solve it in its Chrome window. Waiting for you")
            except Stop:
                return  # the request itself will say so
            if int(seconds) // 30 > minutes[0]:
                minutes[0] = int(seconds) // 30
                say(f"   ... still waiting for the answer ({int(seconds)} seconds)")

        return watch

    def send(self, check: Check, *asks: Ask, watched: tuple[Account, ...] = ()) -> list[Answer | None]:
        """Send ``asks`` at the same time. None for one that failed, with its line in ``check``; Stop at a limit or a captcha."""
        before = {row.get("id") for row in self.proxy.requests()}
        calls = [Call(self.proxy, "POST", CHAT, {"model": a.model or self.model, "stream": False, "reasoning_effort": "none",
                                                 "messages": a.messages, **a.more}, ANSWER,
                      {**a.headers, **({"X-Qwen-Account": a.account.name} if a.account else {})}) for a in asks]
        check.sent += len(calls)  # until the proxy's list says what really went out
        self.save()
        self.proxy.wait(calls, self.watcher(watched or tuple(a.account for a in asks if a.account)))
        answers, stop = [], None
        for ask, call in zip(asks, calls):
            row = self.row(ask, call.reply, before)
            tries = int((row.get("timing") or {}).get("attempts") or 0) if row else 1
            if not 0 <= tries <= 2 * MAX_SENDS:  # no count a request can have
                tries = 1
            check.sent += tries - 1 if tries or not ask.code and call.reply.status != 200 else 0
            try:
                answers.append(self.read(check, ask, call, row))
            except Stop as exc:
                answers.append(None)
                stop = stop or exc
        self.save()
        if stop is not None:
            raise stop
        return answers

    def row(self, ask: Ask, reply: Reply, before: set[Any]) -> dict[str, Any]:
        """The proxy's own line about this request."""
        chat = reply.data.get("conversation_id") if isinstance(reply.data, dict) else None
        for _ in range(6):  # it is written just after the answer went out
            for row in self.proxy.requests():
                if row.get("id") in before or row.get("endpoint") != CHAT or row.get("model") != (ask.model or self.model):
                    continue
                if row.get("chat_id") == chat if chat and row.get("chat_id") else (
                        row.get("status") == reply.status and (ask.account is None or row.get("account") in (None, ask.account.name))):
                    return row
            time.sleep(0.2)
        return {}

    def read(self, check: Check, ask: Ask, call: Call, row: dict[str, Any]) -> Answer | None:
        reply = call.reply
        said = row.get("account") or reply.headers.get("X-Qwen-Account") or ""
        who = ask.account.who if ask.account else self.whose(said, ask.code) if said else NOBODY
        if reply.status != 200:
            code = reply.code
            if ask.expects and code == ask.expects:
                return Answer(refused=True)
            check.mine(f"the proxy's words: {reply.error.get('message') or 'none'}")
            wait = str(reply.headers.get("Retry-After") or "")
            if wait.isdigit():
                check.note("the proxy says to try again in about {minutes} minutes", minutes=max(1, round(int(wait) / 60)))
            if code in LIMITS or reply.status == 429:
                raise Stop(LIMITS.get(code, "{who} is at a limit. Stopped, so that nothing more is used"), "limit", who=who)
            if code in CAPTCHAS:
                raise Stop(CAPTCHAS[code], "captcha", who=who)
            check.bad(PROBLEMS.get(code, "{who} got an error: status {status}, code {code}"), who=who, status=reply.status, code=code)
            return None
        data = reply.data if isinstance(reply.data, dict) else {}
        try:
            text = data["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError):
            text = None
        chat = str(data.get("conversation_id") or "")
        if not isinstance(text, str) or not (chat or ask.code):
            check.bad("{who}: the proxy's answer does not look like a chat answer", who=who)
            return None
        by_code = reply.headers.get("X-Qwen-Backend") == "code" or row.get("backend") == "code"
        if by_code != ask.code:
            check.bad("{who}: the wrong side answered. Qwen Code answered: {code}", who=who, code=by_code)
            return None
        used = str(data.get("qwen_model") or ask.model or self.model).lower()
        if not ask.code and used != (ask.model or self.model).lower():
            check.note("{who}: a backup model answered, {model}", who=who, model=used)
        # Only this request's reply identifies a chat. An old `chats` list mixed replies with title guesses.
        if not ask.code and is_chat_id(data.get("conversation_id")):
            account = reply.headers.get("X-Qwen-Account") or data.get("qwen_account")
            if not account and row.get("chat_id") == chat:
                account = row.get("account")
            if not account and ask.account:
                account = ask.account.name
            # Rotation can pick a browser outside the pair. Match its id, never a label.
            if _browser_id(account) and (account in self.whose_id or any(a.get("id") == account for a in self.added())):
                self.keep(replies={**self.our_chats(), chat: account},
                          whose={**self.state.get("whose", {}), account: self.whose(account)})
        return Answer(text, chat, str(data.get("parent_id") or ""), str(said), row, call.began, call.ended)

    # -- what the person sees -----------------------------------------------------------

    def in_chrome(self, check: Check, account: Account, there: list[tuple[str, str]], gone: list[tuple[str, str]] = ()) -> None:
        """Whose login Qwen used, from outside the proxy. ``there`` and ``gone``: a chat and a word in it (or none), which the
        login in ``account``'s Chrome must have, and must not have."""
        who, other = account.who, TWO if account.number == 1 else ONE
        which = ("the Chrome qwen-proxy has always used" if account.name == "default" else
                 f"the Chrome that opened when you added {who if _page.get() else account.label}")
        say(f"\n   Now look yourself, because only you can see which Qwen login really got the messages.\n"
            f"   Go to {which}: that is the one of {who}. Open the address in a new tab there.\n"
            "   Just say what you see: both y and n can be the right answer.")
        answered = []
        for chats, right in ((there, True), (gone, False)):
            for chat, word in chats:
                if _page.get() and not is_chat_id(chat):
                    raise Stop("the test chat address is not usable")
                say(f"      https://chat.qwen.ai/c/{chat}")
                inside = f'the word "{word}" in it' if word else "your conversation in it"
                said = told(f"In the Chrome of {who}: does this address show a chat with {inside}?")
                answered.append(said)
                if right:
                    check.asked(said, "the chat of {who} is in the Chrome of {who}",
                                "the chat of {who} is NOT in the Chrome of {who}: another login may have got the message", who=who)
                else:
                    if said is not None:
                        self.keep(two_logins=None if said else self.logins())
                    check.asked(None if said is None else not said, "the chat of {other} is not in the Chrome of {who}",
                                "the chat of {other} is also in the Chrome of {who}: both accounts may be one Qwen login", who=who, other=other)
        check.seen = check.seen or bool(answered) and None not in answered

    # -- settings: changed by the person's own clicks, looked at here ------------------------

    def settings(self) -> dict[str, dict[str, Any]]:
        found = self.proxy.get("/ui/api/settings").data
        groups = found.get("groups") if isinstance(found, dict) else None
        if not isinstance(groups, list):
            raise Stop("the proxy's dashboard is off. `qwen-proxy config set QWEN_PROXY_UI 1` and a restart switch it on. Nothing was sent")
        return {row["key"]: {**row, "card": group.get("name")} for group in groups for row in group.get("settings") or []}

    @staticmethod
    def same(row: dict[str, Any], value: Any) -> bool:
        """``value`` None: not set. A default that somebody typed in counts as that too: the page offers no reset for it."""
        if value is None:
            return row.get("source") == "default" or Kit.same(row, row.get("default") or "")
        now, wanted = str(row.get("value") or "").strip(), str(value or "").strip()
        if row.get("kind") == "bool":
            return (now.lower() in ("1", "true", "yes", "on")) == (wanted.lower() in ("1", "true", "yes", "on"))
        if row.get("kind") == "list":
            return {p.strip() for p in now.split(",")} == {p.strip() for p in wanted.split(",")}
        return now == wanted

    def change(self, wanted: dict[str, str]) -> None:
        rows = self.settings()
        if any(key not in rows for key in wanted):
            raise Stop("the running qwen-proxy does not have all the settings this check needs. Update it and restart it. Nothing was sent")
        todo = {key: value for key, value in wanted.items() if not self.same(rows[key], value)}
        fixed = [key for key in todo if rows[key].get("overridden")]
        if fixed:
            raise Stop("the dashboard cannot change {keys}: the environment, a .env file or the command line sets it. Nothing was sent", keys=fixed)
        if not todo:
            return
        had = {key: None if rows[key].get("source") == "default" else rows[key].get("value") for key in todo}  # None: he never set it
        self.keep(settings={**had, **self.state.get("settings", {})})
        if not self.click(todo, "For this check a few settings have to be different. They are put back at the end.\n   They count for "
                                "everything that uses qwen-proxy: close your coding tools and other programs that use it until then, or their\n"
                                "   conversations can go to the other account too."):
            raise Stop("the settings were not changed, so the check was not done", "no")

    def click(self, todo: dict[str, Any], why: str) -> bool:
        """Have the person set ``todo`` on the dashboard, until it is so; False when they skip it."""
        for _ in range(5):
            rows = self.settings()
            todo = {key: value for key, value in todo.items() if not self.same(rows[key], value)}
            if not todo:
                return True
            where = "open Settings in another tab" if _page.get() else f"In your own browser open  {self.proxy.url}/ui#settings"
            say(f"\n   {why}\n   {where} and change these. Press Save where there is such a button:")
            for key, value in todo.items():
                row = rows[key]
                choice = next((c["label"] for c in row.get("choices") or [] if str(c["value"]) == str(value)), None)
                unset = self.state.get("settings", {}).get(key, "") is None and self.same({**row, "value": value}, row.get("default") or "")
                how = ("click Reset to default" if value in (None, "") or unset else
                       "switch it " + ("on" if str(value) == "1" else "off") if row.get("kind") == "bool" else
                       f'choose "{choice}"' if choice else
                       f"it must hold exactly: {', '.join(str(value).split(','))}" if row.get("kind") == "list" else f"type exactly this: {value}")
                if _page.get() and value not in (None, "") and not unset and not choice and row.get("kind") != "bool":
                    if key == "QWEN_PROJECTS_ALLOWED":
                        action = "add" if PROJECT in [p.strip() for p in str(value).split(",")] else "remove"
                        how = f"{action} {PROJECT} and leave the other projects as they were"
                    elif key == "QWEN_PROXY_CONTEXT_LENGTH":
                        # Only the tested model changes; other entries and project names are private.
                        lengths = _test_lengths(str(value))
                        current = _test_lengths(str(row.get("value") or ""))
                        changes = [f"set {m}={lengths[m]}" if m in lengths else f"remove {m}" for m in (MODEL, "qwen4-max")
                                   if current.get(m) != lengths.get(m)]
                        how = "; ".join(changes) or "put back the original formatting and order"
                    elif key != "QWEN_CODE_RESERVE" or not re.fullmatch(r"[0-9]{1,3}", str(value)):
                        raise Stop("the saved setting is not one the dashboard check can show")
                say(f'      - card "{row["card"]}", "{row["label"]}" ({key}): {how}')
            if not by_hand("change them now."):
                return False
            why = "Not all of them are changed yet."
        return False

    def put_back(self, check: Check, keys: set[str] | None = None) -> None:
        old = self.state.get("settings", {})
        mine = {key: value for key, value in old.items() if keys is None or key in keys}
        if not mine:
            return
        self.click(mine, "Now back to what it was.")
        rows = self.settings()
        left = {key: value for key, value in old.items() if key not in mine or not self.same(rows[key], value)}
        self.keep(settings=left)
        still = [key for key in mine if key in left]
        if still:
            check.unsure("not put back yet: {keys}. `qwen-proxy live-check undo` says how", keys=still)
        else:
            check.note("the settings are back to what they were")

    @contextlib.contextmanager
    def changed_settings(self, check: Check, wanted: dict[str, str], *also: str) -> Iterator[None]:
        """``wanted`` for the time of the block. ``also``: what the block itself may change with :meth:`change`."""
        try:
            self.change(wanted)
            yield
        except KeyboardInterrupt:  # no more questions: run() says what is left to do
            raise
        except BaseException:
            self.put_back(check, {*wanted, *also})
            raise
        self.put_back(check, {*wanted, *also})

    def switched_off(self, check: Check) -> None:
        """The first version of these checks put moving back by switching it off, when that was the default."""
        with contextlib.suppress(Stop):
            row = self.settings().get("QWEN_PROXY_ROTATE") or {}
            if row.get("source") == "config" and self.same(row, "0"):
                check.note("QWEN_PROXY_ROTATE is set to off, so nothing moves at a limit. If you did not do that yourself, the first version of "
                           "these checks left it so. `qwen-proxy config unset QWEN_PROXY_ROTATE` and a restart switch moving on")

    @staticmethod
    def no_code(rows: dict[str, dict[str, Any]]) -> dict[str, str]:
        """Qwen Code first would take the message away from the web chat."""
        return {"QWEN_CODE_MODE": "explicit"} if (rows.get("QWEN_CODE_MODE") or {}).get("value") == "prefer" else {}

    # -- is everything ready --------------------------------------------------------------

    def page(self) -> dict[str, Any]:
        """What the dashboard's Accounts page shows."""
        found = self.proxy.get("/ui/api/accounts").data
        if not isinstance(found, dict) or not all(isinstance(found.get(k), kind) for k, kind in (
                ("groups", list), ("rotation", dict), ("browser", list), ("code", list))):
            raise Stop("the running qwen-proxy has no Accounts page: it is too old, or its dashboard is off (QWEN_PROXY_UI). Part 1 of the "
                       "guide says how to update it. Nothing was sent")
        return found

    def pair(self) -> tuple[Account, Account]:
        """Both accounts, when one group has them and takes requests without a project, account 1 first."""
        page = self.page()
        self.look()
        one, two = self.account(1), self.account(2)
        group = next((g for g in page["groups"] if {one.name, two.name} <= set(g["browser"])), None)
        if group is None:
            raise Stop("no group holds both accounts, so nothing can go from one to the other. See part 2 of the guide. Nothing was sent")
        if group["browser"][0] != one.name:
            raise Stop("account 1 is not the first one of the group. Put it first on the dashboard's Accounts page, or say which one is "
                       "account 1 with --first NAME. Nothing was sent")
        if not group["other_projects"]:
            raise Stop("the group does not take requests without a project. `qwen-proxy accounts group rest NAME` lets it. Nothing was sent")
        return one, two

    def sends(self) -> dict[str, dict[str, int]]:
        """How many messages each account took in the last 24 hours, by account id and model."""
        found = self.proxy.get("/ui/api/usage/history?days=1").data
        rows = found.get("accounts") if isinstance(found, dict) and found.get("recording") else None
        if not isinstance(rows, list):
            raise Stop("the proxy keeps no record of what it sends (QWEN_PROXY_SEND_LOG), and this check needs it. Nothing was sent")
        return {str(row.get("account")): {str(m.get("model")): int(m.get("sends") or 0) for m in row.get("models") or []
                                          if m.get("route") == "web"} for row in rows}

    def least_used(self, one: Account, two: Account, *models: str) -> str:
        """The first of ``models`` that account 2 used less than account 1: only then does a new conversation begin there."""
        sends = self.sends()
        for model in dict.fromkeys(models if self.options.model == MODEL else (self.options.model,)):
            if sends.get(two.name, {}).get(model.lower(), 0) < sends.get(one.name, {}).get(model.lower(), 0):
                return model
        raise Stop("this check needs a model that account 1 used more often than account 2 in the last 24 hours: a new conversation then "
                   "begins on account 2 by itself. Work with account 1 as usual for a while, or name such a model with --model. Nothing was sent")

    def ready_or_not(self, check: Check) -> None:
        page = self.page()
        check.good("qwen-proxy answers, and it has the Accounts page")
        if "not known" not in (self.version, self.own_version) and self.version != self.own_version:
            check.note("the running qwen-proxy and these checks are not the same version. After an update, quit qwen-proxy and start it again")
        try:
            one, two = self.account(1), self.account(2)
        except Stop as exc:
            check.unsure(exc.text, **exc.values)
            return
        check.mine(f"account 1 is {one.label}, account 2 is {two.label}")
        for account in (one, two):
            row = next((r for r in page["browser"] if isinstance(r, dict) and r.get("id") == account.name), {})
            if row.get("signed_in") is False:
                check.bad("{who} is NOT signed in", who=account.who)
            elif row.get("login_problem"):
                check.unsure(PROBLEMS["account_login_unchecked"], who=account.who)
                check.mine(f"the proxy's words: {row['login_problem']}")
            else:
                check.note("{who}: signed in: {signed}, its Chrome is open: {running}", who=account.who, signed=row.get("signed_in"),
                           running=row.get("running"))
            for limit in row.get("limits") or []:
                check.note("{who} has something in the way now: {kind}, until {until}", who=account.who, kind=limit.get("kind"),
                           until=moment(limit.get("until")))
        try:
            self.pair()
            check.good("one group holds both accounts, account 1 first, and takes requests without a project")
        except Stop as exc:
            check.unsure(exc.text, **exc.values)
        rules = page["rotation"]
        check.note("moving at a limit is on: {on}; at a captcha: {captcha}; order: {order}", on=rules.get("on"), captcha=rules.get("captcha"),
                   order=rules.get("order"))
        self.switched_off(check)
        check.note("Qwen Code logins: {count}. The check `code` needs two", count=sum(bool(r.get("logged_in")) for r in page["code"]))
        with contextlib.suppress(Stop):
            sends = self.sends()
            for model in sorted({m for name in (one.name, two.name) for m in sends.get(name, {})})[:6]:
                check.note("messages in the last 24 hours with {model}: {one} on account 1, {two} on account 2", model=model,
                           one=sends.get(one.name, {}).get(model, 0), two=sends.get(two.name, {}).get(model, 0))

    # -- both accounts, one after the other and at once -------------------------------------

    def both(self, check: Check) -> None:
        one, two = self.account(1), self.account(2)
        self.ready(one, two)
        project = (self.health.get("project") or {}).get("name")
        allow("one short question to account 1, then one to account 2. The Chrome window of account 2 opens if it is not open yet"
              + (". Your proxy puts new chats into a Qwen project: account 2 gets one with the same name" if project else ""),
              "2 messages, 1 on each account. Only if the proxy fails to keep the chats apart, 1 more", 3 * MAX_SENDS)
        words, answers = [made_up_word(), made_up_word()], []
        for account, word in zip((one, two), words):
            answer = self.send(check, Ask(one_word(word), account))[0]
            if answer is None:
                return
            self.right_word(check, account, answer, word)
            answers.append(answer)
        first, second = answers
        if first.chat == second.chat:
            check.bad("both answers came from the same chat")
            return
        if first.account and second.account and [first.account, second.account] != [one.name, two.name]:
            check.bad("the proxy's own request list shows the wrong account for an answer")
        for owner, other, answer in ((one, two, first), (two, one, second)):
            tried = self.send(check, Ask([user("reply with just: OK")], other, expects="account_conflict",
                                         more={"conversation_id": answer.chat, "parent_id": answer.parent}))[0]
            if tried is None:
                return
            if not tried.refused:
                check.bad("{other} could go on in the chat of {owner}", other=other.who, owner=owner.who)
                return
            check.note("the proxy refuses the chat of {owner} to {other}, without a message", owner=owner.who, other=other.who)
        self.models(check, one, two)
        with contextlib.suppress(ConfigError):
            if one.name == "default" and accounts.known_login("default") and accounts.verified(two.name):
                check.note("qwen-proxy has compared the two Qwen logins: they are different")
        self.in_chrome(check, two, [(second.chat, words[1])], [(first.chat, words[0])])

    @staticmethod
    def right_word(check: Check, account: Account, answer: Answer, word: str) -> None:
        check.mine(f"the word for {account.who} was {word}")
        if answer.has(word):
            check.good("{who} was asked and the right word came back", who=account.who)
        else:
            check.unsure("{who} was asked, but the answer does not have the word it was given", who=account.who)

    def models(self, check: Check, *found: Account) -> None:
        lists = []
        for account in found:
            reply = self.proxy.get("/v1/models", timeout=OPENS_CHROME, headers={"X-Qwen-Account": account.name})
            cards = reply.data.get("data") if isinstance(reply.data, dict) else None
            lists.append({str(c.get("id")) for c in cards if isinstance(c, dict) and c.get("context_source") == "live"}
                         if isinstance(cards, list) else set())
        if all(lists):
            check.note("model lists: {one} models on account 1, {two} on account 2, the same: {same}. The same is normal for the same plan",
                       one=len(lists[0]), two=len(lists[1]), same=lists[0] == lists[1])
        else:
            check.unsure("the model list of an account could not be read from Qwen")

    def side_by_side(self, check: Check) -> None:
        one, two = self.account(1), self.account(2)
        self.ready(one, two)
        allow("one short question to each account at the same time", "2 messages, 1 on each account", 2 * MAX_SENDS)
        before, words = self.captchas(one, two), [made_up_word(), made_up_word()]
        try:
            answers = self.send(check, *(Ask(one_word(w), a) for a, w in zip((one, two), words)))
        finally:
            for account, old, new in zip((one, two), before, self.captchas(one, two)):
                if new != old:
                    check.bad("a captcha or a block appeared on {who}", who=account.who)
        for account, word, other, answer in zip((one, two), words, reversed(words), answers):
            if answer is not None and answer.has(other):
                check.bad("{who} got the answer of the other account", who=account.who)
            elif answer is not None:
                self.right_word(check, account, answer, word)
        if None in answers:
            return
        first, second = answers
        check.note("the answers took {seconds} seconds", seconds=[round(a.ended - a.began, 1) for a in answers])
        if max(a.began for a in answers) < min(a.ended for a in answers):
            check.good("both requests were open at the same time")
        else:
            check.unsure("one request was over before the other began")
        if self.captchas(one, two) == before:
            check.good("no captcha and no block appeared on either account")
        self.in_chrome(check, two, [(second.chat, words[1])], [(first.chat, words[0])])

    def captchas(self, *found: Account) -> list[tuple[Any, Any]]:
        self.look()
        parts = [self.find(a.number, a.name).part("captcha") for a in found]
        return [(c.get("count"), c.get("blocks")) for c in parts]

    def followup(self, check: Check) -> None:
        one, two = self.account(1), self.account(2)
        self.ready(two)
        allow("a made-up word is given to account 2, and then account 2 is asked for it in the same chat", "2 messages on account 2", 2 * MAX_SENDS)
        word = made_up_word()
        first = self.send(check, Ask(remember(word), two))[0]
        if first is None:
            return
        # Only the new message is sent, so the word can come from nowhere but the chat at Qwen.
        second = self.send(check, Ask([user(WHICH_WORD)], two, more={"conversation_id": first.chat, "parent_id": first.parent}))[0]
        if second is None:
            return
        if second.chat != first.chat:
            check.bad("the second message went to another chat")
            return
        check.either(second.has(word), "the chat still knew the word", "the chat did not give the word back")
        self.in_chrome(check, two, [(first.chat, word)])
        self.in_chrome(check, one, [], [(first.chat, word)])

    # -- restarting, and a Chrome that is closed ----------------------------------------------

    def started_at(self) -> str:
        status = self.proxy.get("/ui/api/status").data
        return str(((status if isinstance(status, dict) else {}).get("server") or {}).get("started_at") or "")

    def restart(self, check: Check) -> None:
        one, two = self.account(1), self.account(2)
        self.ready(one, two)
        port, began, word = self.second_port(), self.started_at(), made_up_word()
        if page := _page.get():
            if page.check == "after-restart":
                self.after_restart(check, one, two, port)
                return
            allow("begin a conversation. After you restart qwen-proxy and close account 2's Chrome, start after-restart separately",
                  "1 message to start, 2 more only if you continue after the restart", MAX_SENDS)
            first = self.send(check, Ask(remember(word)), watched=(one, two))[0]
            if first is None:
                return
            pair = self.logins()
            if first.text.strip().upper().rstrip(".") != "OK" or not is_chat_id(first.chat) or not pair:
                check.unsure("the first reply or the accounts were not as expected, so do not restart for this check")
                return
            _pause()
            at = time.time()
            self.keep(restart={"server": page.server, "at": at, "pair": pair, "word": word,
                               "chat": first.chat, "account": first.account})
            page.restart_saved(at)
            check.note("first part done. Quit Qwen Proxy, quit account 2's Chrome, then start Qwen Proxy again. Open Live check and "
                       "choose after-restart with the same accounts within an hour. Nothing is sent again until you agree")
            return
        allow("a short conversation begins. You restart qwen-proxy and close account 2's Chrome. Then the conversation goes on, and account 2 "
              "is asked once", "3 messages, 2 on account 1 and 1 on account 2", 3 * MAX_SENDS)
        talk = remember(word)
        first = self.send(check, Ask(talk), watched=(one, two))[0]
        if first is None:
            return
        if not by_hand("1. Quit qwen-proxy (menu bar or tray: Quit Qwen Proxy; in a Terminal: Ctrl+C). 2. If account 2's Chrome is still "
                       "open, quit " + ("it: close all its windows." if WINDOWS else "it: click on its window and press Cmd+Q.")
                       + " 3. Start qwen-proxy again and wait until it shows its address."):
            check.unsure("the restart was skipped")
            return
        for wait in range(60):
            try:
                self.look()
                break
            except Stop as exc:
                if exc.kind != "down" or wait == 59:
                    raise
                time.sleep(1)
        if not began or self.started_at() == began:
            check.unsure("qwen-proxy was not restarted, so this says nothing")
            return
        self.finish_restart(check, one, two, port, word, talk, first)

    def after_restart(self, check: Check, one: Account, two: Account, port: int) -> None:
        saved = self.state.get("restart")
        if not saved or not saved.get("server") or not 0 <= time.time() - saved.get("at", 0) < 3600:
            raise Stop("start the restart check first. Its second part is available for one hour")
        if saved["server"] == _page.get().server:
            raise Stop("qwen-proxy was not restarted. Quit Qwen Proxy, quit account 2's Chrome and start Qwen Proxy again first")
        pair = self.logins()
        if not pair or saved.get("pair") != pair:
            raise Stop("the accounts or logins have changed since the first part. Start the restart check again")
        # Never replay text from a file as the model's reply. Only an OK can have got us here.
        word = saved["word"]
        if not _test_word(word):
            raise Stop("the record of the first part is damaged. Start the restart check again")
        allow("go on with the conversation from before the restart, then ask account 2 once", "2 short messages", 2 * MAX_SENDS)
        if self.logins() != pair or not 0 <= time.time() - saved["at"] < 3600:
            raise Stop("the accounts changed or the hour is up. Start the restart check again")
        self.keep(restart=None)
        first = Answer("OK", saved["chat"], account=saved["account"])
        self.finish_restart(check, one, two, port, word, remember(word), first)

    def finish_restart(self, check: Check, one: Account, two: Account, port: int, word: str, talk: list[dict[str, Any]], first: Answer) -> None:
        closed = not answers_on(port)
        second = self.send(check, Ask([*talk, {"role": "assistant", "content": first.text}, user(WHICH_WORD)]), watched=(one, two))[0]
        if second is not None:
            if not second.has(word):
                check.bad("after the restart the conversation had lost the word")
            elif second.chat == first.chat and second.account == first.account:
                check.good("after the restart the conversation went on in its old chat, which still knew the word")
            else:  # normal: which chat a conversation is in is only kept in memory
                check.note("after the restart the conversation went on in a new chat, to which the whole conversation was sent again. That is "
                           "normal, and does not show that the old chat still knew the word")
        word = made_up_word()
        third = self.send(check, Ask(one_word(word), two))[0]
        if third is None:
            check.note("account 2 did not answer after the restart. Did its Chrome open, and is it still signed in?")
            return
        self.right_word(check, two, third, word)
        if not closed:
            check.unsure("account 2's Chrome was still open, so this does not show that a closed one is opened")
        elif answers_on(port):
            check.good("account 2's Chrome was closed, and it is open now")
            check.asked(told("Did account 2's Chrome open by itself, already signed in?"),
                        "account 2's Chrome opened by itself and was still signed in", "account 2's Chrome did not open by itself, or asked for a login")
        else:
            check.bad("account 2 answered, but its Chrome is still closed: something else answered")
        self.in_chrome(check, two, [(third.chat, word)])

    # -- a conversation that goes from one account to the other --------------------------------

    def move(self, check: Check) -> None:
        one, two = self.pair()
        rows = self.settings()
        if (rows.get("QWEN_PROJECT_ID") or {}).get("value"):
            raise Stop("QWEN_PROJECT_ID is set. That id belongs to one login, so nothing moves with it. Nothing was sent")
        self.model = self.least_used(one, two, self.model, "qwen4-max")
        self.ready(one, two, code_route=False)
        allow("a conversation with a text file and a picture, in a Qwen project with an instruction. It begins on account 2, and your second "
              "message takes it back to account 1 with everything in it. That is a real move, only without a limit",
              f"2 messages of {self.model}, 1 on each account, and 4 small uploads, 2 on each", 2 * MAX_SENDS)
        if not self.state.get("rule"):
            self.keep(rule=made_up_word())
        rule = self.state["rule"]
        if not by_hand(f"in chat.qwen.ai, signed in as account 1, make a project named  {PROJECT}  with this instruction:\n"
                       f"        End every answer with the word {rule}.\n"
                       "      Put no files into it. If it is there already with this instruction, leave it."):
            raise Stop("the project was not made, so the check was not done", "no")
        allowed = [p for p in str((rows.get("QWEN_PROJECTS_ALLOWED") or {}).get("value") or "").split(",") if p.strip()]
        words, numbers = [made_up_word(), made_up_word()], [str(random.SystemRandom().randrange(1000, 9999)) for _ in range(2)]
        file = f"First word: {words[0]}\nSecond word: {words[1]}\n".encode()
        talk = [{"role": "user", "content": [
            {"type": "text", "text": f"{MARK}: what is the first word in the attached text file, and which number stands at the top of the picture? "
                                     "Answer in one short line, and follow the instruction of this project."},
            {"type": "file", "file": {"filename": "live-check-words.txt", "file_data": data_url("text/plain", file)}},
            {"type": "image_url", "image_url": {"url": data_url("image/png", picture(*numbers))}}]}]
        check.mine(f"the words in the file: {', '.join(words)}; the numbers in the picture: {', '.join(numbers)}; the instruction's word: {rule}")
        headers = {"X-Qwen-Project": PROJECT}
        with self.changed_settings(check, {
                "QWEN_PROXY_ROTATE": "1", "QWEN_PROXY_ROTATE_ORDER": "least_used", "QWEN_PROJECT_HEADER": "1",
                "QWEN_PROJECTS_ALLOWED": ",".join(dict.fromkeys([*allowed, PROJECT])), **self.no_code(rows)}, "QWEN_PROXY_ROTATE_RETURN"):
            first = self.send(check, Ask(talk, headers=headers), watched=(one, two))[0]
            if first is None:
                return
            if first.account != two.name:
                check.unsure("the conversation began on {who}, not on account 2, so nothing moved. Is account 2's Chrome open and signed in, does "
                             "it have the model {model}, and does its project live-check, if it has one, hold no other files? "
                             "`qwen-proxy live-check accounts` opens that Chrome",
                             who=self.whose(first.account), model=self.model)
                return
            self.carried(check, two, first, words[0], numbers[0], rule)
            self.change({"QWEN_PROXY_ROTATE_ORDER": "list", "QWEN_PROXY_ROTATE_RETURN": "1"})
            talk += [{"role": "assistant", "content": first.text}, user(
                "what is the second word in that text file, which number stands at the bottom of the picture, and what was the first word again? "
                "Answer in one short line, and follow the instruction of this project.")]
            second = self.send(check, Ask(talk, headers=headers), watched=(one, two))[0]
            if second is None:
                return
            moved = second.account == one.name and second.chat != first.chat
            check.either(moved, "the proxy says that the conversation moved back to account 1. Reason: {why}",
                         "the conversation did not move back. {who} answered, reason: {why}", who=self.whose(second.account),
                         why=second.move.get("event"))
            self.carried(check, one, second, words[1], numbers[1], rule)
            check.either(second.has(words[0]), "account 1 knew what was said on account 2", "account 1 did not know what was said on account 2")
        if not moved:
            return
        self.in_chrome(check, two, [(first.chat, words[0])], [(second.chat, words[1])])
        check.asked(told(f"In the same Chrome of account 2: is that first chat inside a project named {PROJECT}?"),
                    "account 2 has a project of its own with the chat in it", "the chat is not in a project of account 2")
        self.in_chrome(check, one, [(second.chat, words[1])])

    @staticmethod
    def carried(check: Check, account: Account, answer: Answer, word: str, number: str, rule: str) -> None:
        check.either(answer.has(word), "{who} had the text file", "{who} did not show the text file", who=account.who)
        check.either(answer.shows(number), "{who} had the picture", "{who} did not show the picture", who=account.who)
        check.either(answer.has(rule), "{who} had the instruction of the project", "{who} did not follow the instruction of the project",
                     who=account.who)

    # -- a conversation that is too long to go along whole ----------------------------------------

    def summary(self, check: Check) -> None:
        one, two = self.pair()
        rows = self.settings()
        model = self.model = self.least_used(one, two, "qwen4-max", self.model)
        self.ready(one, two, code_route=False)
        facts = {room: made_up_word() for room in random.SystemRandom().sample(ROOMS, 10)}
        talk = long_talk(facts)
        size = sum(len(m["content"]) for m in talk)
        allow(f"a made-up conversation of {size:,} characters goes to account 2. For this check the proxy is told that {model} takes less than that, "
              "so account 2 first has to write a summary of it, as after a limit with a very long conversation",
              f"2 or 3 messages of {model} on account 2, together about {round(size * 1.4 / 4000)} thousand tokens. That is a noticeable part of a "
              "usage period, but far from all of it", MAX_SENDS)
        lengths = [p for p in re.split(r"[;,\n]", str((rows.get("QWEN_PROXY_CONTEXT_LENGTH") or {}).get("value") or "")) if p.strip()]
        lengths = [p for p in lengths if p.partition("=")[0].strip().lower() != model.lower()]
        wanted = {"QWEN_PROXY_ROTATE": "1", "QWEN_PROXY_ROTATE_ORDER": "least_used", "QWEN_REUSE_CHATS": "1", **self.no_code(rows),
                  "QWEN_PROXY_CONTEXT_LENGTH": ";".join([*lengths, f"{model}=150000"])}
        if (rows.get("QWEN_PROXY_HANDOFF") or {}).get("value") == "off":
            wanted["QWEN_PROXY_HANDOFF"] = "auto"
        check.mine("the decisions: " + ", ".join(f"{room} = {word}" for room, word in facts.items()))
        with self.changed_settings(check, wanted):
            before = self.sends().get(two.name, {}).get(model.lower(), 0)
            answer = self.send(check, Ask(talk), watched=(one, two))[0]
            if answer is None:
                return
            if answer.account != two.name:
                check.unsure("the conversation went to {who}, not to account 2, so no summary was needed. Is account 2's Chrome open and signed "
                             "in, and does it have the model {model}?", who=self.whose(answer.account), model=model)
                return
            for _ in range(10):  # the record is written a moment later
                sent = self.sends().get(two.name, {}).get(model.lower(), 0) - before
                if sent > 1:
                    break
                time.sleep(0.3)
            check.sent = max(check.sent, min(sent, MAX_SENDS))
        if answer.row.get("rollover") != "summary":
            check.bad("account 2 answered, but the proxy shows no summary for it")
            return
        kept = [room for room, word in facts.items() if answer.has(word)]
        check.add("+" if len(kept) >= 9 else "?" if len(kept) >= 7 else "-", "{kept} of {all} decisions from the summarized part were still known",
                  kept=len(kept), all=len(facts))
        self.in_chrome(check, two, [(answer.chat, facts[kept[0]] if kept else "")])
        say("\n   Still in the Chrome of account 2, look for the summary of the made-up library move. Check the contents: "
            "the reply does not name the summary chat, and other conversations can also be called Handoff summary.")
        check.asked(told("Is it there?"), "the chat with the summary is in account 2", "account 2 has no chat with the summary")
        check.asked(told("Read the summary. Does it hold what one needs to go on?"), "the summary is good enough to go on with",
                    "the summary is not good enough to go on with")

    # -- Qwen Code with two logins ------------------------------------------------------------------

    def code(self, check: Check) -> None:
        page = self.page()
        self.look()
        group = next((g for g in page["groups"] if len(g["code"]) > 1), None)
        if group is None:
            raise Stop("no group holds two Qwen Code accounts. Step 7 of the guide says how to add the second one. Nothing was sent")
        ids, rows = group["code"][:2], {r["id"]: r for r in page["code"]}
        for name, who in zip(ids, (CODE_ONE, CODE_TWO)):
            self.whose_id[f"code {name}"] = who
            if not rows.get(name, {}).get("logged_in"):
                raise Stop("{who} is not logged in. `qwen-proxy code login` is for the default one, `qwen-proxy accounts login NAME` for an "
                           "added one. Nothing was sent", who=who)
        allow("each Qwen Code account is asked once by name. Then, if the first one has less of its week left than the second, one more "
              "message shows that it moves", "2 or 3 short messages on Qwen Code (the weekly Agent limit, not the chat limit)", 16)
        settings = self.settings()
        models = [m.partition("=")[0].strip() for m in str((settings.get("QWEN_CODE_MODELS") or {}).get("value") or "").split(",")]
        model = self.model if self.model in models else models[0]
        with self.changed_settings(check, {"QWEN_PROXY_ROTATE": "1", "QWEN_PROXY_ROTATE_RESERVE": "1", "QWEN_CODE_MODE": "prefer"},
                                   "QWEN_CODE_RESERVE"):
            for name in ids:
                word = made_up_word()
                answer = self.send(check, Ask(one_word(word), model=f"code/{model}", headers={"X-Qwen-Account": name}, code=True))[0]
                if answer is None:
                    return
                check.either(answer.account == name and answer.has(word), "{who} was asked by name, and the right word came back",
                             "{who} was asked by name, but the answer came from {other} or without its word", who=self.whose(name, True),
                             other=self.whose(answer.account, True))
            self.code_move(check, ids, model)
        check.asked(told("When you logged in the second Qwen Code account: did the approval page show the login of ACCOUNT 2, not your main one?"),
                    "the second Qwen Code login was approved with the second Qwen login", "the second Qwen Code login may be the same Qwen login as the first")
        check.seen = True

    def code_move(self, check: Check, ids: list[str], model: str) -> None:
        if [r for r in self.page()["code"] if r["id"] in ids and r.get("verified") is False]:
            check.bad("Qwen did not confirm whose login a Qwen Code account is, so no message moves to it")
            return
        left = self.weekly(ids)
        check.note("of the week are left: {left} percent", left=left)
        reserve = 0 if None in left else int(left[0]) + (left[0] % 1 > 0)
        if None in left or not left[0] < left[1] or reserve >= left[1]:
            check.unsure("the move was not tried: it works when the first account has less of its week left than the second. Try again after some "
                         "work with the first one")
            return
        self.change({"QWEN_CODE_RESERVE": str(reserve)})
        word = made_up_word()
        answer = self.send(check, Ask(one_word(word), model=model, code=True))[0]
        if answer is not None:
            check.either(answer.account == ids[1] and answer.move.get("event") == rotation.RESERVE and answer.has(word),
                         "the proxy says that the message went on to {who}. Reason: {why}", "the message did not move. {who} answered, reason: {why}",
                         who=self.whose(answer.account, True), why=answer.move.get("event"))

    def weekly(self, ids: list[str]) -> list[float | None]:
        """The % left of the week, which the proxy reads in the background."""
        for _ in range(20):
            rows = {r["id"]: r.get("weekly_left_pct") for r in self.page()["code"]}
            if all(isinstance(rows.get(name), (int, float)) for name in ids):
                return [rows[name] for name in ids]
            _pause(self.options.click / 6)
        return [None for _ in ids]

    # -- sound and phone ---------------------------------------------------------------------------------

    def alerts(self, check: Check) -> None:
        rows = self.settings()
        if self.same(rows["QWEN_PROXY_CAPTCHA_SOUND"], "1"):
            if by_hand("turn the volume up. After Enter you hear the sound that qwen-proxy makes at a captcha."):
                notify.beep()
                check.asked(told("Did you hear it?"), "the sound can be heard", "no sound was heard")
        else:
            check.note("the sound at a captcha is off")
        if not (rows.get("QWEN_PROXY_NTFY_URL") or {}).get("value"):
            check.note("alerts on the phone are not set up. The README of qwen-proxy says how, under Captchas")
            return
        if page := _page.get():
            sent = page.test_alert()
            if sent is False:
                check.bad("the test alert could not be sent. Check phone alerts in Settings")
        else:
            sent = by_hand("in the Terminal run  qwen-proxy notify-test  and look at your phone.")
        if sent:
            check.asked(told('Did your phone show "CAPTCHA test"?'), "the alert reached the phone", "the alert did not reach the phone")
        target, tunnel = rows["QWEN_PROXY_NTFY_TARGET"].get("value"), str(rows["QWEN_PROXY_WIREGUARD"].get("value") or "").partition("/")[0]
        if target != "verify" or not tunnel:
            check.note("an alert opens no page of an account here: that needs WireGuard and the verification page as QWEN_PROXY_NTFY_TARGET")
            return
        self.look()
        two = self.account(2)
        say(f"\n   An alert for account 2 opens this address:  http://{tunnel}:{self.proxy.port}/ui#verify/{two.name}")
        if by_hand("open it on your phone, with WireGuard on."):
            say("It must be about account 2, not another one." if _page.get() else
                f"   It must be about the account {two.label}, not about another one.")
            check.asked(told("Is it the page of account 2?"), "the phone opens the page of the right account",
                        "the phone did not open the page of account 2")

    # -- limits, captchas and moves that happened by themselves --------------------------------------------

    def happened(self, check: Check) -> None:
        self.look()
        page = self.page()
        found: dict[str, Account] = {}
        for number in (1, 2):
            with contextlib.suppress(Stop):
                account = self.account(number)
                found[account.name] = account
        for row, who in zip(page["code"], (CODE_ONE, CODE_TWO)):
            self.whose_id[f"code {row['id']}"] = who
        rows = [r for r in self.proxy.requests() if r.get("endpoint") == CHAT]
        known = self.limits(check) + self.captchas_met(check, *found.values())
        moves = self.health.get("rotation") if isinstance(self.health.get("rotation"), dict) else {}
        for event, count in (moves.get("by_event") or {}).items():
            check.note("moves since the start with the reason {why}: {count}", why=event, count=count)
        if (moves.get("breaker") or {}).get("open"):
            check.note("two accounts met a captcha within 10 minutes, so no request moves because of one now. Limits still move")
        moved = [n for n, row in enumerate(rows) if row.get("moves")]
        worked = [n for n in moved[:10] if self.one_move(check, rows, n)]
        if _page.get() is None:
            self.log(check)
        if not known and not moved:
            check.verdict = NOT_RUN
            check.note("no limit, no captcha and no move is on record. Moving at a limit is on: {on}. Just go on working, and start this again "
                       "when one happened, before you restart qwen-proxy", on=page["rotation"].get("on"))
            return
        if not worked:
            return
        check.eyes = True
        last = next((r for r in map(rows.__getitem__, worked) if r.get("chat_id") and r["moves"][-1].get("to") in found
                     and r["moves"][-1].get("route") != "code"), None)
        if last is not None:
            say(f"\n   The newest move that worked: {str(last.get('t'))[:16].replace('T', ' ')}.")
            self.in_chrome(check, found[last["moves"][-1]["to"]], [(str(last["chat_id"]), "")])
        else:
            check.unsure("the newest moves were on Qwen Code, which keeps no chats, so whose login answered cannot be seen")
        check.asked(told("After the move, did the answers still know what was said before it?"),
                    "the conversation still knew what was said before the move", "the conversation had lost what was said before the move")
        if any(rows[n].get("rollover") == "summary" for n in worked):
            check.asked(told("One conversation went on with a summary. Did it still know everything important?"),
                        "nothing important was missing after the summary", "something important was missing after the summary")

    def limits(self, check: Check) -> int:
        """Every kind of limit on record, as Qwen reported it."""
        found = self.proxy.get("/ui/api/usage/history?days=30").data
        rows, count = found.get("accounts") if isinstance(found, dict) else None, 0
        for row in rows if isinstance(rows, list) else []:
            for limit in row.get("limits") or []:
                count += 1
                check.note("limit on record: {who}, {kind}, model {model}, {times} time(s), last {last}, over at {over}",
                           who=self.whose(row.get("account"), limit.get("route") == "code"), kind=limit.get("kind"), model=limit.get("model"),
                           times=limit.get("times"), last=moment(limit.get("last_met")), over=moment(limit.get("recovers_at")))
                between = [p.get("sends") for p in limit.get("periods") or []]
                if between:
                    check.note("messages between two of these limits: {counts}", counts=between)
        return count

    @staticmethod
    def captchas_met(check: Check, *found: Account) -> int:
        count = 0
        for account in found:
            seen = account.part("captcha")
            if not (seen.get("count") or seen.get("blocks")):
                continue
            count += 1
            left = (seen.get("solver") or {}).get("handed_to_human")
            check.note("{who} met {captchas} captcha(s) and {blocks} block(s) since the start. The last one ended: {how}. Left to you: {left}",
                       who=account.who, captchas=seen.get("count"), blocks=seen.get("blocks"), how=seen.get("last_outcome"), left=left)
            if left:
                check.asked(told(f"At the captcha of {account.who}: did the RIGHT Chrome window come to the front?"),
                            "the right window came to the front", "the wrong window came to the front, or none")
                check.asked(told("Did you hear the sound?"), "the sound was heard", "no sound was heard")
                check.asked(told("Did the alert on your phone open the page of that account (Enter if you have no phone alerts)?"),
                            "the phone opened the page of the right account", "the phone opened the wrong page, or there was no alert")
        return count

    def log(self, check: Check) -> None:
        """The proxy's own lines about limits, captchas and moves, for the person only: they can name anything."""
        found = self.proxy.get("/ui/api/logs?limit=500").data
        lines = [str(r.get("message") or "") for r in found.get("lines") or []] if isinstance(found, dict) else []
        kept = [line for line in lines if LOG.match(line)][-30:]
        for line in kept:
            check.own.append("      log: " + "".join(c if c.isprintable() else " " for c in line)[:700])
        if kept:
            check.note("{count} lines of qwen-proxy's log about limits, captchas and moves are in your own file", count=len(kept))

    def one_move(self, check: Check, rows: list[dict[str, Any]], n: int) -> bool:
        """One line about the request ``rows[n]`` (newest first) that moved; whether it was answered."""
        row, moves = rows[n], [m for m in rows[n]["moves"] if isinstance(m, dict)]
        path = [moves[0].get("from")] + [m.get("to") for m in moves]
        code = any(m.get("route") == "code" for m in moves)
        facts = {"when": moment(row.get("t")), "path": [self.whose(p, code) for p in path], "why": [m.get("event") for m in moves]}
        if row.get("error") or not 200 <= int(row.get("status") or 0) < 300:
            check.bad("{when}: a request went this way: {path}. Reason: {why}. It was not answered: status {status}", status=row.get("status"), **facts)
            check.mine(f"the error: {row.get('error')}")
            return False
        after = sum(1 for r in rows[:n] if row.get("chat_id") and r.get("chat_id") == row["chat_id"])
        check.note("{when}: a request went this way: {path}. Reason: {why}. It was answered, with a summary: {summary}. {after} later turns went on "
                   "in that chat", summary=row.get("rollover") == "summary", after=after, **facts)
        size = (row.get("tokens") or {}).get("prompt")
        old = next((r for r in rows[n + 1:] if r.get("account") == path[0] and r.get("model") == row.get("model")
                    and r.get("project") == row.get("project") and (r.get("tokens") or {}).get("prompt")), None)
        if size and old is not None:
            before = old["tokens"]["prompt"]
            check.note("Qwen counted {size} tokens after the move, and {before} for the last request before it", size=size, before=before)
            if size < before / 2:
                check.unsure("that is less than half. It can be another conversation, or a part of this one was missing")
        return True

    # -- the Chrome windows on this computer ------------------------------------------------------------------

    def chrome(self, check: Check) -> None:
        if not (MAC or WINDOWS):
            raise Stop("this check is only for a Mac or Windows")
        first, second = self.options.first_port, self.second_port()
        self.pids = {1: process_on(first), 2: process_on(second)}
        if self.pids[2] is None:
            raise Stop("the Chrome of account 2 is not open. `qwen-proxy accounts login NAME` opens it")
        if self.pids[1] is None:
            check.unsure("the Chrome of the default account is not open, so only account 2 was looked at. Start qwen-proxy first")
        else:
            check.either(self.pids[1] != self.pids[2], "the Chromes of both accounts run side by side, each as a program of its own",
                         "both accounts are in one and the same Chrome")
        if self.state.get("chrome") == self.pids[2]:
            check.good("the Chrome of account 2 is still the one from the last time. If you closed the Terminal since then, it survived that")
        self.keep(chrome=self.pids[2])
        if MAC and not self.own_chromes() and not by_hand("Open your own Chrome, the one you use every day, next to the two others."):
            check.unsure("the other parts were skipped")
            return
        if self.own_chromes() or WINDOWS and told("Is your own everyday Chrome open next to the two others?"):
            check.good("your own Chrome runs beside them")
        else:
            check.unsure("your own Chrome was not found, so whether it runs beside them is not known")
        for part in (self.to_the_front, self.slowed_down):
            try:
                part(check, second)
            except Stop as exc:
                check.unsure(exc.text, **exc.values)
        self.links(check, first, second)

    def second_port(self) -> int:
        """The DevTools port of account 2, from the proxy's accounts.json."""
        if self.options.second_port:
            return self.options.second_port
        wanted = (self.options.second or "").strip().casefold()
        try:
            found = [a.port for a in accounts.load().browser if a.enabled and (not wanted or wanted in (a.id.casefold(), a.label.casefold()))]
        except ConfigError as exc:
            raise Stop("the proxy's accounts file cannot be read. `qwen-proxy accounts list` says why", mine=str(exc)) from None
        if len(found) != 1:
            raise Stop("which Chrome is that of account 2 is not clear. Say which account it is with --second NAME")
        return found[0]

    def own_chromes(self) -> set[int]:
        """The person's own Chrome on a Mac: every one that runs, is not about to end, and was not started for the proxy."""
        found = set()
        for line in (ran("ps", "-axww", "-o", "pid=,stat=,command=") or "").splitlines() if MAC else ():
            pid, state, command = (*line.split(None, 2), "", "", "")[:3]
            if MAIN_CHROME.search(command) and "--remote-debugging-port" not in command and not {"E", "Z"} & set(state):
                found.add(int(pid))
        return found - set(self.pids.values())

    def own_chrome_is_gone(self) -> bool:
        end = time.monotonic() + self.options.click  # one that is quitting is still there for a moment
        while self.own_chromes():
            if time.monotonic() > end:
                return False
            time.sleep(0.3)
        return True

    def to_the_front(self, check: Check, port: int) -> None:
        """What happens at a captcha, with the code that does it: account 2's window must come forward, not another Chrome's."""
        if not by_hand(f"Window test. After you press Enter you have {self.options.click:g} seconds to click on a window of YOUR OWN Chrome. Then "
                       "keep your hands off for a moment." + (" macOS may ask whether the Terminal may control System Events: allow it, and "
                                                              "start this check again." if MAC else "")):
            check.unsure("the window test was skipped")
            return
        _pause(self.options.click)
        start = in_front()
        if start is not None and start not in self.own_chromes():
            check.unsure("your own Chrome was not in front before the window test, so it says nothing")
            return
        _pause()
        done = on_the_tab(port, lambda page: notify.bring_forward(page, asked=True))
        time.sleep(min(2.0, self.options.click))
        end = in_front()
        right = end == self.pids[2] if start is not None and end is not None else told("Is the window of ACCOUNT 2 in front now?")
        check.asked(right, "the window of account 2 came to the front, as it would at a captcha",
                    "the wrong window was in front. A captcha of account 2 is then easy to miss")
        if done is False:
            check.note("the system did not let qwen-proxy bring the window forward")
        if right is False and end is not None:
            check.note("in front was the Chrome of account 1: {one}, your own Chrome: {own}", one=end == self.pids[1], own=end in self.own_chromes())

    def slowed_down(self, check: Check, port: int) -> None:
        wait = self.options.covered
        if not by_hand("Cover the window of account 2 completely with another window. Do not minimise it, and leave it covered until "
                       f"this part is over. After Enter this takes about {wait + 10:g} seconds."):
            check.unsure("whether a covered Chrome is slowed down was skipped")
            return
        end = time.monotonic() + wait
        while (left := end - time.monotonic()) > 0:
            say(f"   ... {left:.0f} seconds left")
            _pause(min(30.0, left))

        async def slowest_second(page: CDPPage) -> float:
            """How many ms a timer of 1000 ms takes in the tab, by its clock or by ours, whichever is longer."""
            took = []
            for _ in range(5):
                _pause()
                began = time.monotonic()
                inside = await page.evaluate("new Promise(r=>{const t=performance.now();setTimeout(()=>r(performance.now()-t),1000)})", timeout=90)
                took += [inside if isinstance(inside, (int, float)) else 0, (time.monotonic() - began) * 1000]
            return max(took)

        slowest = round(on_the_tab(port, slowest_second))
        check.either(slowest < 1500, "covered for {wait} seconds, account 2 was not slowed down: a second took at most {ms} ms",
                     "covered for {wait} seconds, account 2 was slowed down: a second took up to {ms} ms", wait=wait, ms=slowest)

    def links(self, check: Check, *ports: int) -> None:
        """A link in another program must not open where a proxy account is signed in."""
        how = ("close all its windows." if WINDOWS else
               "click on its window and press Cmd+Q. Closing the window is not enough, because Chrome goes on running without one.")
        task = ("Quit YOUR OWN Chrome only, and leave the two of the proxy open. They all have the same icon: yours is the one with your own tabs "
                f"and bookmarks, and those of the proxy show only chat.qwen.ai. To quit it, {how}")
        still = ""
        while True:
            if not by_hand(f"{still}{task} After Enter this check opens https://example.com, as a click on a link in a mail would."):
                check.unsure("your own Chrome is still open, so where links open was not tried" if still else "where links open was skipped")
                return
            gone = self.own_chrome_is_gone()
            for number, port in enumerate(ports, 1):
                if self.pids[number] is not None and process_on(port) != self.pids[number]:
                    check.unsure("the Chrome of {who} was closed instead, so where links open was not tried. `qwen-proxy warmup` opens that of the "
                                 "default account again, `qwen-proxy accounts login NAME` that of an added one", who=ONE if number == 1 else TWO)
                    return
            if gone:
                break
            still = "Your own Chrome still runs. Try again: "

        def examples() -> int:
            count = 0
            for port in ports:
                with contextlib.suppress(Stop):
                    found = Proxy(f"http://127.0.0.1:{port}").get("/json/list").data
                    count += sum(isinstance(p, dict) and p.get("type") == "page" and "example.com" in str(p.get("url"))
                                 for p in (found if isinstance(found, list) else []))
            return count

        before = examples()
        _pause()
        try:
            opened = os.startfile("https://example.com") is None if WINDOWS else ran("open", "https://example.com") is not None  # type: ignore[attr-defined]
        except OSError:
            opened = False
        if not opened:
            check.unsure("the system did not open the link")
            return
        _pause(self.options.click)
        check.either(examples() <= before, "with your own Chrome closed, a link from another program does not open in a Chrome of the proxy",
                     "with your own Chrome closed, a link from another program opens in a Chrome of the proxy. Close that tab, and keep your own "
                     "Chrome open while you use the proxy")

    # -- undoing ------------------------------------------------------------------------------------------------

    def undo(self, check: Check) -> None:
        if self.state.get("settings"):
            self.look()
            self.put_back(check)
        if not self.state.get("settings"):
            check.good("every setting that these checks had changed is as it was")
        self.switched_off(check)
        ours = self.our_chats()
        if _page.get() and len(ours) > 400:
            raise Stop("too many test chats to list safely on the page. Review them with the undo command")
        say("Only addresses from test replies are listed. Older checks, unanswered messages and separate summary chats can be missing. "
            "Never delete a chat by its title alone.")
        if not ours:
            check.good("no chat address from a test reply is left on record")
            return
        say("\n   Review each chat in the Chrome of its account. Delete it only if you have checked its contents and want nothing in it.\n"
            f"   If you did `move`, also review the project {PROJECT} in both accounts.")
        for account in dict.fromkeys(ours.values()):
            who = self.state["whose"][account]
            if who == OTHERS:
                who = f"{who} ({account})"
            say(f"\n   In the Chrome of {who}:")
            for chat in (c for c, a in ours.items() if a == account):
                say(f"      https://chat.qwen.ai/c/{chat}")
        if told(f"Did you delete all {len(ours)} of them?"):
            self.keep(replies={})
            check.good("you deleted the {count} chats of these checks", count=len(ours))
        else:
            check.unsure("{count} chats of these checks are still at Qwen. `qwen-proxy live-check undo` lists them again", count=len(ours))

    def our_chats(self) -> dict[str, str]:
        """Chat id -> account id from successful test replies only. Unknown records are not deletion candidates."""
        replies, whose = self.state.get("replies"), self.state.get("whose")
        if not isinstance(replies, dict) or not isinstance(whose, dict):
            return {}
        return {chat: account for chat, account in replies.items() if is_chat_id(chat) and _browser_id(account)
                and whose.get(account) in (ONE, TWO, OTHERS)}

    # -- running and telling ---------------------------------------------------------------------------------------------

    def run(self, name: str) -> int:
        code, halted = 0, False
        try:
            self.load()
            try:
                self.look()
            except Stop:
                if name not in ("chrome", "undo"):  # these two work without the proxy
                    raise
            if self.state.get("two_logins") is True and (now := self.logins()):  # from the first version, which did not keep of which two
                self.keep(two_logins=now if len(self.state["whose"]) == 2 else None)
            if not self.state.get("told"):
                say(f"\nPlease read this once: {TERMS}")
                self.keep(told=True)
            if name == "all":
                say(f"These checks together cost 6 short messages, and never more than {7 * MAX_SENDS}. You are asked before each step.")
            for each in PLAN if name == "all" else (name,):
                title, eyes, run = CHECKS[each]
                check = Check(each, title, eyes)
                self.checks.append(check)
                say(f"\n== {each}: {title}")
                if halted:
                    check.verdict = NOT_RUN
                    check.note("left out because of the limit or the captcha before it")
                    continue
                try:
                    run(self, check)
                except Stop as exc:
                    check.verdict = NOT_RUN if exc.kind in ("no", "setup") and not check.sent else STOPPED
                    check.note(exc.text, **exc.values)
                    if exc.mine:
                        check.mine(exc.mine)
                    halted = exc.kind in ("limit", "captcha")
                    if exc.kind == "down":
                        code = 2
                        break
                except Exception as exc:  # a field of another kind than expected: the other checks can still tell something
                    check.bad("this check does not understand an answer of the running proxy. Is it as new as this check?")
                    check.mine(f"{type(exc).__name__}: {exc}")
                if check.eyes and check.result == PASSED and self.state.get("two_logins") != (self.logins() or "unknown"):
                    check.unsure("that the two accounts are two Qwen logins is not proven yet, or an account or its login changed since. Do "
                                 "`qwen-proxy live-check all` first, with the same --second NAME if you use one")
                self.save()
        except Stop as exc:
            if _page.get():
                say(exc.text.format(**{name: harmless(value) for name, value in exc.values.items()}))
            else:
                say(f"\nCould not start: {exc}")
            return 2
        except KeyboardInterrupt:
            code = 130
            say("\n\nStopped by you.")
            if self.checks:
                self.checks[-1].verdict = STOPPED
                self.checks[-1].note("stopped. Messages of this check already sent or on their way: {count}" if _page.get() else
                                     "stopped with Ctrl+C. Messages of this check already sent or on their way: {count}", count=self.checks[-1].sent)
        if self.state.get("settings") and self.checks:
            self.checks[-1].unsure("settings may still be different from before. `qwen-proxy live-check undo` says how to put them back")
        self.save()
        if _page.get() is None:
            self.tell()
        results = {c.result for c in self.checks}
        return code or (1 if FAILED in results else 0 if results & {PASSED, NOT_PROVEN} else 3)

    def text(self) -> str:
        """What is sent to the developers."""
        lines = [self.head]
        for check in self.checks:
            lines.append(f"{check.name}: {check.result} ({harmless(check.sent)} message{'' if check.sent == 1 else 's'})")
            lines += [f"  {sign} {line}" for sign, line in check.lines]
        return "\n".join([*lines, "(+ good, - bad, ? not proven, i information)"])

    def save(self) -> None:
        if not self.checks:
            return
        own = [f"ONLY FOR YOU. Do not send this file: it can hold names, addresses and error texts. The one to send is {self.to_send.name}", self.head]
        for check in self.checks:
            own += [f"{check.name}: {check.result}", *(f"  {line}" for line in check.own)]
        try:
            _write_atomic(self.to_send, self.text() + "\n")
            if _page.get() is None:
                _write_atomic(self.to_keep, "\n".join(own) + "\n")
        except OSError as exc:
            raise Stop("the results cannot be saved. Another folder can be named with --out", mine=f"{self.out}: {exc.strerror}") from None

    def tell(self) -> None:
        say("\n" + "-" * 30 + " copy from here " + "-" * 30)
        say(self.text())
        say("-" * 32 + " to here " + "-" * 35)
        say(f"To send: {self.to_send}\nOnly for you, do not send it: {self.to_keep}")


# name -> title, whether it is about whose login answered, what it does
CHECKS: dict[str, tuple[str, bool, Callable[[Kit, Check], None]]] = {
    "look": ("is everything ready", False, Kit.ready_or_not),
    "accounts": ("both accounts answer, and nothing is shared", True, Kit.both),
    "side-by-side": ("both accounts answer at the same time without a captcha", True, Kit.side_by_side),
    "followup": ("a conversation on account 2 stays there", True, Kit.followup),
    "chrome": ("the Chrome windows of both accounts", False, Kit.chrome),
    "alerts": ("the sound, and the alert on the phone", False, Kit.alerts),
    "restart": ("a restart in between, and a closed Chrome", True, Kit.restart),
    "move": ("a conversation goes from one account to the other with file, picture and project", True, Kit.move),
    "code": ("Qwen Code with two logins", True, Kit.code),
    "summary": ("a conversation that is too long goes on with a summary", True, Kit.summary),
    "happened": ("limits, captchas and moves that happened by themselves", False, Kit.happened),
    "undo": ("the settings as they were, and the test chats", False, Kit.undo),
}


# ---------------------------------------------------------------------------
# What the checks send and read


def data_url(kind: str, data: bytes) -> str:
    return f"data:{kind};base64,{base64.b64encode(data).decode()}"


def picture(top: str, bottom: str) -> bytes:
    """A PNG with two numbers of four digits, drawn from bars as on a pocket calculator."""
    bars = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg"}
    where = {"a": (0, 0, 40, 8), "b": (32, 0, 40, 40), "c": (32, 32, 40, 72), "d": (0, 64, 40, 72), "e": (0, 32, 8, 72), "f": (0, 0, 8, 40),
             "g": (0, 32, 40, 40)}
    width, height = 280, 240
    rows = [bytearray(b"\xff" * width) for _ in range(height)]
    for number, y in ((top, 24), (bottom, 144)):
        for n, digit in enumerate(number):
            for bar in bars[digit]:
                x0, y0, x1, y1 = where[bar]
                for line in rows[y + y0:y + y1]:
                    line[30 + n * 60 + x0:30 + n * 60 + x1] = bytes(x1 - x0)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\x00" + line for line in rows))) + chunk(b"IEND", b""))


def long_talk(facts: dict[str, str]) -> list[dict[str, Any]]:
    """A made-up conversation a little longer than what the check allows. ``facts`` are decided in its first half, which has to be
    summarized; the latest messages go along word for word."""
    pick = random.SystemRandom()

    def background(size: int) -> str:
        said: list[str] = []
        while size > 0:
            said.append(" ".join(pick.choice(WORDS) for _ in range(9)).capitalize() + ".")
            size -= len(said[-1]) + 1
        return " ".join(said)

    talk = [user("help me to plan the move of a small made-up library. I send you my notes one by one. The decisions in them count, the rest is "
                 f"background. Reply to each with: Noted. {background(1500)}"), {"role": "assistant", "content": "Noted."}]
    decided = [f"Decision: the {room} room gets the code word {word}." for room, word in facts.items()]
    for number in range(1, 40):
        said = decided[number // 2 - 1] if number % 2 == 0 and number // 2 <= len(decided) else "Nothing is decided in this one."
        talk += [{"role": "user", "content": f"Note {number}. {said} Background: {background(2500)}"}, {"role": "assistant", "content": "Noted."}]
    return [*talk, user("now list every decision we made: each room with its code word, one per line. If you no longer know one, leave it out.")]


# ---------------------------------------------------------------------------
# The command


def folder() -> Path:
    return Path.home() / "qwen-livecheck"


def parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--url", default="http://127.0.0.1:8090", help="the address the proxy prints (default: %(default)s)")
    shared.add_argument("--first", default="default", metavar="NAME", help="account 1 (default: the proxy's default account)")
    shared.add_argument("--second", metavar="NAME", help="account 2 (default: the only added account)")
    shared.add_argument("--model", default=MODEL, help="the model to ask (default: %(default)s)")
    shared.add_argument("--out", default=str(folder()), metavar="FOLDER", help="where the results go (default: %(default)s)")
    shared.set_defaults(click=6.0, second_port=None)
    top = argparse.ArgumentParser(prog="qwen-proxy live-check", description="Checks of a running qwen-proxy with real Qwen accounts. docs/LIVE_TEST.md explains them.")
    commands = top.add_subparsers(dest="command", required=True, metavar="CHECK")
    for name, (title, _, _) in CHECKS.items():
        one = commands.add_parser(name, help=title, parents=[shared])
        if name in ("chrome", "restart"):
            one.add_argument("--second-port", type=int, help="the DevTools port of account 2's Chrome (default: from accounts.json)")
        if name == "chrome":
            one.add_argument("--first-port", type=int, default=DEFAULT_PORT, help="that of account 1's Chrome (default: %(default)s)")
            one.add_argument("--covered", type=float, default=120, metavar="SECONDS", help="how long the window stays covered")
        if name in ("chrome", "code"):
            one.add_argument("--click", type=float, default=6.0, metavar="SECONDS", help="how long you have for a click")
    commands.add_parser("all", help=f"{', '.join(PLAN)}: 6 short messages", parents=[shared])
    return top


def from_page(page: Any, url: str, second: str | None, token: str) -> tuple[int, str | None]:
    """In the dashboard's worker, with the command's lock and undo record. Only text(), never own or a file, goes back."""
    name = "restart" if page.check == "after-restart" else page.check
    options = parser().parse_args([name])
    options.url, options.second = url, second
    was = _page.set(page)
    try:
        with accounts._locked(folder() / ".lock", 0, "another live check runs already"):
            kit = Kit(options)
            session = kit.proxy.get("/ui/api/session")
            if session.status != 200 or session.data.get("token") != token:
                say("The local server is not this dashboard. Check its address and port.")
                return 2, None
            code = kit.run(name)
            return code, kit.text() if kit.checks else None
    finally:
        _page.reset(was)


def main(argv: list[str] | None = None) -> int:
    options = parser().parse_args(argv)
    try:
        with accounts._locked(folder() / ".lock", 0, "Another live check runs already. Finish it, or stop it with Ctrl+C in its window."):
            return Kit(options).run(options.command)
    except (ConfigError, Stop) as exc:
        say(f"Could not go on: {exc}")
        return 2
    except KeyboardInterrupt:
        say("\nStopped by you.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
