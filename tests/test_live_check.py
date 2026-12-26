"""live_check.py as a real second process (as ``qwen-proxy live-check``) against create_app on a free local port: the real
client, chat record, request list and moves, with one fake Qwen per account that remembers its chats. ``Person`` does what the check
prints, word for word: it changes settings over the dashboard's own API, as the page does, and looks into the fake account whose
Chrome it is sent to. Every run also proves that the text to send holds only sentences of the source with harmless values.

Not here: a real Qwen, a real Chrome or captcha code (the fake raises what BrowserTransport raises), a Mac (its commands are fakes),
a click on the page itself, and a real Ctrl+C from a terminal (the interrupt is raised in the check's main thread)."""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import zlib
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from aiohttp import WSMsgType, web

from account_fakes import ID_A, ID_B, browser_account, configure
from code_fakes import answer, answer_events, json_of, sse_bytes, stream_of
from qwen_proxy import accounts, cli, live_check, settings_store, updates
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.captcha import CAPTCHA
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import CaptchaRequired, LoginUnchecked, QuotaExhausted, RateLimited, UpstreamRejected
from qwen_proxy.live_check import CHECKS, HARMLESS, OTHER, harmless
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog
from qwen_proxy.settings import SETTINGS, Settings, get_settings, set_settings
from qwen_proxy.usage import USAGE
from test_code_moving import codes, left  # noqa: F401 (fixture)
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_integration_chat import qwen_sse
from test_model_limit import captured, soon_ms
from test_moving import Qwen, chat_limit

SOURCE = Path(live_check.__file__).read_text(encoding="utf-8")
GUIDE = (Path(__file__).resolve().parent.parent / "docs" / "LIVE_TEST.md").read_text(encoding="utf-8")
LABEL = "geheim"
FORBIDDEN = (8090, 9222)
# The second process: no connection but to this computer, the person's answers over HTTP, and the commands of a Mac.
CHILD_GUARD = """
import os, sys
def hook(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple):
        host, port = args[1][:2]
        if host not in ("127.0.0.1", "::1") or port in (8090, 9222):
            os.write(2, b"FORBIDDEN CONNECT"); os._exit(99)
sys.addaudithook(hook)
if hasattr(os, "startfile"):
    def startfile(*_):
        os.write(2, b"FORBIDDEN BROWSER"); os._exit(99)
    os.startfile = startfile
"""
BOOT = CHILD_GUARD + """
import builtins, runpy, threading, _thread
import asyncio, aiohttp, qwen_proxy.accounts, qwen_proxy.cli, qwen_proxy.code.auth, qwen_proxy.notify
if os.environ.get("KIT_PERSON"):
    import http.client, json
    shown_since, plain_print = [], print
    def heard(*args, **kwargs):
        shown_since.append(" ".join(map(str, args)))
        plain_print(*args, **kwargs)
    def asked(prompt=""):
        plain_print(prompt)
        line = http.client.HTTPConnection("127.0.0.1", int(os.environ["KIT_PERSON"]), timeout=60)
        line.request("POST", "/", json.dumps(["\\n".join(shown_since), prompt]))
        shown_since.clear()
        return json.loads(line.getresponse().read())
    builtins.print, builtins.input = heard, asked
if os.environ.get("KIT_INTERRUPT"):
    timer = threading.Timer(float(os.environ["KIT_INTERRUPT"]), _thread.interrupt_main)
    timer.daemon = True; timer.start()
if os.environ.get("KIT_INTERRUPT_QUESTION"):
    def ask(prompt=""):
        raise KeyboardInterrupt
    builtins.input = ask
if os.environ.get("KIT_MAC"):
    import json, pathlib, subprocess, types
    mac, real_print = types.SimpleNamespace(**{"last": None, "tries": 1, "closing": 0, "wrong": "", **json.loads(os.environ["KIT_MAC"])}), print
    def fake(command, **kwargs):
        tool, code, out = os.path.basename(command[0]), 0, ""
        if tool == "lsof":
            pid = mac.listen.get(command[3].rpartition(":")[2])
            code, out = (0, f"{pid}\\n") if pid else (1, "")
        elif tool == "ps":
            app = "/Applications/Google Chrome.app/Contents"
            helper = app + "/Frameworks/Google Chrome Framework.framework/Helpers/Google Chrome Helper.app/Contents/MacOS/Google Chrome Helper"
            out = "\\n".join([
                *(f"  {pid} S    {app}/MacOS/Google Chrome --remote-debugging-port={port} --user-data-dir=/x" for port, pid in mac.listen.items()),
                f"  900 S    {app}/MacOS/Google Chrome --user-data-dir=/y --remote-debugging-port=9333",   # a third account
                f"  901 S    {helper} --type=renderer", "  902 S    /Library/Google/GoogleUpdater/GoogleUpdater --server",
                "  903 S    /Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary", "  904 Z    (Google Chrome)",
                f"  905 SE   {app}/MacOS/Google Chrome", "  906 Ss   vi /Contents/MacOS/Google Chrome.txt",
                *(f"  {pid} S    {app}/MacOS/Google Chrome{' https://a.example/' * (pid % 2)}" for pid in mac.own)])
            if mac.closing and mac.quit:
                mac.closing -= 1
                if not mac.closing:
                    mac.own = []
        elif tool == "lsappinfo" and command[1] == "front":
            code, out = (0, "ASN:0x0-0x1a01a:\\n") if mac.sees else (1, "")
        elif tool == "lsappinfo":
            front, mac.last = mac.last or mac.own[0], None
            out = f'"pid"={front}\\n'
        elif tool == "osascript" and "-l" in command:   # the first way, which macOS can ignore
            mac.last, out = (command[-1], "front") if mac.obeys else (None, "refused")
        elif tool == "osascript":
            mac.last = mac.by_name
        elif tool == "open":
            if mac.opens:
                pathlib.Path(mac.opens).write_text("x")
            else:
                mac.own = [77]
        else:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command, code, out, "")
    real_input = builtins.input
    def obeyed(prompt=""):
        said = real_input(prompt)
        if mac.quitting:
            mac.tries, mac.quitting = mac.tries - 1, False
            if mac.wrong:
                mac.listen.pop(mac.wrong)
            elif not mac.tries:
                mac.quit = True
                mac.own = mac.own if mac.closing else []
        return said
    def watched(*args, **kwargs):
        mac.quitting = "Quit YOUR OWN" in str(args)
        real_print(*args, **kwargs)
    mac.quitting = mac.quit = False
    builtins.print, builtins.input, subprocess.run, sys.platform = watched, obeyed, fake, "darwin"
sys.argv = ["qwen-proxy", "live-check", *sys.argv[1:]]
runpy.run_module("qwen_proxy", run_name="__main__", alter_sys=True)
"""


@pytest.fixture(scope="module", autouse=True)
def local_connections_only():
    # Audit hooks cannot be removed. Stop checking when this module's fixtures have shut down.
    active = True

    def only_here(event, args):
        if active and event == "socket.connect" and isinstance(args[1], tuple):
            assert args[1][0] in ("127.0.0.1", "::1") and args[1][1] not in FORBIDDEN, args[1]

    sys.addaudithook(only_here)
    try:
        yield
    finally:
        active = False


# -- what may be sent --------------------------------------------------------------------------------------------------------

TABLES = {name: getattr(live_check, name) for name in ("LIMITS", "CAPTCHAS", "PROBLEMS")}
TEXTS = {"good": (0,), "bad": (0,), "unsure": (0,), "note": (0,), "add": (1,), "either": (1, 2), "asked": (1, 2)}
UNSAID = "not known, as you could not say it: "


