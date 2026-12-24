"""Closers too many after a whole batch (live 2026-12-23, on the line of the prose): the same calls as without them, and none stays."""

import json

import pytest

from qwen_proxy import tools
from qwen_proxy.rollover import summary_problem
from test_inner_quotes import S, completion, split, tool
from test_integration_chat import fresh_state  # noqa: F401 (autouse)
from test_missing_comma import REPORTS

FILES = tool("read_files", {"paths": {"type": "array"}}, [])
LIST = tool("list_dir", {"path": S}, [])
NOTE = tool("get_note", {"name": S}, ["name"])
TOOLS = [FILES, LIST, NOTE, tool("run_shell", {"command": S}, ["command"]), tool("read_file", {"path": S}, ["path"]), tool("grep", {"pattern": S, "path": S}, ["pattern"])]
PROSE = "I'll start by reading the existing layout notes to understand the format we've been working with, then build the standalone import script."
CALLS = [("read_files", {"paths": ["lab/a.em", "lab/b.em", "lib/c.em", "lib/d.lua"]}), ("list_dir", {"path": "lab/x"}), ("list_dir", {"path": "lab/y"})]
SHELL = [("run_shell", {"command": "ls"})]
SECOND = "I'll create a standalone import script with two buttons for load and save."
SECOND_CALLS = [("get_note", {"name": "layout notes - import api"}), ("read_file", {"path": "lab/a.em"}),
                ("grep", {"pattern": "on_load|on_save|button\\(|draw_[a-z]+|\\bload\\b", "path": "lab"})]


def batch(calls):
    return json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in calls]})


BATCH, OTHER = batch(CALLS), batch(SHELL)
CLOSERS = ["}", "]", "}}", "]}", "}]", "]}}]", " }", "\n}", "\n}\n", "\r\n}\r\n", "}\n]\n}\n", " ] \n }", "}\r\n"]


@pytest.mark.parametrize("stream", [False, True])
def test_the_live_reply_is_delivered(stream):
    shell = [("run_shell", {"command": "ls build"})]
    for prose in (PROSE, "I'll read the files now."):
        assert completion(prose + batch(shell) + "}", stream) == (shell, prose, "tool_calls")


def test_the_live_batch():
    for prose, calls in ((PROSE, CALLS), ("I'll read the files now.", CALLS), (SECOND, SECOND_CALLS)):
        assert split(prose + batch(calls) + "}", TOOLS) == split(prose + batch(calls), TOOLS) == (calls, prose)


BEFORE = ["", PROSE, PROSE + " ", PROSE + "\n\n", "It was missing a comma. ", "It was missing a comma.\n", "Example: ", "Example:\n\n", "> ", "> It wrote ", "- ", "1. Read: ", "`", "It wrote `", '"',
          "```json\n", "```json\nx ", "See `rows[0]`, [1] and {x}: ", "The stray } was here. ", "A smile :] and more. ", "Then.\r\n", OTHER + "\n", OTHER + "\n" + PROSE, OTHER + " " + PROSE + " ", *(lead + " " for lead in REPORTS)]
AFTER = ["", "`", "\n```", '"', "`."]


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("closers", CLOSERS)
def test_the_same_verdict_as_without_them(closers, allowed):
    for before in BEFORE:
        for after in AFTER if "\n" not in closers else ("", "\n```"):  # a line break of its own ends the batch's line
            whole = split(before + BATCH + after, TOOLS, allow_missing_args_open=allowed)
            calls, content = split(before + BATCH + closers + after, TOOLS, allow_missing_args_open=allowed)
            assert calls == whole[0], (before, after)
            assert not calls or after or content.split() == whole[1].split(), (before, after)


def test_only_the_batch_that_ends_the_reply():
    """Closers between two batches stay as they were: the first is no example only where it starts or ends its line."""
    for gap in ("\n", "\n\n", "\nThen this.\n", "\nThen this. "):
        assert split(PROSE + BATCH + gap + OTHER + "}", TOOLS) == split(PROSE + BATCH + gap + OTHER, TOOLS)
        assert split(PROSE + BATCH + gap + OTHER + "}", TOOLS)[0] == CALLS + SHELL
        assert split(BATCH + "}" + gap + OTHER + "}", TOOLS) == (CALLS + SHELL, ("}" + gap).strip())
    assert split(PROSE + BATCH + "} " + OTHER + "}", TOOLS) == (SHELL, PROSE + BATCH + "}")


@pytest.mark.parametrize("before, closers", [("See [the reply: ", "]"), ("const a = { b: ", "}"), ("x = [{ y: ", "}]"), ("{x} and [ here ", "]\n"), ("] and { ", "}"), ("} then x = [ y: ", "]}")])
def test_closers_of_something_opened_before_are_not_surplus(before, closers):
    text = before + BATCH + closers
    assert split(text, TOOLS) == ([], text)
    assert split(before + "\n" + BATCH + closers, TOOLS) == (CALLS, (before + "\n" + closers).strip())


def test_a_bracket_in_a_string_before_it_opens_nothing():
    shown = batch([("run_shell", {"command": "x = [ {"})])
    for before in ("It wrote " + shown + " here.\nLet me look. ", 'Got {"a": "[ {"} back. '):
        assert split(before + BATCH + "}", TOOLS) == split(before + BATCH, TOOLS) == (CALLS, before.strip())


def test_a_batch_that_is_not_whole_does_not_count():
    cut = BATCH[:BATCH.index('"lab/y"') + 7]
    for text in (cut + "\n  ]}}]", BATCH[:-2] + "}]}", BATCH[:-2] + "}]}\n```"):
        assert split(PROSE + text, TOOLS) == ([], PROSE + text)


def test_a_fence_around_it():
    for before, after in (("```json\n", "\n```"), (PROSE + "\n\n```json\n", "\n```\n"), (PROSE, "\n```")):
        assert split(before + BATCH + "}" + after, TOOLS) == split(before + BATCH + after, TOOLS)
        assert split(before + BATCH + "}" + after, TOOLS)[0] == CALLS


def test_text_after_them_keeps_the_batch_text():
    for after in (" and so on.", "\n}\nThat is what it wrote.", "}, then more"):
        text = "It wrote " + BATCH + "}" + after
        assert split(text, TOOLS) == ([], text)


def test_the_batch_is_no_summary():
    body = "- decision: keep the limit at 30\n" * 30
    for closers in ("", "}", "\n]}\n"):
        assert summary_problem(body + PROSE + BATCH + closers, TOOLS) == "the reply contains a tool call"


def test_the_text_before_is_searched_once(monkeypatch):
    """Once for the verdict and once for the content, however many batches there are: it was once per batch, and quadratic."""
    searched = []
    real = tools._brackets_closed
    monkeypatch.setattr(tools, "_brackets_closed", lambda *args, **kwargs: searched.append(1) or real(*args, **kwargs))
    for unit in ("x " + OTHER + "}\n", "x " + OTHER + " ", OTHER + "}}", "- " + OTHER + "]\n", "It wrote " + OTHER + "} here.\n", OTHER + "}\n"):
        searched.clear()
        split(unit * 200, TOOLS)
        assert len(searched) <= 2, unit
