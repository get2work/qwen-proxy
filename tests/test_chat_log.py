"""chats.json: the record of chats qwen-proxy created, and how titles are built."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from qwen_proxy.chat_log import ChatLog, ChatRecord, build_title, chats_path, parse_age, title_source


def record(chat_id: str, *, used: float = 1000.0, account: str | None = None, title: str | None = None) -> ChatRecord:
    return ChatRecord(chat_id, account, "p-1", "my-app", title, "qwen4-max", used - 10, used)


def test_chats_json_lives_next_to_the_config_file(isolated_home, monkeypatch, tmp_path):
    assert chats_path() == isolated_home / ".qwen-proxy" / "chats.json"
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(tmp_path / "elsewhere" / "config.env"))
    assert chats_path() == tmp_path / "elsewhere" / "chats.json"


def test_round_trip(tmp_path):
    path = tmp_path / "chats.json"
    log = ChatLog(path, flush_every=0, clock=lambda: 2000.0)
    log.add(record("c-1-chat-id", account="acc"))
    log.add(record("c-2-chat-id"))
    log.touch("c-1-chat-id")
    log.set_title("c-2-chat-id", "my-app: hello")
    log.touch("not-ours")  # a chat the user made: ignored

    again = ChatLog(path).records()
    assert [r.id for r in again] == ["c-2-chat-id", "c-1-chat-id"]  # least recently used first
    assert again[1] == ChatRecord("c-1-chat-id", "acc", "p-1", "my-app", None, "qwen4-max", 990.0, 2000.0)
    assert again[0].title == "my-app: hello"
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


def test_writes_are_debounced_until_flush(tmp_path):
    path = tmp_path / "chats.json"
    log = ChatLog(path, flush_every=3600)
    log.add(record("c-1-chat-id"))  # the first change writes at once
    log.add(record("c-2-chat-id"))
    assert [r["id"] for r in json.loads(path.read_text(encoding="utf-8"))["chats"]] == ["c-1-chat-id"]
    log.flush()
    assert [r.id for r in ChatLog(path).records()] == ["c-1-chat-id", "c-2-chat-id"]


async def test_a_pending_write_is_flushed_by_the_timer(tmp_path):
    path = tmp_path / "chats.json"
    log = ChatLog(path, flush_every=0.05)
    log.add(record("c-1-chat-id"))
    log.add(record("c-2-chat-id"))
    deadline = time.monotonic() + 2
    while len(ChatLog(path).records()) < 2 and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert [r.id for r in ChatLog(path).records()] == ["c-1-chat-id", "c-2-chat-id"]


@pytest.mark.parametrize("content", ["{not json", "[]", '{"chats": 5}'])
def test_a_corrupt_file_is_moved_aside_and_a_new_record_started(tmp_path, caplog, content):
    path = tmp_path / "chats.json"
    path.write_text(content, encoding="utf-8")
    log = ChatLog(path, flush_every=0)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.chat_log"):
        assert log.records() == []
        log.add(record("c-1-chat-id"))
    aside = [p for p in tmp_path.iterdir() if p.name.startswith("chats.json.corrupt-")]
    assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == content
    assert any("unreadable" in r.getMessage() for r in caplog.records)
    assert [r.id for r in ChatLog(path).records()] == ["c-1-chat-id"]


def test_bad_entries_are_skipped_not_fatal(tmp_path):
    path = tmp_path / "chats.json"
    path.write_text(json.dumps({"chats": [{"id": "ok-chat-id", "last_used": 5}, {"title": "no id"}, "x", {"id": "c-chat-id", "created": "x"}]}),
                    encoding="utf-8")
    assert [r.id for r in ChatLog(path).records()] == ["ok-chat-id"]


def test_the_record_is_capped_dropping_the_least_recently_used(tmp_path):
    path = tmp_path / "chats.json"
    log = ChatLog(path, flush_every=0, max_records=3)
    for n in range(5):
        log.add(record(f"c-{n}-chat-id", used=1000.0 + n))
    assert [r.id for r in ChatLog(path).records()] == ["c-2-chat-id", "c-3-chat-id", "c-4-chat-id"]


def test_a_server_write_does_not_bring_back_chats_pruned_meanwhile(tmp_path):
    path = tmp_path / "chats.json"
    server = ChatLog(path, flush_every=3600, clock=lambda: 5000.0)
    server.add(record("old-chat-id"))
    server.add(record("kept-chat-id"))
    server.flush()
    server.touch("old-chat-id")              # pending in the server
    server.add(record("new-chat-id"))        # pending in the server
    cli = ChatLog(path)
    assert cli.remove(["old-chat-id"]) == 1  # `chats prune` in another process
    server.flush()
    assert sorted(r.id for r in ChatLog(path).records()) == ["kept-chat-id", "new-chat-id"]


def test_remove_counts_only_recorded_ids(tmp_path):
    log = ChatLog(tmp_path / "chats.json", flush_every=0)
    log.add(record("c-1-chat-id"))
    assert log.remove(["c-1-chat-id", "unknown"]) == 1
    assert log.records() == []


# ---------------------------------------------------------------------------
# Titles


def test_default_title_is_project_then_first_line():
    assert build_title("{project}{first}", first="fix the build", project="my-app", model="m") == "my-app: fix the build"
    assert build_title("{project}{first}", first="fix the build", project=None, model="m") == "fix the build"


def test_title_placeholders_and_truncation():
    now = time.mktime((2026, 12, 17, 9, 5, 0, 0, 0, -1))
    assert build_title("[{model}] {date} {time} {first} {unknown}", first="hi", project=None, model="qwen4-max",
                       now=now) == "[qwen4-max] 2026-12-17 09:05 hi {unknown}"
    title = build_title("{project}{first}", first="x" * 300, project="app", model="m")
    assert len(title) == 100 and title.startswith("app: xxx") and title.endswith("…")


@pytest.mark.parametrize("template", ["", "0", "off", "  ", None])
def test_renaming_can_be_turned_off(template):
    assert build_title(template, first="hello", project="app", model="m") is None


def test_title_source_is_the_newest_user_request_never_the_system_prompt():
    messages = [
        {"role": "system", "content": "SECRET=abc123\nYou are helpful."},
        {"role": "user", "content": "\n\n  Refactor   the\tparser  \nsecond line"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "Now  rename\tthe module"},
    ]
    assert title_source(messages) == "Now rename the module"
    assert title_source(messages[:2]) == "Refactor the parser"
    parts = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:x"}},
                                          {"type": "text", "text": "What is this?"}]}]
    assert title_source(parts) == "What is this?"


def test_a_tool_result_turn_is_titled_from_the_request_before_it():
    messages = [{"role": "user", "content": "weather?"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "function": {"name": "f"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "sunny"}]
    assert title_source(messages) == "weather?"
    assert title_source([{"role": "system", "content": "only a system prompt"}]) == ""


@pytest.mark.parametrize(("text", "seconds"), [("7d", 604800), ("12h", 43200), ("30m", 1800), ("1d12h", 129600), (" 0m ", 0)])
def test_parse_age(text, seconds):
    assert parse_age(text) == seconds


@pytest.mark.parametrize("text", ["", "7", "7w", "d", "-1d", "7d x"])
def test_parse_age_refuses_other_forms(text):
    with pytest.raises(ValueError):
        parse_age(text)
