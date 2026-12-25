"""`qwen-proxy accounts ...`: accounts.json through the real command line. No Chrome is started and no port is probed
(fakes for cdp.probe and cdp.launch_chrome), and Qwen Code's device flow runs against code_fakes' server."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from account_fakes import CODE_A, CODE_B, HANGS, ID_A, ID_B, LoginChrome, browser_account, code_account, configure, link
from code_fakes import FakeQwenCode
from fakes import REFUSED
from qwen_proxy import account_changes, accounts, cdp, cli, relogin, warmup
from qwen_proxy.accounts import DEFAULT, BrowserAccount, CodeAccount, Group
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.code import tab
from qwen_proxy.code.auth import AuthUnavailable, CodeAuth


@pytest.fixture(autouse=True)
def chrome(monkeypatch):
    """What the CLI does with Chrome: ``running`` ports answer, launches and opened tabs are only recorded."""
    class Chrome:
        running: set[int] = set()
        launched: list[dict] = []
        tabs: list[int] = []
        busy: set[int] = set()

    fake = Chrome()
    fake.running, fake.launched, fake.tabs, fake.busy = set(), [], [], set()

    async def probe(port=9222):
        return {"Browser": "Chrome"} if port in fake.running else None

    async def launch(*, port, profile, headless, executable, own_session):
        assert own_session                                              # a Ctrl+C while it waits must not end this Chrome
        fake.launched.append({"port": port, "profile": profile, "headless": headless})
        fake.running.add(port)
        return object()

    async def open_tab(port):
        fake.tabs.append(port)

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", launch)
    monkeypatch.setattr(warmup, "_open_qwen_tab", open_tab)
    monkeypatch.setattr(account_changes, "port_free", lambda host, port: port not in fake.busy)
    return fake


def run(*args: str) -> int:
    return cli.main(["accounts", *args])


def test_list_without_accounts_makes_no_file(capsys):
    assert run("list") == 0
    out = capsys.readouterr().out
    assert "default" in out and "no accounts added" in out and not accounts.accounts_path().exists()


def test_add_browser_takes_a_free_port_and_a_new_profile_and_opens_chrome_there(chrome, capsys):
    chrome.busy = {9223}
    assert run("add", "browser", "work") == 0
    assert run("add", "browser", "home") == 0
    work, home = accounts.load().browser
    assert (work.port, home.port) == (9224, 9225)
    assert work.path == accounts.account_dir(work.id) / "browser-profile" and work.path != home.path
    assert chrome.launched == [{"port": a.port, "profile": a.path, "headless": False} for a in (work, home)]
    assert chrome.tabs == [9224, 9225]
    out = capsys.readouterr().out
    assert work.id in out and "against Qwen's terms" in out and "account work" in out


def test_add_browser_can_wait_and_take_a_folder_of_ones_own(chrome, tmp_path, capsys):
    assert run("add", "browser", "work", "--profile", str(tmp_path / "mine"), "--port", "9500", "--no-open") == 0
    [work] = accounts.load().browser
    assert (work.path, work.port, work.custom_path) == (tmp_path / "mine", 9500, True)
    assert chrome.launched == [] and f"accounts login {work.id}" in capsys.readouterr().out
    assert run("login", "work") == 0
    assert chrome.launched == [{"port": 9500, "profile": tmp_path / "mine", "headless": False}]


@pytest.mark.parametrize(("args", "said"), [
    (("browser", "WORK", "--no-open"), "browser account 'work' already has this label"),
    (("browser", "x", "--port", "9222", "--no-open"), "default account's Chrome"),
    (("browser", "x", "--port", "9223", "--no-open"), "port 9223 is already used by work"),
    (("browser", "me@example.com", "--no-open"), "a label has"),
    (("code", "x", "--link", "nobody"), "no browser account"),
])
def test_a_bad_account_is_not_added(args, said, capsys):
    before = configure(browser_account(ID_A, "work", 9223))
    assert run("add", *args) == 1
    assert said in capsys.readouterr().err and accounts.load() == before


def test_add_code_with_a_link(capsys):
    configure(browser_account(ID_A, "work", 9223))
    assert run("add", "code", "code work", "--link", "work") == 0
    [code] = accounts.load().code
    assert code.browser == ID_A and code.path == accounts.account_dir(code.id) / "credentials.json"
    assert not code.path.exists() and f"accounts login {code.id}" in capsys.readouterr().out


def test_add_code_never_takes_over_a_file_that_is_something_else(tmp_path, capsys):
    other = tmp_path / "notes.json"
    other.write_text('{"mine": 1}', encoding="utf-8")
    assert run("add", "code", "x", "--credentials", str(other)) == 1
    assert "would overwrite" in capsys.readouterr().err
    assert other.read_text(encoding="utf-8") == '{"mine": 1}' and not accounts.load()


def test_rename_disable_enable_keep_the_id(capsys):
    configure(browser_account(ID_A, "work", 9223), code_account(CODE_A, "code", ID_A))
    assert run("rename", "work", "office") == 0
    assert run("disable", "office") == 0
    [office] = accounts.load().browser
    assert (office.id, office.label, office.enabled) == (ID_A, "office", False)
    assert run("list") == 0
    assert f"{ID_A}  off  office" in capsys.readouterr().out
    assert run("enable", ID_A) == 0
    assert accounts.load().browser[0].enabled and accounts.load().code[0].browser == ID_A
    assert run("disable", "nobody") == 1 and "no account 'nobody'" in capsys.readouterr().err


def test_a_broken_file_is_an_error_and_is_not_overwritten(capsys):
    configure(browser_account(ID_A, "work", 9223))
    accounts.accounts_path().write_text("{broken", encoding="utf-8")
    for args in (("list",), ("add", "browser", "x", "--no-open"), ("remove", "work")):
        assert run(*args) == 1
        assert "invalid JSON" in capsys.readouterr().err
    assert accounts.accounts_path().read_text(encoding="utf-8") == "{broken"


# -- waiting for the sign-in -------------------------------------------------------------------


@pytest.fixture
async def signing_in(chrome, monkeypatch):
    """Account "work", whose Chrome runs with a chat.qwen.ai tab that nobody is signed in to, in a terminal."""
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    monkeypatch.setattr(warmup, "_LOOK_EVERY", 0.01)
    monkeypatch.setattr(warmup, "_ASK_EVERY", 0.01)
    async with LoginChrome("me") as real:
        tab = real.add_tab("https://chat.qwen.ai/")
        tab.token = None
        chrome.running = {real.port}
        [work] = configure(browser_account(ID_A, "work", real.port)).browser
        yield SimpleNamespace(chrome=real, tab=tab, account=work)


async def test_it_waits_until_qwen_names_the_login_and_opens_no_tab(signing_in, capsys):
    s = signing_in
    waiting = asyncio.create_task(asyncio.to_thread(run, "login", "work"))
    while s.tab.asked < 3:
        assert not waiting.done()
        await asyncio.sleep(0.01)
    s.tab.url = "https://accounts.google.com/signin?continue=https://chat.qwen.ai/"
    await asyncio.sleep(0.1)
    asked, s.tab.token = s.tab.asked, "SECRET-token"
    await asyncio.sleep(0.1)
    assert s.tab.asked <= asked + 1 and not waiting.done()                 # nothing is asked on a page of somebody else
    s.tab.url = "https://chat.qwen.ai/"
    assert await asyncio.wait_for(waiting, 10) == 0
    out = capsys.readouterr()
    assert "Waiting for the sign-in, at most 10 minutes" in out.out and "Qwen confirmed the sign-in of account work" in out.out
    assert "default account has another login" in out.out and "@" not in out.out + out.err and "SECRET" not in out.out + out.err
    assert accounts.known_login(ID_A) and s.chrome.new_tabs == 0


async def test_a_sign_in_with_the_default_accounts_login_is_refused_as_the_server_does(signing_in, capsys):
    signing_in.tab.token = "token"
    accounts.note_default_login("me@example.com")
    assert await asyncio.to_thread(run, "login", "work") == 1
    out = capsys.readouterr()
    assert "same Qwen login as the default account" in out.err and "confirmed" not in out.out and "@" not in out.err
    assert accounts.known_login(ID_A) is None and accounts.load().find("work")


@pytest.mark.parametrize(("token", "says", "why"), [
    (None, None, "nobody is signed in"), ("t", (200, REFUSED), "Qwen says that the sign-in is no longer valid"), ("t", (502, {}), "Qwen did not say who is signed in (HTTP 502)"),
    ("t", HANGS, "Qwen did not say who is signed in (no answer)")])
async def test_without_a_confirmed_sign_in_it_ends_after_a_while_and_says_why(signing_in, monkeypatch, token, says, why, capsys):
    monkeypatch.setattr(warmup, "LOGIN_WAIT", 0.5)
    monkeypatch.setattr(relogin, "_ASK_TIMEOUT", 0.1 if says == HANGS else 15.0)
    signing_in.tab.token, signing_in.tab.says = token, says
    began = time.monotonic()
    assert await asyncio.to_thread(run, "login", "work") == 1 and time.monotonic() - began < 5
    err = capsys.readouterr().err
    assert f"not confirmed: {why}" in err and f"The account is kept; `qwen-proxy accounts login {ID_A}`" in err
    assert signing_in.tab.asked > 1 and accounts.known_login(ID_A) is None and accounts.load().find("work")


async def test_it_does_not_wait_for_a_chrome_that_was_closed(signing_in, chrome):
    chrome.running = set()
    await signing_in.chrome.crash()
    assert (await asyncio.wait_for(warmup.wait_for_login(signing_in.account), 5)).state == "none"


async def test_without_a_terminal_it_does_not_wait(signing_in, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_isatty", lambda: False)
    monkeypatch.setattr(warmup, "LOGIN_WAIT", 0.2)
    assert await asyncio.to_thread(run, "login", "work") == 0
    assert signing_in.tab.asked == 0 and "Waiting" not in capsys.readouterr().out


def test_ctrl_c_ends_the_waiting_and_keeps_the_new_account(monkeypatch, capsys):
    async def interrupted(account):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_isatty", lambda: True)
    monkeypatch.setattr(warmup, "wait_for_login", interrupted)
    try:
        code = run("add", "browser", "work")
    except KeyboardInterrupt:  # would end the whole test run
        code = None
    assert code == 130
    assert "Stopped waiting. The account is kept" in capsys.readouterr().out and accounts.load().find("work")


# -- remove ------------------------------------------------------------------------------------


def chat(chat_id: str, account: str | None) -> ChatRecord:
    return ChatRecord(chat_id, account, None, None, "t", "qwen4-max", 1.0, 1.0)


@pytest.fixture
def used() -> tuple[BrowserAccount, CodeAccount]:
    """A browser account with a profile, a known login and a chat, and a linked, logged-in Qwen Code account."""
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "home", 9224),
                      code_account(CODE_A, "code", ID_A))
    work, code = known.browser[0], known.code[0]
    (work.path / "Default").mkdir(parents=True)
    accounts.check_login(work, "me@example.com")
    code.path.parent.mkdir(parents=True, exist_ok=True)
    code.path.write_text("{}", encoding="utf-8")
    for chat_id, owner in (("00000001", ID_A), ("00000002", ID_B), ("00000003", None)):
        CHATS.add(chat(f"{chat_id}-0000-4000-8000-000000000000", owner))
    return work, code


def owners() -> set[str | None]:
    return {r.account for r in CHATS.records()}


def test_remove_leaves_the_files_and_chats_and_says_so(used, capsys):
    work, code = used
    assert run("remove", "work") == 0
    out = capsys.readouterr().out
    assert [a.id for a in accounts.load()] == [ID_B, CODE_A] and accounts.load().code[0].browser is None
    assert work.path.exists() and str(work.path) in out and "1 chat(s)" in out and "no longer linked" in out
    assert owners() == {ID_A, ID_B, None}
    assert run("remove", "code") == 0
    assert code.path.exists() and str(code.path) in capsys.readouterr().out
    accounts.check_login(accounts.load().find("home"), "me@example.com")   # the removed account no longer holds its login


def test_remove_deletes_only_what_a_flag_names(used, chrome, capsys):
    work, code = used
    chrome.running = {9223}
    assert run("remove", "work", "--delete-profile") == 1
    assert "close it first" in capsys.readouterr().err and accounts.load().find("work") and work.path.exists()
    chrome.running = set()
    assert run("remove", "work", "--delete-profile", "--forget-chats") == 0
    assert not work.path.exists() and owners() == {ID_B, None}
    assert code.path.exists()


def test_a_folder_of_ones_own_is_never_deleted(tmp_path, capsys):
    mine = tmp_path / "mine"
    mine.mkdir()
    configure(BrowserAccount(ID_A, "work", str(mine), 9223, custom_path=True))
    assert run("remove", "work", "--delete-profile") == 1
    assert mine.exists() and accounts.load().find("work") and "folder of your own" in capsys.readouterr().err


def test_only_the_folder_made_for_this_account_is_deleted(used, capsys):
    work, _ = used
    known = accounts.load()
    for profile in ("profiles/mine", f"accounts/{ID_A}/other"):
        moved = replace(work, profile=profile)                          # a hand edit
        (moved.path / "Default").mkdir(parents=True)
        accounts.save(replace(known, browser=(moved, known.browser[1])))
        assert run("remove", "work", "--delete-profile") == 1
        assert str(moved.path) in capsys.readouterr().err
        assert (moved.path / "Default").exists() and (work.path / "Default").exists() and accounts.load().find("work")
        assert accounts.known_login(ID_A)


@pytest.mark.parametrize(("kind", "field", "path", "flag"), [
    ("browser", "profile", "accounts", "--delete-profile"),
    ("code", "credentials", f"accounts/{ID_B}/login.json", "--delete-credentials")])
def test_a_hand_edited_path_never_costs_another_account_its_files(used, kind, field, path, flag, capsys):
    home = accounts.load().find("home")
    (home.path / "Default").mkdir(parents=True)
    accounts.check_login(home, "home@example.com")
    doc = json.loads(accounts.accounts_path().read_text(encoding="utf-8"))
    doc[kind][0][field] = path
    accounts.accounts_path().write_text(json.dumps(doc), encoding="utf-8")
    assert run("remove", doc[kind][0]["label"], flag) == 1
    assert "accounts.json" in capsys.readouterr().err
    assert (home.path / "Default").exists() and accounts.known_login(ID_B) and accounts.known_login(ID_A)


def test_a_profile_that_is_a_link_is_never_deleted_through(used, capsys):
    work, _ = used
    elsewhere = accounts.accounts_path().parent / "elsewhere"
    (elsewhere / "Default").mkdir(parents=True)
    (work.path / "Default").rmdir()
    work.path.rmdir()
    link(work.path, elsewhere)
    assert run("remove", "work", "--delete-profile") == 1
    assert (elsewhere / "Default").exists() and work.path.exists() and accounts.load().find("work")
    assert str(work.path) in capsys.readouterr().err


@pytest.mark.parametrize("custom", [False, True])
def test_credentials_elsewhere_are_never_deleted(used, custom, capsys):
    _, code = used
    known = accounts.load()
    given = "mine.json"
    moved = replace(code, credentials=str(accounts.accounts_path().parent / given) if custom else given, custom_path=custom)
    record = json.dumps({"version": 1, "auth_base": "x", "client_id": "y", "tokens": None})
    moved.path.write_text(record, encoding="utf-8")
    accounts.save(replace(known, code=(moved,)))
    assert run("remove", "code", "--delete-credentials") == 1
    assert str(moved.path) in capsys.readouterr().err and accounts.load().find("code")
    assert moved.path.read_text(encoding="utf-8") == record and code.path.exists()


def test_a_login_never_overwrites_a_file_that_is_something_else(used, monkeypatch, capsys):
    _, code = used
    known = accounts.load()
    moved = replace(code, credentials="notes.json")                     # a hand edit
    moved.path.write_text('{"mine": 1}', encoding="utf-8")
    accounts.save(replace(known, code=(moved,)))

    async def never(*args, **kwargs):
        pytest.fail("started a login")

    monkeypatch.setattr(cli, "_code_run", never)
    assert run("login", "code") == 1
    assert "would overwrite" in capsys.readouterr().err and moved.path.read_text(encoding="utf-8") == '{"mine": 1}'


@pytest.mark.parametrize("given", ["ACCOUN~1/code-cccccccccccc/credentials.json", "elsewhere/mine.json"])
def test_a_login_at_a_hand_edited_path_makes_no_file_there(used, given, monkeypatch, capsys):
    _, code = used
    moved = replace(code, credentials=given)
    accounts.save(replace(accounts.load(), code=(moved,)))
    started = []

    async def sign_in(args, auth, **kwargs):
        started.append(auth.path)
        return 0

    async def whose(self):
        return {"email": ""}

    monkeypatch.setattr(cli, "_code_run", sign_in)
    monkeypatch.setattr(CodeAuth, "userinfo", whose)
    assert run("login", "code") == 1
    said = capsys.readouterr().err
    assert started == [] and not moved.path.parent.exists()
    assert str(moved.path) in said and f"accounts/{code.id}/credentials.json" in said and "accounts.json" in said
    # A login that is there already goes on, and so does a path the person chose.
    moved.path.parent.mkdir(parents=True)
    moved.path.write_text(json.dumps({"version": 1, "auth_base": "x", "client_id": "y", "tokens": None}), encoding="utf-8")
    assert run("login", "code") == 0
    chosen = replace(code, credentials=str(accounts.accounts_path().parent / "chosen.json"), custom_path=True)
    accounts.save(replace(accounts.load(), code=(chosen,)))
    assert run("login", "code") == 0 and started == [moved.path, chosen.path]


# -- groups ------------------------------------------------------------------------------------------


def test_a_group_from_the_command_line(used, capsys):
    assert run("group", "list") == 0 and "no groups" in capsys.readouterr().out
    assert run("group", "add", "office") == 0 and run("group", "add", "rest") == 0
    capsys.readouterr()
    assert run("group", "use", "Office", "home", "work", "code", "HOME") == 0
    assert "group office: browser home, work; code code; projects none" in capsys.readouterr().out
    assert run("group", "use", "office", "work") == 0                    # sets, does not add
    assert "note: the group lacks code, the same Qwen login as work" in capsys.readouterr().out
    assert run("group", "use", "rest", "default") == 0 and run("group", "rest", "rest") == 0
    assert "every project in no group" in capsys.readouterr().out
    office, rest = accounts.load().groups
    assert (office.browser, office.code) == ((ID_A,), ()) and rest.other_projects
    assert (rest.browser, rest.code) == (("default",), ("default",))
    assert run("list") == 0 and "group office: browser work" in capsys.readouterr().out
    assert run("group", "drop", "work") == 0 and accounts.load().groups[0].browser == ()
    assert run("group", "drop", "default") == 0 and accounts.load().groups[1].code == ()
    assert run("group", "rest", "rest", "--off") == 0 and accounts.load().rest is None
    capsys.readouterr()
    assert run("group", "remove", "office") == 0 and "now use the default account" in capsys.readouterr().out
    assert [g.name for g in accounts.load().groups] == ["rest"] and len(list(accounts.load())) == 3


def test_who_makes_a_group_with_two_accounts_learns_that_turns_move(used, capsys, monkeypatch):
    def told(*args: str) -> int:
        assert run("group", *args) == 0
        found = [line for line in capsys.readouterr().out.splitlines() if "meets a limit" in line]
        assert all("QWEN_PROXY_ROTATE 0" in line and "may break Qwen's terms" in line for line in found)
        return len(found)

    assert told("add", "office") == told("use", "office", "work", "code") == 0       # one account
    assert told("use", "office", "work", "home", "code") == 1
    assert told("rest", "office") == told("projects", "office", "app") == told("list") == 0   # not again
    assert run("disable", "home") == 0 and told("use", "office", "work", "home") == 0
    assert run("enable", "home") == 0
    monkeypatch.setenv("QWEN_PROXY_ROTATE", "0")
    assert told("use", "office", "work", "home") == 0


def test_giving_a_group_a_project_says_which_chats_stay_behind(used, capsys):
    for chat_id, owner in (("00000004", ID_B), ("00000005", None), ("00000006", ID_A)):
        record = chat(f"{chat_id}-0000-4000-8000-000000000000", owner)
        record.project = "App"
        CHATS.add(record)
    assert run("group", "add", "office") == 0 and run("group", "projects", "office", "app", "site") == 0
    assert "requests that need the web chat are refused" in capsys.readouterr().out
    assert run("group", "use", "office", "work", "code") == 0
    assert "note: 2 recorded chats of app are on accounts outside the group and stay there" in capsys.readouterr().out
    assert accounts.load().groups[0].projects == ("app", "site")
    assert run("group", "projects", "office") == 0 and accounts.load().groups[0].projects == ()


@pytest.mark.parametrize(("args", "said"), [
    (("use", "nobody", "work"), "no group 'nobody'"), (("use", "office", "work", "nobody"), "no account 'nobody'"),
    (("add", "OFFICE"), "two groups"), (("add", "a/b"), "a name has"), (("use", "rest", "home"), "already in group office"),
    (("projects", "rest", "APP"), "already in group office"), (("drop", "work"), "is in no group"),
    (("drop", "nobody"), "no account 'nobody'"), (("remove", "nobody"), "no group")])
def test_a_bad_group_command_changes_nothing(used, args, said, capsys):
    known = accounts.load()
    accounts.save(replace(known, groups=(Group("office", (ID_B,), projects=("app",)), Group("rest"))))
    before = accounts.load()
    assert run("group", *args) == 1
    assert said in capsys.readouterr().err and accounts.load() == before


def test_a_removed_account_leaves_its_group(used, capsys):
    accounts.save(replace(accounts.load(), groups=(Group("office", (ID_A, ID_B), (CODE_A,)),)))
    assert run("rename", "work", "desk") == 0 and accounts.load().groups[0].browser == (ID_A, ID_B)
    assert run("remove", "desk") == 0
    assert "group office: browser home; code code" in capsys.readouterr().out
    assert accounts.load().groups[0] == Group("office", (ID_B,), (CODE_A,))


def test_the_last_account_takes_the_groups_along(used, capsys):
    accounts.save(replace(accounts.load(), groups=(Group("main", (DEFAULT, ID_A, ID_B), (DEFAULT, CODE_A), other_projects=True),)))
    assert run("remove", "work") == run("remove", "home") == 0 and "gone too" not in capsys.readouterr().out
    assert run("remove", "code") == 0
    out = capsys.readouterr().out
    assert "group main is gone too, as only the default account is left" in out and "now:" not in out
    assert accounts.load() == accounts.Accounts()


def test_remove_says_what_it_could_not_delete(used, monkeypatch, capsys):
    note = accounts.account_dir(ID_A) / "login.json"
    note.unlink(missing_ok=True)
    note.mkdir()

    def locked(target, records):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(CHATS, "_write", locked)
    assert run("remove", "work", "--forget-chats") == 1
    told = capsys.readouterr()
    assert "could not be deleted" in told.out and "the account is removed, but its 1 chat(s) are still in" in told.err
    assert not accounts.load().find("work")


# -- two commands at once ----------------------------------------------------------------------------

# A second `qwen-proxy accounts` process; its save is slow, so that two of them overlap.
_PROCESS = """
import sys, time
from qwen_proxy import account_changes, accounts, cli
account_changes.port_free = lambda host, port: True
save = accounts.save
def slow(known):
    time.sleep(0.5)
    save(known)
