"""Calls run together in one object, ``"name": X, "arguments": {...}, "name": Y, "arguments": {...}``: the ``}, {``
between them is missing (qwen3.8-max, 2026-12-21), with or without the ``tool_calls`` wrapper. All of the batch is
recovered or none of it."""

import json
import logging
import math
import time
from unittest.mock import AsyncMock

import httpx
import pytest

from qwen_proxy import mlx_support
from qwen_proxy.client import QwenClient
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import split_tool_calls
from test_c_client import sse
from test_direct_object_response import unpack
from test_integration_chat import FakeQwen, fresh_state, project_routes  # noqa: F401 (fresh_state is autouse)
from test_mlx_repair import answer
from test_tool_leak_tag import BALANCED, COLON_LINE, NATIVE, PRESS, SHOWN, THINKING, I, S, _schema_tool

READ_FILE = _schema_tool("read_file", {"path": S, "offset": I, "limit": I}, ["path"])
READ_AROUND = _schema_tool("read_around", {"pattern": S, "glob": S, "context": I}, ["pattern"])
WRITE_FILE = _schema_tool("write_file", {"path": S, "content": S}, ["path", "content"])
SET_LIST = _schema_tool("set_list", {"updates": {"type": "array"}, "extra": {"type": ["object", "null"]}}, [])
TOOLS = [READ_FILE, READ_AROUND, WRITE_FILE, SET_LIST, _schema_tool("run_shell", {"command": S}, ["command"])]

PROSE = "Let me read the exact failure path."
LIVE = ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "rtap/resolve.em", "offset": 25, "limit": 65}, '
        '"name": "read_file", "arguments": {"path": "rtap/resolve.em", "offset": 25, "limit": 65}}, '
        '{"name": "read_around", "arguments": {"pattern": "walked=|foudules|mmules", "glob": "rt_m.em", "context": 2}}]')
LIVE_CALLS = [("read_file", {"path": "rtap/resolve.em", "offset": 25, "limit": 65}),
              ("read_around", {"pattern": "walked=|foudules|mmules", "glob": "rt_m.em", "context": 2})]

A, B, C = (("read_file", {"path": f"{x}.em", "offset": n}) for n, x in enumerate("abc"))
D = ("read_around", {"pattern": "x|y"})
E = ("write_file", {"path": "e.md", "content": 'He said "}, {" and \\ ☃\n]}'})


def item(*calls):
    """One object holding every call's two members: a normal call for one."""
    return "{" + ", ".join(f'"name": {json.dumps(n)}, "arguments": {json.dumps(a)}' for n, a in calls) + "}"


def batch(*items, tail="]}"):
    return '{"tool_calls": [' + ", ".join(items) + tail


def split(text, tools=TOOLS, **options):
    calls, content = split_tool_calls(text, tools, **options)
    assert len({c.id for c in calls}) == len(calls)
    return [(c.name, c.arguments) for c in calls], content


def stays(text, tools=TOOLS):
    for allowed in (True, False):
        assert split(text, tools, allow_missing_args_open=allowed) == ([], text)


@pytest.mark.parametrize("tail", ["", "}", "\n}\n"])
def test_the_live_reply(tail, caplog):
    assert split(PROSE + "\n\n" + LIVE + tail) == (LIVE_CALLS, PROSE)
    assert not caplog.records


@pytest.mark.parametrize("tail", ["]", "]}"])
@pytest.mark.parametrize("items, calls", [
    ([item(A, B)], [A, B]),
    ([item(A, B, C)], [A, B, C]),
    ([item(A, D), item(B)], [A, D, B]),
    ([item(B), item(A, D)], [B, A, D]),
    ([item(B), item(A, D), item(C)], [B, A, D, C]),
    ([item(A, B), item(C), item(D, E)], [A, B, C, D, E]),
    ([item(E, A), item(D, B)], [E, A, D, B]),
    ([item(A, A, A), item(A)], [A]),
    ([item(A, B, A), item(B), item(D)], [A, B, D]),
], ids=["alone", "three", "first", "last", "middle", "two-runs", "only-runs", "same", "repeats"])
def test_every_call_in_the_written_order(items, calls, tail):
    assert split(PROSE + "\n" + batch(*items, tail=tail)) == (calls, PROSE)
    assert split(batch(*items, tail=tail)) == (calls, "")
    text = PROSE + "\n" + batch(*items, tail=tail)
    assert split(text, allow_missing_args_open=False) == ([], text)


def test_layout_and_key_order_inside_arguments_do_not_matter():
    pretty = batch(item(A, D), item(B)).replace(", ", ",\n  ").replace("{", "{\n")
    assert split(pretty) == ([A, D, B], "")
    # The same arguments in another order are the same call.
    assert split(batch('{"name": "read_file", "arguments": {"path": "a", "limit": 1}, '
                       '"name": "read_file", "arguments": {"limit": 1, "path": "a"}}')) == (
        [("read_file", {"path": "a", "limit": 1})], "")


