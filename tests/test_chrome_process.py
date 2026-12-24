"""The right Chrome comes to the front when several run: chrome_process.py and notify's OS part.

macOS: the exact command lines, over a fake subprocess.run. Windows: the real table of listening ports, and the choice of the
window over a fake user32. No window is raised, no Chrome runs."""

from __future__ import annotations

import asyncio
import ctypes
import json
import shutil
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from qwen_proxy import chrome_process, notify
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.cdp import CDPPage
from qwen_proxy.settings import Settings
from test_b_browser import FakeChrome, fast

LSOF = ["/usr/sbin/lsof", "-nP", "-a", "-iTCP@127.0.0.1:9223", "-sTCP:LISTEN", "-t"]
JXA = ["/usr/bin/osascript", "-l", "JavaScript", "-e", chrome_process._ACTIVATE]
EVENTS = ["/usr/bin/osascript", "-e", chrome_process._SYSTEM_EVENTS]


class Process:
    def __init__(self, pid: int, code: int | None = None) -> None:
        self.pid, self.code = pid, code

    def poll(self):
        return self.code


class Page:
    def __init__(self, port: int = 9223, process=None) -> None:
        self.ws_url = f"ws://127.0.0.1:{port}/devtools/page/T1"
        self.process = process
        self.sent: list[str] = []

    async def send(self, method, params=None, *, timeout=30):
        self.sent.append(method)
        return {}

    async def evaluate(self, expression, *, await_promise=True, timeout=60):
        return 'Qwen" & do shell script "x'


class Tools:
    """What the Mac's tools answer: a printed text, an exit code, or an exception; and what each was asked."""

    def __init__(self, lsof="501\n", jxa="front\n", events="") -> None:
        self.answers = {"lsof": lsof, "JavaScript": jxa, "events": events}
        self.asked: list[list[str]] = []
        self.limits: list[float] = []

    def run(self, args, **options):
        assert options["stdin"] == subprocess.DEVNULL and not options.get("shell") and all(type(a) is str for a in args)
        self.asked.append(list(args))
        self.limits.append(options["timeout"])
        answer = self.answers["lsof" if "lsof" in args[0] else "JavaScript" if "JavaScript" in args else "events"]
        if isinstance(answer, Exception):
            raise answer
        code, text = (answer, "") if isinstance(answer, int) else (0, answer)
        return SimpleNamespace(returncode=code, stdout=text, stderr="not allowed")