accounts.save = slow
print("ready", flush=True)
sys.stdin.readline()
sys.exit(cli.main(["accounts", *sys.argv[1:]]))
"""
_HOLDER = """
import sys, time
from qwen_proxy import accounts
with accounts.changing():
    print("ready", flush=True)
    time.sleep(60)
"""


def start(code: str, *args: str) -> subprocess.Popen:
    """Another process in the test's own HOME, once it is ready."""
    process = subprocess.Popen([sys.executable, "-B", "-c", code, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    line = process.stdout.readline()
    assert line.strip() == "ready", process.communicate(timeout=30)
    return process


def test_two_processes_changing_the_accounts_at_once_lose_nothing():
    configure(browser_account(ID_A, "work", 9223))
    commands = [("add", "browser", "one", "--no-open"), ("add", "browser", "two", "--no-open"), ("rename", "work", "office")]
    running = [start(_PROCESS, *command) for command in commands]
    for process in running:
        process.stdin.write("go\n")
        process.stdin.flush()
    done = [(*process.communicate(timeout=60), process.returncode) for process in running]
    assert [code for *_, code in done] == [0, 0, 0], done
    known = accounts.load()
    assert sorted(a.label for a in known) == ["office", "one", "two"]
    assert sorted(a.port for a in known.browser) == [9223, 9224, 9225]
    folders = {p.name for p in accounts.account_dir(ID_A).parent.iterdir() if p.is_dir()}
    assert folders == {a.id for a in known} - {ID_A}


def test_the_lock_of_a_process_that_died_is_free_and_a_held_one_times_out(monkeypatch, capsys):
    monkeypatch.setattr(accounts, "_LOCK_WAIT", 0.3)
    before = configure(browser_account(ID_A, "work", 9223))
    holder = start(_HOLDER)
    try:
        for args in (("add", "browser", "x", "--no-open"), ("add", "code", "x"), ("rename", "work", "x"), ("disable", "work"),
                     ("enable", "work"), ("remove", "work")):
            assert run(*args) == 1, args
            assert "another `qwen-proxy accounts` command" in capsys.readouterr().err
        assert accounts.load() == before and run("list") == 0           # reading needs no lock
    finally:
        holder.kill()
        holder.communicate(timeout=30)
    monkeypatch.setattr(accounts, "_LOCK_WAIT", 10.0)
    assert run("rename", "work", "office") == 0


def test_nothing_is_locked_while_a_person_signs_in(monkeypatch):
    monkeypatch.setattr(accounts, "_LOCK_WAIT", 0.1)
    asked = []

    async def sign_in(settings, account):
        with accounts.changing():
            asked.append(account.label)
        return 0

    monkeypatch.setattr(warmup, "warmup", sign_in)
    assert run("add", "browser", "work") == run("login", "work") == 0
    assert asked == ["work", "work"]


def test_a_flag_for_the_other_kind_is_refused(used, capsys):
    assert run("remove", "code", "--delete-profile") == 2
    assert run("remove", "work", "--delete-credentials") == 2
    assert len(list(accounts.load())) == 3


# -- Qwen Code logins ---------------------------------------------------------------------------


@pytest.fixture
async def fake(monkeypatch):
    server = FakeQwenCode()
    await server.start()

    async def no_wait(seconds):
        return None

    monkeypatch.setattr(cli, "_code_auth", lambda account: CodeAuth(base=server.url(), path=account.path, sleep=no_wait))
    opened = []

    async def open_in_chrome(url, *, port=None):
        with accounts.changing():                                        # not locked while a person approves it
            opened.append(port)
        return "browser"

    monkeypatch.setattr(tab, "open_in_chrome", open_in_chrome)
    server.opened = opened
    yield server
    await server.close()


async def login(account: CodeAccount, port: int = 0) -> int:
    return await cli._accounts_code_login(argparse.Namespace(action="login", no_browser=False), account, port)


async def test_a_code_login_goes_into_the_accounts_own_file(fake, capsys):
    known = configure(browser_account(ID_A, "work", 9223), code_account(CODE_A, "one", ID_A), code_account(CODE_B, "two"))
    one, two = known.code
    assert await login(one, 9223) == 0
    assert one.path.exists() and not two.path.exists() and not CodeAuth().path.exists()
    assert fake.opened == [9223] and accounts.known_login(CODE_A)
    out = capsys.readouterr()
    assert "SECRET" not in out.out + out.err and "@" not in out.out + out.err
    # The fake signs everybody in as the same person: the second account must not keep that login.
    assert await login(two) == 1
    assert "same Qwen login as one" in capsys.readouterr().err
    assert not two.path.exists() and len(fake.revoked) == 1 and one.path.exists()
    assert CodeAuth(base=fake.url(), path=one.path).load().refresh_token not in fake.revoked


@pytest.mark.parametrize("answer", ["fails", "no email"])
async def test_a_login_nobody_could_check_is_kept_as_unverified(fake, monkeypatch, answer, capsys):
    known = configure(code_account(CODE_A, "one"))
    [one] = known.code
    real, calls = CodeAuth.userinfo, []

    async def userinfo(self):
        calls.append(1)
        if len(calls) == 1:                                              # the plan check of the login itself
            return await real(self)
        if answer == "fails":
            raise AuthUnavailable("userinfo: auth.qwen.ai answered HTTP 503", status=503)
        return {"member_type": "pro"}

    monkeypatch.setattr(CodeAuth, "userinfo", userinfo)
    accounts.check_login(one, "earlier@example.com")                     # an older login was checked: not this one
    assert await login(one) == 0
    assert "not checked" in capsys.readouterr().err and one.path.exists() and not accounts.verified(CODE_A)
    monkeypatch.setattr(CodeAuth, "load", lambda self, **kw: SimpleNamespace(member_type="pro", expires_at=2e9))
    assert run("list") == 0
    assert "logged in, unverified" in capsys.readouterr().out
    accounts.check_login(one, "earlier@example.com")
    assert run("list") == 0
    assert "unverified" not in capsys.readouterr().out


async def test_delete_credentials_revokes_and_deletes_the_accounts_own_file(fake, capsys):
    configure(code_account(CODE_A, "one"))
    [one] = accounts.load().code
    credentials = fake.log_in(CodeAuth(base=fake.url(), path=one.path))
    assert await asyncio.to_thread(run, "remove", "one", "--delete-credentials") == 0
    assert not one.path.exists() and fake.revoked == [credentials.refresh_token] and not accounts.load()


def test_login_uses_the_linked_accounts_chrome_or_none_of_the_proxys(monkeypatch):
    configure(browser_account(ID_A, "work", 9223), code_account(CODE_A, "one", ID_A), code_account(CODE_B, "two"))
    ports = []

    async def record(args, account, port):
        ports.append((account.id, port, args.no_browser))
        return 0

    monkeypatch.setattr(cli, "_accounts_code_login", record)
    assert run("login", "one") == run("login", "two", "--no-browser") == 0
    assert ports == [(CODE_A, 9223, False), (CODE_B, 0, True)]           # 0: never the default account's Chrome


async def test_port_0_never_opens_a_chrome_of_the_proxy(monkeypatch):
    seen = []

    async def new_window(url, port):
        seen.append(port)
        return True

    monkeypatch.setattr(tab, "_new_window", new_window)
    monkeypatch.setattr(tab.webbrowser, "open", lambda url, *a, **k: True)
    assert await tab.open_in_chrome("https://chat.qwen.ai/authorize?user_code=ABCD-1234", port=0) == "browser"
    assert seen == []