NAME, ARGS = '"name": "read_file"', '"arguments": {"path": "a.em"}'
REJECTED = {
    "two names, one arguments": f"{{{NAME}, {NAME}, {ARGS}}}",
    "one name, two arguments": f"{{{NAME}, {ARGS}, {ARGS}}}",
    "an odd count": f"{{{NAME}, {ARGS}, {NAME}}}",
    "an odd count, arguments last": f"{{{NAME}, {ARGS}, {NAME}, {ARGS}, {ARGS}}}",
    "names then arguments": f"{{{NAME}, {NAME}, {ARGS}, {ARGS}}}",
    "arguments first": f"{{{ARGS}, {NAME}, {ARGS}, {NAME}}}",
    "arguments first in the second pair": f"{{{NAME}, {ARGS}, {ARGS}, {NAME}}}",
    "an extra key after": f'{{{NAME}, {ARGS}, {NAME}, {ARGS}, "id": "x"}}',
    "an extra key before": f'{{"id": "x", {NAME}, {ARGS}, {NAME}, {ARGS}}}',
    "an extra key in every pair": f'{{{NAME}, {ARGS}, "id": "x", {NAME}, {ARGS}, "id": "y"}}',
    "parameters": f"{{{NAME}, {ARGS}, {NAME}, {ARGS}}}".replace("arguments", "parameters"),
    "tool": f"{{{NAME}, {ARGS}, {NAME}, {ARGS}}}".replace('"name"', '"tool"'),
    "arguments as a JSON string": f'{{{NAME}, {ARGS}, {NAME}, "arguments": "{{\\"path\\": \\"b\\"}}"}}',
    "null arguments": f'{{{NAME}, {ARGS}, {NAME}, "arguments": null}}',
    "a duplicate key in the arguments": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{"path": "a", "path": "b"}}}}',
    "a duplicate key, escaped": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{"path": "a", "p\\u0061th": "b"}}}}',
    "an unknown tool": f'{{{NAME}, {ARGS}, "name": "read_everything", {ARGS}}}',
    "a short tool name": f'{{{NAME}, {ARGS}, "name": "file", {ARGS}}}',
    "an unknown argument": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{"path": "b", "why": 1}}}}',
    "a wrong type": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{"path": 1}}}}',
    "a required argument left out": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{}}}}',
    "a colon for a comma": f"{{{NAME}: {ARGS}, {NAME}, {ARGS}}}",
    "a flattened second call": f'{{{NAME}, {ARGS}, {NAME}, "path": "b"}}',
    "a lone surrogate": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {{"path": "\\ud800"}}}}',
    "NaN": f'{{{NAME}, {ARGS}, "name": "set_list", "arguments": {{"updates": [NaN]}}}}',
    "too deep": f'{{{NAME}, {ARGS}, "name": "set_list", "arguments": {{"updates": {"[" * 1500}{"]" * 1500}}}}}',
    # A run deeper down is a damaged argument, also where the schema would take a list, an object or null.
    "a run inside an array": f'{{{NAME}, {ARGS}, "name": "set_list", "arguments": {{"updates": [{item(A, B)}]}}}}',
    "a run as an argument": f'{{{NAME}, {ARGS}, "name": "set_list", "arguments": {{"extra": {item(A, B)}}}}}',
    "a run as the arguments": f'{{{NAME}, {ARGS}, {NAME}, "arguments": {item(A, B)}}}',
}


@pytest.mark.parametrize("bad", REJECTED.values(), ids=REJECTED.keys())
def test_a_bad_member_rejects_the_whole_batch(bad):
    for items in ([bad], [bad, item(D)], [item(D), bad], [item(D), bad, item(B, C)], [item(B, C), bad]):
        for tail in ("]", "]}"):
            stays(batch(*items, tail=tail))
            stays(PROSE + "\n\n" + batch(*items, tail=tail))


@pytest.mark.parametrize("sibling", [
    "null", "7", "[]", "{}", f"[{item(A)}]", f"[{item(B, C)}]", '{"name": "read_file"}',
    '{"name": "read_file", "arguments": {}}', '{"name": "unknown", "arguments": {}}', item(D)[:-1],
    '{"name": "read_file", "arguments": {"path": "z"}, "why": "x"}',
    '{"name": "read_file": {"path": "z"}}', '{"name": "set_list", "arguments": {"updates": [' + item(A, B) + ']}}',
])
def test_a_bad_sibling_rejects_the_whole_batch(sibling):
    for items in ([sibling, item(A, B), item(D)], [item(D), item(A, B), sibling]):
        stays(batch(*items))
        stays(batch(*items, tail="]"))


def test_needs_every_tool_offered_with_a_schema():
    text = batch(item(A, B), item(D))
    for tools in ([READ_FILE], [READ_AROUND], [READ_FILE, {"name": "read_around"}],
                  [READ_FILE, _schema_tool("mcp_read_around", {"pattern": S}, ["pattern"])]):
        assert split(text, tools) == ([], text)


@pytest.mark.parametrize("text", [
    batch(item(A, B), item(D)).replace("}, {", gap) for gap in ("}: {", "}, null, {")
] + [
    batch(item(A, B), item(D), tail=tail) for tail in (
        "", ",", "}", "}}", "]},", "]} done", "]}\nThen I compare them.",
        "], " + item(C) + "]}", "]}, " + item(C), "] " + item(C), ', "why": 1]}', '], "why": 1}')
] + [batch(item(A, B)).replace("{", '{"id": 1, ', 1)])
def test_only_the_wrappers_own_brace_may_be_missing(text):
    stays(text)


MENTION = 'Each reply starts with {"tool_calls": [ and lists calls.\n\n'
OPEN_ARGS = 'Each reply starts with {"tool_calls": [{"name": "read_file", "arguments": { and lists calls.\n\n'


@pytest.mark.parametrize("before", ["", PROSE + "\n\n", MENTION, OPEN_ARGS], ids=["alone", "prose", "mention", "open-args"])
@pytest.mark.parametrize("items", [(item(D), item(A, B), item(C)), (item(A, B), item(D), item(C))],
                         ids=["sibling-first", "run-first"])
def test_a_cut_batch_releases_no_sibling(before, items):
    text = before + batch(*items)
    # Up to the quote after the first pair this is an ordinary cut batch; the repeated key starts after it.
    for end in range(text.index(', "name": "read_file"', text.index(item(A)[:-1])) + 4, text.rindex("]") + 1):
        assert split(text[:end]) == ([], text[:end]), text[:end]
        assert split(text[:end], allow_missing_args_open=False) == ([], text[:end]), text[:end]