def _texts(node: ast.expr) -> list[str]:
    """The sentences an argument can be; an assertion for anything that is not written out in the source."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _texts(node.body) + _texts(node.orelse)
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in TABLES:
        return list(TABLES[node.value.id].values())
    if isinstance(node, ast.Call) and ast.unparse(node.func).removesuffix(".get") in TABLES:
        return list(TABLES[ast.unparse(node.func).removesuffix(".get")].values()) + _texts(node.args[1])
    assert ast.unparse(node) == "exc.text", f"line {node.lineno}: {ast.unparse(node)}"   # of a Stop, which is looked at itself
    return []


def sentences() -> list[str]:
    """Every sentence a result can hold, from every call that makes one."""
    found = []
    tree = ast.parse(SOURCE)
    tree.body = [n for n in tree.body if not (isinstance(n, ast.ClassDef) and n.name in ("Check", "Stop"))]
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "Stop":
            found += _texts(node.args[0])
        elif isinstance(node.func, ast.Attribute) and node.func.attr in TEXTS and ast.unparse(node.func.value) in ("check", "self.checks[-1]"):
            for n in TEXTS[node.func.attr]:
                found += _texts(node.args[n])
    return found


_WORD = "|".join(sorted(map(re.escape, {*HARMLESS, OTHER, "yes", "no", "not known", "none"}), key=len, reverse=True))
_VALUE = rf"(?:{_WORD}|-?\d{{1,3}}(?:,\d{{3}}){{0,2}}(?:\.\d)?|20\d\d-\d\d-\d\d \d\d:\d\d)"
_LINE = re.compile("|".join(sorted({"".join(
    f"{_VALUE}(?:, {_VALUE})*" if n % 2 else re.escape(part) for n, part in enumerate(re.split(r"\{(\w+)\}", text)))
    for text in sentences()})))
_REST = re.compile(r"qwen-proxy live check, 20\d\d-\d\d-\d\d \d\d:\d\d, (Windows|Mac|another system), Python 3\.\d+, version ([0-9a-f]{7}|not known)(, these checks are from ([0-9a-f]{7}|not known))?|"
                   r"(?P<check>[a-z-]+): (?P<result>PASSED|FAILED|NOT PROVEN|NOT RUN|STOPPED) \((?P<sent>\d+) messages?\)|"
                   r"\(\+ good, - bad, \? not proven, i information\)")


def parsed(text: str) -> dict[str, SimpleNamespace]:
    """The checks in a text to send, every line of which must be one of :func:`sentences`."""
    checks: dict[str, SimpleNamespace] = {}
    for line in text.splitlines():
        if line.startswith("  "):
            assert line[2] in "+-?i" and line[3] == " " and _LINE.fullmatch(line[4:].removeprefix(UNSAID)), line
            last.signs += line[2]
            last.lines.append(line[4:])
            continue
        found = _REST.fullmatch(line)
        assert found, line
        if found["check"]:
            assert found["check"] in CHECKS
            last = checks[found["check"]] = SimpleNamespace(result=found["result"], sent=int(found["sent"]), signs="", lines=[])
    return checks


# -- the world ----------------------------------------------------------------------------------------------------------------


class Clever(Qwen):
    """One account at chat.qwen.ai that does what it is told, and knows only its own chats and uploads."""

    def __init__(self, name: str, *models: str) -> None:
        super().__init__(name)
        self.json_routes["GET", "/api/v2/models/"] = {"data": [
            {"id": m, "name": m, "info": {"meta": {"max_context_length": 1_000_000}}} for m in ("qwen3.8-max", *models)]}
        self.told: dict[str, str] = {}
        self.script = None
        self.gone = 0
        self.keeps, self.summarized = 99, None   # how many decisions its summary keeps, and how many it was shown
        self.opens = None                 # what a message does to this account's Chrome

    def _instruction(self, chat: str) -> str:
        made = self.called("create_chat")[int(chat.rsplit("-", 1)[1]) - 1]["project_id"]
        return next((p["custom_instruction"] for p in self.projects.values() if p["id"] == made), "")

    def _attached(self, payload) -> tuple[str, list[str]]:
        """The text file and the numbers in the picture, only when this account got them and they are on this message."""
        names = {f["id"].removeprefix("id-") for f in payload["messages"][0]["files"]}
        got = {c["url"].partition("?")[0].rsplit("/", 1)[1]: c["body"] for c in self.called("send_raw") if c["method"] == "PUT"}
        text = "".join(body.decode() for name, body in got.items() if name in names and name.endswith(".txt"))
        return text, next((numbers(body) for name, body in got.items() if name in names and name.endswith(".png")), ["", ""])

    def _say(self, payload) -> str:
        text, chat = payload["messages"][0]["content"], payload["chat_id"]
        if "Summarize everything we have established" in text:
            known = re.findall(r"Decision: the (\w+) room gets the code word (\w+)", text)
            self.summarized = len(known)
            return "HANDOFF. " + "Settled and written down with care. " * 20 + " ".join(
                f"Decision: the {room} room gets the code word {word}." for room, word in known[:self.keeps])
        if "now list every decision" in text:
            return "\n".join(f"{room}: {word}" for room, word in re.findall(r"Decision: the (\w+) room gets the code word (\w+)", text))
        if "in the attached text file, and which" in text:
            (words, seen), rule = self._attached(payload), re.search(r"with the word (\w+)", self._instruction(chat))
            last = "second word in that" in text
            word = re.search(rf"{'Second' if last else 'First'} word: (\w+)", words)
            before = re.search(r"\[Assistant\]\s*The word is (\w+)", text) if last else None
            return (f"The word is {word[1] if word else 'missing'}, the number {seen[last] or 'missing'}. "
                    + (f"Before it was {before[1]}. " if before else "") + (rule[1] if rule else ""))
        if found := re.search(r"nothing else: ([a-z]+)", text):
            return found[1]
        if "ask you to remember?" in text:            # in this chat, or in the history that came with the message
            sent = re.findall(r"remember this made-up word: ([a-z]+)", text)
            return (sent[-1] if sent else self.told.get(chat, "UNKNOWN")).capitalize() + "."
        if found := re.search(r"remember this made-up word: ([a-z]+)", text):
            self.told[chat] = found[1]
            return "OK"
        return "OK"

    async def stream(self, path, payload, *, token=None):
        if self.opens is not None:
            await self.opens()
        if self.script is not None:
            async for chunk in self.script():
                yield chunk
            return
        if not self.replies:
            self.replies = [qwen_sse(self._say(payload), rid=f"r{len(self.calls)}", usage=(40, 2))]
        async for chunk in super().stream(path, payload, token=token):
            yield chunk


def numbers(png: bytes) -> list[str]:
    """The two numbers in the script's picture, read from the pixels."""
    raw, width = zlib.decompress(png[png.index(b"IDAT") + 4:-16]), 280
    bars = {"abcdef": "0", "bc": "1", "abdeg": "2", "abcdg": "3", "bcfg": "4", "acdfg": "5", "acdefg": "6", "abc": "7", "abcdefg": "8", "abcdfg": "9"}
    middles = {"a": (20, 4), "b": (36, 20), "c": (36, 52), "d": (20, 68), "e": (4, 52), "f": (4, 20), "g": (20, 36)}
    return ["".join(bars["".join(bar for bar, (x, y) in middles.items() if raw[(top + y) * (width + 1) + 1 + 30 + n * 60 + x] == 0)]
                    for n in range(4)) for top in (24, 144)]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def serving(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="on", log_config=None, ws="none",
                                           timeout_graceful_shutdown=2))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            assert not task.done()
            await asyncio.sleep(0.01)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 20)


GROUP = Group("office", (DEFAULT, ID_B), other_projects=True)


@pytest.fixture
async def world(tmp_path):
    CAPTCHA.blocks = 0                                                     # what the shared reset leaves from another test
    eventlog.LOGS.clear()
    port, chrome = free_port(), free_port()
    assert not {port, chrome} & set(FORBIDDEN)

    def use(**changes):
        set_settings(Settings(**{"port": port, "proxy_url": f"http://127.0.0.1:{port}", "chat_title": "", "update_check": False,
                                 "send_log": False} | changes,
                              sources={s.key: "config" for s in SETTINGS if s.attr in changes}))      # as when the person set them

    use()
    configure(browser_account(ID_B, LABEL, chrome), groups=(GROUP,))
    it = SimpleNamespace(one=Clever("default", "qwen4-max"), two=Clever("b", "qwen4-max"), url=f"http://127.0.0.1:{port}", out=tmp_path / "out", use=use,
                         restarts=0, mixed=False, chrome=None, forgets=True)
    it.logins = {1: it.one, 2: it.two}                                     # which Qwen login each Chrome is signed in to

    def connect():
        """``mixed``: a proxy that sends the messages for account 2 to the login of account 1."""
        it.account = RUNTIMES.web(accounts.load().browser[0])
        it.account._client = QwenClient(it.one if it.mixed else it.two, account=it.account)

    async def open_chrome():
        if it.chrome is None:
            it.chrome = await asyncio.start_server(lambda _, writer: writer.close(), "127.0.0.1", chrome)

    async def close_chrome():
        if it.chrome is not None:
            it.chrome.close()
            it.chrome = None

    @asynccontextmanager
    async def running():
        default = QwenClient(it.one)
        connect()
        it.app = app_module.create_app(backend_factory=lambda: default)
        async with serving(it.app, port):
            yield

    async def restart():
        await it.now.__aexit__(None, None, None)
        await close_chrome()
        await asyncio.sleep(1.1)                                           # started_at counts whole seconds
        if it.forgets:                                                     # as a new process: which chat holds what is in memory
            CACHE.clear()
        it.now, it.restarts = running(), it.restarts + 1
        await it.now.__aenter__()

    it.now, it.restart, it.connect = running(), restart, connect
    it.two.opens = open_chrome
    await open_chrome()
    await it.now.__aenter__()
    yield it
    await it.now.__aexit__(None, None, None)
    await close_chrome()


