"""Added accounts for tests: a fake Chrome per login (test_b_browser's, which also says who is signed in) and accounts.json.

The real BrowserTransport, relogin and captcha code run against it; only the DevTools page and Qwen's answers are fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

from fakes import auths
from qwen_proxy import accounts, relogin
from qwen_proxy.accounts import Accounts, BrowserAccount, CodeAccount, Group
from qwen_proxy.browser import BrowserTransport
from test_b_browser import FakeChrome, FakeTab, Resp
from test_integration_chat import qwen_sse

ID_A, ID_B = "browser-aaaaaaaaaaaa", "browser-bbbbbbbbbbbb"
CODE_A, CODE_B = "code-aaaaaaaaaaaa", "code-bbbbbbbbbbbb"
BASE = "http://127.0.0.1:8090"
HANGS = "hangs"


class LoginTab(FakeTab):
    """A chat.qwen.ai tab signed in as ``email``; counts how often Qwen was asked who that is. ``says``: another answer of
    Qwen's, as (HTTP status, JSON), or HANGS: DevTools gets no reply to that question (shorten relogin._ASK_TIMEOUT)."""

    def __init__(self, chrome, tid, url, email) -> None:
        super().__init__(chrome, tid, url)
        self.email = email
        self.asked = 0
        self.says: tuple[int | None, dict] | str | None = None

    def command(self, conn, method, params):
        result = super().command(conn, method, params)
        return None if self.says == HANGS and params.get("expression") == relogin._AUTH_JS else result

    def evaluate(self, expression):
        if expression == relogin._AUTH_JS:
            self.asked += 1
            if not self.token or self.says == HANGS:
                return {"token": False}
            url = re.search(r"fetch\(['\"]([^'\"]+)", expression)[1]
            status, answer = self.says or auths(url, self.email)
            return {"token": True, "tag": self.op_login_tag({}), "status": status, "answer": answer}
        return super().evaluate(expression)


class LoginChrome(FakeChrome):
    """One account's Chrome, and what Qwen answers there: chats, a project ``work``, and replies "from NAME"."""

    def __init__(self, name: str, email: str | None = None) -> None:
        super().__init__()
        self.name = name
        self.email = email or f"{name}@example.com"
        self.sent: list[dict] = []        # completion payloads
        self.created: list[dict] = []     # chats/new payloads
        project = f"project-{name}"
        self.routes |= {
            "/api/v2/chats/new": self._new_chat,
            "/api/v2/chat/completions": self._complete,
            "/api/v2/projects/": Resp(text=json.dumps({"success": True, "data": [{"id": project, "name": "work"}]})),
            f"/api/v2/projects/{project}/files": Resp(text=json.dumps({"success": True, "data": {"files": []}})),
        }

    def add_tab(self, url: str) -> LoginTab:
        self.next_id += 1
        tab = LoginTab(self, f"T{self.next_id}", url, self.email)
        self.tabs[tab.id] = tab
        return tab

    def _new_chat(self, args: dict) -> Resp:
        self.created.append(json.loads(args["body"]))
        chat = f"{len(self.created):08d}-0000-4000-8000-{self.name.encode().hex():0<12.12}"
        return Resp(text=json.dumps({"success": True, "data": {"id": chat}}))

    def _complete(self, args: dict) -> Resp:
        self.sent.append(json.loads(args["body"]))
        return Resp(ct="text/event-stream", chunks=[qwen_sse("same answer", rid=f"r{len(self.sent)}")])

    def asked(self) -> int:
        return sum(tab.asked for tab in self.tabs.values())

    def requests(self, path: str) -> list[dict]:
        return [a for tab in self.tabs.values() for a in tab.started if path in a["url"]]


def fast_browsers(monkeypatch) -> None:
    """test_b_browser.fast() for transports the proxy makes itself."""
    for name, value in {"_JSON_TICK": 0.001, "_STREAM_TICK": 0.001, "_WARMUP_PAUSE": 0, "_BAXIA_POLL": 0.001,
                        "_CAPTCHA_EVERY": 2, "_JSON_TIMEOUT": 2.0, "_SLOW_FOR": 0.0}.items():
        monkeypatch.setattr(BrowserTransport, name, value)


def browser_account(account_id: str, label: str, port: int, **changes) -> BrowserAccount:
    return BrowserAccount(account_id, label, f"accounts/{account_id}/browser-profile", port, **changes)


def code_account(account_id: str, label: str, browser: str | None = None, **changes) -> CodeAccount:
    return CodeAccount(account_id, label, f"accounts/{account_id}/credentials.json", browser, **changes)


def configure(*configs: BrowserAccount | CodeAccount, groups: tuple[Group, ...] = ()) -> Accounts:
    known = Accounts(tuple(c for c in configs if c.kind == accounts.BROWSER), tuple(c for c in configs if c.kind == accounts.CODE),
                     tuple(groups))
    accounts.save(known)
    return known


def link(at: Path, target: Path) -> None:
    """A folder link: a junction on Windows, which needs no rights there."""
    at.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        at.symlink_to(target, target_is_directory=True)


async def longest_stall(work) -> tuple[float, object]:
    """How long the event loop stood still at most while ``work`` ran, and its result."""
    running, worst, last = asyncio.ensure_future(work), 0.0, time.monotonic()
    while not running.done():
        await asyncio.sleep(0.01)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    return worst, await running


@contextlib.asynccontextmanager
async def logins_lock_held():
    """Another process holds the lock around the login records."""
    code = ("import time; from qwen_proxy import accounts\n"
            "with accounts._logins_locked(): print('ready', flush=True); time.sleep(60)")
    holder = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert (await asyncio.to_thread(holder.stdout.readline)).strip() == "ready"
        yield
    finally:
        holder.kill()
        await asyncio.to_thread(holder.communicate, None, 30)


def local(app, *, client: tuple[str, int] = ("127.0.0.1", 5), base: str = BASE) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=client), base_url=base, timeout=30)