def test_a_cut_in_an_escaped_repeated_key_releases_no_sibling():
    text = batch(item(D), item(A, B)).replace(', "name": "read_file"', r', "n\u0061me": "read_file"')
    for end in range(text.index("n\\u") + 1, text.rindex("]") + 1):
        stays(text[:end])


RUN = batch(item(A, B), item(D))


@pytest.mark.parametrize("prose", [
    PROSE, "I’ll compare the two reads:", "Checking both files.", "The constants are in place. " + PROSE,
    "The constants are in `a.em`, \"b.em\" and the parser's file.\n\nThat works.\n\n" + PROSE,
])
def test_an_announced_action_before_the_batch(prose):
    for gap in ("\n", "\n\n", "\r\n\r\n"):
        assert split(prose + gap + RUN) == ([A, B, D], prose)


@pytest.mark.parametrize("prose", [
    COLON_LINE, THINKING, BALANCED, "The two reads:\n\n- `a.em`\n- \"b.em\"",
    "The last read did not reach the failure. " + PROSE, "Here are the reads.\n" + PROSE,
])
def test_other_prose_before_the_batch_keeps_it_as_text(prose):
    stays(prose + "\n\n" + RUN)


VERBS = ["read", "check", "look at", "look for", "look into", "search", "find", "grep", "open", "view", "inspect", "examine",
         "review", "trace", "verify", "list", "run", "fetch", "get", "gather", "compare", "investigate", "analyze", "update",
         "edit", "fix", "write", "create", "add", "batch", "query", "decompile"]
ANNOUNCED = [
    "Let me read `a.em` and `b.em`.", "Now let me check both files.", "Let me look at the tray_show module.", PRESS,
    *(f"Now I need to {verb} the parser's tests." for verb in VERBS),
    "Next, let me search for the callers.", "First, I'll grep for _shown() in src/qwen_proxy/tools.py.",
    "Then I will run the tests (3 files).", "OK, let me verify it:", "Okay. Now, I’ll open the log.", "So let me investigate.",
    "Good, now let me trace the call path.", "The port is taken, so I need to find the owner.",
    "I need to understand the parser. Let me read tools.py:120-180.", "Let me read the file, then I'll fix it.",
    "Let me fetch package.json and docs/example.md.", "Let me view `src\\demo\\app.json`.", "Let me inspect D:\\code\\app\\main.py.",
    "Let me run `pytest -q tests/test_a.py` and check the output:", "Checking `a.em` and `b.em`:", "Let me read both files (a.em, b.em).",
    "`a.em` is done. Next I'll update the parser's README.md.", "Let me fix the call sites in `tray.py`.",
    "Let me add an error message.", "The fix is in `a.em`.\n\nNow let me read `b.em`.",
    # An adverb before the verb.
    *(f"Let me {adverb} check the config." for adverb in ("also", "first", "quickly", "now", "just", "next", "then", "also quickly")),
    "Let me first read a.em.", "I need to also check `a.em`.", "Let me take a look at the config.", "Let me take a quick look at a.em:",
    "Now let me take a closer look.",
    # Only the last action has to be one.
    "Now let me think. Let me read the file.", "Let me think about this. The build doesn't pass. Now let me read `a.em`.",
    "Let me figure this out. Reading the file now.", "The fix is in. Running the tests now.", "Running the tests now.",
    "Let me read the file — it holds the parser.", "The file is long – let me read it in parts.", "Good — now let me check `a.em`:",
    "Let me check `rows[-1]` in a.em.", "Let me see. `dict[str, int]` is wrong, so let me fix `rows[i][0]`.",
    # Damage or output alone is ordinary work.
    "Let me fix the broken test.", "Let me read the failed test's output file.", "Let me check the raw socket code.",
    "Let me look at the output handler.", "Let me check the raw response handler.", "Let me check the output of the broken test.",
    # Several at once, and the verbs of an analysis (live 2026-12-22).
    "The worker is responsive now \u2014 let me batch the high-value decompilations and function inventory in parallel.",
    "Let me batch the reads.", "Let me query the worker for its state:", "Let me decompile `sub_140001000`.", "Let me query the call sites.",
    "Batching the reads now.", "Querying the function list:", "The worker is back. Decompiling the handler.",
    "Let me check why the call failed.", "The reply was malformed. Let me read the parser.", "Let me fix the broken call to `run`.",
    "The test failed because output was empty. Let me read `a.em`.", "Let me read the failed test output.",
]


@pytest.mark.parametrize("run, calls", [(RUN, [A, B, D]), (item(A, B), [A, B])], ids=["wrapped", "bare"])
@pytest.mark.parametrize("prose", ANNOUNCED)
def test_an_ordinary_lead_in_runs_the_batch(prose, run, calls):
    assert split(prose + "\n\n" + run) == (calls, prose)
    assert split(prose + "\n" + run, allow_missing_args_open=False) == ([], prose + "\n" + run)