class Person:
    """Reads what the check prints and does it. ``says``: other answers, by a part of the question or of what was printed."""

    def __init__(self, world, **says: str) -> None:
        self.world, self.says, self.changed, self.questions = world, {k.replace("_", " "): v for k, v in says.items()}, [], []

    async def answer(self, request):
        printed, question = json.loads(await request.read())
        self.questions.append(question.strip())
        for part, said in self.says.items():
            if part in question or part in printed:
                return web.json_response(said)
        if found := re.search(r"In the Chrome of account (\d): does this address show", question):
            chat = re.findall(r"https://chat\.qwen\.ai/c/(\S+)", printed)[-1]
            return web.json_response("y" if any(p["chat_id"] == chat for p in self.world.logins[int(found[1])].sent) else "n")
        for key, how in re.findall(r"^ +- card \"[^\"]+\", \"[^\"]+\" \((QWEN_\w+)\): (.+)$", printed, re.MULTILINE):
            await self.set(key, how)
        if found := re.search(r"make a project named  (\S+)  with this instruction:\n +(.+)", printed):
            self.world.one.project(found[1], instruction=found[2])
        if "Start qwen-proxy again" in printed:
            await self.world.restart()
        return web.json_response("y" if "y/" in question else "")

    async def set(self, key: str, how: str) -> None:
        async with httpx.AsyncClient(base_url=self.world.url, timeout=30, trust_env=False) as http:
            rows = [r for g in (await http.get("/ui/api/settings")).json()["groups"] for r in g["settings"]]
            row = next(r for r in rows if r["key"] == key)
            if how.startswith("choose "):
                value = next(c["value"] for c in row["choices"] if f'"{c["label"]}"' in how)
            else:
                value = {"switch it on": "1", "switch it off": "0", "click Reset to default": None}.get(
                    how, how.partition(": ")[2].replace(", ", ","))
            token = (await http.get("/ui/api/session")).json()["token"]
            reply = await http.post("/ui/api/settings", json={"key": key, "value": value},
                                    headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"})
            assert reply.status_code == 200 and reply.json()["applied"], reply.text
            self.changed.append((key, value))


async def with_person(world, *args: str, KIT_INTERRUPT: str = "", url: str | None = None, **says) -> SimpleNamespace:
    person = Person(world, **says)
    app = web.Application()
    app.router.add_post("/", person.answer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        done = await kit(world, *args, url=url, KIT_INTERRUPT=KIT_INTERRUPT, KIT_PERSON=str(site._server.sockets[0].getsockname()[1]))
    finally:
        await runner.cleanup()
    done.person = person
    return done


async def chat(world, *texts: str, model: str = "qwen4-max") -> httpx.Response:
    """A conversation as any program sends it."""
    async with httpx.AsyncClient(base_url=world.url, timeout=30, trust_env=False) as http:
        return await http.post("/v1/chat/completions", json={"model": model, "messages": [
            {"role": "user" if n % 2 == 0 else "assistant", "content": t} for n, t in enumerate(texts)]})


async def kit(world, *args: str, say: str = "", url: str | None = None, **env: str) -> SimpleNamespace:
    """Run the check; ``say``: one letter per question. ``to_send`` and ``own`` are the two files it wrote."""
    out = Path(args[args.index("--out") + 1]) if "--out" in args else world.out
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-X", "utf8", "-c", BOOT, args[0], "--url", url or world.url, "--out", str(out), *args[1:],
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=os.environ | env)
    try:
        printed, _ = await asyncio.wait_for(process.communicate("".join(f"{c}\n" for c in say).encode()), 120)
    except BaseException:
        process.kill()
        raise
    text = printed.decode().replace("\r\n", "\n")
    assert "Traceback" not in text and "FORBIDDEN" not in text, text
    named = re.search(r"^To send: (.+)\nOnly for you, do not send it: (.+)$", text, re.MULTILINE)
    to_send, own = (Path(p).read_text(encoding="utf-8") for p in named.groups()) if named else ("", "")
    checks = parsed(to_send)
    if named:
        assert text[text.index("copy from here"):text.index("-- to here")].split("\n", 1)[1].rsplit("\n", 1)[0] + "\n" == to_send
        assert own.startswith("ONLY FOR YOU. Do not send") and not list(out.glob("*.tmp"))
    return SimpleNamespace(code=process.returncode, text=text, checks=checks, to_send=to_send, own=own)


def titled() -> int:
    """How many chats the proxy recorded, with a recognizable hint for the person."""
    records = CHATS.records()
    assert all("qwen-proxy live check" in (r.title_source or "") for r in records), [r.title_source for r in records]
    return len(records)


def sent(world) -> tuple[int, int]:
    return len(world.one.sent), len(world.two.sent)


def values() -> tuple:
    now = get_settings()
    return (now.rotate, now.rotate_order, now.rotate_return, now.project_header, tuple(now.projects_allowed), now.code_mode, now.context_length,
            now.handoff, now.code_reserve)


async def used_more(world, times: int = 1) -> None:
    """Account 1 took more messages than account 2, which decides where the next new conversation begins."""
    for n in range(times):
        assert (await chat(world, f"work {n}")).status_code == 200
    SENDS.flush(10)


def proven(world) -> None:
    """As after `all`: the person saw that the two accounts are two logins."""
    world.out.mkdir(exist_ok=True)
    (world.out / "only-for-you-state.json").write_text('{"two_logins": true}')


def bound(name: str) -> str:
    """What the guide's table says that a step costs at most, as the check must print it."""
    row = re.search(rf"^\| \d+ \| `{name}` \| [^|]+ \| (\d+) \|", GUIDE, re.MULTILINE)
    return f"ever more than {row[1]}"


# -- the text to send ------------------------------------------------------------------------------------------------------------

NASTY = [  # text -> the private part of it; the first thirty are the reviewer's
    (r"cannot read C:\Users\John Smith\.qwen-proxy\accounts.json", "Smith"), ("cannot read C:/Users/jsmith/.qwen-proxy/accounts.json", "jsmith"),
    (r"cannot read C:\\Users\\jsmith\\.qwen-proxy\\accounts.json", "jsmith"), (r"c:\users\jsmith\x", "jsmith"),
    ("cannot read /Users/jsmith/.qwen-proxy/accounts.json", "jsmith"), ("profile /Users/John Smith/.qwen/browser-profile is locked", "Smith"),
    ("profile /Volumes/Johns-Disk/qwen/profile is locked", "Johns-Disk"), (r"\\JOHNS-MACBOOK\share\x.json", "JOHNS-MACBOOK"),
    ("Chrome on Johns-MacBook-Pro.local:9301 refused", "Johns-MacBook"), ("login of john.smith+q@gmail.com is refused", "john.smith"),
    ("login of jsmith@localhost is refused", "jsmith"), ("login j***h@gmail.com is refused", "gmail"),
    ("the login +8613800138000 belongs to another account", "13800138000"), ("key sk-ab12cd34ef56 was refused", "ab12cd34ef56"),
    ("Authorization: Bearer abc.def.ghi", "abc.def"), ("sent Cookie: cna=AbCdEf12; ssxmod_itna=eqGx0D9; tfstk=g1x2", "tfstk"),
    ("sent Cookie: cna=AbCdEf12; ssxmod_itna=eqGx0D9", "eqGx0D9"), ("bx-umidtoken: T2gAshort77", "T2gAshort77"),
    ("user_id=a1b2c3d4 is over its limit", "a1b2c3d4"), ('Qwen says: user "John Smith" has reached the limit', "John Smith"),
    ("project secret-client lacks its files on account spare", "secret-client"), ("project acme-merger lacks its files on account spare", "acme-merger"),
    ("a captcha waits for a person in the Chrome of account johns-private", "johns-private"), ("the Chrome of account SPARE", "SPARE"),
    ("chat 0a1b2c3d-1111-4222-8333-444455556666 is gone", "0a1b2c3d"), ("account browser-0123456789ab", "0123456789ab"),
    ("see https://chat.qwen.ai/c/abc?token=x", "token="), ('Qwen rejected: "please review my contract with ACME" is not allowed', "ACME"),
    ("File tax-return-2026-john.pdf was attached here; it is missing", "tax-return"), ("peer 10.77.0.5 may not choose an account", "10.77.0.5"),
    ("johnny", "johnny"), ("13800138000", "13800138000"), ("{who} {0} %s johnny", "johnny"), ("chat\nmodel\njohnny", "johnny"), ("chat ", "chat "),
    ("\u202ejohnny\x1b[2J", "johnny"), ("account 1 johnny", "johnny"), ("CHAT", "CHAT"), ("2026-12-24T00:00:00Z johnny", "johnny"),
    ("用户约翰的合同", "约翰"), ("johnny" * 5000, "johnny"),
]


def test_only_known_words_numbers_and_times_are_harmless():
    for text, _ in NASTY:
        for value in (text, text.encode(), {text: 1}, {text}, [text], [[text]]):
            assert harmless(value) == OTHER, value
    for number in (13800138000, -13800138000, 1e300, float("inf"), float("nan")):
        assert harmless(number) == OTHER
    assert [harmless(v) for v in (None, True, 3, 1234567, 2.55, [], [1, "chat"], "qwen4-max")] == [
        "not known", "yes", "3", "1,234,567", "2.5", "none", "1, chat", "qwen4-max"]
    assert live_check.moment("2026-12-24T10:00:00Z") and not live_check.moment("2026-12-24T10:00:00Z johnny") and not live_check.moment(None)


def test_every_sentence_of_a_result_is_written_out_in_the_source():
    """No f-string, variable or text from outside is ever the sentence itself: it can only be a value, which harmless() shows."""
    found = sentences()                                                    # asserts for every call
    assert len(found) > 150 and all(len(text) > 15 for text in found)
    with pytest.raises(AssertionError):
        _texts(ast.parse('f"{who} said"', mode="eval").body)
    with pytest.raises(AssertionError):
        parsed("  + johnny")


@asynccontextmanager
async def poisoned(world, how: str):
    """The proxy, but with nasty texts in the fields of all its answers: ``texts`` where the check does not need the value to go
    on, ``all`` in every text, ``numbers`` for every number."""
    needed = {"service", "id", "endpoint", "conversation_id", "chat_id", "account", "key", "kind", "value", "content", "started_at", "route",
              "browser", "code", "model", "qwen_model", "status", "to", "from", "mode", "context_source"}
    turn = iter(range(10**9))

    def bad(value, key=None):
        if isinstance(value, dict):
            return {k: bad(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [bad(v, key) for v in value]
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, str):
            return value if key == "service" or how == "numbers" or how == "texts" and key in needed else NASTY[next(turn) % len(NASTY)][0]
        return 13800138000 if how == "numbers" else value

    async def pass_on(request):
        async with httpx.AsyncClient(base_url=world.url, timeout=60, trust_env=False) as http:
            reply = await http.request(request.method, str(request.rel_url), content=await request.read(), headers={
                k: v for k, v in request.headers.items() if k.lower().startswith("x-") or k.lower() == "content-type"})
        headers = {"X-Qwen-Account": "johnny"} if how == "all" and "x-qwen-account" in reply.headers else {}
        try:
            return web.json_response(bad(reply.json()), status=reply.status_code, headers=headers)
        except ValueError:
            return web.Response(status=reply.status_code, body=reply.content)

    app = web.Application(client_max_size=10**8)
    app.router.add_route("*", "/{path:.*}", pass_on)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("how", ["texts", "all", "numbers"])
async def test_nothing_private_gets_into_the_text_to_send(world, how):
    """kit() looks at every line of every run; here also for the private parts themselves."""
    world.use(send_log=True, rotate=True)
    world.one.replies = [qwen_sse("one", usage=(40, 1)), chat_limit()]
    for texts in (["private-text"], ["private-text", "one", "2"]):
        assert (await chat(world, *texts)).status_code == 200
    USAGE.clear()
    CAPTCHA.count, CAPTCHA.last_outcome = 1, "solved"
    async with poisoned(world, how) as url:
        for name in ("look", "accounts", "followup", "summary", "code", "alerts", "happened"):
            if name == "followup":
                world.two.replies = [UpstreamRejected("Qwen rejected me@example.com", status=400)]
            done = await with_person(world, name, url=url)
            told = done.to_send.replace(OTHER, "")
            assert all(c.sent <= 24 for c in done.checks.values()), told
            leaked = [part for _, part in NASTY if part in told and part not in ("chat ", "SPARE", "gmail")]
            assert not leaked and "private-text" not in told and "@" not in told and done.checks, (name, leaked, told)
            if name == "accounts" and how == "texts":
                assert done.checks[name].result == "PASSED", done.text      # the poison did not only stop everything early
            if name == "happened" and how == "texts":
                assert OTHER in done.to_send and "only for you" in done.text, done.text


async def test_what_the_person_types_stays_out_too(world):
    done = await kit(world, "accounts", "--second", "John Smith", "--model", "johnny-model", say="y")
    assert "no browser account with the name" in done.to_send and "John" not in done.to_send + done.own
    world.two.replies = [UpstreamRejected("Qwen rejected me@example.com", status=400)]
    done = await with_person(world, "followup", "--out", str(world.out / "John Smith"))
    assert "John Smith" in done.text and "me@example.com" in done.own and "John" not in done.to_send and "@" not in done.to_send
    down = await kit(world, "accounts", url=f"http://user:pw@127.0.0.1:{free_port()}/johnny")
    assert "nothing answers" in down.text and not down.to_send and "pw" not in down.text


# -- everything works ----------------------------------------------------------------------------------------------------------------


async def test_all_with_two_good_accounts(world):
    world.use(chat_title="{project}{first}")
    done = await with_person(world, "all")
    assert {name: c.result for name, c in done.checks.items()} == {
        "look": "PASSED", "accounts": "PASSED", "side-by-side": "PASSED", "followup": "PASSED"}, done.text
    assert done.code == 0 and sent(world) == (2, 4) and [c.sent for c in done.checks.values()] == [0, 2, 2, 2]
    assert bound("all") in done.text and 'Their names have "qwen-proxy live check" in them' in done.text
    said = done.to_send
    assert said.count("the chat of account 2 is in the Chrome of account 2") == 3 and said.count("is not in the Chrome of account 2") == 2
    assert "the chat of account 2 is not in the Chrome of account 1" in said and said.count("without a message") == 2
    assert "both requests were open at the same time" in said and "no captcha and no block" in said
    follow = world.two.sent[-1]["messages"][0]["content"]
    assert world.two.told and not any(w in follow for w in world.two.told.values())   # the word was not sent again
    assert "may break Qwen's terms" in done.text and "can afford to lose" in done.text and "terms" not in said
    assert titled() == 5                                                   # six messages, one of them in the chat before it
    assert not any(w in said for w in (LABEL, "office", ID_B, *world.two.told.values()))


async def test_no_and_no_answer_send_nothing(world):
    for answers in ("n", ""):
        done = await kit(world, "accounts", say=answers)
        assert done.code == 3 and done.checks["accounts"].result == "NOT RUN" and "said no" in done.to_send
        assert ("Qwen's terms" in done.text) == (answers == "n")             # said once, not at every start
    assert sent(world) == (0, 0) and "Cost: 2 messages" in done.text


async def test_the_results_go_to_the_home_folder_and_one_check_runs_at_a_time(world):
    home = live_check.folder()
    assert home.is_relative_to(Path(os.environ["USERPROFILE"]))
    options = live_check.parser().parse_args(["look"])
    assert options.out == str(home) and options.url == "http://127.0.0.1:8090"
    with accounts._locked(home / ".lock", 0, "busy"):
        done = await kit(world, "accounts", say="yyy")
    assert done.code == 2 and "Another live check runs already" in done.text and sent(world) == (0, 0) and not world.out.exists()
    assert (await kit(world, "look")).code == 0


# -- each check, with the thing it is about broken: never PASSED -----------------------------------------------------------------------

EYES = [name for name, (_, eyes, _) in CHECKS.items() if eyes and name != "code"]


async def prepared(world, name: str) -> None:
    world.use(send_log=True, rotate=name == "happened")
    if name in ("move", "summary"):
        await used_more(world, 4)
    if name == "happened":
        world.one.replies = [chat_limit()]
        assert (await chat(world, "private-text")).status_code == 200


@pytest.mark.parametrize("name", [*EYES, "happened"])
@pytest.mark.parametrize("how", ["mixed", "one_login", "nobody_looks"])
async def test_an_answer_from_the_wrong_login_is_never_passed(world, name, how):
    if how != "nobody_looks":                                              # the proxy's own request list still says account 2
        world.mixed = True
        world.connect()
    if how == "one_login":                                                 # as when the second Chrome is signed in with the first login
        world.logins[2], world.one.opens = world.one, world.two.opens
    await prepared(world, name)
    done = await with_person(world, name, **({"does_this_address_show": ""} if how == "nobody_looks" else {}))
    result = done.checks[name].result
    if how == "nobody_looks":
        assert result == "NOT PROVEN", done.text
        return
    assert not world.two.sent
    if how == "one_login" and name in ("restart", "summary", "happened"):   # they ask only whether the chat is there
        assert result != "PASSED" and "two Qwen logins is not proven yet" in done.to_send, done.text
    else:
        assert result == "FAILED", done.text
        assert ("may be one Qwen login" if how == "one_login" else "another login may have got the message") in done.to_send


@pytest.mark.parametrize("name", [*EYES, "happened"])
async def test_the_same_checks_pass_when_nothing_is_broken(world, name):
    await prepared(world, name)
    proven(world)
    done = await with_person(world, name)
    assert done.checks[name].result == "PASSED" and done.code == 0, done.text


def test_no_check_about_logins_passes_on_the_proxys_word_alone():
    check = live_check.Check("x", "x", True)
    check.good("everything is fine")
    assert check.result == "NOT PROVEN"
    check.seen = True
    assert check.result == "PASSED"


async def test_look_finds_what_is_not_ready(world):
    world.account.switches.logged_in = False
    done = await kit(world, "look")
    assert done.checks["look"].result == "FAILED" and "account 2 is NOT signed in" in done.to_send
    world.account.switches.logged_in = True
    configure(browser_account(ID_B, LABEL, 9302))
    done = await kit(world, "look")
    assert done.checks["look"].result == "NOT PROVEN" and "no group holds both accounts" in done.to_send


async def test_a_login_that_qwen_did_not_name_is_not_called_signed_out(world):
    world.account.switches.logged_in, world.account.switches.login_problem = None, "Qwen did not say who is signed in (HTTP 502)"
    done = await kit(world, "look")
    sentence = "Qwen gave no usable answer to the question who is signed in on account 2; this is not your sign-in"
    assert done.checks["look"].result == "NOT PROVEN" and f"? {sentence}" in done.to_send and "HTTP 502" not in done.to_send and "HTTP 502" in done.own
    world.two.replies = [LoginUnchecked("account geheim: Qwen did not say who is signed in (HTTP 502)")]
    done = await with_person(world, "followup")
    assert f"- {sentence}" in done.to_send and "is not signed in" not in done.text, done.text


async def test_the_version_is_that_of_the_running_proxy(world):
    updates.UPDATES.installed = updates.installed()                         # the kit finds the same
    done = await kit(world, "look")
    assert "these checks" not in done.to_send
    updates.UPDATES.installed = updates.Installed("1", "a" * 40, "git")
    for name in ("look", "undo"):
        done = await kit(world, name)
        assert re.search(r"version aaaaaaa, these checks are from (\w{7}|not known)$", done.to_send.splitlines()[0]), done.text
        assert name != "look" or "from not known" in done.to_send or "are not the same version" in done.to_send
    updates.UPDATES.installed = updates.Installed("1", "acme-merger", "git")
    assert "version not known" in (await kit(world, "look")).to_send


async def test_a_chat_that_the_other_account_may_use_is_found(world, monkeypatch):
    monkeypatch.setattr(CHATS, "get", lambda *_: None)                    # the proxy no longer knows whose chat it is
    done = await with_person(world, "accounts")
    assert done.code == 1 and "account 2 could go on in the chat of account 1" in done.to_send
    assert done.checks["accounts"].sent == 3 and sum(sent(world)) == 3 and "ever more than 24" in done.text


async def test_a_limit_while_the_chats_are_compared_ends_it(world, monkeypatch):
    monkeypatch.setattr(CHATS, "get", lambda *_: None)
    world.two.replies = [qwen_sse("hello"), chat_limit()]
    done = await with_person(world, "all")
    assert [c.result for c in done.checks.values()] == ["PASSED", "STOPPED", "NOT RUN", "NOT RUN"], done.text
    assert "account 2 has reached Qwen's chat limit" in done.to_send and sent(world) == (1, 2)


async def test_a_wrong_or_forgotten_word(world):
    world.two.replies = [qwen_sse("OK"), qwen_sse("I do not know")]
    done = await with_person(world, "followup")
    assert done.checks["followup"].result == "FAILED" and "did not give the word back" in done.to_send
    world.two.replies = [qwen_sse("hello")]
    done = await with_person(world, "side-by-side")
    assert done.checks["side-by-side"].result == "NOT PROVEN" and "does not have the word" in done.to_send


async def test_a_message_that_the_proxy_repeats_is_counted(world):
    world.account._client.retry_delay = 0
    world.two.replies = [RateLimited("Qwen answered 429", status=429)] * 2
    done = await with_person(world, "followup")
    assert done.checks["followup"].result == "PASSED" and done.checks["followup"].sent == 4 and sent(world) == (0, 4), done.text


async def test_after_a_restart_the_old_chat_and_a_new_one_are_told_apart(world):
    proven(world)
    done = await with_person(world, "restart")                              # a new process knows no chat: the word was sent again
    check = done.checks["restart"]
    assert (check.result, check.signs, check.sent) == ("PASSED", "i++++", 3) and world.restarts == 1, done.text
    assert "went on in a new chat" in done.to_send and "still knew the word" in check.lines[0] and "does not show" in check.lines[0]
    assert len({p["chat_id"] for p in world.one.sent}) == 2 and bound("restart") in done.text
    world.forgets = False
    done = await with_person(world, "restart")
    assert "+ after the restart the conversation went on in its old chat" in done.to_send, done.text


async def test_a_restart_that_went_wrong(world):
    done = await with_person(world, "restart", **{"Start qwen-proxy again": ""})
    assert done.checks["restart"].result == "NOT PROVEN" and "was not restarted" in done.to_send and world.restarts == 0
    opens, world.two.opens = world.two.opens, None                         # an answer, but no Chrome opened for it
    done = await with_person(world, "restart")
    assert done.checks["restart"].result == "FAILED" and "its Chrome is still closed" in done.to_send
    world.two.opens = opens
    done = await with_person(world, "restart", open_by_itself="n")
    assert done.checks["restart"].result == "FAILED"


async def test_the_proof_of_two_logins_ends_with_a_new_login_or_account(world):
    async def result() -> tuple[str, bool]:
        done = await with_person(world, "restart")
        return done.checks["restart"].result, "two Qwen logins is not proven yet, or an account or its login changed" in done.to_send

    accounts.note_default_login("me@example.com")
    assert (await with_person(world, "accounts")).code == 0 and await result() == ("PASSED", False)
    accounts.note_default_login("other@example.com")
    assert await result() == ("NOT PROVEN", True)
    assert (await with_person(world, "accounts")).code == 0 and await result() == ("PASSED", False)
    configure(browser_account(ID_A, "new", accounts.load().browser[0].port), groups=(Group("office", (DEFAULT, ID_A), other_projects=True),))
    world.connect()
    assert await result() == ("NOT PROVEN", True)


@pytest.mark.parametrize(("second", "result"), [(ID_B, "PASSED"), (ID_A, "NOT PROVEN")], ids=["the same", "replaced"])
async def test_the_state_of_the_first_version_still_counts_for_its_own_accounts(world, second, result):
    proven(world)
    state = {"told": True, "two_logins": True, "whose": {"default": "account 1", second: "account 2"},
             "chats": [{"id": "chat-from-before", "account": "default"}]}
    (world.out / "only-for-you-state.json").write_text(json.dumps(state))
    done = await with_person(world, "restart")
    assert done.checks["restart"].result == result and "may break Qwen's terms" not in done.text, done.text
    # Older records mixed reply ids with guesses by title. Their login proof still counts, their chat list does not.
    assert "/c/chat-from-before" not in (await with_person(world, "undo")).text


# -- limits, captchas, missing things --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("limit", "words"), [(chat_limit, "chat limit"), (lambda: captured(soon_ms()), "limit for this model")],
                         ids=["chat", "model"])
async def test_the_first_limit_ends_everything(world, limit, words):
    world.two.replies = [limit()]
    done = await with_person(world, "all")
    assert [c.result for c in done.checks.values()][1:] == ["STOPPED", "NOT RUN", "NOT RUN"], done.text
    assert words in done.to_send and "try again in about" in done.to_send and sent(world) == (1, 1)
    again = await kit(world, "side-by-side", say="y")
    assert "already at Qwen's" in again.to_send and re.search(r"until 20\d\d-", again.to_send) and sent(world) == (1, 1)


async def test_a_known_limit_of_the_default_account_costs_nothing(world):
    USAGE.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))
    done = await kit(world, "accounts", say="y")
    assert "account 1 is already at Qwen's chat limit" in done.to_send and sent(world) == (0, 0)


