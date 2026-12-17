"""Review 4 fixes in `chats prune`: a huge --older-than is a usage error (it raised OverflowError), and a
recorded id that is not a UUID (``batch_delete``, from a hand-edited chats.json) is never offered for deletion."""

from __future__ import annotations

import json
import logging

import pytest

from qwen_proxy import cli
from qwen_proxy.chat_log import ChatLog, parse_age
from test_chats_cli import DAY, batches, nth, qwen, recorded, seed  # noqa: F401


@pytest.mark.parametrize("age", ["9" * 400 + "d", "9" * 30 + "h", "1d" + "9" * 400 + "m", "9" * 5000 + "d"])
def test_a_huge_age_is_a_value_error(age):
    with pytest.raises(ValueError, match="digits"):
        parse_age(age)
    assert parse_age("999999999d") == 999999999 * 86400.0  # nine digits still work


@pytest.mark.parametrize("action", ["prune", "list"])
def test_a_huge_age_is_a_usage_error_not_a_traceback(qwen, capsys, action):
    seed({"id": nth(1), "age": 30 * DAY})
    argv = ["chats", action, "--older-than", "9" * 400 + "d", *(["--yes"] if action == "prune" else [])]
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "--older-than" in err and "digits" in err and len(err) < 300
    assert qwen.calls == [] and recorded() == [nth(1)]


@pytest.mark.parametrize("word", ["batch_delete", "archive-all", "chat-0001", "abcdefgh12"])
def test_a_recorded_route_word_is_never_offered_to_prune(qwen, capsys, caplog, word):
    seed({"id": nth(1), "age": 30 * DAY}, {"id": word, "age": 30 * DAY})
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.chat_log"):
        assert cli.main(["chats", "prune", "--yes"]) == 1
    assert batches(qwen) == [[nth(1)]]
    assert [(c["method"], c["path"]) for c in qwen.called("fetch_json")] == [("POST", "/api/v2/chats/batch_delete")]
    assert f"skipped {word!r}" in capsys.readouterr().err
    assert recorded() == [word]  # kept in the record: `chats forget` drops it
    assert any("not UUIDs" in r.getMessage() and repr(word) in r.getMessage() for r in caplog.records)


def test_the_loader_warns_once_per_id_and_keeps_it_listable(tmp_path, caplog):
    path = tmp_path / "chats.json"
    path.write_text(json.dumps({"chats": [{"id": "batch_delete"}, {"id": nth(1)}]}), encoding="utf-8")
    log = ChatLog(path)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.chat_log"):
        assert sorted(r.id for r in log.records()) == sorted(["batch_delete", nth(1)])
        log.records()
    warnings = [r.getMessage() for r in caplog.records if "not UUIDs" in r.getMessage()]
    assert len(warnings) == 1 and "'batch_delete'" in warnings[0] and nth(1) not in warnings[0]
