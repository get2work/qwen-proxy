"""Real Windows venv launchers and Job Objects. No GUI, package install, Git or network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import venv
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qwen_proxy import settings, tray_process, tray_update, tray_windows, updates
from qwen_proxy.tray_process import ProxyStatus

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows venv and Job Objects")
OLD, NEW = "a" * 40, "b" * 40
URL = "https://github.com/get2work/qwen-proxy"
SECRET = "SECRET-never-display"

# Record only the isolated command's environment, not the test runner's. Simulate pip
# replacing the same package version, and a Git/build child outliving pip on timeout.
PIP = r"""
import json, os, subprocess, sys, time
from pathlib import Path
root = Path(sys.prefix)
mode = (root / 'mode').read_text()
assert sys.flags.isolated and sys.stdout is not None and sys.stderr is not None
(root / 'pip.json').write_text(json.dumps([sys.executable, sys.argv[1:], os.getcwd(), dict(os.environ)]))
if mode == 'timeout':
    child = subprocess.Popen([sys.executable, '-I', '-c',
        "import time, sys; from pathlib import Path; p = Path(sys.prefix) / 'git'; "
        "f = p.open('w'); time.sleep(15)"])
    child.wait()
if mode == 'fail':
    sys.exit('SECRET-never-display')
record = next((root / 'Lib/site-packages').glob('*.dist-info/direct_url.json'))
info = json.loads(record.read_text())
if mode != 'unchanged':
    info['vcs_info']['commit_id'] = sys.argv[-1].split('@')[-1]
if mode == 'fork':
    info['url'] += '-fork'