async def test_a_captcha_is_told_while_it_waits_and_then_ends_everything(world):
    async def captcha():
        state = world.account.captcha
        state.begin()
        await asyncio.sleep(7)
        state.end("timeout")
        raise CaptchaRequired("not solved in time")
        yield

    world.two.script = captcha
    done = await kit(world, "side-by-side", say="y")
    assert "account 2 shows a captcha: please solve it" in done.text
    assert done.checks["side-by-side"].result == "FAILED" and "a captcha or a block appeared on account 2" in done.to_send
    assert "needs a captcha solved" in done.to_send


async def test_an_open_captcha_or_block_stops_before_anything_is_sent(world):
    CAPTCHA.block(300, "300")
    done = await kit(world, "all", say="yyy")
    assert "captcha or a block open now" in done.to_send and sent(world) == (0, 0) and done.checks["followup"].result == "NOT RUN"


async def test_missing_wrong_disabled_and_unreadable_accounts(world):
    configure()
    for name in ("accounts", "side-by-side", "followup"):
        done = await kit(world, name, say="y")
        assert done.code == 3 and "needs a second account" in done.to_send
    configure(browser_account(ID_B, LABEL, 9302))
    assert "name the same account" in (await kit(world, "accounts", "--second", "default", say="y")).to_send
    configure(browser_account(ID_A, "other", 9301), browser_account(ID_B, LABEL, 9302))
    assert "several added accounts" in (await kit(world, "accounts", say="y")).to_send
    configure(browser_account(ID_B, LABEL, 9302, enabled=False))
    assert "is switched off" in (await kit(world, "accounts", "--second", LABEL, say="y")).to_send
    accounts.accounts_path().write_text("{", encoding="utf-8")
    assert "cannot read its accounts file" in (await kit(world, "accounts", say="y")).to_send
    assert sent(world) == (0, 0)