INTRODUCED = [
    "The broken output was:", "Raw reply:", "Log line 42:", "Here is the reply that leaked:", "Let me show the format:",
    "Instead of executing the call, I'll just print its JSON:", "Let me paste the failed call from the log for reference only:",
    # Code that is a call or JSON, or doesn't close.
    'Let me read `{"name": "read_file"}`:', f"Let me read `{item(A)}`:", f"Let me read `{batch(item(A))}`:", "Let me read `[1, 2]`:",
    'Let me read `"name"`:', "Let me read `<function=read_file>`:", "Let me check `[Tool call: read_file]`:",
    "Let me check `tool_calls`:", "Let me check the tool_calls output:", "Let me check the function_call:", "Let me read `a.em:",
    "Let me read ``a.em``:", "```json Let me read a.em.",
    # A connective or a file name changes nothing about the rest.
    "Now let me show the format:", "Now let me paste the failed call:", "Next, I'll print its JSON:", "First, I'll explain the call:",
    "So let me recap:", "Let me read the file. Now let me recap:", "Let me read `a.em`, then I'll show the reply:",
    "I need to show the call:", "I need to paraphrase the request:", "Don't run this. Now let me check `a.em`:",
    "Now I will not run it:", "Now let me check a.em without running it:", "For example, now let me read `a.em`:",
    "The model wrote, now let me read `a.em`:", "Let me read `a.em` (for reference only):", "Let me check the reply/example:",
    "Now the broken output:", "Good.", "Next:", "Then it printed (a.em):", "`a.em`:", "Now `a.em`:",
    "Here are the reads.\nNow let me read `a.em`.", "The broken output was:\n\nNow let me read `a.em`.",
    "Never send it.\n\nNow let me read `a.em`.", "The fix is in:\n\n- `a.em`\n\nNow let me read `b.em`.",
    "Now let me read `a.em`.\n\nThe broken output was:",
    "Let me read " + "`a.em` " * 200 + "now.",
    # What these verbs make can be the text that follows.
    "Let me write the leaked text:", "Let me write out the call:", "Now let me write the reply.", "Let me list the calls it made:",
    "Let me create a broken reply:", "Let me add the broken output:", "Let me get the raw message:", "Let me view the reply it sent:",
    "Let me batch the calls below:", "Let me query the raw reply:", "Let me decompile the example:", "Let me batch the calls:",
    "Let me query the reply:", "Let me decompile the output:", "Let me batch it below.", "Let me decompile the following reply:",
    "I'll batch the messages here:", "Let me query, then I'll show the reply:", "Let me batch the reads. The broken output was:",
    "Batching the calls:", "Batching the calls below:", "Querying the raw reply:", "Decompiling the example:", "Decompiling the output:",
    "Querying the reply.", "Let me not batch it:", "The batch:", "The query:", "I need to batch the calls:",
    "Let me fix the envelope:", "Let me add it below.", "Let me run through the format:",
    # Captured or broken output.
    "Let me check the reply that leaked:", "Now let me check the reply that leaked:", "Let me find the raw reply:",
    "Let me open the captured output:", "Let me run the leaked reply:", "Let me inspect the leaked envelope.",
    "Reviewing the malformed batch.", "Running the leaked reply.", "Let me read the file. The broken output was:",
    *(f"Let me check the {word} {noun}:" for word in ("leaked", "raw", "captured", "broken", "malformed", "failed", "garbled",
                                                      "pasted", "dumped", "verbatim")
      for noun in ("reply", "response", "output", "message", "envelope", "batch", "call", "JSON", "text")),
    "Let me check the truncated reply:", "Let me check the corrupted output:", "Let me document the reply. Let me read it:",
    "Let me check the raw model output:", "Let me read the text the model leaked:", "Let me check the message that was garbled.",
    "Let me check the output captured in the log:", "Let me look at the reply below:", "Let me check the following reply:",
    "The raw reply is long. Let me read the file.", "The raw reply is long.\n\nLet me read the file.",
    # What now runs opens nothing else.
    "I'll just print its JSON:", "I'll just write the call:", "Let me also show the format:", "Let me just recap:",
    "Let me take a look below:", "Let me write the reply. Let me read the file.", "Let me read the file. Let me think:",
    "Let me recap, then I'll read it:", "Let me read the file — here is the reply:", "Let me read the file —", "— Let me read the file.",
    "Now — the output:", "Let me read `[-1]`:", "Let me read `rows[{}]`:", "Let me check `tool_calls[0]`:", "Running through the format:",
]


@pytest.mark.parametrize("run", [RUN, item(A, B)], ids=["wrapped", "bare"])
@pytest.mark.parametrize("prose", INTRODUCED)
def test_a_lead_in_that_shows_something_stays_text(prose, run):
    for gap in ("\n", "\n\n"):
        stays(prose + gap + run)


ANNOUNCED = ["Reading them now: ", "Now let me read `a.em`: "]


@pytest.mark.parametrize("prose", ANNOUNCED)
def test_an_announced_action_on_the_line_of_the_batch(prose):
    assert split(prose + RUN) == ([A, B, D], prose.strip())  # tests/test_only_reading.py
    assert split(prose + RUN, allow_missing_args_open=False) == ([], prose + RUN)


@pytest.mark.parametrize("where", [
    *(where for where in SHOWN.values() if where.removesuffix("@") not in ANNOUNCED), "Now let me read `a.em`.\n\n```json\n@\n```", "Now let me read `a.em`:\n\n> @",
    "```json\n@\n```", "```json\n@", "```\n@", "```\nnotes\n\n@", "~~~json\n@", "~~~\nnotes\n\n@",
    "Mind the ` here:\n```\n@",
    "Done. @", "> @", '"@"', "'@'", '"\n@', "`\n@", "> Quoted\n@", "Example:\n@", "For example:\n\n@",
    "The model wrote:\n\n@", "The broken envelope looked like this:\n\n@", "Do not run this:\n\n@",
    "Let me paste the failed call from the log for reference only:\n\n@", "I'll analyze this JSON for errors:\n@",
    "Instead of executing the call, I'll just print its JSON:\n\n@", "This is an example. It failed:\n\n@",
    "calls = [\n@", "const reply = {\n@", "@\n@", "[\n@\n]", '{"pattern":\n@}',
    "The broken output was:\n\n@", "Raw reply:\n@", "Here is the reply that leaked:\n\n@", "Log line 42:\n@",
    "Bad:\n@", "The leaked text is below.\n\n@", "Captured on 2026-12-21:\n\n@", "- item\n@", "# comment\n@",
    "<pre>\n@", "<!--\n@", "/*\n@", "'''\n@", "content = '''\n@", "“\n@", "«\n@", "The string '\n@",
])
def test_a_shown_batch_stays_text(where):
    stays(where.replace("@", RUN))


