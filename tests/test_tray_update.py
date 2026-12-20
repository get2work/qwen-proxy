"""Mac tray updater: real UpdateState and controller entry points; no real GitHub, pip, child or GUI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from qwen_proxy import settings, tray_process, tray_update, updates
from qwen_proxy.tray_process import ProxyStatus

OLD = "a" * 40
NEW = "b" * 40
OTHER = "c" * 40
URL = "https://github.com/get2work/qwen-proxy"
SECRET = "SECRET-never-display"


class Mac:
    def __init__(self, tmp_path, monkeypatch):
        self.events = []
        self.commands = []
        self.asked = []
        self.state = "running"
        self.stop_state = "stopped"
        self.config = settings.Settings()
        self.latest = NEW
        self.compare = {"ahead_by": 1, "behind_by": 0}
        self.failure = ""
        self.info = {"url": URL + ".git", "vcs_info": {"vcs": "git", "commit_id": OLD}}
        self.version = self.import_version = tray_update.__version__
        self.root = (tmp_path / "my venv").resolve()
        self.site = self.root / "lib" / "python3.12" / "site-packages"
        self.dist_site = self.site
        self.cfg = self.root / "pyvenv.cfg"
        self.python = self.root / "bin" / "python3"
        self.pip = self.site / "pip" / "__main__.py"
        # Inert markers in pytest's scratch, not a usable environment.
        for path in (self.python, self.pip):
            path.parent.mkdir(parents=True)
            path.touch()
        self.python.chmod(0o700)
        self.cfg.write_text("include-system-site-packages = false\n", encoding="utf-8")
        self.runtime = SimpleNamespace(platform="darwin", prefix=str(self.root), exec_prefix=str(self.root),
                                       base_prefix=str(tmp_path), executable=str(self.python),
                                       version_info=SimpleNamespace(major=3, minor=12))
        self.checker = updates.UpdateState(fetch=self.github, find=lambda: updates.installed(dist=self))
        monkeypatch.setattr(updates, "UPDATES", self.checker)
        monkeypatch.setattr(tray_update, "_pending", None)
        monkeypatch.setattr(tray_update, "__file__", str(self.site / "qwen_proxy" / "tray_update.py"))
        monkeypatch.setattr(tray_update, "sys", self.runtime)
        monkeypatch.setattr(tray_update, "metadata", SimpleNamespace(distribution=lambda name: self))
        monkeypatch.setattr(settings, "load_settings", lambda: self.config)
        self.available = Mock(return_value=True)
        monkeypatch.setattr(tray_process, "_available", self.available)
        monkeypatch.setattr(tray_update, "subprocess", SimpleNamespace(Popen=self.launch, DEVNULL=subprocess.DEVNULL,
                                                                      TimeoutExpired=subprocess.TimeoutExpired))
        monkeypatch.setattr(tray_update, "signal", SimpleNamespace(SIGKILL=9))
        monkeypatch.setattr(tray_update, "os", SimpleNamespace(devnull="/dev/null", access=os.access,
                                                             X_OK=os.X_OK, W_OK=os.W_OK,
                                                             killpg=lambda *args: self.events.append(args)))

    def locate_file(self, name):
        return self.dist_site / name

    def read_text(self, name):
        assert name == "direct_url.json"
        return json.dumps(self.info)

    async def github(self, url):
        self.asked.append(url)
        if self.failure == "github":
            raise OSError(SECRET)
        if url.endswith("/commits/main"):
            return 200, {"sha": self.latest}
        return 200, self.compare

    def status(self):
        return ProxyStatus(self.state, SECRET)

    def stop(self):
        self.events.append("stop")
        self.state = self.stop_state
        if self.failure == "during stop":
            self.checker.latest["sha"] = OTHER

    def start(self):
        self.events.append("start")
        if self.failure == "restart":
            raise OSError(SECRET)
        self.state = "running"

    def launch(self, argv, **kwargs):
        self.commands.append((argv, kwargs))
        if "-c" in argv:
            self.events.append(("verify", argv[-3]))
            return SimpleNamespace(wait=lambda timeout: self.probe(argv))
        self.events.append("pip")
        if self.failure == "launch":
            raise OSError(SECRET)
        return SimpleNamespace(pid=123, wait=self.pip_wait)

    def pip_wait(self, timeout):
        if self.failure in ("timeout", "still running"):
            if timeout == 5 and self.failure == "timeout":
                return -9
            raise subprocess.TimeoutExpired(SECRET, timeout)
        if self.failure == "broken old":
            self.import_version = "broken"
        if self.failure in ("pip", "restart", "broken old"):
            return 1
        if self.failure != "unchanged":
            self.info["vcs_info"]["commit_id"] = NEW
        if self.failure == "wrong commit":
            self.info["vcs_info"]["commit_id"] = OTHER
        if self.failure == "wrong repo":
            self.info["url"] = URL + "-fork"
        if self.failure == "version":
            self.import_version = "different"
        return 0

    def probe(self, argv):
        # Exercise the actual -c checks against fake imports. Never spawn or import GUI modules.
        package = SimpleNamespace(__file__=str(self.site / "qwen_proxy" / "__init__.py"),
                                  __version__=self.import_version, cli=True, tray=True, tray_worker=True)
        modules = {
            "json": json, "sys": SimpleNamespace(prefix=self.runtime.prefix, base_prefix=self.runtime.base_prefix,
                                                argv=argv[4:], exit=sys.exit),
            "pathlib": SimpleNamespace(Path=Path),
            "importlib": SimpleNamespace(metadata=tray_update.metadata, util=SimpleNamespace(find_spec=lambda n: True)),
            "pip": SimpleNamespace(__file__=str(self.pip.with_name("__init__.py"))),
            "qwen_proxy": package, "qwen_proxy.server": SimpleNamespace(app=True), "PIL": SimpleNamespace(Image=True),
        }
        if self.failure == "preflight" or (self.failure == "import" and "pip" in self.events):
            del package.tray
        try:
            exec(argv[4], {"__builtins__": {"__import__": lambda name, *_: modules[name], "set": set}})
        except (ImportError, SystemExit):
            return 1
        return 0


@pytest.fixture
def mac(tmp_path, monkeypatch):
    return Mac(tmp_path, monkeypatch)


def denied(mac, sha=NEW):
    with pytest.raises(RuntimeError) as error:
        tray_update.install(mac, sha)
    assert str(error.value) and SECRET not in str(error.value)
    assert mac.events == []


@pytest.mark.parametrize("state", ["running", "stopped"])
def test_confirm_once_in_current_venv_same_version(mac, monkeypatch, state):
    mac.state = state
    for key in ("HOME", "PATH", "VIRTUAL_ENV", "PIP_TARGET", "PIP_CONFIG_FILE", "GIT_CONFIG_GLOBAL", "GITHUB_TOKEN",
                "PYTHONPATH", "QWEN_PROXY_UPDATE_REPO", "GIT_ASKPASS", "HTTPS_PROXY", "DYLD_INSERT_LIBRARIES"):
        monkeypatch.setenv(key, SECRET)
    monkeypatch.setattr(updates, "update_command", lambda _: SECRET)
    assert tray_update.candidate() == NEW
    assert mac.events == []
    assert tray_update.install(mac, NEW) is None
    assert mac.state == "stopped"
    assert mac.events == [("verify", OLD)] + (["stop"] if state == "running" else []) + ["pip", ("verify", NEW)]
    assert len(mac.asked) == 2  # install never looks up main again
    for argv, kwargs in mac.commands:
        assert argv[:2] == [str(mac.python), "-I"]
        assert kwargs["cwd"] == "/" and not kwargs["shell"] and kwargs["start_new_session"]
        assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert SECRET not in repr((argv, kwargs))
        assert kwargs["env"]["PIP_CONFIG_FILE"] == kwargs["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    pip = mac.commands[1][0]
    assert pip[2:5] == ["-m", "pip", "--isolated"]
    assert {"--require-virtualenv", "install", "--force-reinstall", "--no-deps", "--no-input"} <= set(pip)
    assert pip[-1] == "qwen-proxy @ git+" + URL + ".git@" + NEW
    mac.events.clear()
    denied(mac)


def test_forced_check_and_no_fallback_to_cached_success(mac):
    assert tray_update.candidate() == NEW
    mac.failure = "github"
    assert tray_update.candidate() is None
    assert len(mac.asked) == 3 and mac.checker.behind == 1
    denied(mac)


@pytest.mark.parametrize("sha", ["", NEW[:7], NEW.upper(), NEW + "0", NEW + "\n", "g" * 40, "main", OLD, 2, None])
def test_only_full_different_sha(mac, sha):
    mac.latest = sha
    assert tray_update.candidate() is None
    denied(mac, sha)


@pytest.mark.parametrize("behind,ahead", [(0, 0), (-1, 0), (True, 0), (None, 0), (1, None), (1, False), (1, 1)])
def test_positive_non_diverged_compare_required(mac, behind, ahead):
    mac.compare = {"ahead_by": behind, "behind_by": ahead}
    assert tray_update.candidate() is None
    denied(mac)


def test_disabled_and_forks_are_never_offered(mac):
    mac.config = settings.Settings(update_check=False)
    assert tray_update.candidate() is None and not mac.asked
    mac.config = settings.Settings(update_repo="owner/fork")
    assert tray_update.candidate() is None and len(mac.asked) == 2
    mac.config = settings.Settings()
    denied(mac)  # status() now displays the official repo even though the check was for a fork


@pytest.mark.parametrize("url", [URL + ".git/../other", URL + "?x=1", URL + "#branch", URL.replace("https", "http"),
                                 URL.replace("github.com", "github.com.evil"), URL.replace("github", "token@github"),
                                 URL.replace("get2work", "fork"), "file:///tmp/local", "git@github.com:get2work/qwen-proxy"])
def test_never_install_from_other_origins(mac, url):
    mac.info["url"] = url
    assert tray_update.candidate() is None
    denied(mac)


@pytest.mark.parametrize("change", [{"dir_info": {"editable": True}}, {"subdirectory": "src"},
                                    {"vcs_info": {"vcs": "hg", "commit_id": OLD}},
                                    {"vcs_info": {"vcs": "git", "commit_id": OLD[:8]}}])
def test_require_unambiguous_git_record(mac, change):
    mac.info.update(change)
    assert tray_update.candidate() is None
    denied(mac)


@pytest.mark.parametrize("problem", ["windows", "global", "outside", "missing cfg", "system site", "ambiguous cfg",
                                     "no pip", "source", "outside dist", "editable", "wrong version"])
def test_check_only_installs(mac, monkeypatch, problem):
    if problem == "windows":
        mac.runtime.platform = "win32"
    elif problem == "global":
        mac.runtime.base_prefix = mac.runtime.prefix
    elif problem == "outside":
        mac.runtime.executable = str(mac.root.parent / "bin" / "python")
    elif problem == "missing cfg":
        mac.cfg.unlink()
    elif problem in ("system site", "ambiguous cfg"):
        prefix = "include-system-site-packages = false\n" if problem == "ambiguous cfg" else ""
        mac.cfg.write_text(prefix + "include-system-site-packages = true\n", encoding="utf-8")
    elif problem == "no pip":
        mac.pip.unlink()
    elif problem == "source":
        monkeypatch.setattr(tray_update, "__file__", str(mac.root / "src" / "qwen_proxy" / "tray_update.py"))
    elif problem == "outside dist":
        mac.dist_site = mac.root.parent
    elif problem == "editable":
        mac.checker._find = lambda: updates.Installed(mac.version, OLD, "editable", str(mac.root))
        mac.info = {"url": mac.root.as_uri(), "dir_info": {"editable": True}}
    else:
        mac.version = "1.2.3"
    assert tray_update.candidate() is None and len(mac.asked) == 2
    denied(mac)


@pytest.mark.parametrize("change", ["different sha", "other check", "new status", "disabled", "repo", "replaced",
                                    "metadata", "stale", "platform", "stale error", "no check", "no candidate"])
def test_confirmation_revalidates_offer_locally(mac, change):
    if change == "no candidate":
        import asyncio

        asyncio.run(mac.checker.check(mac.config, force=True))
    elif change != "no check":
        assert tray_update.candidate() == NEW
    if change == "other check":
        mac.checker.checked_mono -= 1
    elif change == "new status":
        mac.checker.latest["sha"] = OTHER
    elif change == "disabled":
        mac.config = settings.Settings(update_check=False)
    elif change == "repo":
        mac.config = settings.Settings(update_repo="fork/other")
    elif change == "replaced":
        mac.info["vcs_info"]["commit_id"] = OTHER
    elif change == "metadata":
        mac.info["url"] = URL + "-fork"
    elif change == "stale":
        mac.checker.checked_at -= 301
    elif change == "platform":
        mac.runtime.platform = "linux"
    elif change == "stale error":
        mac.checker.error = SECRET
    before = list(mac.asked)
    denied(mac, OTHER if change == "different sha" else NEW)
    denied(mac)
    assert mac.asked == before


@pytest.mark.parametrize("state", ["external", "starting", "stopping", "error", "stop_failed", "other"])
def test_never_stop_external_or_uncertain(mac, state):
    mac.state = state
    assert tray_update.candidate() == NEW
    denied(mac)


def test_lost_external_health_does_not_mean_free_port(mac):
    mac.state = "stopped"  # Stale status: an external listener still holds the port.
    mac.available.return_value = False
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError, match="port"):
        tray_update.install(mac, NEW)
    mac.available.assert_called_once_with("127.0.0.1", 8090)
    assert mac.events == [("verify", OLD)]


def test_occupied_port_after_owned_shutdown(mac, monkeypatch):
    def stop():
        Mac.stop(mac)
        mac.config = settings.Settings(host="0:0:0:0:0:0:0:1", port=9123)
        mac.available.return_value = False

    monkeypatch.setattr(mac, "stop", stop)
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError, match="port"):
        tray_update.install(mac, NEW)
    mac.available.assert_called_once_with("::1", 9123)
    assert mac.events == [("verify", OLD), "stop"]


@pytest.mark.parametrize("host,port", [("0.0.0.0", 8090), ("example.org", 8090), ("::1%lo0", 8090),
                                       ("localhost", -1), ("localhost", 65536), ("localhost", True)])
def test_invalid_endpoint_never_probed_or_installed(mac, host, port):
    mac.state = "stopped"
    mac.config = settings.Settings(host=host, port=port)
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError):
        tray_update.install(mac, NEW)
    mac.available.assert_not_called()
    assert "pip" not in mac.events


@pytest.mark.parametrize("port", [0, 9123])
def test_stopped_checks_current_fixed_port(mac, port):
    mac.state = "stopped"
    assert tray_update.candidate() == NEW
    mac.config = settings.Settings(host="LOCALHOST", port=port)
    tray_update.install(mac, NEW)
    if port:
        mac.available.assert_called_once_with("127.0.0.1", port)
    else:
        mac.available.assert_not_called()


@pytest.mark.parametrize("change", [{"wireguard": "10.1.0.2/24"}, {"origin": "http://127.0.0.1:8091"},
                                    {"url": None}, {"message": "changed"}])
def test_same_state_snapshot_change_during_preflight(mac, monkeypatch, change):
    origin = "http://127.0.0.1:8090"
    before = ProxyStatus("running", SECRET, origin + "/ui", origin)
    monkeypatch.setattr(mac, "status", lambda: replace(before, **change) if mac.events else before)
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError) as error:
        tray_update.install(mac, NEW)
    assert SECRET not in str(error.value)
    assert mac.events == [("verify", OLD)]
    mac.available.assert_not_called()


@pytest.mark.parametrize("state", ["stop_failed", "running", "external"])
def test_unconfirmed_shutdown(mac, state):
    mac.stop_state = state
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError, match="Stop"):
        tray_update.install(mac, NEW)
    assert mac.events == [("verify", OLD), "stop"]


@pytest.mark.parametrize("failure,after_stop", [
    ("preflight", []),
    ("during stop", [("verify", OLD), "start"]),
    ("pip", ["pip", ("verify", OLD), "start"]),
    ("restart", ["pip", ("verify", OLD), "start"]),
    ("launch", ["pip", ("verify", OLD), "start"]),
    ("timeout", ["pip", (123, 9), ("verify", OLD), "start"]),
    ("still running", ["pip", (123, 9)]),
    ("broken old", ["pip", ("verify", OLD)]),
    ("unchanged", ["pip", ("verify", NEW), ("verify", OLD), "start"]),
    ("wrong commit", ["pip", ("verify", NEW)]),
    ("wrong repo", ["pip", ("verify", NEW)]),
    ("version", ["pip", ("verify", NEW)]),
    ("import", ["pip", ("verify", NEW)]),
])
def test_safe_failure_restarts_only_verified_old_package(mac, failure, after_stop):
    mac.failure = failure
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError) as error:
        tray_update.install(mac, NEW)
    assert SECRET not in str(error.value) and str(error.value)
    assert mac.events == [("verify", OLD)] + (["stop"] if after_stop else []) + after_stop
    mac.events.clear()
    denied(mac)


def test_never_restart_previously_stopped_service(mac):
    mac.state = "stopped"
    mac.failure = "pip"
    assert tray_update.candidate() == NEW
    with pytest.raises(RuntimeError):
        tray_update.install(mac, NEW)
    assert mac.events == [("verify", OLD), "pip"]