async def test_qwen_code_first_is_refused(world):
    world.use(code_mode="prefer")
    assert "QWEN_CODE_MODE" in (await kit(world, "accounts", say="y")).to_send and sent(world) == (0, 0)


async def test_without_the_dashboard_the_person_still_proves_it(world):
    world.use(ui=False)
    done = await with_person(world, "accounts")
    assert done.checks["accounts"].result == "PASSED" and sent(world) == (1, 1), done.text
    assert "dashboard is off" in (await kit(world, "alerts")).to_send


# -- undoing ----------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("title", ["{project}{first}", "{model} {date}", "0"])
async def test_undo_lists_only_addresses_from_test_replies(world, title):
    world.use(send_log=True, chat_title=title)
    await used_more(world, 4)
    mine = {p["chat_id"] for p in world.one.sent}
    for name in ("accounts", "move", "summary"):
        done = await with_person(world, name)
        assert done.checks[name].result == "PASSED", done.text
        assert ("do not show where they come from" in done.text) == (title != "{project}{first}")
    answered = {p["chat_id"] for p in world.two.sent}
    world.two.replies = [UpstreamRejected("no", status=400)]                # a chat that no answer named
    assert (await with_person(world, "followup")).code == 1
    CHATS.flush_quietly()
    assert (await chat(world, "my own", "x", "qwen handoff")).status_code == 200
    mine |= {world.one.sent[-1]["chat_id"]}
    done = await with_person(world, "undo", Did_you_delete="n")
    assert done.checks["undo"].result == "NOT PROVEN"
    listed = {who: set(re.findall(r"/c/(\S+)", part)) for who, part in re.findall(
        r"^   In the Chrome of (.+):\n((?: +https://chat\.qwen\.ai/c/\S+\n)+)", done.text, re.MULTILINE)}
    summaries = {r.id for r in CHATS.records() if (r.title_source or "").startswith("Handoff summary")}
    assert summaries and summaries < answered and world.two.sent[-1]["chat_id"] not in answered
    assert listed == {"account 1": {p["chat_id"] for p in world.one.sent} - mine, "account 2": answered - summaries}
    done = await with_person(world, "undo")
    assert done.checks["undo"].result == "PASSED" and re.search(r"deleted the \d+ chats", done.to_send)
    assert "no chat address from a test reply is left" in (await with_person(world, "undo")).to_send