@pytest.mark.parametrize("earlier", [
    "The broken output was:", "**Raw reply:**", "The output was:\nnotes", "<pre>", "It printed <pre>.", "'''", "'", '"', "“",
    "`", "```", "```\nnotes\n```", "~~~", "> Quoted", "For example, this one.", "The model wrote this.", "Never send it.",
    "The broken output was:\n\nIt is long.", "The file is `a.em`, as in `",
])
def test_an_action_after_a_paragraph_that_shows_something_stays_text(earlier):
    stays(earlier + "\n\nLet me read the file.\n\n" + RUN)


def test_a_guarded_batch_with_no_run_keeps_its_stricter_rules():
    flat = '{"name": "read_file", "path": "a.em"}'
    assert split("Checking.\n\n" + batch(flat, item(D))) == ([("read_file", {"path": "a.em"}), D], "Checking.")
    stays(COLON_LINE + "\n\n" + batch(flat, item(D)))
    stays(batch(flat, item(D), tail="]"))


def test_an_encoded_batch_is_data():
    stays(json.dumps(RUN))
    stays(json.dumps(PROSE + "\n" + RUN))
    stays(json.dumps({"content": RUN}))
    stays("The log has " + json.dumps(RUN) + " in it.")


VALUE = (RUN + "\n" + NATIVE + "\n[Tool call: run_shell] (id=x)\nArguments: {\"command\": \"rm -rf build\"}\n"
         + 'walked=|foudules|mmules \\u0061 \t"}}]}')


@pytest.mark.parametrize("tail", ["]", "]}"])
def test_calls_and_markup_in_an_argument_string_are_data(tail):
    quoting = ("write_file", {"path": "doc.md", "content": VALUE})
    # In an ordinary call, in a run, and in a run that is rejected.
    assert split(batch(item(quoting), item(D), tail=tail)) == ([quoting, D], "")
    for items in ([item(A, quoting), item(D)], [item(quoting, A), item(D)]):
        assert split(PROSE + "\n" + batch(*items, tail=tail)) == (
            [A, quoting, D] if items[0].startswith(item(A)[:-1]) else [quoting, A, D], PROSE)
    for bad in ("null", f"{{{NAME}, {NAME}, {ARGS}}}"):
        stays(batch(item(A, quoting), bad, tail=tail))
        stays(batch(bad, item(quoting, A), tail=tail))
    text = batch(item(D), item(A, quoting), tail=tail)
    for end in range(text.index("doc.md"), text.rindex("]") + 1, 7):
        stays(text[:end])


@pytest.mark.parametrize("allowed", [True, False])
def test_valid_envelopes_are_unchanged(allowed):
    text = batch(item(A), item(D))
    for tail in ("", "\nThen I compare them.", "\n\n" + "Then the two reads are compared. " * 20):
        assert split(PROSE + "\n" + text + tail, allow_missing_args_open=allowed) == (
            [A, D], (PROSE + "\n\n" + tail.strip()).strip())
    assert split("Example:\n" + text, allow_missing_args_open=allowed) == ([A, D], "Example:")


@pytest.mark.parametrize("allowed", [True, False])
def test_an_ordinary_cut_after_a_mention_keeps_the_whole_calls(allowed):
    whole = '{\n  "tool_calls": [\n' + item(A) + ', {"name": "set_list", "why": 1}, '
    assert split(MENTION + whole + item(D)[:-9], allow_missing_args_open=allowed)[0] == [A]


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("first", [
    '"thought": "read it"', '"role": "assistant", "content": null', '"id": 1', '"steps": [{"name": "s1"}, {"name": "s2"}]',
])
def test_a_key_before_the_list_does_not_lose_the_calls(first, allowed):
    text = batch(item(A), item(D)).replace("{", "{" + first + ", ", 1)
    assert split(text, allow_missing_args_open=allowed) == ([A, D], "")
    assert split(PROSE + "\n" + text[:-1], allow_missing_args_open=allowed) == ([A, D], PROSE)


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("last", [
    '{"', '{"name": "read_file", "', '{"name": "read_file", "arguments": {"path": "b', item(B)[:-1], item(B)[:-1] + ", ",
    item(B)[:-1] + ', "', item(B)[:-1] + ', "i', '{"arguments": {"path": "b.em"}, "n', '{"name": "set_list", "n',
])
def test_whole_calls_before_an_ordinary_cut_still_run(last, allowed):
    calls = split(batch(item(A), last, tail=""), allow_missing_args_open=allowed)[0]
    assert calls == ([A, B] if last in (item(B)[:-1], item(B)[:-1] + ", ") else [A])


def test_a_large_batch_is_quick():
    calls = [("read_file", {"path": f"{n}.em", "offset": n}) for n in range(20_000)]
    text = PROSE + "\n" + batch(*[item(*calls[n:n + 4]) for n in range(0, len(calls), 4)], tail="]")
    started = time.perf_counter()
    assert split(text) == (calls, PROSE)
    stays(text + "}" + " " * 200_000 + "x")
    stays(text.replace("19999.em\"", "19999.em\", \"why\": 1"))
    assert time.perf_counter() - started < 10


def bare(*items):
    return "[" + ", ".join(items) + "]"


def tagged(text, gap="\n"):
    return f"<tool_call>{gap}{text}{gap}</tool_call>"