record.write_text(json.dumps(info))
"""


@pytest.fixture
def win(tmp_path, monkeypatch):
    programs = tmp_path / "Program Files"
    local = tmp_path / "Local"
    folders = {tray_windows._SYSTEM: tray_windows._folder(tray_windows._SYSTEM),
               "905e63b6-c1bf-494e-b29c-65b732d3d21a": programs, tray_windows._LOCAL_APP_DATA: local}
    monkeypatch.setattr(tray_windows, "_folder", folders.__getitem__)
    git = programs / "Git/cmd/git.exe"
    git.parent.mkdir(parents=True)
    git.touch()
    root = (tmp_path / "my venv").resolve()
    venv.create(root, with_pip=False)
    site = root / "Lib/site-packages"
    python = root / "Scripts/pythonw.exe"
    version = tray_update.__version__
    dist = site / f"qwen_proxy-{version}.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(f"Name: qwen-proxy\nVersion: {version}\n")
    record = dist / "direct_url.json"
    record.write_text(json.dumps({"url": URL + ".git", "vcs_info": {"vcs": "git", "commit_id": OLD}}))
    for path in ("pip/__init__.py", "PIL/__init__.py", "PIL/Image.py", "PIL/ImageTk.py", "pystray.py", "uvicorn.py",
                 "qwen_proxy/__init__.py", "qwen_proxy/cli.py", "qwen_proxy/tray.py", "qwen_proxy/tray_worker.py",
                 "qwen_proxy/tray_update.py", "qwen_proxy/server/__init__.py", "qwen_proxy/server/app.py"):
        (site / path).parent.mkdir(exist_ok=True, parents=True)
        (site / path).touch()
    (site / "qwen_proxy/__init__.py").write_text(f"__version__ = {version!r}\n")
    (site / "qwen_proxy/windows_window.py").write_text("WindowsWindow = object\n")
    (site / "pip/__main__.py").write_text(PIP)
    (root / "mode").write_text("ok")
    (site / "qwen_proxy/tray.py").write_text(
        "import sys, json\nfrom pathlib import Path\n"
        "p = Path(sys.prefix) / 'probes'\n"
        "with p.open('a') as f: print(json.dumps([sys.flags.isolated, sys.executable]), file=f)\n"
    )
    runtime = SimpleNamespace(platform="win32", prefix=str(root), exec_prefix=str(root), base_prefix=sys.base_prefix,
                              executable=str(python), flags=SimpleNamespace(isolated=1),
                              orig_argv=[str(python), "-I", "-m", "qwen_proxy.tray"])
    distribution = next(metadata.distributions(name=updates.DIST, path=[str(site)]))
    monkeypatch.setattr(tray_update, "sys", runtime)
    monkeypatch.setattr(tray_update, "__file__", str(site / "qwen_proxy/tray_update.py"))
    monkeypatch.setattr(tray_update, "metadata", SimpleNamespace(distribution=lambda name: distribution))
    monkeypatch.setattr(tray_update, "_pending", None)
    monkeypatch.setattr(settings, "load_settings", settings.Settings)
    monkeypatch.setattr(tray_process, "_available", lambda *_: True)
    asked = []

    async def github(url):
        asked.append(url)
        return 200, {"sha": NEW} if url.endswith("/main") else {"ahead_by": 1, "behind_by": 0}

    checker = updates.UpdateState(fetch=github, find=lambda: updates.installed(dist=distribution))
    monkeypatch.setattr(updates, "UPDATES", checker)
    process = Mock(state="running")
    process.status.side_effect = lambda: ProxyStatus(process.state, SECRET)
    process.stop.side_effect = lambda: setattr(process, "state", "stopped")
    process.start.side_effect = lambda: setattr(process, "state", "running")
    return SimpleNamespace(root=root, python=python, site=site, record=record, runtime=runtime, process=process,
                           git=git, local_git=local / "Programs/Git/cmd/git.exe",
                           checker=checker, asked=asked, pip=root / "pip.json", probes=root / "probes")


@pytest.mark.parametrize("state", ["running", "stopped"])
@pytest.mark.parametrize("local_only", [False, True])
def test_confirmed_pinned_install(win, monkeypatch, state, local_only):
    win.process.state = state
    win.local_git.parent.mkdir(parents=True)
    win.local_git.touch()
    if local_only:
        win.git.unlink()
    for key in ("PATH", "GIT_CONFIG_GLOBAL", "GIT_ASKPASS", "GITHUB_TOKEN", "GIT_DIR", "PIP_TARGET", "PIP_INDEX_URL",
                "PYTHONPATH", "PYTHONHOME", "PIP_CONFIG_FILE", "HTTPS_PROXY", "QWEN_PROXY_CONFIG", "VIRTUAL_ENV"):
        monkeypatch.setenv(key, SECRET)
    assert tray_update.candidate() == NEW
    assert not win.pip.exists() and not win.probes.exists()
    assert tray_update.install(win.process, NEW) is None
    assert win.process.state == "stopped" and win.process.stop.call_count == (state == "running")
    win.process.start.assert_not_called()
    assert len(win.asked) == 2
    assert [json.loads(line) for line in win.probes.read_text().splitlines()] == [[1, str(win.python)]] * 2
    exe, args, cwd, env = json.loads(win.pip.read_text())
    assert exe == str(win.python) and Path(cwd).is_relative_to(win.root)
    assert {"--isolated", "--require-virtualenv", "--no-input", "install", "--force-reinstall", "--no-deps"} <= set(args)
    assert args[-1] == "qwen-proxy @ git+" + URL + ".git@" + NEW
    assert SECRET not in win.pip.read_text()
    assert env["PIP_CONFIG_FILE"] == env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "https"
    assert env["GIT_CONFIG_KEY_0"] == "http.followRedirects" and env["GIT_CONFIG_VALUE_0"] == "false"
    assert Path(env["SYSTEMROOT"]).is_dir()
    assert Path(env["PATH"].split(os.pathsep)[-1]) == (win.local_git if local_only else win.git).parent
    assert all(Path(env[k]).is_relative_to(win.root) for k in ("HOME", "USERPROFILE", "TEMP", "TMP", "APPDATA"))
    with pytest.raises(RuntimeError, match="Check for updates"):
        tray_update.install(win.process, NEW)


def test_nonstandard_git_is_check_only(win, tmp_path, monkeypatch):
    portable = tmp_path / "PortableGit" / "cmd"
    portable.mkdir(parents=True)
    win.git.rename(portable / "git.exe")
    monkeypatch.setenv("PATH", str(portable))
    assert tray_update.candidate() is None
    assert len(win.asked) == 2 and win.checker.behind == 1 and not win.checker.error
    with pytest.raises(RuntimeError):
        tray_update.install(win.process, NEW)
    win.process.stop.assert_not_called()
    assert not win.pip.exists() and not win.probes.exists()


@pytest.mark.parametrize("when", ["before confirmation", "during preflight"])
def test_git_removed_before_stop(win, monkeypatch, when):
    assert tray_update.candidate() == NEW
    if when == "before confirmation":
        win.git.unlink()
    else:
        monkeypatch.setattr(tray_update, "_verify", lambda *_: win.git.unlink(missing_ok=True))
    with pytest.raises(RuntimeError):
        tray_update.install(win.process, NEW)
    win.process.stop.assert_not_called()
    win.process.start.assert_not_called()
    assert not win.pip.exists()


def test_git_removed_during_stop_can_restore_old_server(win):
    def stop():
        win.process.state = "stopped"
        win.git.unlink()

    win.process.stop.side_effect = stop
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError):
        tray_update.install(win.process, NEW)
    win.process.start.assert_called_once_with()
    assert not win.pip.exists()


@pytest.mark.parametrize("problem", ["console", "not isolated", "global", "system site", "wrong origin", "editable",
                                     "no pip", "source", "redirected site", "redirected metadata"])
def test_check_only(win, monkeypatch, problem):
    if problem == "console":
        win.runtime.executable = str(win.python.with_name("python.exe"))
    elif problem == "not isolated":
        win.runtime.flags.isolated = 0
    elif problem == "global":
        win.runtime.base_prefix = win.runtime.prefix
    elif problem == "system site":
        (win.root / "pyvenv.cfg").write_text("include-system-site-packages = true\n")
    elif problem in ("wrong origin", "editable"):
        info = json.loads(win.record.read_text())
        if problem == "editable":
            info["dir_info"] = {"editable": True}
        else:
            info["url"] = URL.replace("https", "http")
        win.record.write_text(json.dumps(info))
    elif problem == "no pip":
        (win.site / "pip/__main__.py").unlink()
    elif problem == "source":
        monkeypatch.setattr(tray_update, "__file__", str(win.root / "src/qwen_proxy/tray_update.py"))
    else:
        import _winapi

        moved = win.root.parent / "outside"
        target = win.site if problem == "redirected site" else win.record.parent
        target.rename(moved)
        _winapi.CreateJunction(str(moved), str(target))
    assert tray_update.candidate() is None and len(win.asked) == 2
    with pytest.raises(RuntimeError):
        tray_update.install(win.process, NEW)
    win.process.stop.assert_not_called()
    assert not win.pip.exists() and not win.probes.exists()


@pytest.mark.parametrize("problem", ["external", "stale", "missing Tk", "missing pystray", "locked console"])
def test_refuse_before_stop(win, problem):
    assert tray_update.candidate() == NEW
    if problem == "external":
        win.process.state = "external"
    elif problem == "stale":
        win.checker.checked_mono -= 301
    elif problem == "missing Tk":
        # Site packages come after the stdlib; a shadow _tkinter.py would still import the real DLL.
        (win.site / "sitecustomize.py").write_text("import sys; sys.modules['_tkinter'] = None\n")
    elif problem == "missing pystray":
        (win.site / "pystray.py").unlink()
    else:
        import _winapi

        console = win.python.with_name("qwen-proxy.exe")
        console.touch()
        handle = _winapi.CreateFile(str(console), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        with pytest.raises(RuntimeError) as error:
            tray_update.install(win.process, NEW)
        assert SECRET not in str(error.value) and not win.pip.exists()
        win.process.stop.assert_not_called()
    finally:
        if problem == "locked console":
            _winapi.CloseHandle(handle)


@pytest.mark.parametrize("mode,restart", [("fail", True), ("unchanged", True), ("fork", False), ("timeout", True)])
def test_failure_and_child_cleanup(win, monkeypatch, mode, restart):
    (win.root / "mode").write_text(mode)
    run = tray_update._run
    monkeypatch.setattr(tray_update, "_run", lambda args, timeout: run(args, 2 if "pip" in args else timeout))
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError) as error:
        tray_update.install(win.process, NEW)
    assert SECRET not in str(error.value) and win.pip.exists()
    if mode == "timeout":
        (win.root / "git").unlink()  # Windows refuses this while the grandchild still has it open.
    assert win.process.start.called == restart


def test_real_start_menu_command(win):
    tray = win.site / "qwen_proxy/tray.py"
    tray.write_text("import json, sys\nfrom pathlib import Path\n"
                    "Path(sys.prefix, 'launch').write_text(json.dumps([sys.executable, sys.prefix, sys.exec_prefix, "
                    "sys.base_prefix, sys.orig_argv, sys.flags.isolated]))\n")
    subprocess.run([win.python, "-I", "-m", "qwen_proxy.tray"], cwd=win.root, check=True, timeout=10)
    runtime = win.runtime
    (runtime.executable, runtime.prefix, runtime.exec_prefix, runtime.base_prefix, runtime.orig_argv,
     runtime.flags.isolated) = json.loads((win.root / "launch").read_text())
    assert tray_update.candidate() == NEW


def test_no_redirect_or_remote_message_in_tray_check(win, monkeypatch):
    import aiohttp
    from unittest.mock import MagicMock

    session = MagicMock()
    session.__aenter__.return_value = session
    reply = session.get.return_value.__aenter__.return_value
    reply.status = 302
    reply.text.return_value = json.dumps({"message": SECRET})
    client = Mock(return_value=session)
    monkeypatch.setattr(aiohttp, "ClientSession", client)
    win.checker._fetch = updates._github_get
    assert tray_update.candidate() is None
    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert not client.call_args.kwargs.get("trust_env")
    assert win.checker._fetch is updates._github_get
    assert win.checker.error and SECRET not in win.checker.error
