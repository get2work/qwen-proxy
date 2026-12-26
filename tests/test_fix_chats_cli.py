"""Review 3 fix: `chats prune/list --older-than ""` is a usage error (it used to drop the age filter and
delete every recorded chat), one malformed recorded id no longer aborts a prune, and `forget` takes only ids."""

from __future__ import annotations

import json

import pytest

from fakes import FAKE_OWNER
from qwen_proxy import cli
from qwen_proxy.chat_log import CHATS, ChatRecord, chats_path
from test_chats_cli import DAY, FRESH, IN_APP, OK, OLD1, OLD2, OTHER, batches, nth, qwen, recorded, seed, standard  # noqa: F401


@pytest.mark.parametrize("action", ["prune", "list"])
def test_an_empty_age_is_a_usage_error(qwen, capsys, action):
    standard()
    assert cli.main(["chats", action, "--older-than", "", *(["--yes"] if action == "prune" else [])]) == 2
    assert "--older-than" in capsys.readouterr().err
    assert qwen.made == [] and qwen.calls == [] and len(recorded()) == 5


def test_only_an_explicit_zero_age_selects_every_chat_of_the_login(qwen):
    standard()
    assert cli.main(["chats", "prune", "--older-than", "", "--yes"]) == 2
    assert qwen.made == []
    assert cli.main(["chats", "prune", "--older-than", "0m", "--yes"]) == 0
    assert sorted(batches(qwen)[0]) == sorted([FRESH, IN_APP, OLD1, OLD2])
    assert recorded() == [OTHER]


def test_a_malformed_recorded_id_is_skipped_not_fatal(qwen, monkeypatch, capsys):
    good = ChatRecord(nth(1), None, None, None, None, "m", 0.0, 0.0, owner=FAKE_OWNER)
    bad = ChatRecord("%2e", None, None, None, None, "m", 0.0, 0.0)  # cannot come from the loader any more
    seed({"id": nth(1), "age": 30 * DAY})
    monkeypatch.setattr(CHATS, "records", lambda: [bad, good])
    assert cli.main(["chats", "prune", "--yes"]) == 1
    assert batches(qwen) == [[nth(1)]]
    assert not any(c["method"] == "DELETE" for c in qwen.called("fetch_json"))
    captured = capsys.readouterr()
    assert "skipped '%2e': not a Qwen chat id" in captured.err and "chats forget" in captured.err
    assert "deleted 1, already gone 0, failed 0, skipped 1" in captured.out


def test_a_hand_edited_record_with_a_trick_id_never_reaches_qwen(qwen):
    seed({"id": nth(1), "age": 30 * DAY})
    path = chats_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["chats"] += [{"id": cid, "last_used": 0.0} for cid in ("%2e", "%2E", ".\t", "\n.")]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cli.main(["chats", "prune", "--yes"]) == 0
    assert batches(qwen) == [[nth(1)]]
    assert all(c["path"] == "/api/v2/chats/batch_delete" for c in qwen.called("fetch_json"))
    assert json.loads(path.read_text(encoding="utf-8"))["chats"] == []  # the bad records are dropped on write


def test_forget_takes_only_chat_ids(qwen, capsys):
    standard()
    assert cli.main(["chats", "forget", "%2e"]) == 1
    assert "not a Qwen chat id" in capsys.readouterr().err and len(recorded()) == 5
    assert cli.main(["chats", "forget", "f2e5"]) == 0  # a unique start still works
    assert FRESH not in recorded()
