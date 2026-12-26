"""`qwen-proxy chats list | prune | forget`: only recorded chats of the current login are ever deleted."""

from __future__ import annotations

import json
import time

import pytest

from fakes import FAKE_OWNER, FakeTransport
from qwen_proxy import apikey, cli
from qwen_proxy.apikey import account_id
from qwen_proxy.chat_log import chats_path
from test_integration_chat import jwt

DAY = 86400.0
BATCH = ("POST", "/api/v2/chats/batch_delete")
OK = {"success": True, "data": {"status": True}}
# Real Qwen chat ids are UUIDs, and only those are ever deleted; OLD1/OLD2 share the start "01d0".
OLD1 = "01d00001-0000-4000-8000-000000000000"
OLD2 = "01d00002-0000-4000-8000-000000000000"
FRESH = "f2e50000-0000-4000-8000-000000000000"
OTHER = "07e40000-0000-4000-8000-000000000000"
IN_APP = "1a990000-0000-4000-8000-000000000000"


def nth(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def seed(*chats: dict) -> None:
    now = time.time()
    items = [{
        "id": c["id"], "account": c.get("account"), "project_id": c.get("project_id"), "project": c.get("project"),
        "title": c.get("title", f"title of {c['id']}"), "model": "qwen4-max",
        "created": now - c["age"] - 60, "last_used": now - c["age"], "owner": c.get("owner", FAKE_OWNER),
    } for c in chats]
    path = chats_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "chats": items}), encoding="utf-8")


def recorded() -> list[str]:
    return sorted(c["id"] for c in json.loads(chats_path().read_text(encoding="utf-8"))["chats"])


def standard() -> None:
    seed(
        {"id": OLD1, "age": 30 * DAY},
        {"id": OLD2, "age": 10 * DAY},
        {"id": FRESH, "age": 3600},
        {"id": OTHER, "age": 40 * DAY, "account": "f" * 64},
        {"id": IN_APP, "age": 8 * DAY, "project": "app", "project_id": "p-1"},
    )


@pytest.fixture
def qwen(monkeypatch) -> FakeTransport:
    transport = FakeTransport(json_routes={BATCH: OK})
    made: list = []
    monkeypatch.setattr("qwen_proxy.client.make_transport", lambda settings: made.append(settings) or transport)
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    transport.made = made
    return transport


def batches(qwen: FakeTransport) -> list[list[str]]:
    return [c["payload"]["ids"] for c in qwen.called("fetch_json") if c["path"] == BATCH[1]]


def test_prune_deletes_only_old_chats_of_the_current_login(qwen, capsys):
    standard()
    assert cli.main(["chats", "prune", "--yes"]) == 0
    assert batches(qwen) == [[OLD1, OLD2, IN_APP]]
    assert recorded() == sorted([FRESH, OTHER])
    assert qwen.closed
    out = capsys.readouterr().out
    assert "3 chat(s) unused for 7d" in out and "deleted 3, already gone 0, failed 0" in out
    assert all(c["path"] != "/api/v2/chats/" for c in qwen.called("fetch_json"))


def test_older_than_and_project_filters(qwen):
    standard()
    assert cli.main(["chats", "prune", "--older-than", "20d", "--yes"]) == 0
    assert batches(qwen) == [[OLD1]]
    assert cli.main(["chats", "prune", "--older-than", "1h", "--project", "app", "--yes"]) == 0
    assert batches(qwen)[1] == [IN_APP]
    assert recorded() == sorted([FRESH, OLD2, OTHER])


def test_prune_with_an_api_key_touches_only_that_logins_chats(qwen, monkeypatch):
    key = jwt(tag="k")
    monkeypatch.setenv("QWEN_API_KEY", key)
    seed({"id": nth(1), "age": 9 * DAY, "account": account_id(key)}, {"id": nth(2), "age": 9 * DAY})
    assert cli.main(["chats", "prune", "-y"]) == 0
    [call] = [c for c in qwen.called("fetch_json") if c["path"] == BATCH[1]]
    assert call["payload"] == {"ids": [nth(1)]} and call["token"] == key
    assert recorded() == [nth(2)]


