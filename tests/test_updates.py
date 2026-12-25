"""The update checker (updates.py): what is installed (pip's git commit, an editable checkout, unknown), behind / up to
date / GitHub errors, QWEN_PROXY_UPDATE_CHECK=off making no request, the 12 h cache, and where it shows (CLI,
/health, the dashboard). GitHub is always a fake."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import sys

import pytest

from qwen_proxy import cli, updates
from qwen_proxy.settings import Settings, load_settings, set_settings
from qwen_proxy.updates import CHECK_EVERY, Installed, UpdateState, git_head, installed, parse_repo
from test_dashboard_api import fresh_state, serve, token_of  # noqa: F401  (autouse fixture)

MINE = "a" * 40
LATEST = "b" * 40
COMMITS = "https://api.github.com/repos/get2work/qwen-proxy/commits/main"
COMPARE = f"https://api.github.com/repos/get2work/qwen-proxy/compare/{MINE}...{LATEST}"


class GitHub:
    def __init__(self, routes: dict | None = None) -> None:
        self.routes = routes if routes is not None else {
            COMMITS: (200, {"sha": LATEST, "commit": {"message": "Add usage\n\nlong text",
                                                      "committer": {"date": "2026-12-17T12:00:00Z"}}}),
            COMPARE: (200, {"ahead_by": 3, "behind_by": 0, "status": "behind"}),
        }
        self.asked: list[str] = []

    async def __call__(self, url: str):
        self.asked.append(url)
        answer = self.routes.get(url, (404, {"message": "Not Found"}))
        if isinstance(answer, BaseException):
            raise answer
        return answer


def state(github: GitHub, *, commit: str | None = MINE, clock=None) -> UpdateState:
    found = Installed("0.1.0", commit, "git" if commit else "unknown")
    kwargs = {"clock": clock} if clock else {}
    return UpdateState(fetch=github, find=lambda: found, **kwargs)


class Dist:
    def __init__(self, direct_url: dict | None, version: str = "0.1.0") -> None:
        self.version = version
        self._text = None if direct_url is None else json.dumps(direct_url)

    def read_text(self, name: str):
        assert name == "direct_url.json"
        return self._text


def make_git(folder, sha: str, *, packed: bool = False):
    git = folder / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    if packed:
        (git / "packed-refs").write_text(f"# pack-refs\n{sha} refs/heads/main\n", encoding="utf-8")
    else:
        (git / "refs" / "heads" / "main").write_text(sha + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# What is installed


def test_a_git_install_reports_pips_commit(tmp_path):
    dist = Dist({"url": "https://github.com/get2work/qwen-proxy.git",
                 "vcs_info": {"vcs": "git", "commit_id": MINE, "requested_revision": "main"}})
    found = installed(package_dir=tmp_path, dist=dist)
    assert found == Installed("0.1.0", MINE, "git", "https://github.com/get2work/qwen-proxy.git")
    assert found.as_dict()["short"] == "aaaaaaa"


@pytest.mark.parametrize("packed", [False, True])
def test_an_editable_install_reports_the_checkouts_head(tmp_path, packed):
    checkout = tmp_path / "qwen proxy"
    checkout.mkdir()
    make_git(checkout, MINE, packed=packed)
    url = checkout.resolve().as_uri()
    found = installed(package_dir=tmp_path / "elsewhere", dist=Dist({"url": url, "dir_info": {"editable": True}}))
    assert (found.commit, found.kind) == (MINE, "editable")


def test_a_source_checkout_without_pip_record(tmp_path):
    make_git(tmp_path, MINE)
    package = tmp_path / "src" / "qwen_proxy"
    package.mkdir(parents=True)
    assert installed(package_dir=package, dist=Dist(None)) == Installed("0.1.0", MINE, "source", str(package))
    assert git_head(package) == MINE


def test_unknown_and_plain_package_installs(tmp_path, monkeypatch):
    # An unborn branch stops git_head from finding the checkout when tmp_path is inside it.
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert installed(package_dir=tmp_path, dist=Dist(None)) == Installed("0.1.0", None, "package", None)
    monkeypatch.setattr(updates.metadata, "distribution",
                        lambda name: (_ for _ in ()).throw(updates.metadata.PackageNotFoundError(name)))
    found = installed(package_dir=tmp_path)
    assert found.commit is None and found.kind == "unknown" and found.version == updates.__version__


def test_parse_repo():
    for value in ("https://github.com/get2work/qwen-proxy", "https://github.com/get2work/qwen-proxy.git/",
                  "get2work/qwen-proxy", " http://GitHub.com/get2work/qwen-proxy "):
        assert parse_repo(value) == "get2work/qwen-proxy"
    for bad in ("https://gitlab.com/a/b", "a", "a/b/c", "https://github.com/a/b?x=1", "../b", "https://u@github.com/a/b"):
        with pytest.raises(ValueError):
            parse_repo(bad)


# ---------------------------------------------------------------------------
# Checking


async def test_behind_reports_the_count_and_the_latest_commit():
    github = GitHub()
    checker = state(github)
    status = await checker.check(Settings())
    assert github.asked == [COMMITS, COMPARE]
    assert status["behind"] == 3 and status["ahead"] == 0 and status["error"] is None
    assert status["latest"] == {"sha": LATEST, "short": "bbbbbbb", "date": "2026-12-17T12:00:00Z", "message": "Add usage"}
    assert status["installed"]["short"] == "aaaaaaa" and status["checked_at"]
    assert status["command"] == ('python -m pip install --force-reinstall --no-deps '
                                 '"qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"')
    assert "3 commits behind" in checker.summary()


async def test_compare_uses_the_checked_commit_even_if_main_moves():
    # The checked commit is older than ours, but main has since moved ahead.
    repo = "https://api.github.com/repos/me/fork"
    older = "c" * 40
    pinned = f"{repo}/compare/{MINE}...{older}"
    github = GitHub({
        f"{repo}/commits/main": (200, {"sha": older}),
        pinned: (200, {"ahead_by": 0, "behind_by": 1}),
        f"{repo}/compare/{MINE}...main": (200, {"ahead_by": 2, "behind_by": 0}),
    })
    status = await state(github).check(Settings(update_repo="me/fork"))
    assert status["error"] is None and status["latest"]["sha"] == older
    assert (status["behind"], status["ahead"]) == (0, 1)
    assert github.asked == [f"{repo}/commits/main", pinned]


@pytest.mark.parametrize("sha", [None, 123, "main", LATEST[:7], "g" * 40, LATEST.upper(), MINE + "0", LATEST + "\n"])
async def test_invalid_latest_sha_is_never_published_or_compared(sha):
    github = GitHub({COMMITS: (200, {"sha": sha})})
    status = await state(github).check(Settings())
    assert github.asked == [COMMITS]
    assert status["error"] and status["latest"] is None
    assert status["behind"] is None and status["ahead"] is None


async def test_up_to_date_needs_no_compare():
    github = GitHub()
    checker = state(github, commit=LATEST)
    status = await checker.check(Settings())
    assert status["behind"] == 0 and github.asked == [COMMITS] and checker.summary() == "up to date with main"


async def test_an_unknown_install_shows_the_latest_only():
    github = GitHub()
    status = await state(github, commit=None).check(Settings())
    assert status["behind"] is None and status["latest"]["short"] == "bbbbbbb" and github.asked == [COMMITS]


@pytest.mark.parametrize("answer, said", [
    ((403, {"message": "API rate limit exceeded"}), "rate limit"),
    ((429, None), "rate limit"),
    ((500, {"message": "boom"}), "HTTP 500: boom"),
    ((200, {"sha": "main"}), "invalid commit SHA"),
    (asyncio.TimeoutError(), "could not reach GitHub"),
    (OSError("offline"), "could not reach GitHub: OSError: offline"),
])
async def test_github_errors_are_reported_quietly_and_keep_the_last_answer(answer, said, caplog):
    caplog.set_level(logging.DEBUG, logger="qwen_proxy.updates")
    github = GitHub()
    checker = state(github)
    await checker.check(Settings())
    github.routes[COMMITS] = answer
    status = await checker.check(Settings(), force=True)
    assert said in status["error"] and status["behind"] == 3 and status["latest"]["short"] == "bbbbbbb"
    assert all(r.levelno <= logging.DEBUG for r in caplog.records)


async def test_a_commit_github_does_not_know():
    github = GitHub()
    del github.routes[COMPARE]
    status = await state(github).check(Settings())
    assert status["behind"] is None and "does not know the installed commit" in status["error"]


async def test_off_makes_no_request_at_all():
    github = GitHub()
    checker = state(github)
    status = await checker.check(Settings(update_check=False), force=True)
    assert github.asked == [] and status["enabled"] is False and status["error"] is None
    set_settings(Settings(update_check=False))
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(checker.watch(), 0.2)
    assert github.asked == []


async def test_results_are_cached_for_12_hours():
    now = [100.0]
    github = GitHub()
    checker = state(github, clock=lambda: now[0])
    await checker.check(Settings())
    await checker.check(Settings())
    now[0] += CHECK_EVERY - 1
    await checker.check(Settings())
    assert len(github.asked) == 2
    now[0] += 1
    await checker.check(Settings())
    assert len(github.asked) == 4
    await checker.check(Settings(), force=True)
    assert len(github.asked) == 6


async def test_watch_checks_at_start_and_logs_one_info_line_when_behind(caplog):
    caplog.set_level(logging.INFO, logger="qwen_proxy.updates")
    github = GitHub()
    checker = state(github)
    set_settings(Settings())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(checker.watch(), 0.2)
    [line] = [r for r in caplog.records if r.levelno == logging.INFO]
    assert "3 commits behind" in line.getMessage() and "pip install --force-reinstall" in line.getMessage()
    assert github.asked == [COMMITS, COMPARE]


async def test_a_running_server_keeps_the_version_it_started_with():
    found = [Installed("0.1.0", MINE, "git")]
    checker = UpdateState(fetch=GitHub(), find=lambda: found[-1])
    set_settings(Settings(update_check=False))
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(checker.watch(), 0.05)
    found.append(Installed("0.1.0", LATEST, "git"))                       # pip replaced the files meanwhile
    assert checker.status()["installed"]["commit"] == MINE


async def test_the_repo_setting_is_used(monkeypatch):
    github = GitHub({"https://api.github.com/repos/me/fork/commits/main": (200, {"sha": MINE})})
    status = await state(github).check(Settings(update_repo="https://github.com/me/fork"))
    assert status["behind"] == 0 and status["command"].endswith('git+https://github.com/me/fork.git"')


def test_the_settings():
    settings = load_settings({"QWEN_PROXY_UPDATE_CHECK": "off"})
    assert settings.update_check is False and Settings().update_check is True
    assert Settings().update_repo == "https://github.com/get2work/qwen-proxy"
    with pytest.raises(Exception, match="QWEN_PROXY_UPDATE_REPO"):
        from qwen_proxy.settings import SPECS_BY_KEY, check_value

        check_value(SPECS_BY_KEY["QWEN_PROXY_UPDATE_REPO"], "https://evil.example/x")


# ---------------------------------------------------------------------------
# Where it shows


@pytest.fixture
def github(monkeypatch):
    fake = GitHub()
    monkeypatch.setattr(updates.UPDATES, "_fetch", fake)
    monkeypatch.setattr(updates.UPDATES, "_find", lambda: Installed("0.1.0", MINE, "git"))
    return fake


def test_cli_update_prints_the_status_and_a_line_to_copy(github, capsys, monkeypatch):
    monkeypatch.setattr(sys, "executable", "/opt/qwen/bin/python" if sys.platform != "win32" else r"C:\qwen\Scripts\python.exe")
    assert cli.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "commit aaaaaaa (git)" in out and "3 commits behind" in out and "Add usage" in out
    assert "Nothing was installed" in out and "ensurepip" not in out
    assert out.splitlines()[-1] == (f'{sys.executable} -m pip install --force-reinstall --no-deps '
                                    '"qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"')
    assert cli.main(["update"]) == 0 and len(github.asked) == 2  # cached in this process
    assert cli.main(["update", "--check"]) == 0 and len(github.asked) == 4


def test_cli_update_without_pip_says_how_to_get_it(github, capsys, monkeypatch):
    from importlib import util

    real = util.find_spec
    monkeypatch.setattr(util, "find_spec", lambda name, *more: None if name == "pip" else real(name, *more))
    assert cli.main(["update"]) == 0
    first, second = capsys.readouterr().out.splitlines()[-2:]
    assert first == f"{updates.python_here()} -m ensurepip" and " -m pip install " in second


def test_the_path_of_this_python_is_quoted_for_the_shell(monkeypatch):
    for platform, path, shown in (
            ("darwin", "/Users/me/.venvs/qwen-proxy/bin/python", "/Users/me/.venvs/qwen-proxy/bin/python"),
            ("darwin", "/Users/me/my env/bin/python3", "'/Users/me/my env/bin/python3'"),
            ("win32", r"C:\Users\J\u00fcrgen\venv\Scripts\python.exe", r"C:\Users\J\u00fcrgen\venv\Scripts\python.exe"),
            ("win32", r"C:\Program Files\Python\python.exe", r"& 'C:\Program Files\Python\python.exe'"),
            ("win32", "C:\\O'Brien\\O\u2019Brien\\python.exe", "& 'C:\\O''Brien\\O\u2019\u2019Brien\\python.exe'")):
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(sys, "executable", path)
        assert updates.python_here() == shown


def test_the_shell_of_this_system_runs_the_line(tmp_path, monkeypatch):
    windows = sys.platform == "win32"
    shell = shutil.which("powershell" if windows else "sh")
    if shell is None:
        pytest.skip("no shell")
    python = tmp_path / "O'Brien's own $HOME" / ("python.cmd" if windows else "python")
    python.parent.mkdir()
    python.write_text("@echo ran %*\n" if windows else '#!/bin/sh\necho ran "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    line = updates.update_command("get2work/qwen-proxy", updates.python_here())
    done = subprocess.run([shell, *(["-NoProfile", "-Command"] if windows else ["-c"]), line], capture_output=True, text=True, timeout=60)
    said = done.stdout.replace('"', "").strip()
    assert said == ("ran -m pip install --force-reinstall --no-deps qwen-proxy[mcp] @ git+https://github.com/get2work/qwen-proxy.git"), done


def test_cli_update_off_asks_nothing(github, capsys, monkeypatch):
    monkeypatch.setenv("QWEN_PROXY_UPDATE_CHECK", "off")
    assert cli.main(["update", "--check"]) == 0
    assert "is off" in capsys.readouterr().out and github.asked == []


def test_health_and_dashboard(github):
    with serve(Settings()) as http:
        assert http.get("/health").json()["update"]["behind"] is None and github.asked == []
        assert http.get("/ui/api/update").json()["latest"] is None and github.asked == []
        assert http.post("/ui/api/update/check", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 403
        checked = http.post("/ui/api/update/check", headers=token_of(http), json={})
        assert checked.status_code == 200 and checked.json()["behind"] == 3 and len(github.asked) == 2
        again = http.post("/ui/api/update/check", headers=token_of(http), json={})
        assert again.json()["behind"] == 3 and len(github.asked) == 2  # forced checks: at most every 30 s
        health = http.get("/health").json()["update"]
        status = http.get("/ui/api/status").json()
    assert health["behind"] == 3 and health["command"].startswith("python -m pip install")  # no path here
    [row] = [r for r in status["doctor"] if r["id"] == "update"]
    assert row["state"] == "warn" and "3 commits behind" in row["detail"] and row["fix"] == health["command"]