async def test_undo_lists_chats_whose_first_words_a_setting_leaves_out(world):
    world.use(title_skip="live check")
    assert (await with_person(world, "followup")).code == 0
    CHATS.flush_quietly()
    assert "live check" not in str([r.title_source for r in CHATS.records()])
    assert world.two.sent[0]["chat_id"] in (await with_person(world, "undo")).text


async def test_settings_that_were_not_changed_or_not_put_back(world):
    world.use(send_log=True)
    before = values()
    await used_more(world)
    start = sent(world)
    done = await with_person(world, "move", change_them_now="s")
    assert done.checks["move"].result == "NOT RUN" and sent(world) == start and values() == before
    done = await with_person(world, "move", Now_back_to_what_it_was="s")
    assert done.checks["move"].result == "NOT PROVEN" and "not put back yet: QWEN_PROXY_ROTATE" in done.to_send and values() != before
    done = await with_person(world, "undo", Now_back_to_what_it_was="s")
    assert done.checks["undo"].result == "NOT PROVEN" and values() != before
    done = await with_person(world, "undo")
    assert done.code == 0 and values() == before and "every setting" in done.to_send


@pytest.mark.parametrize(("his", "wanted", "after"), [(None, None, None), ("0", "1", "0"), ("1", None, "1")], ids=["not set", "off", "on"])
async def test_what_he_had_comes_back_and_what_he_never_set_is_not_set(world, his, wanted, after):
    world.use(send_log=True)
    if his is not None:
        settings_store.set_value("QWEN_PROXY_ROTATE", his)
        get_settings().set("QWEN_PROXY_ROTATE", his, source="config")
    before = settings_store.stored_values()
    await used_more(world)
    done = await with_person(world, "move", Now_back_to_what_it_was="s")
    changed = [value for key, value in done.person.changed if key == "QWEN_PROXY_ROTATE"]
    assert changed == ([] if wanted is None else [wanted]) and settings_store.stored_values() != before, done.text
    done = await with_person(world, "undo")
    assert "every setting" in done.to_send and settings_store.stored_values() == before, done.text
    assert before.get("QWEN_PROXY_ROTATE") == after and get_settings().rotate is (after != "0")
    assert ("QWEN_PROXY_ROTATE is set to off" in done.to_send) == (after == "0")
    assert ("config unset QWEN_PROXY_ROTATE" in (await kit(world, "look")).to_send) == (after == "0")


async def test_a_default_he_typed_in_himself_counts_as_put_back(world):
    """The page has no reset for it then, so the check must not go on asking for one."""
    world.use(send_log=True)
    world.out.mkdir(exist_ok=True)
    (world.out / "only-for-you-state.json").write_text('{"settings": {"QWEN_PROXY_ROTATE_ORDER": null}}')
    settings_store.set_value("QWEN_PROXY_ROTATE_ORDER", "list")
    get_settings().set("QWEN_PROXY_ROTATE_ORDER", "list", source="config")
    done = await with_person(world, "undo")
    assert done.person.changed == [] and "every setting" in done.to_send, done.text


async def test_a_no_after_the_first_message_is_no_result(world):
    world.use(send_log=True)
    before = values()
    await used_more(world)
    done = await with_person(world, "move", account_2_had_the_text_file="s")
    assert done.checks["move"].result == "STOPPED" and done.checks["move"].sent == 1 and values() == before, done.text


async def test_ctrl_c_in_between_says_how_to_put_the_settings_back(world):
    world.use(send_log=True)
    before = values()
    await used_more(world)

    async def slow():
        await asyncio.sleep(60)
        yield ""

    world.two.script = slow
    done = await with_person(world, "move", KIT_INTERRUPT="8")
    assert done.code == 130 and "may still be different" in done.to_send and values() != before
    world.two.script = None
    assert (await with_person(world, "undo")).code == 0 and values() == before


# -- a conversation goes from one account to the other --------------------------------------------------------------------------------------


async def test_a_conversation_moves_with_file_picture_and_project(world):
    world.use(send_log=True, projects_allowed=("mine",), code_mode="prefer", code_models="none-of-these")
    before = values()
    await used_more(world)
    start = sent(world)
    done = await with_person(world, "move")
    check = done.checks["move"]
    assert (check.result, check.signs, check.sent) == ("PASSED", "++++++++i++++", 2), done.text
    assert sent(world) == (start[0] + 1, start[1] + 1) and bound("move") in done.text
    assert "moved back to account 1. Reason: return" in done.to_send and "account 1 knew what was said on account 2" in done.to_send
    assert values() == before and "close your coding tools" in done.text
    assert {key for key, _ in done.person.changed} == {"QWEN_PROXY_ROTATE_ORDER", "QWEN_PROXY_ROTATE_RETURN", "QWEN_PROJECT_HEADER",
                                                       "QWEN_PROJECTS_ALLOWED", "QWEN_CODE_MODE"}   # moving is on already
    assert world.two.projects["live-check"]["custom_instruction"].startswith("End every answer with")
    assert "mine" not in done.to_send and "used more often" in (await with_person(world, "move", "--model", "qwen3.7-max")).to_send


async def test_what_did_not_come_along_is_found(world, monkeypatch):
    world.use(send_log=True)
    await used_more(world)
    monkeypatch.setattr(world.one, "_attached", lambda payload: ("", ["", ""]))
    done = await with_person(world, "move", inside_a_project="n")
    assert done.checks["move"].result == "FAILED"
    for words in ("account 1 did not show the text file", "account 1 did not show the picture", "not in a project of account 2"):
        assert words in done.to_send, done.text


async def test_a_conversation_that_does_not_move_back(world):
    async def limited():
        USAGE.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))

    world.use(send_log=True)
    await used_more(world)
    world.two.opens = limited                                              # account 1 cannot take it while account 2 answers
    done = await with_person(world, "move")
    assert done.checks["move"].result == "FAILED" and "did not move back. account 2 answered" in done.to_send, done.text


async def test_a_model_that_account_2_does_not_have(world):
    world.use(send_log=True)
    world.two.json_routes["GET", "/api/v2/models/"] = {"data": [{"id": "qwen3.8-max", "name": "qwen3.8-max"}]}
    assert (await with_person(world, "accounts")).code == 0                 # now the proxy knows both lists
    await used_more(world)
    done = await with_person(world, "move")
    assert done.checks["move"].result == "NOT PROVEN" and "does it have the model qwen4-max" in done.to_send, done.text


async def test_a_move_needs_a_group_with_both(world):
    world.use(send_log=True)
    for groups, words in (((), "no group holds both"), ((Group("office", (ID_B, DEFAULT), other_projects=True),), "is not the first one"),
                          ((Group("office", (DEFAULT, ID_B)),), "does not take requests without a project")):
        configure(browser_account(ID_B, LABEL, 9302), groups=groups)
        done = await with_person(world, "move")
        assert words in done.to_send and done.code == 3, done.text
    assert sent(world) == (0, 0)