def test_confirmation(qwen, monkeypatch, capsys):
    standard()
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "n")
    assert cli.main(["chats", "prune"]) == 0
    assert prompts == ["Delete 3 chats? [y/N] "] and qwen.made == [] and len(recorded()) == 5
    assert "nothing was deleted" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli.main(["chats", "prune"]) == 0
    assert batches(qwen) == [[OLD1, OLD2, IN_APP]]


def test_a_non_terminal_without_yes_is_refused(qwen, monkeypatch, capsys):
    standard()
    monkeypatch.setattr(cli, "_isatty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("prompted"))
    assert cli.main(["chats", "prune"]) == 2
    assert "--yes" in capsys.readouterr().err
    assert qwen.made == [] and len(recorded()) == 5


def test_dry_run_deletes_nothing(qwen, capsys):
    standard()
    assert cli.main(["chats", "prune", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and f"title of {OLD1}" in out and f"title of {FRESH}" not in out
    assert qwen.made == [] and len(recorded()) == 5


def test_batches_hold_at_most_200_ids(qwen):
    seed(*({"id": nth(n), "age": 8 * DAY + n} for n in range(450)))
    assert cli.main(["chats", "prune", "--yes"]) == 0
    assert [len(b) for b in batches(qwen)] == [200, 200, 50]
    assert recorded() == []


def test_a_failed_batch_falls_back_to_single_deletes(qwen, capsys):
    standard()
    qwen.json_routes.update({
        BATCH: {"success": False, "status": 500, "raw": "server error"},
        ("DELETE", f"/api/v2/chats/{OLD1}"): OK,
        ("DELETE", f"/api/v2/chats/{OLD2}"): {"success": False, "data": {"code": "Not_Found", "details": "chat not found"}},
        ("DELETE", f"/api/v2/chats/{IN_APP}"): {"success": False, "data": {"code": "Bad_Request", "details": "nope"}},
    })
    assert cli.main(["chats", "prune", "--yes"]) == 1
    singles = [c["path"] for c in qwen.called("fetch_json") if c["method"] == "DELETE"]
    assert singles == [f"/api/v2/chats/{OLD1}", f"/api/v2/chats/{OLD2}", f"/api/v2/chats/{IN_APP}"]
    assert recorded() == sorted([FRESH, IN_APP, OTHER])  # Not_Found counts as removed; the failure stays
    captured = capsys.readouterr()
    assert "deleted 1, already gone 1, failed 1" in captured.out and f"{IN_APP}: nope" in captured.err


def test_a_refused_login_stops_and_keeps_what_was_done(qwen, capsys):
    seed(*({"id": nth(n), "age": 8 * DAY + n} for n in range(250)))
    answers = iter([OK, {"success": False, "status": 401, "raw": "unauthorized"}])
    qwen.json_routes[BATCH] = lambda payload, token: next(answers)
    assert cli.main(["chats", "prune", "--yes"]) == 1
    assert len(recorded()) == 50  # the first batch of 200 is gone; the rest was not tried
    assert "stopped" in capsys.readouterr().err
    assert not any(c["method"] == "DELETE" for c in qwen.called("fetch_json"))


def test_list_and_forget(qwen, capsys):
    standard()
    assert cli.main(["chats", "list"]) == 0
    out = capsys.readouterr().out
    assert "4 chat(s) of the browser login" in out and OTHER[:8] not in out
    assert out.index(OLD1) < out.index(FRESH)  # least recently used first
    assert cli.main(["chats", "list", "--all", "--older-than", "9d"]) == 0
    out = capsys.readouterr().out
    assert "key ffffff" in out and FRESH not in out and IN_APP not in out
    assert cli.main(["chats", "forget", "01d0", FRESH, "nope"]) == 1
    err = capsys.readouterr().err
    assert "01d0: matches several" in err and "nope: not a recorded chat" in err
    assert cli.main(["chats", "forget", OLD1]) == 0
    assert recorded() == sorted([IN_APP, OLD2, OTHER])
    assert qwen.made == [] and qwen.calls == []


def test_bad_age_is_a_usage_error(capsys):
    assert cli.main(["chats", "prune", "--older-than", "a week"]) == 2
    assert "--older-than" in capsys.readouterr().err


def test_path(capsys, isolated_home):
    assert cli.main(["chats", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(isolated_home / ".qwen-proxy" / "chats.json")