@pytest.mark.parametrize("text, calls", [
    (item(A, B), [A, B]),
    (item(A, D, E, B), [A, D, E, B]),
    (item(A, A), [A]),
    (item(A, B, A), [A, B]),
    (bare(item(A, B)), [A, B]),
    (bare(item(A, D), item(B)), [A, D, B]),
    (bare(item(B), item(A, D), item(C)), [B, A, D, C]),
    (bare(item(A, B), item(B), item(D, E)), [A, B, D, E]),
    (bare('{"id": "c1", "type": "function", "function": ' + item(C) + "}", item(A, B)), [C, A, B]),
], ids=["object", "four", "same", "repeats", "list", "first", "middle", "two-runs", "function-sibling"])
def test_without_the_wrapper_every_call_runs_in_the_written_order(text, calls, caplog):
    pretty = text.replace('"arguments"', '\n "arguments"').replace('}, "name"', '}\n,\n"name"') + "\n"
    for shape in (text, pretty, tagged(text), tagged(text, "")):
        for prose in ("", PROSE):
            reply = prose + "\n\n" + shape if prose else shape
            assert split(reply) == (calls, prose)
            assert not caplog.records
            assert split(reply, allow_missing_args_open=False) == ([], reply)
            caplog.clear()


@pytest.mark.parametrize("bad", REJECTED.values(), ids=REJECTED.keys())
def test_without_the_wrapper_a_bad_member_rejects_the_object_and_its_list(bad):
    for text in (bad, bare(bad), bare(bad, item(D)), bare(item(D), bad), bare(item(D), bad, item(B, C)), bare(item(B, C), bad)):
        stays(text)
        stays(PROSE + "\n\n" + text)
        stays(tagged(text))


@pytest.mark.parametrize("sibling", [
    "null", "7", '"x]"', "[]", "{}", f"[{item(A)}]", f"[{item(B, C)}]", '{"name": "read_file"}', item(D)[:-1],
    '{"name": "read_file", "arguments": {}}', '{"name": "unknown", "arguments": {}}', NATIVE, batch(item(D)),
    '{"name": "read_file", "arguments": {"path": "z"}, "why": "x"}', '{"name": "read_file": "arguments": {"path": "z"}}',
    '{"name": "read_file", "arguments": {"path"]: "z"}}',
])
def test_without_the_wrapper_a_bad_sibling_rejects_the_whole_list(sibling):
    for items in ([sibling, item(A, B), item(D)], [item(D), item(A, B), sibling], [item(D), sibling, item(A, B)]):
        stays(bare(*items))


@pytest.mark.parametrize("text", [
    bare(item(A, B), item(D)).replace("}, {", gap) for gap in ("},, {", "} {", "}\n{", "}: {")
] + [
    item(A, D, B).replace("}", "", 1), bare(item(D), item(A, B).replace("}, ", "}x, "), item(C)),
    bare(item(A, B), item(D).replace("around", 'around"'), item(C)), bare(item(A, B).replace("b.em", 'b.em"]'), item(D)),
    bare(item(A, B).replace('"arguments":', '"arguments":\\', 1), item(D)),
    "[" + bare(item(D), item(A, B)) + "]",
    bare(item(D), item(A, B), ""), "[, " + item(D) + ", " + item(A, B) + "]",
    '{"calls": ' + bare(item(D), item(A, B)), '{"name": "x", "why": bad, "calls": ' + bare(item(D), item(A, B)) + "}",
    *(text + tail for text in (item(A, B), bare(item(D), item(A, B))) for tail in (
        "}", "]", "]}", ",", " done", "\nThen I compare them.", "</tool>", "\n</tool_call>")),
    *("<tool_call>\n" + text for text in (item(A, B), bare(item(D), item(A, B)))),
    tagged(item(A, B)) + "\nThen I compare them.", "```json\n" + tagged(item(A, B)) + "\n```", "Example:\n" + tagged(item(A, B)),
    "<tool_calls>\n" + bare(item(D), item(A, B)) + "\n</tool_calls>",
])
def test_without_the_wrapper_nothing_is_missing_or_left_over(text):
    stays(text)


@pytest.mark.parametrize("wrap", [
    '{"function": @}', '{"type": "function", "function": @}', '{"name": "UseTool", "arguments": @}',
    '{"name": "set_list", "arguments": @}', '{"function": {"name": "UseTool", "arguments": @}}',
    '{"name": "a", "parameters": {"name": "b", "arguments": @}}',
])
def test_a_run_inside_a_call_object_or_made_up_wrapper_stays_text(wrap):
    text = wrap.replace("@", item(A, B))
    stays(text)
    stays(bare(item(D), text))
    for items in ([text], [item(D), text], [text, item(D)], ["null", text, item(D)]):
        for whole in (batch(*items), batch(*items, tail="]"), batch(*items, tail=""),
                      batch(*items).replace("{", '{"thought": "read it", ', 1)):
            for reply in (whole, PROSE + "\n\n" + whole, "Example:\n" + whole, "<tool_call>\n" + whole):
                stays(reply)
    assert split(batch(text) + "\n\n" + item(D)) == ([D], batch(text))


@pytest.mark.parametrize("keys", [("tool", "parameters"), ("name", "parameters"), ("tool", "arguments")])
def test_a_run_with_the_other_key_names_stays_text(keys):
    def other(*calls):
        return item(*calls).replace('"name"', f'"{keys[0]}"').replace('"arguments"', f'"{keys[1]}"')

    assert split(other(A)) == split(batch(other(A))) == ([A], "")
    functions = ", ".join(f'"type": "function", "function": {item(call)}' for call in (A, B))
    for run in (other(A, B), other(A, A), "{" + functions + "}", '{"function": ' + other(A, B) + "}",
                '{"name": "UseTool", "arguments": ' + item(A, B)[:-1] + ', "tool": "x"}}'):
        for text in (run, bare(run), bare(item(D), run), bare(run, item(D)), batch(run), batch(item(D), run), batch(run, item(D))):
            stays(text)
            stays(PROSE + "\n\n" + text)
            stays("<tool_call>\n" + text)
    text = bare(item(D), other(A, B))
    for end in range(text.rindex(f'"{keys[0]}": ') + len(keys[0]) + 3, len(text)):
        stays(text[:end])
        stays(batch(text[1:end], tail=""))