async def test_a_long_conversation_goes_on_with_a_summary(world):
    proven(world)
    world.use(send_log=True, context_length="qwen3.7-max=200000", handoff="off")
    before = values()
    await used_more(world, 4)
    start = sent(world)
    done = await with_person(world, "summary")
    check = done.checks["summary"]
    assert (check.result, check.signs) == ("PASSED", "i++++") and "10 of 10 decisions" in done.to_send, done.text
    assert world.two.summarized == 10                                       # every decision was in the summarized part
    assert sent(world) == (start[0], start[1] + check.sent) and check.sent in (2, 3) and bound("summary") in done.text
    assert values() == before and ("QWEN_PROXY_CONTEXT_LENGTH", "qwen3.7-max=200000;qwen4-max=150000") in done.person.changed
    written = done.text.split("look for the summary of the made-up library move")[1].split("Is it there?")[0]
    assert "reply does not name the summary chat" in written and "/c/" not in written


async def test_a_poor_summary_is_seen(world):
    world.use(send_log=True)
    await used_more(world, 4)
    world.two.keeps = 6
    done = await with_person(world, "summary", Does_it_hold_what="n")
    assert done.checks["summary"].result == "FAILED" and "- 6 of 10 decisions" in done.to_send and "not good enough" in done.to_send, done.text


# -- what happened by itself -------------------------------------------------------------------------------------------------------------------


async def test_limits_and_moves_are_read_and_never_made(world):
    done = await kit(world, "happened")
    assert "no move is on record. Moving at a limit is on: yes" in done.to_send and done.code == 3
    proven(world)
    world.use(rotate=True, send_log=True)
    world.one.replies = [qwen_sse("one", usage=(40, 1)), chat_limit()]
    world.two.replies = [qwen_sse("two", usage=(60, 1)), qwen_sse("three", usage=(80, 1))]
    for texts in (["private-text"], ["private-text", "one", "2"], ["private-text", "one", "2", "two", "3"]):
        assert (await chat(world, *texts)).status_code == 200
    before = sent(world)
    for said, code, result in (("yy", 0, "PASSED"), ("yn", 1, "FAILED"), ("y", 0, "NOT PROVEN")):
        done = await kit(world, "happened", say=said)
        assert (done.code, done.checks["happened"].result) == (code, result), done.text
    assert "this way: account 1, account 2. Reason: chat_limit. It was answered, with a summary: no. 1 later turns" in done.to_send
    assert "limit on record: account 1, chat, model not known, 1 time(s)" in done.to_send
    assert "Qwen counted 60 tokens after the move, and 40 for the last request" in done.to_send
    assert "with the reason chat_limit: 1" in done.to_send and sent(world) == before


async def test_the_log_is_only_for_the_person(world, caplog):
    caplog.set_level(logging.INFO)                                         # as the server runs
    world.use(rotate=True, send_log=True)
    world.one.replies = [chat_limit()]
    assert (await chat(world, "private-text")).status_code == 200
    logging.getLogger("qwen_proxy.usage").warning("Qwen's limit for work of %s, project acme-merger, me@example.com", LABEL)
    logging.getLogger("qwen_proxy.client").warning("private-line about a file")
    done = await with_person(world, "happened")
    assert "project acme-merger, me@example.com" in done.own and "the turn goes from account" in done.own and "private-line" not in done.own
    assert "log about limits, captchas and moves are in your own file" in done.to_send and "acme" not in done.text


async def test_the_person_is_asked_about_a_captcha_that_was_left_to_them(world, monkeypatch):
    state = world.account.captcha
    real = state.snapshot
    monkeypatch.setattr(state, "snapshot", lambda: {**real(), "count": 1, "last_outcome": "solved", "solver": {"handed_to_human": 1}})
    done = await with_person(world, "happened", did_the_RIGHT_Chrome="n")
    assert "account 2 met 1 captcha(s)" in done.to_send and "Left to you: 1" in done.to_send
    assert done.checks["happened"].result == "FAILED" and done.checks["happened"].signs == "i-++"


# -- sound and phone, Qwen Code ----------------------------------------------------------------------------------------------------------------


async def test_sound_and_phone(world):
    mac = {"KIT_MAC": json.dumps({"listen": {}, "own": []})}
    done = await kit(world, "alerts", say="ey", **mac)
    assert done.checks["alerts"].result == "PASSED" and "are not set up" in done.to_send
    world.use(ntfy_url="https://ntfy.sh/SECRET-topic", wireguard="10.77.0.5/24")
    done = await kit(world, "alerts", say="eyeye", **mac)                    # the last question has no answer
    assert done.checks["alerts"].signs == "++?" and f"http://10.77.0.5:{world.url.rpartition(':')[2]}/ui#verify/{ID_B}" in done.text
    assert f"about the account {LABEL}" in done.text and "10.77" not in done.to_send + done.own
    done = await kit(world, "alerts", say="eneyen", **mac)
    assert done.checks["alerts"].result == "FAILED" and done.checks["alerts"].signs == "-+-" and sent(world) == (0, 0)


def echo(request, body):
    word = re.search(r"nothing else: ([a-z]+)", json.dumps(body["messages"]))[1]
    return (stream_of(sse_bytes(answer_events(word))) if body.get("stream") else json_of(answer(word)))(request, body)


async def test_qwen_code_moves_between_two_logins(world, codes):  # noqa: F811
    proven(world)
    world.use(code_mode="explicit")
    before = values()
    codes.one.chat, codes.two.chat = [echo] * 9, [echo] * 9
    left(ID_A, 40.0)
    left(ID_B, 80.0)
    done = await with_person(world, "code", "--first", "one", "--second", "two")
    check = done.checks["code"]
    assert (check.result, check.signs, check.sent) == ("PASSED", "++i+i+", 3) and "went on to Qwen Code account 2" in done.to_send, done.text
    assert (len(codes.one.chat_bodies), len(codes.two.chat_bodies)) == (1, 2) and sent(world) == (0, 0) and bound("code") in done.text
    assert values() == before and ("QWEN_CODE_RESERVE", "40") in done.person.changed and "example.com" not in done.to_send
    assert (await with_person(world, "code", "--first", "one", "--second", "two", did_the_approval_page="n")).checks["code"].result == "FAILED"
    assert (await with_person(world, "code", "--first", "one", "--second", "two", did_the_approval_page="")).checks["code"].result == "NOT PROVEN"
    left(ID_A, 90.0)
    done = await with_person(world, "code", "--first", "one", "--second", "two")
    assert done.checks["code"].result == "NOT PROVEN" and "the move was not tried" in done.to_send
    codes.one.chat = [lambda request, body: echo(request, {**body, "messages": "nothing else: hello"})]
    assert (await with_person(world, "code", "--first", "one", "--second", "two")).checks["code"].result == "FAILED"


async def test_qwen_code_needs_two_logins_in_a_group(world):
    assert "no group holds two Qwen Code accounts" in (await kit(world, "code", say="y")).to_send and sent(world) == (0, 0)


# -- the Chromes on the Mac ---------------------------------------------------------------------------------------------------------------------------