@pytest.fixture
def mac(monkeypatch):
    def use(**answers) -> Tools:
        tools = Tools(**answers)
        monkeypatch.setattr(chrome_process, "sys", SimpleNamespace(platform="darwin", byteorder="little"))
        monkeypatch.setattr(notify, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
        monkeypatch.setattr(chrome_process, "subprocess", SimpleNamespace(
            run=tools.run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired))
        monkeypatch.setattr(notify, "subprocess", SimpleNamespace(run=tools.run, Popen=None, DEVNULL=subprocess.DEVNULL))
        return tools
    return use


async def test_the_started_chrome_is_raised_by_its_process(mac):
    tools, page = mac(), Page(process=Process(777))
    await notify.focus_chrome(page)
    assert tools.asked == [[*JXA, "777"]]
    assert page.sent == ["Browser.getWindowForTarget", "Page.bringToFront"]  # the tab first, as before


@pytest.mark.parametrize("process", [None, Process(777, code=0)])           # attached, or it ended and another one runs
async def test_any_other_chrome_is_raised_by_who_listens_on_its_port(mac, process):
    tools = mac()
    await notify.focus_chrome(Page(process=process))
    assert tools.asked == [LSOF, [*JXA, "501"]]


@pytest.mark.parametrize("answer", ["", "501\n502\n", 1, OSError("no lsof"), subprocess.TimeoutExpired("lsof", 5)])
async def test_when_the_process_is_not_known_no_chrome_is_raised(mac, answer):
    tools = mac(lsof=answer)
    await notify.focus_chrome(Page())
    assert tools.asked == [LSOF]


async def test_nothing_from_a_page_and_no_program_name_is_in_a_command(mac):
    tools = mac(jxa="refused\n")
    await notify.focus_chrome(Page())
    text = json.dumps(tools.asked)
    assert "Google Chrome" not in text and "do shell script" not in text and len(tools.asked) == 3


@pytest.mark.parametrize(("first", "then", "raised"), [
    ("front\n", None, True), ("gone\n", None, False),
    ("refused\n", "", True), ("refused\n", 1, False),                       # no permission for System Events
    (1, "", True), (subprocess.TimeoutExpired("osascript", 1), subprocess.TimeoutExpired("osascript", 1), False),
])
def test_a_refusal_is_tried_once_more_another_way_and_harms_nothing(mac, first, then, raised):
    tools = mac(jxa=first, events=then)
    assert chrome_process.raise_on_mac(501, time.monotonic() + 5) is raised
    assert tools.asked == [[*JXA, "501"], *([] if then is None else [[*EVENTS, "501"]])]


def test_all_steps_share_one_time_limit(mac, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(chrome_process, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(notify, "time", SimpleNamespace(monotonic=lambda: now[0]))
    tools = mac(jxa="refused\n")
    real = tools.run

    def slow(args, **options):
        now[0] += 2.0
        return real(args, **options)

    tools.run = slow
    monkeypatch.setattr(chrome_process.subprocess, "run", slow)
    notify._focus_os_window("t", Page())
    assert tools.limits == [5.0, 3.0, 1.0]
    now[0] += 10
    assert chrome_process._run(["/usr/bin/osascript"], 105.0) is None and len(tools.limits) == 3


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize(("front", "answer"), [(501, "front"), (999, "refused"), (None, "refused"), ("nil", "gone")])
def test_the_mac_script_itself(front, answer):
    """In node, over stand-ins for the Objective-C objects: its syntax and its answers."""
    code = chrome_process._ACTIVATE + f"""
    const front = {json.dumps(front)}, asked = [];
    globalThis.ObjC = {{ import() {{}} }};
    globalThis.$ = {{
      NSRunningApplication: {{ runningApplicationWithProcessIdentifier: (pid) => ({{ isNil: () => front === "nil",
        activateWithOptions: (o) => asked.push([pid, o]) }}) }},
      NSRunLoop: {{ currentRunLoop: {{ runUntilDate() {{}} }} }}, NSDate: {{ dateWithTimeIntervalSinceNow() {{}} }},
      NSWorkspace: {{ sharedWorkspace: {{ frontmostApplication: {{ processIdentifier: front }} }} }},
    }};
    console.log(run(["501"]) + " " + JSON.stringify(asked));"""
    code = code.replace('ObjC.import("AppKit");', "", 1)                     # hoisting: the stand-ins come after it
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert done.stdout.strip() == f"{answer} {'[]' if front == 'nil' else '[[501,2]]'}", done.stderr


async def test_the_transport_names_the_process_it_started_and_no_other(monkeypatch):
    from qwen_proxy import cdp

    async with FakeChrome() as chrome:
        chrome.add_tab("https://chat.qwen.ai/")
        attached = fast(BrowserTransport(Settings(activity=0), port=chrome.port))
        await attached.start()
        assert attached._page.process is None
        await attached.close()

        chrome.alive, mine = False, SimpleNamespace(pid=777, poll=lambda: None, terminate=lambda: None, wait=lambda timeout: 0)

        async def launch(**options):
            chrome.alive = True
            return mine

        monkeypatch.setattr(cdp, "launch_chrome", launch)
        started = fast(BrowserTransport(Settings(activity=0), port=chrome.port))
        await started.start()
        assert chrome_process.process_of(started._page, time.monotonic() + 5) == 777
        await started.close()


# -- Windows -----------------------------------------------------------------------------------------------

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@windows
def test_the_listener_on_a_port_is_found_in_windows_own_table():
    import os

    code = "import socket, time; s = socket.create_server(('127.0.0.1', 0)); print(s.getsockname()[1], flush=True); time.sleep(60)"
    child = subprocess.Popen([sys._base_executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        with socket.create_server(("127.0.0.1", 0)) as mine, socket.create_server(("127.0.0.2", 0)) as elsewhere:
            until = time.monotonic() + 5
            assert chrome_process.process_of(Page(int(child.stdout.readline())), until) == child.pid
            assert chrome_process.process_of(Page(mine.getsockname()[1]), until) == os.getpid()
            assert chrome_process.process_of(Page(elsewhere.getsockname()[1]), until) is None
            port = mine.getsockname()[1]
        assert chrome_process.process_of(Page(port), until) is None
    finally:
        child.kill()
        child.communicate()


class User32:
    """Top-level windows as (process id, class, title), front to back."""

    def __init__(self, *windows: tuple[int, str, str]) -> None:
        self.windows = windows
        self.raised: list[int] = []

    def EnumWindows(self, visit, _):
        for hwnd in range(1, len(self.windows) + 1):
            if not visit(hwnd, 0):
                return

    def GetClassNameW(self, hwnd, text, _size):
        text.value = self.windows[hwnd - 1][1]

    def GetWindowTextW(self, hwnd, text, _size):
        text.value = self.windows[hwnd - 1][2]

    def GetWindowThreadProcessId(self, hwnd, process):
        if process is not None:
            process._obj.value = self.windows[hwnd - 1][0]
        return 0

    def IsWindowVisible(self, _hwnd):
        return True

    def SetForegroundWindow(self, hwnd):
        self.raised.append(hwnd)

    def __getattr__(self, _name):
        return lambda *args: 0


@windows
@pytest.mark.parametrize(("title", "raised"), [("Qwen Chat", [4]), ("", [3]), ("Changed meanwhile", [3])])
def test_of_two_chromes_with_one_title_the_right_one_is_raised(monkeypatch, title, raised):
    chrome = "Chrome_WidgetWin_1"
    user32 = User32((1, chrome, "Qwen Chat - Google Chrome"), (2, "Other", "Qwen Chat"), (2, chrome, "New tab"),
                    (2, chrome, "Qwen Chat - Google Chrome"), (3, chrome, "Qwen Chat - Google Chrome"))
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **options: user32)
    notify._focus_os_window(title, Page(process=Process(2)))
    assert user32.raised == raised
    user32.raised.clear()
    notify._focus_os_window(title, Page(process=Process(9)))               # none of its windows is there
    assert user32.raised == []


@windows
async def test_the_real_calls_raise_nothing_for_a_process_without_a_chrome_window():
    with socket.create_server(("127.0.0.1", 0)) as mine:                   # this process listens there
        page = CDPPage(f"ws://127.0.0.1:{mine.getsockname()[1]}/devtools/page/T1")
        await asyncio.to_thread(notify._focus_os_window, "", page)
