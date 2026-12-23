"""accounts.json (accounts.py): what is stored, what is refused, and which Qwen login an account is."""

from __future__ import annotations

import json
import logging
import os
import re
import stat

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, browser_account, code_account, configure, link
from qwen_proxy import accounts
from qwen_proxy.accounts import Accounts
from qwen_proxy.errors import (
    AccountDisabled,
    AccountsUnreadable,
    ConfigError,
    UnknownAccount,
    WrongLogin,
)
from qwen_proxy.settings import Settings, config_dir, set_settings


def write(doc) -> None:
    path = accounts.accounts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")


def browser(**changes) -> dict:
    return {"id": ID_A, "label": "work", "profile": "profiles/a", "port": 9223} | changes


def code(**changes) -> dict:
    return {"id": CODE_A, "label": "code work", "credentials": "logins/c.json"} | changes


def test_no_file_means_no_accounts():
    assert not accounts.load() and accounts.configured() is False and not accounts.accounts_path().exists()


def test_what_is_saved_comes_back_and_only_its_owner_can_read_it():
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "Home 2", 9224, enabled=False),
                      code_account(CODE_A, "code work", ID_A))
    assert accounts.load() == known and accounts.configured()
    assert accounts.accounts_path() == config_dir() / "accounts.json"
    if os.name == "posix":
        assert stat.S_IMODE(accounts.accounts_path().stat().st_mode) == 0o600
    assert list(accounts.accounts_path().parent.glob(".accounts.json.*")) == []      # no temp file left
    assert known.find("WORK").id == ID_A and known.find(ID_B).label == "Home 2" and known.find("nobody") is None


def test_ids_are_generated_and_never_look_like_todays_identities():
    made = {accounts.new_id(accounts.BROWSER) for _ in range(50)}
    assert len(made) == 50 and all(accounts.is_account_id(i) for i in made)
    assert not any(accounts.is_account_id(i) for i in (None, "f" * 64, "default", "browser-../../x", 5))


def test_a_changed_file_is_read_again():
    configure(browser_account(ID_A, "work", 9223))
    assert accounts.load().find("work")
    write({"version": 1, "browser": [browser(label="renamed")]})
    assert accounts.load().find("renamed") and not accounts.load().find("work")


@pytest.mark.parametrize(("doc", "said"), [
    ("{not json", "invalid JSON"),
    ([], "version"),
    ({"version": 2}, "version"),
    ({"version": 1, "tokens": []}, "unknown field 'tokens'"),
    ({"version": 1, "browser": {}}, "must be a list"),
    ({"version": 1, "browser": ["x"]}, "must be an object"),
    ({"version": 1, "browser": [{"id": ID_A}]}, "label is missing"),
    ({"version": 1, "browser": [browser(port="9223")]}, "port must be a number"),
    ({"version": 1, "browser": [browser(port=True)]}, "port must be a number"),
    ({"version": 1, "browser": [browser(enabled="yes")]}, "enabled must be true or false"),
    ({"version": 1, "browser": [browser(password="hunter2-secret")]}, "unknown field 'password'"),
    ({"version": 1, "browser": [browser(id="../../evil")]}, "bad id"),
    ({"version": 1, "browser": [browser(id=CODE_A)]}, "bad id"),
    ({"version": 1, "browser": [browser(label="me@example.com")]}, "a label has"),
    ({"version": 1, "browser": [browser(label="Default")]}, "a label has"),
    ({"version": 1, "browser": [browser(label=ID_B)]}, "a label has"),
    ({"version": 1, "browser": [browser(port=9222)]}, "default account's Chrome"),
    ({"version": 1, "browser": [browser(port=80)]}, "from 1024"),
    ({"version": 1, "browser": [browser(profile="../elsewhere")]}, "outside"),
    ({"version": 1, "browser": [browser(profile=".")]}, "outside"),
    ({"version": 1, "browser": [browser(profile="a\0b")]}, "not a path"),
    ({"version": 1, "browser": [browser(profile="relative", custom_path=True)]}, "full path"),
    ({"version": 1, "browser": [browser(), browser(label="x", port=9224, profile="p2")]}, "used twice"),
    ({"version": 1, "browser": [browser(), browser(id=ID_B, label="WORK", port=9224, profile="p2")]}, "this label"),
    ({"version": 1, "browser": [browser()], "code": [code(label="work")]}, "this label"),
    ({"version": 1, "browser": [browser(), browser(id=ID_B, label="x", profile="p2")]}, "port 9223 is already used"),
    ({"version": 1, "browser": [browser(), browser(id=ID_B, label="x", port=9224, profile="profiles/b/../a")]},
     "already used by work"),
    ({"version": 1, "code": [code(), code(id=CODE_B, label="x")]}, "already used by code work"),
    ({"version": 1, "code": [code(browser=ID_B)]}, "no browser account"),
    ({"version": 1, "code": [code(credentials="code_credentials.json")]}, "default Qwen Code login"),
    ({"version": 1, "code": [code(credentials="config.env")]}, "a file of qwen-proxy"),
    ({"version": 1, "code": [code(credentials="accounts.json.lock")]}, "a file of qwen-proxy"),
    # The folders of the accounts: all of them, another one's, a removed one's, and its own files in its own.
    ({"version": 1, "browser": [browser(profile="accounts")]}, "every account"),
    ({"version": 1, "browser": [browser(profile=f"accounts/{ID_B}")]}, "another account's folder"),
    ({"version": 1, "browser": [browser(profile=f"accounts/{ID_B}/browser-profile/Default")]}, "another account's folder"),
    ({"version": 1, "browser": [browser(profile=f"ACCOUNTS/{ID_B}/browser-profile")]}, "another account's folder"),
    ({"version": 1, "browser": [browser(profile=f"accounts/{ID_A}")]}, "its own files"),
    ({"version": 1, "code": [code(credentials=f"accounts/{ID_A}/login.json")]}, "another account's folder"),
    ({"version": 1, "code": [code(credentials=f"accounts/{CODE_A}/login.json")]}, "its own files"),
    # One path inside another.
    ({"version": 1, "browser": [browser(), browser(id=ID_B, label="x", port=9224, profile="profiles/a/Default")]}, "overlaps"),
    ({"version": 1, "browser": [browser(profile="profiles/a/b"), browser(id=ID_B, label="x", port=9224, profile="profiles")]},
     "overlaps"),
    ({"version": 1, "browser": [browser()], "code": [code(credentials="profiles/a/login.json")]}, "overlaps"),
])
def test_a_bad_file_is_refused_as_a_whole_and_left_alone(doc, said):
    write(doc)
    before = accounts.accounts_path().read_bytes()
    with pytest.raises(ConfigError, match=re.escape(said)) as caught:
        accounts.load()
    assert "accounts.json" in str(caught.value) and "hunter2" not in str(caught.value)
    assert accounts.configured() is False                     # the default account goes on
    assert accounts.accounts_path().read_bytes() == before