@asynccontextmanager
async def two_chromes(tmp_path, slow=1.0):
    """DevTools of both accounts; the second one's tab answers a 1000 ms timer with ``slow`` times that."""
    opened, asked = tmp_path / "opened", []

    async def listed(request):
        port = request.url.port
        tabs = [{"type": "page", "url": "chrome://newtab", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/no"},
                {"type": "page", "url": "https://chat.qwen.ai/", "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/T1"}]
        return web.json_response(tabs + [{"type": "page", "url": "https://example.com/"}] * opened.exists())

    async def talk(request):
        assert "Origin" not in request.headers and request.path.endswith("/T1")   # Chrome refuses an Origin it does not know
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            assert message.type == WSMsgType.TEXT
            call = json.loads(message.data)
            asked.append(call["method"])
            await ws.ping()
            for size in (10, 1000, 70_000):
                await ws.send_json({"method": "Some.event", "params": "x" * size})
            value = {"result": {"type": "number", "value": 1000 * slow}} if call["method"] == "Runtime.evaluate" else {}
            await ws.send_json({"id": call["id"], "result": value})
        return ws

    app = web.Application()
    app.add_routes([web.get("/json/list", listed), web.get("/devtools/page/{id}", talk)])
    runner = web.AppRunner(app)
    await runner.setup()
    ports = []
    for _ in range(2):
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        ports.append(site._server.sockets[0].getsockname()[1])
    configure(browser_account(ID_B, LABEL, ports[1]))
    try:
        yield SimpleNamespace(ports=ports, opened=opened, asked=asked, out=tmp_path / "out", url=f"http://127.0.0.1:{free_port()}")
    finally:
        await runner.cleanup()


async def mac(chromes, *args, say="", **changes):
    state = {"listen": {str(chromes.ports[0]): 11, str(chromes.ports[1]): 22}, "own": [33], "sees": True, "obeys": True, "by_name": 22,
             "opens": ""} | changes
    return await kit(chromes, "chrome", "--first-port", str(chromes.ports[0]), "--covered", "0.1", "--click", "0.05", *args, say=say,
                     KIT_MAC=json.dumps(state))


async def test_a_good_mac(tmp_path):
    async with two_chromes(tmp_path) as chromes:
        done = await mac(chromes, say="eee")
        assert (done.checks["chrome"].result, done.checks["chrome"].signs) == ("PASSED", "+++++"), done.text
        assert chromes.asked == ["Browser.getWindowForTarget", "Page.bringToFront"] + ["Runtime.evaluate"] * 6   # the proxy's own code
        assert "the window of account 2 came to the front" in done.to_send and "took at most 1,0" in done.to_send
        done = await mac(chromes, say="eee", obeys=False)                   # macOS ignores the first way: System Events
        assert done.checks["chrome"].result == "PASSED" and "still the one from the last time" in done.to_send, done.text
        again = await mac(chromes, say="sss")
        assert again.checks["chrome"].result == "NOT PROVEN" and again.to_send.count("skipped") == 3 and again.checks["chrome"].sent == 0


async def test_a_mac_with_every_problem(tmp_path):
    async with two_chromes(tmp_path, slow=4.0) as chromes:
        done = await mac(chromes, say="eee", obeys=False, by_name=11, opens=str(chromes.opened))
        assert (done.checks["chrome"].result, done.checks["chrome"].signs) == ("FAILED", "++-i--"), done.text
        for words in ("the wrong window was in front", "the Chrome of account 1: yes", "up to 4,000 ms", "opens in a Chrome of the proxy"):
            assert words in done.to_send, words
        # Without lsappinfo the person says what is in front.
        assert "+ the window of account 2 came" in (await mac(chromes, say="eyss", sees=False)).to_send
        assert "- the wrong window" in (await mac(chromes, say="enss", sees=False)).to_send
        both = await mac(chromes, say="sss", listen={str(p): 11 for p in chromes.ports})
        assert "both accounts are in one and the same Chrome" in both.to_send and both.checks["chrome"].result == "FAILED"


async def test_quitting_the_own_chrome_can_be_tried_again(tmp_path):
    async with two_chromes(tmp_path) as chromes:
        done = await mac(chromes, say="eeeee", tries=3)
        assert done.checks["chrome"].result == "PASSED" and done.text.count("still runs") == 2, done.text
        done = await mac(chromes, say="eees", tries=3)
        assert done.checks["chrome"].signs == "+++++?" and "is still open, so where links open was not tried" in done.to_send
        done = await mac(chromes, "--click", "1.5", say="eee", closing=2)   # it takes a moment to end
        assert done.checks["chrome"].result == "PASSED" and "still runs" not in done.text, done.text
        for number, port in enumerate(chromes.ports, 1):
            done = await mac(chromes, say="eee", wrong=str(port))
            assert f"the Chrome of account {number} was closed instead" in done.to_send and "opens in a" not in done.to_send


async def test_a_mac_without_the_second_chrome(tmp_path):
    async with two_chromes(tmp_path) as chromes:
        done = await mac(chromes, listen={str(chromes.ports[0]): 11})
        assert done.code == 3 and "Chrome of account 2 is not open" in done.to_send
        configure()
        assert "is not clear" in (await mac(chromes)).to_send and chromes.asked == []


@pytest.mark.skipif(sys.platform != "win32", reason="the system's own calls of Windows")
async def test_the_windows_on_windows(tmp_path):
    async with two_chromes(tmp_path) as chromes:
        done = await kit(chromes, "chrome", "--first-port", str(chromes.ports[0]), "--covered", "0.1", "--click", "0.05", say="yeyes")
        said = done.to_send
        assert "in one and the same Chrome" in said and "your own Chrome runs beside" in said        # this test listens on both ports
        assert "the window of account 2 came to the front" in said and "did not let qwen-proxy bring" in said   # it has no window
        assert "took at most 1,0" in said and "where links open was skipped" in said, done.text


# -- Ctrl+C, no proxy, nonsense ------------------------------------------------------------------------------------------------------------------------


async def test_ctrl_c_while_qwen_answers(world):
    async def slow():
        try:
            await asyncio.sleep(60)
            yield ""
        finally:
            world.two.gone += 1

    world.two.script = slow
    done = await kit(world, "all", say="yyy", KIT_INTERRUPT="7")
    assert done.code == 130 and "Stopped by you" in done.text and "on their way: 2" in done.to_send
    assert done.checks["accounts"].result == "STOPPED"
    for _ in range(100):
        if world.two.gone:
            break
        await asyncio.sleep(0.1)
    assert world.two.gone == 1                                             # the proxy gave the turn up


async def test_ctrl_c_at_a_question(world):
    done = await kit(world, "accounts", KIT_INTERRUPT_QUESTION="1")
    assert done.code == 130 and "on their way: 0" in done.to_send and sent(world) == (0, 0)


@asynccontextmanager
async def answering(answer):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body = answer(self.path)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()


@asynccontextmanager
async def babbling():
    async def talk(reader, writer):
        await reader.readuntil(b"\r\n\r\n")                                # closing with it unread would reset the connection
        writer.write(b"\x00\x01 SSH-2.0 what?\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(talk, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


async def test_no_proxy_and_nonsense(tmp_path):
    world = SimpleNamespace(out=tmp_path / "out", url=f"http://127.0.0.1:{free_port()}")
    done = await kit(world, "all", say="yyy")
    assert done.code == 2 and "nothing answers at" in done.text and "Start qwen-proxy first" in done.text
    for body in (b"<html>hello</html>", b"[1, 2]", b'{"status": "ok"}', b""):
        async with answering(lambda path, body=body: (200, body)) as url:
            done = await kit(world, "all", say="yyy", url=url)
            assert done.code == 2 and "it is not qwen-proxy" in done.text
    async with babbling() as url:
        done = await kit(world, "accounts", url=url)
        assert done.code == 2 and "it is not qwen-proxy" in done.text
    assert "is not an address" in (await kit(world, "accounts", url="http://127.0.0.1:port")).text


@pytest.mark.parametrize("chat", [b"[]", b"{}", b'{"choices": [], "conversation_id": 5}', b"oops", b'{"error": "text"}'])
async def test_a_proxy_that_talks_nonsense_afterwards(tmp_path, chat):
    health = json.dumps({"service": "qwen-proxy", "accounts": {"browser": [{"id": ID_B, "label": LABEL}], "code": None}}).encode()
    world = SimpleNamespace(out=tmp_path / "out")
    async with answering(lambda path: (200, health if path == "/health" else chat)) as url:
        done = await kit(world, "all", say="yyy", url=url)
    assert done.code == 1 and "does not look like a chat answer" in done.to_send, done.text


# -- the guide -------------------------------------------------------------------------------------------------------------------------------------------


def test_the_guide_names_every_check_and_nothing_else():
    named = set(re.findall(r"^ *qwen-proxy live-check ([a-z-]+)$", GUIDE, re.MULTILINE))
    assert named == {*CHECKS, "all"} - {"accounts", "side-by-side", "followup"}
    assert all(f"`{name}`" in GUIDE for name in CHECKS) and "live_check" not in GUIDE and "python3 -m" not in GUIDE
    for file in ("README.md", "docs/ACCOUNTS.md"):
        assert "LIVE_TEST.md" in (Path(__file__).resolve().parent.parent / file).read_text(encoding="utf-8"), file


def test_the_command_hands_everything_over(monkeypatch, capsys):
    assert cli.main(["live-check", "--help"]) == 0
    assert "usage: qwen-proxy live-check" in capsys.readouterr().out
    assert cli.main(["live-check"]) == 2 and cli.main(["live-check", "chrome", "--after-quit"]) == 2
    got = []
    monkeypatch.setattr(live_check, "main", lambda argv: got.append(argv) or 3)
    assert cli.main(["live-check", "chrome", "--second", "two", "--port", "--", "-h"]) == 3
    assert got == [["chrome", "--second", "two", "--port", "--", "-h"]]


@pytest.fixture
def guarded_python(tmp_path, monkeypatch):
    # These two children start Python directly, without BOOT.
    (tmp_path / "sitecustomize.py").write_text(CHILD_GUARD, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)


async def test_the_module_can_still_be_started_itself(tmp_path, guarded_python):
    url = f"http://127.0.0.1:{free_port()}"
    process = await asyncio.create_subprocess_exec(sys.executable, "-B", "-m", "qwen_proxy.live_check", "look", "--url", url, "--out", str(tmp_path / "out"),
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    printed, _ = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode == 2 and b"nothing answers at" in printed


def test_the_server_loads_it_only_on_demand(guarded_python):
    package = Path(live_check.__file__).parent
    assert not [p.name for p in package.rglob("*.py") if p.name not in ("live_check.py", "cli.py", "live_api.py")
                and "live_check" in p.read_text(encoding="utf-8")]
    loaded = subprocess.run([sys.executable, "-B", "-c", "import sys, qwen_proxy.cli, qwen_proxy.server.app; print('qwen_proxy.live_check' in sys.modules)"],
                            capture_output=True, text=True, timeout=60)
    assert loaded.stdout.strip() == "False", loaded
