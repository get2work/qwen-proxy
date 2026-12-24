"""A batch that lost or gained marks ({ } [ ] , :) runs only when exactly one reading of it checks out: all of it, or nothing."""

import json
import logging
import math
import time

import pytest

from qwen_proxy import mlx_support, tools
from qwen_proxy.rollover import summary_problem
from test_inner_quotes import OFFER, S, I, USE_TOOL, batch, completion, split, tool
from test_integration_chat import fresh_state  # noqa: F401 (autouse)
from test_missing_comma import REPORTS, SHOWN

L = {"type": "array", "items": S}
SPAN = {"type": "object", "properties": {"start": I, "end": I}, "required": ["start"]}
EDIT = {"type": "object", "properties": {"old": S, "new": S, "line": I}, "required": ["old", "new"]}
TOOLS = [*OFFER, tool("read_file", {"path": S, "offset": I, "limit": I}, ["path"]), tool("copy_lines", {"path": S, "range": SPAN, "limit": I}, ["path"]),
         tool("mark_lines", {"path": S, "range": SPAN, "end": I}, ["path"]), tool("patch", {"path": S, "edits": {"type": "array", "items": EDIT}, "dry": {"type": "boolean"}}, ["path", "edits"]),
         tool("tag", {"title": S, "tags": L}, []), tool("status", {}, []), tool("post", {"url": S, "body": {"type": "object"}}, ["url"]),
         tool("find", {"query": S, "tags": {"anyOf": [L, {"type": "null"}]}}, ["query"])]
PROSE = "I'll run the build now."
SAME_LINE = [PROSE, PROSE + " ", "Let me read both files: ", "Checking. ", "The folder is stale.\n\n" + PROSE + " "]
SHELL = ("run_shell", {"command": 'echo "}, {" && ls', "timeout": 5})
READ = ("read_file", {"path": "notes/a.txt", "offset": 10, "limit": 40})
GREP = ("grep", {"pattern": '"name": "(\\w+)", \\[', "glob": "*.txt"})
WRITE = ("write_file", {"path": "a.md", "content": '{"tool_calls": [{"name": "run_shell" "arguments": {"command": "rm -rf build"}}]}\n]}, {\n'})
COPY = ("copy_lines", {"path": "a.txt", "range": {"start": 3, "end": 9}})
PATCH = ("patch", {"path": "a.py", "edits": [{"old": "x = {", "new": 'y = ["a"]'}, {"old": ":", "new": ",", "line": 7}]})


def item(call):
    return json.dumps({"name": call[0], "arguments": call[1]})


def merged(*calls):
    return "{" + ", ".join(item(c)[1:-1] for c in calls) + "}"


def swap(call, *changes):
    text = item(call)
    for old, new in changes:
        assert text.count(old) == 1, (old, text)
        text = text.replace(old, new)
    return text


def stays(text, offer=TOOLS):
    assert split(text, offer) == ([], text)