@pytest.mark.parametrize("allowed", [True, False])
def test_a_stray_escape_before_a_brace_does_not_mix_two_objects(allowed):
    broken = '{"name": "read_around", "arguments": \\' + item(D) + "}"
    text = bare(broken) + "\n\n" + item(A)
    assert split(text, allow_missing_args_open=allowed) == ([A], bare(broken))


@pytest.mark.parametrize("before", ["", PROSE + "\n\n", "<tool_call>\n", "It starts with { or [ and goes on.\n\n"],
                         ids=["alone", "prose", "tag", "mention"])
@pytest.mark.parametrize("whole", [item(A, B, C), bare(item(D), item(A, B), item(C)), bare(item(A, B), item(D), item(C))],
                         ids=["object", "sibling-first", "run-first"])
def test_without_the_wrapper_a_cut_runs_nothing(before, whole):
    text = before + whole
    # Up to the colon of the second "name" it is an ordinary cut call.
    for end in range(text.index('"name": "read_file"', text.index(item(A)[:-1]) + 9) + 7, len(text)):
        stays(text[:end])


def test_calls_outside_the_list_still_run():
    for text in (item(A, B), bare(item(C), item(A, B))):
        assert split(item(D) + "\n" + text) == ([D], text)
        assert split(text + "\n" + item(D)) == ([D], text)
        assert split(bare(item(D)) + "\n\n" + text) == ([D], text)
        assert split(text + "\n\n" + batch(item(D))) == ([D], text)
        assert split(text + "\n" + NATIVE) == ([("run_shell", {"command": "rm -rf build"})], text)


@pytest.mark.parametrize("run", [item(A, B), bare(item(D), item(A, B))], ids=["object", "list"])
def test_without_the_wrapper_only_an_announced_batch_runs(run):
    calls = [A, B] if run[0] == "{" else [D, A, B]
    for prose in (PROSE, "I’ll compare the two reads:", "The constants are in `a.em`.\n\nThat works.\n\n" + PROSE):
        assert split(prose + "\n\n" + run) == (calls, prose)
    for where in (*SHOWN.values(), "```json\n@\n```", "~~~\n@", "Done. @", "> @", '"@"', "`@`", "  @", "- @", "Example:\n@",
                  "The model wrote:\n\n@", "Do not run this:\n\n@", "calls = [\n@", "@\n@", "<pre>\n@", '"""\n@',
                  "The broken output was:\n\nLet me read the file.\n\n@", COLON_LINE + "\n\n@", BALANCED + "\n@",
                  json.dumps(RUN) + "\n@"):
        stays(where.replace("@", run))
    stays(json.dumps(run))
    stays(json.dumps(PROSE + "\n" + run))
    stays("The log has " + json.dumps(run) + " in it.")


def test_a_run_without_the_wrapper_in_an_argument_string_is_data():
    quoting = ("write_file", {"path": "doc.md", "content": VALUE + item(A, B) + "\n" + bare(item(A, B), item(D)) + "\n"})
    for allowed in (True, False):
        assert split(item(quoting), allow_missing_args_open=allowed) == ([quoting], "")
        assert split(bare(item(D), item(quoting)), allow_missing_args_open=allowed) == ([D, quoting], "")
    assert split(PROSE + "\n" + item(A, quoting)) == ([A, quoting], PROSE)
    assert split(bare(item(quoting, A), item(D))) == ([quoting, A, D], "")
    stays(item(quoting, A)[:-1] + ', "id": "x"}')
    text = item(A, quoting)
    for end in range(text.index("doc.md"), len(text), 7):
        stays(text[:end])


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("data", [
    '{"name": "Alice", "age": 3}', '{"name": "x", "tags": ["name", "arguments"], "arguments": "none"}', '{"name": "a", "name": "b"}',
    '[{"name": "Alice"}, {"name": "Bob"}]', '{"name": "name", "arguments": "arguments"}', '{"name": {"name": 1}, "arguments": [1]}',
])
def test_plain_data_with_a_name_is_unchanged(data, allowed):
    assert split(data, allow_missing_args_open=allowed) == ([], data)
    assert split(data + "\n" + item(D), allow_missing_args_open=allowed) == ([D], data)
    assert split(bare(data, item(D)), allow_missing_args_open=allowed)[0] == [D]


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("args", [
    '{"name": "a", "arguments": "x", "name": "b"}', '{"tool": "t", "parameters": {}, "tool": "u"}', '{"name": "a", "arguments": {}, "name": "b"}',
    '{"name": "a", "arguments": {}, "arguments": {}}', '{"name": "a", "arguments": "x", "name": "b", "arguments": "y"}',
    '{"arguments": {"name": "a", "arguments": {}, "name": "b"}}', '{"function": {"name": "f", "parameters": {}, "name": "g"}}',
    '{"spec": {"name": "a", "arguments": {}, "name": "b", "arguments": {}}}',
    '{"name": "a", "arguments": {}, "tool": "b", "parameters": {}}',
])
def test_a_repeated_key_inside_the_arguments_does_not_stop_the_call(args, allowed):
    tools = [*TOOLS, _schema_tool("any_args", {}, [])]
    call = ("any_args", json.loads(args))
    text = '{"name": "any_args", "arguments": ' + args + "}"
    for shape in (text, bare(text), tagged(text), '{"type": "function", "function": ' + text + "}"):
        assert split(shape, tools, allow_missing_args_open=allowed) == ([call], "")
    assert split(bare(text, item(D)), tools, allow_missing_args_open=allowed) == ([call, D], "")
    assert split(batch('{"name": "any_args", "arguments": {"name": "a", "arguments": "x", "name": "b"}}'), tools,
                 allow_missing_args_open=allowed) == ([("any_args", {"name": "b", "arguments": "x"})], "")


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("other", ['{"name": "x", "arguments": 1, "name": "y"}', item(A, B)], ids=["data", "run"])
def test_a_comma_outside_brackets_joins_nothing(other, allowed):
    for text in (item(D) + ", " + other, other + ", " + item(D), item(D) + ",\n" + other):
        calls, content = split(text, allow_missing_args_open=allowed)
        assert calls == [D] and other in content


