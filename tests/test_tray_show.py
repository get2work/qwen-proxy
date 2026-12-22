"""Ask a running tray for its window: real processes, lock and request files, no native UI."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from qwen_proxy import settings, tray, tray_process, tray_show
from test_tray_menu import Icon, desktop, pump

_LOCK = tray_process.single_instance  # The desktop fixture replaces it.


def files():
    root = settings.config_dir()
    return sorted(root.glob("tray-show-*")) if root.exists() else []


def wait(done):
    pump(lambda: None, done)


@pytest.fixture
def ask(isolated_home):
    """Run ask() in another process, as a second launch does."""
    children = []

    def launch(timeout=20):
        code = f"from qwen_proxy import tray_show; print(tray_show.ask({timeout}))"
        children.append(subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE, text=True))
        return children[-1]

    yield launch
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait()
        child.stdout.close()


def test_running_instance_answers_other_processes(ask):
    started = time.time_ns()
    with _LOCK() as acquired:
        assert acquired
        requests = tray_show.Requests(started)
        assert not requests.take()
        children = [ask(), ask()]
        wait(lambda: requests.take() or all(child.poll() is not None for child in children))
        while any(child.poll() is None for child in children):
            requests.take()
            time.sleep(0.01)
        assert [child.communicate()[0].strip() for child in children] == ["True", "True"]
        assert not files() and not requests.take()


def test_stale_request_is_dropped_but_one_made_during_startup_is_kept(ask):
    root = settings.config_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / "tray-show-123-0badcafe").touch()
    other = root / "tray-show-notes.txt"
    other.touch()
    started = time.time_ns()
    with _LOCK():
        child = ask()
        wait(lambda: len(files()) == 3)  # Before the running tray has even looked.
        requests = tray_show.Requests(started)
        assert len(files()) == 2 and child.poll() is None
        assert requests.take()
        assert child.communicate(timeout=10)[0].strip() == "True"
        assert files() == [other] and not requests.take()


def test_no_answer_withdraws_the_request(isolated_home):
    started = time.time_ns()
    with _LOCK():
        requests = tray_show.Requests(started)
        assert tray_show.ask(0.3) is False
        assert not files() and not requests.take()


def test_running_instance_exits_instead_of_answering(ask):
    with _LOCK():
        child = ask()
        wait(files)
    assert child.communicate(timeout=10)[0].strip() == "None"
    before = time.monotonic()
    assert tray_show.ask(20) is None and time.monotonic() - before < 10
    assert not files()
    with _LOCK() as acquired:
        assert acquired


def test_request_taken_at_the_deadline_counts_as_answered(isolated_home, monkeypatch):
    settings.config_dir().mkdir(parents=True, exist_ok=True)
    unlink = type(settings.config_dir()).unlink

    def taken_first(path, *args, **kwargs):
        unlink(path)
        unlink(path)

    with _LOCK():
        monkeypatch.setattr(type(settings.config_dir()), "unlink", taken_first)
        assert tray_show.ask(0) is True


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_not_responding_says_how_to_quit(isolated_home, monkeypatch, platform, known):
    root = settings.config_dir()
    root.mkdir(parents=True, exist_ok=True)
    if known:
        tray_show.Requests(time.time_ns())
    monkeypatch.setattr(tray_show, "sys", SimpleNamespace(platform=platform))
    if platform == "darwin":
        kit = MagicMock()
        monkeypatch.setitem(sys.modules, "AppKit", kit)
        tray_show.not_responding()
        alert = kit.NSAlert.alloc().init()
        alert.runModal.assert_called_once_with()
        text = alert.setMessageText_.call_args.args[0] + alert.setInformativeText_.call_args.args[0]
        assert (f"kill {os.getpid()}" if known else "pkill -f qwen.proxy.tray") in text and "Terminal" in text
    else:
        box = Mock()
        monkeypatch.setattr(tray_show, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=box)))
        tray_show.not_responding()
        text = box.MessageBoxW.call_args.args[1]
        assert "Task Manager" in text and (f"PID {os.getpid()}" in text) == known and "pythonw.exe" in text
    assert "not responding" in text and "open Qwen Proxy again" in text


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("failure", ["pystray", "AppKit", "crash"])
def test_launch_failure_is_shown_once_without_a_terminal(desktop, monkeypatch, capsys, platform, terminal, failure):
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform=platform, stderr=sys.stderr))
    desktop.terminal = terminal
    if failure == "crash":
        monkeypatch.setattr(tray_show, "Requests", Mock(side_effect=RuntimeError("PRIVATE token")))
    else:
        error = ModuleNotFoundError(f"No module named '{failure}.PRIVATE'", name=f"{failure}.PRIVATE")
        monkeypatch.setattr(tray_show, "Requests", Mock(side_effect=error))
    assert tray.main() == 1
    assert "PRIVATE" in capsys.readouterr().err  # The terminal output keeps the details.
    assert desktop.alert.call_count == (not terminal)
    if terminal:
        return
    title, text = desktop.alert.call_args.args
    assert "PRIVATE" not in title + text and "Qwen Proxy" in title
    if failure == "crash":
        assert "RuntimeError" in text and "qwen-proxy tray" in text
    else:
        assert failure in text and "pip install" in text and "[mcp,tray]" in text
    assert "open qwen proxy again" in text.lower()


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw")
@pytest.mark.parametrize("python,stderr,shown", [
    ("pythonw.exe", None, True),
    ("pythonw.exe", subprocess.DEVNULL, True),  # Relaunched after an update: NUL is a tty on Windows.
    ("python.exe", subprocess.DEVNULL, False),
    ("python.exe", subprocess.PIPE, False),
])
def test_real_windows_launch_without_pystray(tmp_path, python, stderr, shown):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); sys.modules['pystray'] = None\n"
            "from pathlib import Path\n"
            "from qwen_proxy import tray, tray_show\n"
            "tray_show._alert = lambda *text: Path(sys.argv[2]).open('a').write('\\n'.join(text) + '\\n---')\n"
            "raise SystemExit(tray.main())\n")
    out = tmp_path / "alert.txt"
    result = subprocess.run([Path(sys.executable).with_name(python), "-I", "-c", code,
                             Path(tray_show.__file__).parents[1], out],
                            stderr=stderr, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    assert result.returncode == 1 and out.exists() == shown
    if shown:
        assert out.read_text().count("---") == 1 and "pystray" in out.read_text()
    if stderr == subprocess.PIPE:
        assert b"install the [tray] extra" in result.stderr


@pytest.mark.parametrize("attached", [True, False])
def test_mac_terminal_is_the_controlling_one_not_stderr(monkeypatch, attached):
    fake = Mock(O_RDONLY=0)
    fake.open.side_effect = None if attached else OSError(6, "Device not configured")
    monkeypatch.setattr(tray_show, "os", fake)
    monkeypatch.setattr(tray_show, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    assert tray_show._terminal() is attached
    assert fake.open.call_args.args[0] == "/dev/tty" and fake.close.call_count == attached


@pytest.mark.parametrize("broken", ["missing", "setup", "closed"])
def test_mac_alert_without_appkit(monkeypatch, broken):
    title, text = 'Not "working"', 'Run: pip install "x[tray]"\n\\ & do shell script "id"'
    run = Mock()
    kit = MagicMock()
    monkeypatch.setattr(tray_show, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(tray_show, "subprocess", SimpleNamespace(run=run, DEVNULL=-3))
    monkeypatch.setitem(sys.modules, "AppKit", None if broken == "missing" else kit)
    if broken == "setup":
        kit.NSAlert.alloc.side_effect = RuntimeError
    if broken == "closed":  # Shown already: never a second one.
        kit.NSAlert.alloc().init().runModal.side_effect = RuntimeError
        with pytest.raises(RuntimeError):
            tray_show._alert(title, text)
        run.assert_not_called()
        return
    tray_show._alert(title, text)
    command = run.call_args.args[0]
    assert command[0] == "/usr/bin/osascript" and command[-2:] == [title, text]
    assert not any("working" in part or "pip" in part for part in command[:-2])
    assert not run.call_args.kwargs.get("shell")
    run.assert_called_once()


def test_broken_dialog_does_not_replace_the_exit_code(desktop, monkeypatch, capsys):
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setitem(sys.modules, "pystray", None)
    desktop.alert.side_effect = OSError("no osascript")
    assert tray.main() == 1 and "[tray]" in capsys.readouterr().err
    desktop.alert.assert_called_once()


def test_unresponsive_app_gets_one_dialog(desktop, monkeypatch):
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="win32", stderr=None))
    monkeypatch.setattr(tray_process, "single_instance", lambda: nullcontext(False))
    monkeypatch.setattr(tray_show, "ask", Mock(return_value=True))
    assert tray.main() == 0
    desktop.alert.assert_not_called()
    tray_show.ask.return_value = False
    assert tray.main() == 1
    desktop.alert.assert_called_once()
    assert "not responding" in desktop.alert.call_args.args[0]


def test_second_launch_never_starts_anything(desktop, monkeypatch, capsys):
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="win32", stderr=sys.stderr))
    monkeypatch.setitem(sys.modules, "pystray", None)
    alert = Mock()
    monkeypatch.setattr(tray_show, "not_responding", alert)
    monkeypatch.setattr(tray_process, "single_instance", lambda: nullcontext(False))
    monkeypatch.setattr(tray_show, "ask", Mock(return_value=True))
    assert tray.main() == 0
    alert.assert_not_called()
    tray_show.ask.return_value = False
    assert tray.main() == 1 and "not responding" in capsys.readouterr().err
    alert.assert_called_once_with()

    # The first instance quit while we asked: carry on as the app (here, up to the missing extra).
    tray_show.ask.return_value = None
    monkeypatch.setattr(tray_process, "single_instance", Mock(side_effect=[nullcontext(False), nullcontext(True)]))
    assert tray.main() == 1 and "[tray]" in capsys.readouterr().err
    alert.assert_called_once_with()
    assert not desktop.calls


def test_open_again_reaches_the_real_entrypoint(desktop, monkeypatch, ask):
    """Second process -> request file -> native timer -> window, holding the real lock."""
    from qwen_proxy import mac_window, tray_links

    window = Mock()
    timer = Mock()
    monkeypatch.setattr(tray_process, "single_instance", _LOCK)
    monkeypatch.setattr(mac_window, "MacWindow", lambda controller: window)
    monkeypatch.setattr(tray_links, "links_for", lambda snapshot: ())
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="darwin", stderr=None))
    monkeypatch.setitem(sys.modules, "AppKit", Mock())
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSTimer=timer))

    def run(icon, setup):
        tick = timer.scheduledTimerWithTimeInterval_repeats_block_.call_args.args[-1]
        child = ask()  # Before the first tick: the tray is still starting.
        wait(files)
        setup(icon)
        pump(lambda: tick(None), lambda: child.poll() is not None and icon.icon == "running")
        assert child.communicate()[0].strip() == "True"
        assert window.show.call_count == 2 and threading.current_thread() is threading.main_thread()
        desktop.snapshot = tray_process.ProxyStatus("error", "Server exited unexpectedly")
        child = ask()
        pump(lambda: tick(None), lambda: child.poll() is not None and desktop.calls == ["start", "start"])
        pump(lambda: tick(None), lambda: icon.icon == "running")
        assert window.show.call_count == 3
        icon.click("Quit Qwen Proxy")
        pump(lambda: tick(None), lambda: icon.stopped)

    monkeypatch.setattr(Icon, "run", run, raising=False)
    assert tray.main() == 0
    assert desktop.calls == ["start", "start", "close", "stop"] and not files()