@pytest.mark.parametrize("chosen", ["", "accounts", f"accounts/{ID_B}/browser-profile"])
def test_a_chosen_path_cannot_reach_the_accounts_folders_either(chosen):
    write({"version": 1, "browser": [browser(profile=str(config_dir() / chosen), custom_path=True)]})
    with pytest.raises(ConfigError, match="every account|another account's folder"):
        accounts.load()


def test_an_accounts_folder_that_is_a_link_to_another_one_is_refused():
    configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "home", 9224))
    accounts.account_dir(ID_B).mkdir(parents=True)
    link(accounts.account_dir(ID_A), accounts.account_dir(ID_B))
    accounts._cache = None
    with pytest.raises(ConfigError, match="link"):
        accounts.load()


def test_a_bad_file_is_logged_once(caplog):
    write("{")
    with caplog.at_level(logging.ERROR, logger="qwen_proxy.accounts"):
        assert [accounts.configured() for _ in range(3)] == [False] * 3
    assert len([m for m in caplog.messages if "added accounts are off" in m]) == 1


def test_a_path_outside_the_config_folder_must_have_been_chosen(tmp_path):
    outside = str(tmp_path / "elsewhere")
    with pytest.raises(ConfigError, match="outside"):
        accounts.save(Accounts((browser_account(ID_A, "work", 9223).__class__(ID_A, "work", outside, 9223),)))
    assert not accounts.accounts_path().exists()              # nothing was written
    chosen = browser_account(ID_A, "work", 9223).__class__(ID_A, "work", outside, 9223, custom_path=True)
    accounts.save(Accounts((chosen,)))
    assert accounts.load().find("work").path == tmp_path / "elsewhere"


def test_the_default_accounts_profile_and_qwen_codes_own_login_are_never_shared(tmp_path, isolated_home):
    set_settings(Settings(browser_profile=tmp_path / "mine"))
    make = browser_account(ID_A, "x", 9223).__class__
    with pytest.raises(ConfigError, match="default account's profile"):
        accounts.save(Accounts((make(ID_A, "work", str(tmp_path / "mine"), 9223, custom_path=True),)))
    theirs = isolated_home / ".qwen" / "subscription_credentials.json"
    with pytest.raises(ConfigError, match="Qwen Code's own login"):
        accounts.save(Accounts(code=(code_account(CODE_A, "x").__class__(CODE_A, "x", str(theirs), custom_path=True),)))


def test_enabled_says_why_an_account_cannot_be_used():
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "off", 9224, enabled=False))
    assert known.enabled(" Work ").id == ID_A
    with pytest.raises(UnknownAccount, match="nobody"):
        known.enabled("nobody")
    with pytest.raises(AccountDisabled, match="accounts enable"):
        known.enabled("off")


# -- whose login --------------------------------------------------------------------------------