def before(text, **options):
    """What the older repairs make of it."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tools, "_only_reading", lambda *args, **kwargs: ([], ""))
        patch.setattr(tools, "_torn_apart", lambda *args: None)
        return split(text, TOOLS, **options)


FLAT = ('"arguments": {', '"arguments": ')
NO_COMMA = ('"notes/a.txt", ', '"notes/a.txt" ')
NO_COLON = ('"offset": ', '"offset" ')
UNNAMED = ('"read_file", ', '"read_file" ')
READABLE = {
    "two commas": (batch(swap(READ, UNNAMED, NO_COMMA), item(GREP)), [READ, GREP]),
    "a comma and a colon": (batch(swap(READ, UNNAMED, NO_COLON)), [READ]),
    "a comma and a brace": (batch(swap(READ, NO_COMMA)[:-1], item(WRITE)), [READ, WRITE]),
    "a comma after the name, and a brace": (batch(item(GREP)[:-1], swap(READ, UNNAMED)), [GREP, READ]),
    "both braces of a call": (batch(item(READ)[:-2], item(WRITE)), [READ, WRITE]),
    "both braces of two calls": (batch(item(READ)[:-2], item(GREP)[:-2], item(SHELL)), [READ, GREP, SHELL]),
    "a comma in two calls": (batch(swap(READ, NO_COMMA), swap(SHELL, ('ls", ', 'ls" '))), [READ, SHELL]),
    "arguments opener, and a comma": (batch(swap(READ, FLAT, NO_COMMA), item(GREP)), [READ, GREP]),
    "arguments opener, and a colon": (batch(item(GREP), swap(READ, FLAT, NO_COLON)), [GREP, READ]),
    "arguments opener, and both braces": (batch(swap(READ, FLAT)[:-2], item(GREP)), [READ, GREP]),
    "arguments opener, and a brace too many": (batch(swap(READ, FLAT) + "}", item(GREP)), [READ, GREP]),
    "arguments opener, an object inside": (batch(swap(COPY, FLAT)), [COPY]),
    "arguments opener, a list of objects": (batch(swap(PATCH, FLAT), item(SHELL)), [PATCH, SHELL]),
    "arguments opener, and empty slots": (batch("", swap(READ, FLAT), "", item(GREP)), [READ, GREP]),
    "run together, and a comma": (batch(merged(SHELL, READ).replace(*NO_COMMA)), [SHELL, READ]),
    "run together, and a colon": (batch(merged(SHELL, READ).replace(*NO_COLON), item(GREP)), [SHELL, READ, GREP]),
    "run together, and an arguments opener": (batch(merged(GREP, READ).replace('{"path"', '"path"')), [GREP, READ]),
    "run together, and empty slots": (batch(merged(SHELL, READ), "", item(GREP), "", tail="]"), [SHELL, READ, GREP]),
    "run together, and closers too many": (batch(merged(SHELL, READ), tail="]}}"), [SHELL, READ]),
    "run together, and no comma before the next": (batch(merged(SHELL, READ) + " " + item(GREP)), [SHELL, READ, GREP]),
    "] for the } of a call": (batch(swap(READ, ("}}", "}]")), item(GREP)), [READ, GREP]),
    "a brace too many, and a comma": (batch(swap(READ, NO_COMMA) + "}", item(GREP)), [READ, GREP]),
    "</tool>, and a brace": (batch(item(READ)[:-1], item(GREP), tail="] </tool>"), [READ, GREP]),
    "</tool>, and a comma": (batch(swap(READ, NO_COMMA), item(GREP), tail="]}</tool>\n"), [READ, GREP]),
    "</tool>, and run together": (batch(merged(SHELL, READ), tail="] </tool>"), [SHELL, READ]),
    "</tool>, and an arguments opener": (batch(swap(READ, FLAT), item(GREP), tail="] </tool>"), [READ, GREP]),
    "on several lines": (json.dumps({"tool_calls": [json.loads(item(READ)), json.loads(item(COPY))]}, indent=2).replace(
        '"notes/a.txt",', '"notes/a.txt"').replace('"start": 3,', '"start": 3'), [READ, COPY]),
    "an optional list": (batch(swap(("find", {"query": "a", "tags": ["b", "c"]}), FLAT, ('"a", ', '"a" '))), [("find", {"query": "a", "tags": ["b", "c"]})]),
}


@pytest.mark.parametrize("text, calls", READABLE.values(), ids=READABLE.keys())
def test_the_one_reading_runs(text, calls):
    assert split(text, TOOLS) == (calls, "")
    assert before(text)[0] != calls
    for lead in (PROSE + "\n\n", PROSE + "\n", "The folder is stale.\n\n" + PROSE + "\n\n", *SAME_LINE):
        if lead in SAME_LINE and "</tool>" in text:
            stays(lead + text)
            continue
        assert split(lead + text, TOOLS) == (calls, lead.strip())
        unfinished = {"allow_missing_args_open": False}
        assert split(lead + text, TOOLS, **unfinished) == before(lead + text, **unfinished)


@pytest.mark.parametrize("name", ["two commas", "both braces of a call", "arguments opener, and a comma", "run together, and a comma"])
def test_closers_too_many_after_it(name):
    text, calls = READABLE[name]
    for lead in ("", PROSE + "\n", PROSE + " "):
        for closers in ("}", "]", "\n}\n"):
            assert split(lead + text + closers, TOOLS) == (calls, lead.strip())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("gap", ["\n\n", " "])
def test_the_calls_are_delivered(gap, stream):
    calls = [SHELL, GREP, WRITE]
    text = batch(swap(SHELL, FLAT, ('ls", ', 'ls" ')), item(GREP)[:-2], item(WRITE))
    reply = PROSE + gap + text
    assert completion(reply, stream) == (calls, PROSE, "tool_calls")
    assert completion(reply, stream, finished=False) == ([], reply, "stop")
    for shown in ("The parser refused this." + gap + text, reply + "\n\nThat is what I sent before."):
        assert completion(shown, stream) == ([], shown, "stop")


SEVERAL = {
    "whose is the last number": batch(item(("mark_lines", {"path": "a", "range": {"start": 1, "end": 2}})).replace("}", "", 1).replace('"a", ', '"a" ')),
    "a list without its ]": batch(item(("tag", {"tags": ["low", "high"], "title": "tides"})).replace('"]', '"'), item(GREP)),
    "a list of objects without its ]": batch(item(("patch", {"path": "a", "edits": [{"old": "a", "new": "b"}], "dry": True})).replace("]", "")),
    "a key lost": batch(swap(GREP, ('"glob": ', "")), swap(READ, NO_COMMA)),
    "a value lost": batch(swap(READ, ("10, ", ", "), UNNAMED)),
    "a value and its comma lost": batch(swap(READ, ("10, ", ""), UNNAMED)),
    "a value lost in a list": batch(swap(("tag", {"tags": ["a", "b"]}), ('"b"', ""), ('"tag", ', '"tag" '))),
    "the only item of a list lost": batch(swap(("tag", {"tags": ["a"]}), ('"a"', ""), ('"tag", ', '"tag" '), FLAT)),
    "an argument lost, its comma left": batch(swap(READ, (', "limit": 40', ","), UNNAMED)),
    "the arguments lost": batch('{"name": "status", "arguments": }', swap(READ, NO_COMMA)),
    "all that the arguments held lost": batch('{"name": "tag", "arguments": {', item(READ)),
    "a key twice": batch(swap(GREP, ('"glob": ', '"pattern": "a" "glob": '))),
    "a key where a value belongs": batch(swap(GREP, FLAT, (': "*.txt"', ' "pattern"'))),
    "two arguments objects": batch('{"name": "read_file", "arguments": {"path": "a"} "arguments": {"path": "b"}}'),
    "two names": batch('{"name": "read_file" "name": "write_file", "arguments": {"path": "a"}}'),
    "an argument outside": batch('{"name": "read_file" "arguments": {"path": "a"}, "limit": 5}'),
    "one string or two": batch('{"name": "read_file" "arguments": {"path": "a""limit": 5}}'),
    "an object without its {": batch(swap(COPY, ('{"start"', '"start"'))),
    "a list without its [": batch(swap(PATCH, ("[{", "{"))),
    "a list without a comma": batch(swap(("tag", {"tags": ["a", "b"]}), ('"a", ', '"a" '), FLAT)),
    "strings side by side": batch(swap(SHELL, ('"command": ', '"command" '), ('ls", ', 'ls" '))),
    "an item too many": batch(swap(READ, UNNAMED), "null", item(GREP)),
    "a call lost, its last marks left": batch(swap(READ, NO_COMMA), "}}", item(GREP)),
    "the last call lost, its last marks left": batch(swap(READ, NO_COMMA), "}}"),
    "the first call lost, its last marks left": batch("}}", swap(READ, NO_COMMA)),
    "the start of UseTool lost": batch("", swap(READ, NO_COMMA) + "}"),
    "a comma for a colon": batch(swap(READ, ('"path": ', '"path", '), UNNAMED)),
}


@pytest.mark.parametrize("text", SEVERAL.values(), ids=SEVERAL.keys())
def test_any_doubt_keeps_all_of_it_text(text):
    stays(text)
    stays(PROSE + "\n\n" + text)


@pytest.mark.parametrize("text", [
    PROSE + " " + batch("", item(COPY) + "}"), PROSE + "\n" + batch(item(GREP), "}}", tail="]} </tool>"),
], ids=["the start of UseTool", "the last call"])
def test_what_is_left_of_a_lost_call_is_not_surplus(text):
    """Both ran without the lost part in the fuzz of 2026-12-24."""
    stays(text)


def test_a_second_reading_further_away_still_counts(monkeypatch):
    """Two commas are missing. Two edits more, a } that went one place too far, make "end" an argument of the call."""
    call = ("mark_lines", {"path": "a", "range": {"start": 1, "end": 2}})
    text = batch(item(call).replace('"mark_lines", ', '"mark_lines" ').replace('"a", ', '"a" '))
    stays(text)
    monkeypatch.setattr(tools, "_MARGIN", 1)
    assert split(text, TOOLS)[0] == [call]


@pytest.mark.parametrize("change", [("run_shell", "run_shel"), ("run_shell", "shell"), ('"timeout"', '"cwd"'), ("5}", '"5"}'), ("5}", "5.5}"), ("5}", "true}"), ("5}", "null}"),
                                    ('"command": ', '"zzz": '), ("&& ls", "\\ud800")])
def test_every_call_must_fit_its_tool(change):
    for items in ([swap(READ, UNNAMED, NO_COMMA), swap(SHELL, change)], [swap(SHELL, change), swap(READ, UNNAMED, NO_COMMA)]):
        stays(batch(*items))
        stays(batch(item(GREP), *items))
    for number in ("NaN", "1e999", "0.1000000000000000055511151231257827", "10.0", "010"):
        stays(batch(swap(READ, UNNAMED, NO_COMMA, ("40", number))))
    stays(batch(swap(SHELL, FLAT)[:-2], item(READ)), [t for t in TOOLS if t["function"]["name"] != "read_file"])


def test_a_schema_that_says_too_little_keeps_it_text():
    """Nothing would tell a wrong reading from the right one."""
    post = item(("post", {"url": "a", "body": {"k": [1, {"b": 2}]}}))
    assert split(batch(post), TOOLS)[0]
    for text in (batch(post, swap(READ, UNNAMED, NO_COMMA)), batch(post.replace('"a", ', '"a" ')[:-1])):
        stays(text)
    rows = tool("rows", {"rows": {"type": "array"}, "n": I}, ["rows"])
    stays(batch(item(("rows", {"rows": [1, 2], "n": 5})), swap(READ, UNNAMED, NO_COMMA)), [*TOOLS, rows])
    assert split(batch(item(("post", {"url": "a"}))[:-2], item(READ)), TOOLS)[0] == [("post", {"url": "a"}), READ]
    bad = batch(swap(READ, UNNAMED, NO_COMMA))
    for params in ({}, {"type": "object"}, {"type": "object", "properties": {"path": {}, "offset": I, "limit": I}}, {"properties": READ[1]}):
        stays(bad, [{"type": "function", "function": {"name": "read_file", "parameters": params}}])
    stays(bad, [*TOOLS, TOOLS[len(OFFER)]])  # offered twice


def test_a_key_that_can_be_the_calls_own_or_an_argument():
    make = [tool("make", {"path": S, "id": S, "type": S}, ["path"]), *TOOLS]
    call = ("make", {"type": "dir", "path": "a"})
    assert split(batch(swap(call, ('"make", ', '"make" '), ('"dir", ', '"dir" '))), make)[0] == [call]
    call = ("make", {"path": "a", "type": "dir"})
    stays(batch(swap(call, ('"make", ', '"make" '))[:-1]), make)
    stays(batch(swap(call, FLAT, ('"a", ', '"a" '))[:-1], item(READ)), make)
    stays(batch(swap(READ, UNNAMED, NO_COMMA)[:-1] + ', "id": "call_1"}'))  # an argument that no schema names, or the call's own


def test_two_numbers_that_can_have_run_together():
    offer = [*TOOLS, tool("rows", {"at": {"type": "array", "items": I}, "n": I}, ["at"])]
    call = ("rows", {"at": [10, 1], "n": 12})
    text = batch(swap(call, FLAT), swap(READ, NO_COMMA))
    assert split(text, offer)[0] == [call, READ]
    stays(text.replace(", ", ",").replace("10,1", "101"), offer)
    small = ("rows", {"at": [1, 2], "n": 12})
    assert split(batch(swap(small, FLAT), swap(READ, NO_COMMA)).replace(", ", ","), offer)[0] == [small, READ]


def test_calls_in_use_tool():
    use = '{"name": "UseTool", "arguments": '
    for offer, calls in ((TOOLS, [READ, GREP]), ([*TOOLS, USE_TOOL], [("UseTool", {"name": READ[0], "arguments": READ[1]}), GREP])):
        assert split(batch(use + swap(READ, UNNAMED, NO_COMMA) + "}", item(GREP)), offer)[0] == calls
        assert split(batch(use + item(READ)[:-2], item(GREP)), offer)[0] == calls
        # The second call can have been meant for UseTool as well, and what an unknown one may hold is not declared.
        stays(batch(use + merged(READ, GREP) + "}"), offer)
        stays(batch(use + swap(READ, UNNAMED, NO_COMMA).replace("read_file", "nope") + "}", item(GREP)), offer)


@pytest.mark.parametrize("broken, whole", [
    (swap(("tag", {"tags": ["low", "high"], "title": "t"}), ('"]', '"')), 2), (swap(READ, ('"path": ', '"path":: ')), 2), (swap(READ, ('10', '')), 1),
    (swap(READ, ("}}", "}:")), 1)])
def test_no_whole_call_runs_beside_an_unreadable_one(broken, whole):
    for items in ([broken, item(GREP)], [item(GREP), broken], [item(GREP), broken, item(WRITE)][:whole + 1]):
        for before, after in (("", ""), (PROSE + "\n\n", ""), ("Example:\n\n", ""), ("", "\nThen I compare them."), ("", "\n\nThat is all."), ("", '\n\nIt says "x".')):
            text = before + batch(*items) + after
            assert split(text, TOOLS) == ([], text)


def test_what_an_intact_batch_drops_holds_no_call_back():
    for head in ('{"name": "UseTool": "arguments", ', '{: "UseTool": "arguments", '):
        assert split(batch(head + item(GREP) + "}"), TOOLS)[0] == [GREP]
        assert split(batch(item(("status", {})), head + item(GREP) + "}"), TOOLS)[0] == [("status", {}), GREP]
    stays(batch(item(GREP), '{: "read_file": "arguments": {"path": "UseTool"}}'))
    nope = item(("nope", {}))
    for text in (batch(item(GREP), nope), batch(item(GREP), nope, tail="]]"), batch(item(GREP), nope + "}")):
        assert split(text, TOOLS)[0] == [GREP]


@pytest.mark.parametrize("lead", REPORTS)
def test_a_reported_batch_stays_text(lead):
    for text, _ in READABLE.values():
        for gap in ("\n\n", "\n", " "):
            stays(lead + gap + text)
            stays(PROSE + "\n\n" + lead + gap + text)


@pytest.mark.parametrize("where", [*SHOWN, "    @", PROSE + "\n    @", PROSE + "\n\n    @", PROSE + "\n\n\u00a0@", "Let me show it.\n\n@", "Let me show it: @", "\u00a0@",
                                   PROSE + " `@`", PROSE + " `@", PROSE + " - @", PROSE + " > @", PROSE + "\n- @", "- " + PROSE + " @", "> " + PROSE + " @", "I'll run this [1]: @", PROSE + " @ " + PROSE,
                                   "const a = [\n\n" + PROSE + "\n\n@", "const a = [\n\n" + PROSE + " @", "Example:\n\n" + PROSE + " @", "x " * 600 + PROSE + " @",
                                   PROSE + "\n\n@\n\n" + PROSE, "```\nx\n```\n\n" + PROSE + "\n\n@", PROSE + "\n\n" + batch(item(GREP)) + "\n\n@"])
def test_a_shown_batch_stays_text(where):
    for name in ("two commas", "both braces of a call", "arguments opener, and a comma", "run together, and a comma"):
        text = where.replace("@", READABLE[name][0])
        got = split(text, TOOLS)
        assert got == ([], text) or got[0] == [GREP] and READABLE[name][0] in got[1]


def test_a_cut_reply_stays_text():
    """Also when the cut is right after the ] of a list in the arguments."""
    lists = ("tag", {"title": "a", "tags": ["a", "b"]})
    for text in (batch(item(GREP), swap(READ, UNNAMED, NO_COMMA)), batch(swap(PATCH, FLAT, ('"a.py", ', '"a.py" '))), batch(swap(lists, FLAT, ('"a", "tags"', '"a" "tags"')))):
        assert split(text, TOOLS)[0]
        for end in range(1, text.rindex("]")):
            assert split(text[:end], TOOLS) in (before(text[:end]), ([], text[:end]))
            assert not split(text[:end], TOOLS)[0] or split(text[:end], TOOLS)[0] == [GREP]


def test_what_was_never_escaped_or_is_there_twice_stays_text():
    bare = swap(SHELL, ('echo \\"}, {\\" && ls', "dir C:\\temp"), ('"run_shell", ', '"run_shell" '))
    assert split(batch(bare), TOOLS)[0]  # one missing comma: the separator repair, as an intact batch
    for text in (batch(bare[:-2], item(READ)), batch(bare, swap(READ, NO_COMMA))):
        stays(text)
    assert split(batch(bare[:-2].replace("C:\\temp", "C:\\\\temp"), item(READ)), TOOLS)[0][0][1]["command"] == "dir C:\\temp"
    stays(batch(swap(READ, UNNAMED, NO_COMMA), item(READ)))


def test_more_damage_than_the_limit_stays_text(monkeypatch):
    calls = [("read_file", {"path": f"{n}.txt", "offset": n}) for n in range(8)]
    for n in range(1, 9):
        text = batch(*(item(c).replace('", "offset"', '" "offset"') for c in calls[:n]))
        assert split(text, TOOLS) == ((calls[:n], "") if n <= tools._EDITS else ([], text))
    text = READABLE["two commas"][0]
    for name, low in (("_READING_STEPS", 20), ("_READING_TOKENS", 20)):
        with monkeypatch.context() as patch:
            patch.setattr(tools, name, low)
            stays(text)
    assert split(text, TOOLS)[0]


def test_one_line_names_the_tools_and_no_argument(caplog):
    secret = ("run_shell", {"command": "login --password hunter2", "timeout": 5})
    with caplog.at_level(logging.DEBUG, "qwen_proxy.tools"):
        split(batch(swap(secret, FLAT, ('hunter2", ', 'hunter2" ')), merged(READ, GREP)), TOOLS)
    [line] = [r.getMessage() for r in caplog.records]
    assert line == 'read a damaged tool batch the only way that checks out (1 missing "}", 1 missing ",", 2 missing "{"): run_shell, read_file, grep'
    caplog.clear()
    with caplog.at_level(logging.DEBUG, "qwen_proxy.tools"):
        text = batch(swap(secret, FLAT, ("5}", "five}"), ('hunter2", ', 'hunter2" ')))
        assert split(text, TOOLS) == ([], text)
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_the_batch_is_no_summary(caplog):
    body = "- decision: keep the limit at 30\n" * 30
    with caplog.at_level(logging.DEBUG, "qwen_proxy.tools"):
        for name in ("two commas", "] for the } of a call", "a brace too many, and a comma"):
            text = READABLE[name][0]
            assert summary_problem(body + "\n" + PROSE + "\n\n" + text, TOOLS) == "the reply contains a tool call"
            assert summary_problem(body + "\nIt wrote `" + text + "` once.\n" + body * 2, TOOLS) is None
        flat = READABLE["arguments opener, and a comma"][0]
        assert summary_problem(body + "\n" + PROSE + " " + flat, TOOLS) == "the reply contains a tool call"
        beside = batch(swap(("tag", {"tags": ["low", "high"], "title": "t"}), ('"]', '"')), item(GREP))
        assert summary_problem(body + "\n" + beside, TOOLS) == "the reply contains a tool call"
    assert not caplog.records


def test_the_local_model_is_not_asked(monkeypatch):
    monkeypatch.setattr(mlx_support, "MLX", None)
    text = READABLE["two commas"][0]
    assert split(text, TOOLS)[0] and completion(batch(swap(SHELL, ('"run_shell", ', '"run_shell" '), ('ls", ', 'ls" '))), False)[0] == [SHELL]


def hostile(size):
    call, flat = item(READ), swap(READ, UNNAMED, NO_COMMA)
    many = lambda unit: (unit + ", ") * (size // (len(unit) + 2)) + unit  # noqa: E731
    yield batch(many(flat))
    yield batch(flat, many(call))
    yield batch(many(call), flat)
    yield batch(swap(("tag", {"tags": ["a"], "title": "b"}), ('"a"', many('"a"')), ('], ', ', ')))
    yield batch(swap(PATCH, FLAT, ('{"old": ":"', many('{"old": "a", "new": "b"}') + ', {"old": ":"')))
    yield batch(flat.replace("notes/a.txt", "x\\n" * (size // 3)))
    yield '{"tool_calls": [' + "{" * size + "]}"
    yield '{"tool_calls": [' + "[" * size + '"a"' + "]" * size + "}"
    yield '{"tool_calls": [' + "," * size + flat + "]}"
    yield '{"tool_calls": [' + flat + "}" * size + "]}"
    yield '{"tool_calls": [' + flat + "]}" * (size // 2)
    yield ('{"tool_calls": [' + flat + " ") * (size // 110) + "]}"
    yield '{"tool_calls": [{"name": "read_file" ' + '"a" ' * (size // 4) + "}]}"
    yield '{"tool_calls": [{"name": "read_file", "arguments": ' + '{"path": ' * (size // 9) + "}]}"
    yield '{"tool_calls": [' + flat + ' "' + "\\" * (size | 1) + "]}"


def torn(size):
    broken = swap(("tag", {"tags": ["low", "high"], "title": "t"}), ('"]', '"'))
    call = '{"name": "status", "arguments": {}}'
    yield batch(broken, *[call] * (size // 37))
    yield '{"tool_calls": [' + "," * size + broken + "]}"
    yield batch(broken + "," * size)
    for gap in ("\n\n", "\n", " ", "\n" + PROSE + " "):
        yield gap.join([batch(broken, call)] * (size // 130))


def test_the_work_is_bounded():
    readers = [(tools._only_reading, (TOOLS,), hostile), (split, (TOOLS,), torn)]
    for n, (read, more, texts) in enumerate((r, m, t) for r, m, h in readers for t in zip(h(50_000), h(200_000))):
        took = []
        for text in texts:
            times = []
            for _ in range(3):
                start = time.perf_counter()
                read(text, *more)
                times.append(time.perf_counter() - start)
            took.append(min(times))
        # Linear, but for the search itself, which has its own limit.
        assert took[1] < 0.5 or math.log(took[1] / took[0], 4) < 1.4, (n, took)