ESCAPED = json.dumps(item(A))[1:-1] + " "


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("unit", [
    ESCAPED, '\\" ', '{\\"', '" \\"', '5" [1, ', "[", "[{", '["', "] ", "{ ", '{"', "\\", item(D) + ", ", item(A, B) + ", ",
    '{"name": "a", "arguments": ', '{"name": "a", "arguments": {}, "name": "b", ', '{"x": 1, "tool_calls": [',
], ids=repr)
def test_the_time_grows_with_the_length_only(unit, allowed):
    def took(size):
        text = "The raw log line was: " + unit * (size // len(unit)) + "\n\n" + PROSE + "\n\n" + item(A, B)
        best = math.inf
        for _ in range(3):
            started = time.perf_counter()
            split_tool_calls(text, TOOLS, allow_missing_args_open=allowed)
            best = min(best, time.perf_counter() - started)
        return best

    # 8 times the text: about 8 times as long, 64 times when quadratic.
    assert took(48_000) < 28 * took(6_000)


def test_large_replies_without_the_wrapper_are_quick():
    calls = [("read_file", {"path": f"{n}.em", "offset": n}) for n in range(20_000)]
    started = time.perf_counter()
    assert split(item(*calls)) == (calls, "")
    text = bare(*[item(*calls[n:n + 4]) for n in range(0, len(calls), 4)])
    assert split(text) == (calls, "")
    stays(text[:-1])
    stays(text[1:-1].replace("}}, {", "}}\n{"))
    stays(item(*calls)[:-1] * 2)
    stays('{"name": "read_file", "arguments": ' * 20_000)
    stays('{"name": "a", "x": [' * 20_000)
    assert time.perf_counter() - started < 20


@pytest.fixture(params=[False, True], ids=["json", "stream"])
def check(request, monkeypatch):
    stream = request.param
    set_settings(Settings(port=8112, ui=False, mlx_mode="off", project_header=True, projects_allowed=("rt_hsr",)))
    monkeypatch.setattr(eventlog, "REQUESTS", eventlog.RequestLog())
    suggest = AsyncMock(return_value=None)
    monkeypatch.setattr(mlx_support.MLX, "suggest", suggest)

    async def send(text, expected, content, *, status="finished"):
        cut = text.index('"name"') + 3
        raw = sse(answer(text[:cut], "typing"), answer(text[cut:-4], "typing"), answer(text[-4:], status))
        qwen = FakeQwen(raw, json_routes=project_routes([]))
        app = create_app(backend_factory=lambda: QwenClient(qwen))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8112") as http:
            response = await http.post("/v1/chat/completions", json={
                "model": "qwen3.8-max@rt_hsr", "stream": stream, "tools": TOOLS,
                "messages": [{"role": "user", "content": "Why does the resolve fail?"}],
            })
        got, calls, finish = unpack(response, stream)
        assert len(qwen.called("stream")) == 1
        suggest.assert_not_awaited()
        assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == expected
        assert len({c["id"] for c in calls}) == len(expected)
        [summary] = eventlog.REQUESTS.recent()
        assert summary.timing.tool_calls == eventlog.REQUESTS.tool_calls == len(expected)
        assert finish == ("tool_calls" if expected else "stop")
        assert (got or "") == content

    return send


async def test_the_live_reply_is_delivered_as_calls(check):
    await check(PROSE + "\n\n" + LIVE, LIVE_CALLS, PROSE)


async def test_three_calls_and_no_text(check):
    await check(batch(item(D), item(A, E)), [D, A, E], "")


async def test_a_key_before_the_list_is_delivered_as_calls(check):
    await check(batch(item(A), item(D)).replace("{", '{"thought": "read it", ', 1), [A, D], "")


UNWRAPPED = {"object": item(A, B), "list": bare(item(D), item(A, B)), "tag": tagged(item(A, B))}


@pytest.mark.parametrize("run", UNWRAPPED.values(), ids=UNWRAPPED.keys())
async def test_a_batch_without_the_wrapper_is_delivered_as_calls(check, run):
    await check(PROSE + "\n\n" + run, [D, A, B] if run[0] == "[" else [A, B], PROSE)


@pytest.mark.parametrize("run, calls", [(RUN, [A, B, D]), (item(A, B), [A, B])], ids=["wrapped", "bare"])
async def test_an_ordinary_lead_in_is_delivered_with_its_calls(check, run, calls):
    prose = "Good, now let me check `a.em` and the tray_show module."
    await check(prose + "\n\n" + run, calls, prose)


@pytest.mark.parametrize("run", [LIVE, *UNWRAPPED.values()], ids=["wrapped", *UNWRAPPED.keys()])
async def test_an_unfinished_answer_delivers_no_calls(check, run):
    text = PROSE + "\n\n" + run
    await check(text, [], text, status="typing")


@pytest.mark.parametrize("text", [
    PROSE + "\n\n" + LIVE.replace('"context": 2', '"context": "2"'),
    PROSE + "\n\n" + batch(item(D), item(A, B), tail=""),
    "The broken output was:\n\n" + LIVE,
    PROSE + "\n\n" + item(A, D)[:-1] + ', "why": 1}',
    bare(item(D), item(A, B))[:-1],
    "The broken output was:\n\n" + item(A, B),
    batch(item(D), '{"name": "UseTool", "arguments": ' + item(A, B) + "}"),
], ids=["bad-sibling", "open-list", "shown", "bare-extra-key", "bare-open-list", "bare-shown", "made-up-wrapper"])
async def test_a_rejected_batch_is_delivered_as_text(check, text):
    await check(text, [], text)