@pytest.fixture
def two():
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "home", 9224),
                      code_account(CODE_A, "code work", ID_A), code_account(CODE_B, "code home"))
    return {a.id: a for a in known}


def test_the_first_login_stays_the_accounts_login(two):
    assert accounts.known_login(ID_A) is None
    accounts.check_login(two[ID_A], "Someone@Example.com")
    accounts.check_login(two[ID_A], " someone@example.COM ")
    with pytest.raises(WrongLogin, match="different Qwen login") as caught:
        accounts.check_login(two[ID_A], "other@example.com")
    assert "@" not in caught.value.message
    kept = (accounts.account_dir(ID_A) / "login.json").read_text(encoding="utf-8")
    assert "someone" not in kept.lower() and accounts.known_login(ID_A) in kept
    accounts.check_login(two[ID_A], "someone@example.com")    # the refused login changed nothing


def test_two_accounts_never_share_a_login(two):
    accounts.check_login(two[ID_A], "one@example.com")
    with pytest.raises(WrongLogin, match="same Qwen login as work"):
        accounts.check_login(two[ID_B], "one@example.com")
    assert accounts.known_login(ID_B) is None                 # it can still get its own
    accounts.check_login(two[ID_B], "two@example.com")


def test_the_default_accounts_login_is_taken_too_but_may_change(two):
    accounts.note_default_login("main@example.com")
    with pytest.raises(WrongLogin, match="the default account"):
        accounts.check_login(two[ID_A], "main@example.com")
    version = accounts.logins_version()
    accounts.note_default_login("main@example.com")
    assert accounts.logins_version() == version
    accounts.note_default_login("new@example.com")
    assert accounts.logins_version() != version               # the added accounts are compared again
    accounts.check_login(two[ID_A], "main@example.com")


def test_a_code_login_must_match_its_linked_browser_account_and_no_other_code_account(two):
    accounts.check_login(two[ID_A], "one@example.com")
    with pytest.raises(WrongLogin, match="linked browser account"):
        accounts.check_login(two[CODE_A], "two@example.com")
    accounts.check_login(two[CODE_A], "one@example.com")      # the same person, on the other route
    with pytest.raises(WrongLogin, match="same Qwen login as code work"):
        accounts.check_login(two[CODE_B], "one@example.com")


def test_a_code_login_seen_first_is_compared_when_its_browser_account_signs_in(two):
    accounts.check_login(two[CODE_A], "one@example.com")
    with pytest.raises(WrongLogin, match="linked Qwen Code account code work") as caught:
        accounts.check_login(two[ID_A], "two@example.com")
    assert "@" not in caught.value.message and accounts.known_login(ID_A) is None
    accounts.check_login(two[ID_A], "one@example.com")


def test_a_code_login_is_refused_while_its_linked_accounts_record_is_damaged(two):
    accounts.check_login(two[ID_A], "one@example.com")
    (accounts.account_dir(ID_A) / "login.json").write_text("{}", encoding="utf-8")
    with pytest.raises(WrongLogin, match="cannot be compared"):
        accounts.check_login(two[CODE_A], "two@example.com")


def test_a_new_login_is_unverified_until_it_was_checked_and_forgets_nothing(two):
    assert not accounts.verified(CODE_A)
    accounts.mark_unverified(CODE_A)
    assert not accounts.verified(CODE_A) and accounts.known_login(CODE_A) is None
    accounts.check_login(two[CODE_A], "one@example.com")
    assert accounts.verified(CODE_A)
    accounts.mark_unverified(CODE_A)
    assert not accounts.verified(CODE_A)
    with pytest.raises(WrongLogin):                           # still the login it had
        accounts.check_login(two[CODE_A], "two@example.com")
    assert not accounts.verified(CODE_A)
    accounts.check_login(two[CODE_A], "one@example.com")
    assert accounts.verified(CODE_A)


def test_two_processes_cannot_check_logins_at_once(two, monkeypatch):
    monkeypatch.setattr(accounts, "_LOGINS_WAIT", 0.05)
    with accounts._logins_locked():
        with pytest.raises(AccountsUnreadable, match="another qwen-proxy"):
            accounts.check_login(two[ID_A], "one@example.com")
        accounts.note_default_login("main@example.com")       # the default account goes on
    accounts.check_login(two[ID_A], "one@example.com")


def test_a_damaged_login_record_is_not_replaced_by_whoever_comes_next(two):
    accounts.check_login(two[ID_A], "one@example.com")
    (accounts.account_dir(ID_A) / "login.json").write_text("{}", encoding="utf-8")
    with pytest.raises(WrongLogin, match="cannot be checked"):
        accounts.check_login(two[ID_A], "two@example.com")
    accounts.check_login(two[ID_B], "two@example.com")        # the other account works on


def test_no_login_is_accepted_while_the_file_is_broken(two):
    write("{")
    with pytest.raises(AccountsUnreadable):
        accounts.check_login(two[ID_A], "one@example.com")
    assert accounts.known_login(ID_A) is None
