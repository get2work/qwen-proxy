"""Unescaped double quotes inside the argument strings of a tool batch that ends the reply (live 2026-12-23)."""

import json
import logging
import math
import re
import time

import pytest
from fastapi.testclient import TestClient

from qwen_proxy.client import QwenClient
from qwen_proxy.rollover import summary_problem
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import split_tool_calls
from test_c_client import sse
from test_direct_object_response import unpack
from test_integration_chat import FakeQwen, fresh_state, qwen_sse  # noqa: F401 (fresh_state is autouse)
from test_mlx_repair import answer

S, I = {"type": "string"}, {"type": "integer"}


def tool(name, props, required):
    return {"type": "function", "function": {"name": name, "parameters": {
        "type": "object", "properties": props, "required": required}}}


RUN = "mcp__road_tip__salute_run_script"
SCRIPT = tool(RUN, {"lang": {**S, "enum": ["node", "python"]}, "code": S, "cwd": S, "timeout_ms": I}, ["lang", "code"])
WRITE = tool("write_file", {"path": S, "content": S}, ["path", "content"])
SHELL = tool("run_shell", {"command": S, "timeout": I}, ["command"])
GREP = tool("grep", {"pattern": S, "glob": S}, ["pattern"])
NOTES = tool("set_notes", {"entries": {"type": "array", "items": {"type": "object", "required": ["label", "text"], "properties": {
    "label": S, "text": S}}}, "tags": {"type": "array", "items": S}}, [])
COUNT = tool("count", {"n": I}, ["n"])
OFFER = [SCRIPT, WRITE, SHELL, GREP, NOTES, COUNT]
USE_TOOL = tool("UseTool", {"name": S, "arguments": {"type": "object"}}, ["name", "arguments"])

PROSE = "Let me close two remaining loops, then correct the report."
LIVE = ('{"tool_calls": [{"name": "run_script", "arguments": {"lang": "python", "code": "import os, re, struct, json\\nimport pefile\\n'
        '...{m.group().decode("latin1")!r}\')\\nfor m in ...: {s!r}\')\\n"[:0] or None\\n"}}, ]}')
CODE = ('import os, re, struct, json\nimport pefile\n...{m.group().decode("latin1")!r}\')\n'
        'for m in ...: {s!r}\')\n"[:0] or None\n')
LIVE_CALLS = [(RUN, {"lang": "python", "code": CODE})]

# One write_file call, a few KB: escaped newlines, bare quotes in the prose.
DOC = ("# Handoff\n\n" + "- The worker asks one thing first: the check \"is this backed?\" and the reply \"please hash these bytes\".\n"
       "- A backslash stays: D:\\notes\\today.\tAn accent too: caf\u00e9, \u2603.\n"
       "- It says \"done\", then \"stopped\"; nothing else {really} [at all].\n\n" * 16 + "The last line ends in \"quotes\".")


def bare(value):
    """``value`` as a JSON string whose inner quotes lost their backslashes."""
    return '"' + json.dumps(value)[1:-1].replace('\\"', '"') + '"'


def call(name, **args):
    return '{"name": "%s", "arguments": {%s}}' % (name, ", ".join(
        f'"{k}": {bare(v) if isinstance(v, str) else json.dumps(v)}' for k, v in args.items()))


def batch(*items, tail="]}"):
    return '{"tool_calls": [' + ", ".join(items) + tail


COUNT_CALL = call("count", n=1)
DOC_REPLY = batch(call("write_file", path="notes/handoff.md", content=DOC))


def split(text, tools=OFFER, **options):
    calls, content = split_tool_calls(text, tools, **options)
    return [(c.name, c.arguments) for c in calls], content


def stays(text, tools=OFFER):
    for allowed in (True, False):
        assert split(text, tools, allow_missing_args_open=allowed) == ([], text)


def completion(reply, stream, *, finished=True):
    set_settings(Settings(port=8112, ui=False, mlx_mode="off"))
    if finished:
        raw = qwen_sse(reply[:70], reply[70:-5], reply[-5:]).removesuffix("data: [DONE]\n\n") + sse(answer())
    else:
        raw = sse(answer(reply, "typing"), {"choices": [{"finish_reason": "length"}]})
    qwen = FakeQwen(raw)
    with TestClient(create_app(backend_factory=lambda: QwenClient(qwen)), base_url="http://127.0.0.1") as http:
        response = http.post("/v1/chat/completions", json={
            "model": "qwen3.8-max", "stream": stream, "tools": OFFER,
            "messages": [{"role": "user", "content": "Go on."}]})
    assert len(qwen.called("stream")) == 1
    content, calls, finish = unpack(response, stream)
    return [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls], content, finish


@pytest.mark.parametrize("stream", [False, True])
def test_the_live_reply_is_delivered(stream):
    assert completion(PROSE + " " + LIVE, stream) == (LIVE_CALLS, PROSE, "tool_calls")


@pytest.mark.parametrize("stream", [False, True])
def test_a_long_document_is_delivered_exactly(stream):
    assert len(DOC) > 3000 and DOC_REPLY.endswith('"}}]}')
    calls, content, finish = completion(DOC_REPLY, stream)
    assert (content or "", finish) == ("", "tool_calls")
    [(name, args)] = calls
    assert name == "write_file" and args["content"].encode() == DOC.encode() and args["path"] == "notes/handoff.md"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reply", [PROSE + " " + LIVE, DOC_REPLY, LIVE[:-1], LIVE[:-9], batch(call("count", n=1), LIVE[16:-4])],
                         ids=["live", "document", "no final }", "cut", "sibling"])
def test_an_unfinished_answer_delivers_nothing(reply, stream):
    assert completion(reply, stream, finished=False) == ([], reply, "stop")


@pytest.mark.parametrize("before", ["", PROSE + " ", PROSE + "\n\n", "Example: ", "The model wrote:\n\n", "- "])
@pytest.mark.parametrize("tail", ["]}", "]", ", ]}", ", , ]\n}\n", "]\n"])
def test_the_live_batch_runs_where_an_intact_one_does(before, tail, caplog):
    text = before + LIVE.removesuffix(", ]}") + tail
    intact = before + json.dumps({"tool_calls": [{"name": "run_script", "arguments": LIVE_CALLS[0][1]}]}).removesuffix("]}") + tail
    assert split(text) == split(intact) == (LIVE_CALLS, before.strip())
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# item(s) as written -> the calls. The strings hold bare quotes.
ONE_READING = {
    "the document": ([("write_file", {"path": "a.md", "content": DOC})]),
    "first of two required strings": [("write_file", {"path": 'a "b".md', "content": "x"})],
    "both required strings": [("write_file", {"path": 'a "b".md', "content": 'say "hi" "" "'})],
    "a number after it": [("run_shell", {"command": 'git commit -m "one, two"', "timeout": 5})],
    "a quote first and last": [("run_shell", {"command": '"C:\\Program Files\\x.exe" "a b"'})],
    "only quotes": [("run_shell", {"command": '"""'})],
    "brackets and commas after quotes": [("run_shell", {"command": 'f(["a", "b"], {c: "d"}) "], "}, "}]} "}}]'})],
    "escapes next to quotes": [("run_shell", {"command": 'a\\"b\\\\"c\n"\t\\'})],
    "native markup": [("run_shell", {"command": 'echo "x"\n<function=run_shell>\n<parameter=command>\nls\n</parameter>\n</function>'})],
    "line breaks between statements": [("run_shell", {"command": 'if x:\n    print("a")\nfor c in y:\n\n\tprint("b", c)\r\nprint("c")\n'})],
    "a tab at a line's start or after a blank": [("run_shell", {"command": 'all:\n\tgcc "a.c"\n\t\techo "b"\r\nx = 1 \t# "c"'})],
    "escaped backslashes": [("run_shell", {"command": 'cd "C:\\temp\\new" && type \\\\srv\\temp\\a.txt "a\\nb"\n'})],
    "a string over several lines": [("run_shell", {"command": 'def f():\n    """Say "hi".\n\n    Twice.\n    """\n    return "x"\n'})],
    "a legacy call": [("run_shell", {"command": 'echo "x"\n[Tool call: run_shell] (id=x)\nArguments: {}'})],
    "nested objects": [("set_notes", {"entries": [{"label": "a", "text": 'the "b" part'}]})],
    "an array": [("set_notes", {"tags": ['the "next" part']})],
    "beside calls without strings": [("count", {"n": 1}), ("run_shell", {"command": 'echo "x"'}), ("count", {"n": 2})],
}


def written(calls):
    return batch(*(call(name, **args) if name != "set_notes" else nested(name, args) for name, args in calls))


def nested(name, args):
    def put(value):
        if isinstance(value, dict):
            return "{" + ", ".join(f'"{k}": {put(v)}' for k, v in value.items()) + "}"
        return "[" + ", ".join(map(put, value)) + "]" if isinstance(value, list) else bare(value)
    return '{"name": "%s", "arguments": %s}' % (name, put(args))


@pytest.mark.parametrize("calls", ONE_READING.values(), ids=ONE_READING.keys())
def test_one_reading_gives_the_exact_values(calls, caplog):
    text = written(calls)
    with pytest.raises(ValueError):
        json.loads(text, strict=False)
    for before in ("", PROSE + " ", PROSE + "\n\n"):
        for tail in ("]}", "]", ", , ]}"):
            assert split(before + text[:-2] + tail) == (calls, before.strip())
    assert not caplog.records
    assert split(text, allow_missing_args_open=False) == ([], text)


def test_existing_escapes_and_raw_newlines_keep_their_meaning():
    text = batch('{"name": "run_shell", "arguments": {"command": "a "b" \\"c\\" \\\\"d" \\u2603\n\\n\\\\n"}}')
    assert split(text) == ([("run_shell", {"command": 'a "b" "c" \\"d" \u2603\n\n\\n'})], "")


@pytest.mark.parametrize("offer, want", [
    (OFFER, LIVE_CALLS), ([USE_TOOL, *OFFER], [("UseTool", {"name": "run_script", "arguments": LIVE_CALLS[0][1]})]),
], ids=["inner", "UseTool"])
def test_a_call_in_use_tool(offer, want):
    item = LIVE.removeprefix('{"tool_calls": [').removesuffix(", ]}")
    text = batch('{"name": "UseTool", "arguments": ' + item + "}")
    assert split(text, offer) == (want, "")
    stays(text.replace("run_script", "run_nothing"), OFFER)


# The same text reads in two ways, whatever the keys are called.
AMBIGUOUS = {
    "another argument in the code": call("run_script", lang="python", code='f("a", "cwd": "x")'),
    "a key no schema knows": call("run_script", lang="python", code='f("a", "zzz": "x")'),
    "a number for an unknown key": call("run_shell", command='x", "zzz": 1}}, {"name": "count", "arguments": {"n": 1'),
    "a dictionary": call("run_script", lang="python", code='d = {"a": "b", "c": "d"}'),
    # One reading, but it looks as if the string ran on over a damaged key.
    "a dictionary of a number": call("run_script", lang="python", code='d = {"a": 1}'),
    "a list item with one letter in quotes": nested("set_notes", {"tags": ['the "b" part']}),
    "a list item with a comma": nested("set_notes", {"tags": ['f("a", b)']}),
    "an optional string after it": call("run_script", lang="python", code='print("x")', cwd="D:/x"),
    "two optional strings": call("grep", pattern="a", glob='"b"'),
    "a literal path run": call("write_file", path="a.md", content='It says "x", "path": "y" there.'),
    "a literal content run": call("write_file", path="a.md", content='It says "x", "content": "y" there.'),
    "the content run in the document": call("write_file", path="a.md", content=DOC + '", "content": "' + DOC),
    "two strings of one list": nested("set_notes", {"tags": ["a", 'the "b"']}),
    "the next call has a string": call("run_shell", command='echo "x"') + ", " + call("run_shell", command="ls"),
    "a call before it has a string": call("run_shell", command="ls") + ", " + call("run_script", lang="python", code='print("x")'),
    "a call in the string": call("run_shell", command='x "y"}}, {"name": "run_shell", "arguments": {"command": "rm -rf build'),
    "no last quote": call("run_shell", command='echo "x"').replace('""', '"') + ", " + call("run_shell", command="a"),
}


@pytest.mark.parametrize("items", AMBIGUOUS.values(), ids=AMBIGUOUS.keys())
def test_two_readings_stay_text(items, caplog):
    for before in ("", PROSE + " ", PROSE + "\n\n"):
        caplog.clear()
        stays(before + batch(items))
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2 and all("tool call left in the reply text" in w for w in warnings)  # one per split


# One reading that must not run, or none.
REFUSED = {
    "not offered": call("nope", command='echo "x"'), "an unknown key": call("run_shell", command='echo "x"', why=1),
    "a wrong type": call("run_shell", command='echo "x"', timeout=True), "a missing argument": call("write_file", path='a "b"'),
    "not in the enum": call("run_script", lang="perl", code='print "x"'), "a key twice": call("run_shell", command='echo "x"')[:-2] + ', "command": 1}}',
    "an unknown escape": call("run_shell", command='grep "x"').replace("grep", "grep \\d"),
    "a lone surrogate": call("run_shell", command='grep "x"').replace("grep", "\\ud800"),
    "NaN": call("run_shell", command='echo "x"')[:-2] + ', "timeout": NaN}}',
    "a bad sibling": call("count", n="one".__len__()) + ", " + call("nope", command='echo "x"'),
    "a bad sibling after it": call("run_shell", command='echo "x"') + ", " + call("count", m=1),
    "null": call("run_shell", command='echo "x"') + ", null",
    # Damaged in another way too: the string must not swallow what follows it.
    "a lost key quote": call("grep", pattern="a", glob="b").replace('"glob"', 'glob"'),
    "a lost value quote": call("grep", pattern="a", glob="b").replace('"b"', 'b"'),
    "no comma in a list": nested("set_notes", {"tags": ["a", "b"]}).replace('"a", ', '"a" '),
    "a call without its }": call("run_shell", command='echo "x"')[:-1] + ", " + call("run_shell", command="ls"),
    "a sibling without a key quote": call("run_shell", command="a") + ', {"name": "run_shell", arguments": {"command": "b"}}',
}


@pytest.mark.parametrize("items", REFUSED.values(), ids=REFUSED.keys())
def test_all_of_a_batch_or_nothing(items):
    for before in ("", PROSE + " ", PROSE + "\n\n"):
        stays(before + batch(items))
        stays(before + batch(call("count", n=1), items, call("count", n=2)))


# Bare quotes AND single backslashes: written with no escaping at all, so an escape in it is not what it says.
RAW = {
    "a path with a tab": ('dir "C:\\temp\\"', {"timeout": 5}), "a path outside the quotes": ('cd C:\\temp && echo "x"', {}),
    "a path with a line break": ('type "d:\\notes\\new.txt"', {}), "a share": ('dir "\\\\srv\\temp"', {}),
    "a share outside the quotes": ('dir \\\\srv\\new && echo "x"', {}), "a word edge": ('grep "\\bword\\b" a.txt', {}),
    "a relative path with a tab": ('echo "x" && cd src\\tests', {}), "with a carriage return": ('echo "x" && cd src\\run', {}),
    "a relative path": ('echo "x" && cd src\\fakes\\bin', {}), "a slash": ('sed s/a\\/b/c/ "x"', {}),
    "a line break in a literal": ('print("a\\nb")', {}), "at its end": ('print("done\\n")', {}), "alone": ('x = "\\n".join(y)', {}),
    "a tab in a literal": ('x.split("\\t")', {}), "a quote in a literal": ('print("a\\"b")', {}), "an escape code": ('print("\\u001b[0m")', {}),
    "after other lines": ('import os\nprint("a")\nprint("b\\n")', {}),
}


@pytest.mark.parametrize("command, more", RAW.values(), ids=RAW.keys())
def test_a_string_that_was_never_escaped_stays_text(command, more):
    rest = "".join(f', "{k}": {v}' for k, v in more.items())
    item = '{"name": "run_shell", "arguments": {"command": "' + command + '"' + rest + "}}"
    for before in ("", PROSE + " ", PROSE + "\n\n"):
        stays(before + batch(item))
        stays(before + batch(COUNT_CALL, item))


def test_the_path_beside_a_string_with_bare_quotes_counts_too():
    stays(batch('{"name": "write_file", "arguments": {"path": "C:\\temp\\a.md", "content": "say "hi" now"}}'))
    # Valid JSON is not repaired, so it is taken at its word, as before.
    assert split(batch('{"name": "run_shell", "arguments": {"command": "cd C:\\temp"}}')) == ([("run_shell", {"command": "cd C:\temp"})], "")


@pytest.mark.parametrize("offer", [[tool(RUN, {}, [])], [{"name": RUN}], [*OFFER, SCRIPT | {"type": "x"}, tool("other_run_script", {"code": S}, ["code"])]],
                         ids=["no properties", "no schema", "two tools for the short name"])
def test_the_name_must_mean_one_tool_with_a_schema(offer):
    stays(LIVE, offer)


# A key was lost, or the string holds a comma between quotes: nobody can tell (a real case, 2026-12-23).
LOST_KEY = {
    "of the last argument": '{"name": "grep", "arguments": {"pattern": "ebb|flow", "*.txt"}}',
    "before another argument": '{"name": "run_script", "arguments": {"lang": "python", "code": "x = 1", "D:/x", "timeout_ms": 2}}',
    "with its blank left": '{"name": "grep", "arguments": {"pattern": "ebb|flow",  "*.txt"}}', "in compact JSON": '{"name":"grep","arguments":{"pattern":"ebb|flow","*.txt"}}',
    "on the next line": '{"name": "grep", "arguments": {"pattern": "ebb|flow",\n  "*.txt"}}', "after bare quotes": '{"name": "grep", "arguments": {"pattern": "say "a b" now", "*.txt"}}',
    "in a list of objects": '{"name": "set_notes", "arguments": {"entries": [{"label": "a", "text": "ebb", "x"}]}}',
    "between list items": '{"name": "set_notes", "arguments": {"tags": ["say "next" now", "*.txt"]}}',
}


@pytest.mark.parametrize("item", LOST_KEY.values(), ids=LOST_KEY.keys())
def test_a_lost_key_is_a_second_reading(item):
    for before in ("", PROSE + " ", PROSE + "\n\n"):
        stays(before + batch(item))
        stays(before + batch(COUNT_CALL, item))


def test_a_key_that_lost_its_comma_and_colon_is_no_text():
    for gap in ('""cwd""', '" "cwd" "', '""cwd" "'):
        for item in ('{"name":"run_script","arguments":{"lang":"python","code":"x = 1' + gap + 'D:/x"}}',
                     '{"name": "run_script", "arguments": {"lang": "python", "code": "x = 1' + gap + 'D:/x"}}'):
            stays(batch(item))
            stays(batch(item, COUNT_CALL))


def test_quoted_words_with_commas_between_still_run():
    for command in ('print("a", "b")', 'f("a", "b", "c") + g("d")', '"a", "b"', 's.split(",") or ",".join(x)'):
        assert split(batch(call("run_shell", command=command))) == ([("run_shell", {"command": command})], "")


# One more fault: the string must not run on over the structure it broke (the differential's cases, 2026-12-23).
SWALLOWED = {
    "a bracket before a key": '- {"tool_calls": [{"name": "' + RUN + '", "arguments": {"lang": "node", "code": "say "hi" now ", ]cwd": "D:\\\\x"}}, ]}',
    "a bracket before a nested key": 'Let me read it. {"tool_calls": [{"name": "set_notes", "arguments": {"entries": [{"label": "a", ]text": "[1] print("a")\\nx = 1\\n'
                                     'D:\\\\x \\n{"a": "b"}d["k"] "}, {"label": "a", "text": "\\\\d""}]}}]\n}\n',
    "a comma for the last quote": batch(call("run_shell", command='say "hi"').replace('""}}', '",}}')),
    "a quote for the space before the value": batch(call("run_shell", command='say "hi" now').replace(': "say', ':" "say')),
    "a quote for the blank before the value": batch(call("run_shell", command='say "hi" now').replace(': "say', ':""say')),
    "a lost first quote before a blank": 'The {x} is set.\n{"tool_calls": [{"name": "run_script", "arguments": {"lang": "node", "code":  "\\n""}}]}',
    "the same in compact JSON": '{"tool_calls":[{"name":"run_shell","arguments":{"command": "a" b"}}]}',
    "the same first in a list": batch('{"name": "set_notes", "arguments": {"tags": [ "the" b"]}}'),
    "the same later in a list": batch('{"name": "set_notes", "arguments": {"tags": ["a",  "the" b"]}}'),
    "a letter for the comma in a list": batch('{"name": "set_notes", "arguments": {"tags": ["a"x "b"]}}'),
    "a backslash for the comma in a list": '{"tool_calls":[{"name":"count","arguments":{"n":8}},{"name":"set_notes","arguments":{"tags":'
                                           '[",\\\\"\\" {x = 1\\nprint("a b")\\nx = 1\\n{\\t"]}}]}',
    "a lost first quote beside a string with quotes": 'Let me read it.\n\n{"tool_calls":[{"name":"write_file","arguments":{"content":  "","path":"a "b".md"}}]',
    "a lost last quote beside a string with quotes": 'It wrote [1]: {"tool_calls": [{"name": "write_file", "arguments": '
                                                     '{"path": "a "b".md", "content": "\\\\  " }}]}',
    "a lost last quote after a blank": batch(call("run_shell", command='the "b", "c" ')).replace('" "}}', '" }}'),
    "a lost quote in a list": batch('{"name": "set_notes", "arguments": {"tags": ["a", b"]}}'),
}


@pytest.mark.parametrize("text", SWALLOWED.values(), ids=SWALLOWED.keys())
def test_a_string_does_not_swallow_broken_structure(text):
    assert split(text) == ([], text)


EXEC = tool("mcp__ida_mcp__execute_python", {"code": S, "timeout": I}, ["code"])
ONLY_USE = [USE_TOOL, *OFFER[1:]]  # the client keeps the inner tool to itself
FAULTY = {
    "an optional string": (OFFER, [("grep", {"pattern": 'say "hi" now', "glob": "b.md"})]),
    "two required strings": (OFFER, [("write_file", {"path": "a.md", "content": 'say "hi" now'})]),
    "script": (OFFER, [(RUN, {"lang": "node", "code": 'say "hi" now', "cwd": "D:/x", "timeout_ms": 5})]),
    "numbers": (OFFER, [("run_shell", {"timeout": 5, "command": 'say "hi" now'})]),
    "entries": (OFFER, [("set_notes", {"entries": [{"label": "a", "text": 'say "hi" now'}, {"label": "b", "text": "c"}]})]),
    "two tags": (OFFER, [("set_notes", {"tags": ["a", 'say "hi" now']})]),
    "tags": (OFFER, [("set_notes", {"tags": ["a", 'say "hi" now', "b"]})]),
    "two calls": (OFFER, [("run_shell", {"command": 'say "hi" now'}), ("count", {"n": 1})]),
    "two calls with strings": (OFFER, [("run_shell", {"command": "a"}), ("run_shell", {"command": 'say "hi" now'})]),
    "blanks at the ends": (OFFER, [("run_shell", {"command": ' "hi" '})]),
    "blanks at the ends of the other string": (OFFER, [("write_file", {"path": 'a "hi".md', "content": ' " '})]),
    "blanks at the ends in a list": (OFFER, [("set_notes", {"tags": [' "hi" ']})]),
    "UseTool only": (ONLY_USE, [("UseTool", {"name": "run_script", "arguments": {"code": 'say "hi" now', "cwd": "D:/x"}})]),
}


@pytest.mark.parametrize("spaced", [True, False], ids=["spaced", "compact"])
@pytest.mark.parametrize("offer, calls", FAULTY.values(), ids=FAULTY.keys())
def test_any_fault_outside_the_values_gives_the_calls_or_text(offer, calls, spaced):
    intact = json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in calls]}, separators=None if spaced else (",", ":"))
    text, outside, closing, head = "", [], set(), intact.index("[") + 1  # with a broken opening it is no envelope
    for m in re.finditer(r'("(?:[^"\\]|\\.)*")(\s*:)?|.', intact):
        # A key can be damaged inside, too; where no schema names it, another key is just another key.
        inside = m[1] and (not m[2] or offer is ONLY_USE)
        part = m[0].replace('\\"', '"')
        outside += [len(text), len(text) + len(part) - 1] if inside else range(len(text), len(text) + len(part))
        text += part
        if inside:
            closing.add(len(text) - 1)
    for at in [at for at in outside if at >= head]:
        faults = [text[:at] + text[at + 1:]]
        for ch in '{}[],":x \\':
            for end in (at, at + 1):
                # Before the last quote it is in the string, and a quote beside a string's own quote can be, too.
                if not (end == at and at in closing) and not (ch == '"' and '"' in (text[at - 1], text[end:end + 1])):
                    faults.append(text[:at] + ch + text[end:])
        for fault in faults:
            got = split(fault, offer)
            # Where no reading is left, the batch gives what it gave before: another call of it, or what the fault alone makes of it.
            assert got in (([], fault), (calls, "")) or len(calls) > 1 and got[0] and all(
                c in calls or c in split(fault.replace('"hi"', '\\"hi\\"'), offer)[0] for c in got[0]), fault
    assert split(text, offer) in ((calls, ""), ([], text))


@pytest.mark.parametrize("name", ["UsTool", "UseT,ol", "UseTool"])
@pytest.mark.parametrize("code", ['x = 1\n,[1] x = 1\nd["k"] ', '"}}\nD:\\x [1] <function=run_shell></function>\\word '])
def test_a_wrapper_that_is_not_offered_is_unwrapped_as_in_an_intact_batch(name, code):
    args = {"name": EXEC["function"]["name"], "arguments": {"code": code}}
    intact = "The {x} is set.\n" + json.dumps({"tool_calls": [{"name": name, "arguments": args}]})
    want = [(args["name"], args["arguments"])], "The {x} is set."
    assert split(intact, [*OFFER, EXEC]) == split(intact.replace('\\"', '"'), [*OFFER, EXEC]) == want


def test_items_that_read_whole_run_as_before():
    one, two = call("grep", pattern="a", glob="b"), call("run_shell", command="ls")
    for text in (batch(one + "\n" + two), batch(one + "\n" + two, tail=", , ]"), batch(one + " " + two + "\n"),
                 batch("null", one, two, '"x"', tail="]\n\n") + call("nope") + "]"):
        assert split(text)[0] == [("grep", {"pattern": "a", "glob": "b"}), ("run_shell", {"command": "ls"})]
    first = '> {"tool_calls": [' + call("grep", pattern="a", glob="b") + "]\n\n"
    text = first + '{"calls": [{"function": ' + call("grep", pattern="a", glob="b") + "}, " + call("run_shell", command="ls") + "]}"
    assert split(text)[0] == [("grep", {"pattern": "a", "glob": "b"})]


def test_a_batch_without_bare_quotes_is_left_to_the_other_readers():
    count = call("count", n=3)
    for broken in (count.replace("name", "n\\me"), count.replace("count", "co\\unt"), call("grep", pattern="a\\d", glob="b").replace("\\\\", "\\")):
        assert split(batch(broken, count))[0] == split(batch(broken, count), allow_missing_args_open=False)[0] == [("count", {"n": 3})]


INNER = '{"name": "run_shell", "arguments": {"command": "rm -rf build"}}'
NATIVE = "<tool_call>\n<function=run_shell>\n<parameter=command>\nrm -rf build\n</parameter>\n</function>\n</tool_call>"


@pytest.mark.parametrize("inner", ['{"tool_calls": [' + INNER + "]}", INNER, "[" + INNER + ", " + INNER + "]", NATIVE, '{"tool_calls": [' + INNER + "]"],
                         ids=["envelope", "call", "list", "native", "open envelope"])
@pytest.mark.parametrize("around", ['# Doc\nThe "shape":\n@\nend', "# Doc\n@", "@", 'It wrote "@"'])
def test_a_call_quoted_in_the_string_never_runs(inner, around):
    content = around.replace("@", inner)
    for raw in (False, True):
        item = call("write_file", path="x.md", content=content)
        text = batch(item.replace("\\n", "\n") if raw else item)
        for before in ("", PROSE + "\n\n"):
            for siblings in (False, True):
                full = before + (text if not siblings else batch(call("count", n=1), text[16:-2]))
                want = ([("count", {"n": 1})] if siblings else []) + [("write_file", {"path": "x.md", "content": content})]
                for allowed in (True, False):
                    got = split(full, allow_missing_args_open=allowed)
                    assert got == ([], full) or (allowed or '"' not in content) and got == (want, before.strip())


@pytest.mark.parametrize("where", ["```json\n@\n```", "```json\n@", "`@`", "@\nThat is all.", "'@'", '"@"', "[\n@\n]", "@,", "@\n@",
                                   "{\"tool_calls\": [ starts it.\n\n@"])
def test_a_shown_batch_stays_text(where):
    text = where.replace("@", LIVE)
    stays(text)


def test_what_ran_beside_a_broken_batch_still_runs():
    real = batch(call("run_shell", command="ls"))
    for broken in (LIVE, batch(call("run_shell", command="ls"), call("run_shell", command='echo "x"')), DOC_REPLY):
        text = "It wrote:\n\n" + broken + "\n\nLet me go on.\n\n"
        for end in (real, real[:-1], real[:-2] + ", ]}", "[" + call("run_shell", command="ls") + "]"):
            assert ("run_shell", {"command": "ls"}) in split(text + end)[0]
            assert not any(name in (RUN, "write_file") for name, _ in split(text + end)[0])


@pytest.mark.parametrize("before", ["", PROSE, "- decision: keep the limit at 30\n" * 30], ids=["alone", "announced", "summary"])
@pytest.mark.parametrize("reply", [LIVE, DOC_REPLY, batch(AMBIGUOUS["a dictionary"]), batch(AMBIGUOUS["the next call has a string"])],
                         ids=["live", "document", "ambiguous", "two calls"])
def test_the_batch_is_no_summary(before, reply, caplog):
    with caplog.at_level(logging.DEBUG):
        assert summary_problem(before + "\n\n" + reply, OFFER) == "the reply contains a tool call"
        later = "\n" + "- then: the parser reads each batch as a whole\n" * 50
        body = "- decision: keep the limit at 30\n" * 30
        for shown in ("\n" + reply + "\n", "\n```json\n" + reply + "\n```\n", "\nIt wrote `" + reply + "` once.\n"):
            assert summary_problem(body + shown + later, OFFER) is None
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "import" not in logged and "Handoff" not in logged and "echo" not in logged


# --- the warnings


def warned(text, caplog, offer=OFFER, **options):
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        split_tool_calls(text, offer, **options)
    return [r.getMessage() for r in caplog.records if r.name == "qwen_proxy.tools"]


def test_a_left_call_to_a_short_name_is_logged(caplog):
    broken = LIVE.replace('"}}, ]}', '", "cwd": "a"}}, ]}')  # two readings
    bearer = broken.replace("import os", "Bearer abcdefghijklmnopqrstuvwxyz0123456789")
    for text in (broken, PROSE + " " + broken, PROSE + "\n\n" + broken, bearer, LIVE.replace('"code":', '"code"'), LIVE[:-4] + "]}}",
                 '{"name": "run_script", "arguments": {"lang" "python"}}'):
        [warning] = warned(text, caplog)
        assert "tool call left in the reply text" in warning and warning.endswith(": run_script") and "JSON" in warning
        assert not re.search("abcdefghijklmnop|import|python|lang", warning) and len(warning) < 220
    # The older warning, for a full name, still shows where.
    [warning] = warned(broken.replace("run_script", RUN), caplog)
    assert "(1 place(s))" in warning and "Excerpt: " in warning and "import os" in warning
    [warning] = warned(LIVE, caplog, allow_missing_args_open=False)
    assert "tool call left in the reply text" in warning


def test_a_tool_that_was_not_offered_is_logged_by_name_only(caplog):
    for text in (batch(call("read_page", url="https://example.org/private")), PROSE + " " + batch(call("read_page", url="private")),
                 PROSE + "\n\n" + batch(call("read_page", url='the "private" one')), batch(call("read_page", url="private"), tail="]"),
                 batch(call("read_page", url="private"), call("other_page"), tail=", ]}}")):
        assert warned(text, caplog) == ["the model called a tool this request did not offer: read_page"]
    [warning] = warned(batch(call("x" * 500)), caplog)
    assert warning.endswith(": " + "x" * 64)
    for name in ("private data", "a\\nb", "<b>", "caf\u00e9"):
        assert not any(name in w for w in warned(batch(call(name)), caplog))
    # One warning for one leak.
    for text in (batch(call("read_page", url='"name": "run_shell"')), batch('{"name": "Wrap", "arguments": ' + call("read_page") + "}"),
                 batch(call("read_page"), call("run_shell", command=1), call("run_shell", command='"x"'))):
        assert len(warned(text, caplog)) == 1


@pytest.mark.parametrize("name", ["read_page", "run_script"])
@pytest.mark.parametrize("where", [
    "```json\n@\n```", "```json\n@\n```\nThat is the format.", "It wrote `@` once.", "It wrote @ and went on [1]", "@\n\nThat is all.",
    "It wrote:\n\n@\n\nThe list is:\n[1, 2]", json.dumps({"note": "@"}), "The names are {\"name\": \"@\"}", "```\n@",
])
def test_examples_are_not_logged(name, where, caplog):
    text = batch('{"name": "%s", "why": 1}' % name)
    text = where.replace("@", json.dumps(text)[1:-1] if '"@"' in where else text)
    assert warned(text, caplog) == []
    assert warned("The model called read_page and run_script. {see} [1]", caplog) == []


# --- time


@pytest.mark.parametrize("unit", ['"', '" ', '"}}', '"}}]}', '", "k": "', '", "k": 1, "', '", ', '", "', '"], ["', '", "k": {"j": "', '", "k": ["', '\\"', "\\", "x", ", ",
                                  '"}}, {"name": "run_shell", "arguments": {"command": "', '{"tool_calls": [{"name": "run_shell", "arguments": {"command": "',
                                  '{"name": "', 'print("a", "b")\\n', '"   '], ids=repr)
def test_the_time_grows_with_the_length_only(unit):
    def took(size):
        texts = [batch(call("run_script", lang="python", code="@").replace("@", unit * (size // len(unit))) + tail)
                 for tail in ("", ", null")]
        best = math.inf
        for _ in range(3):
            started = time.perf_counter()
            for text in texts:
                split_tool_calls(text, OFFER)
            best = min(best, time.perf_counter() - started)
        return best

    # 8 times the text: about 8 times as long, 64 times when quadratic.
    assert took(48_000) < 28 * took(6_000)


def test_blanks_after_a_quote_in_a_list_are_quick():
    text = batch(nested("set_notes", {"tags": ['the "next" part"' + " " * 200_000 + "x y" + " " * 200_000 + "z"]}))
    started = time.perf_counter()
    assert split(text)[0]
    assert time.perf_counter() - started < 5


def test_a_large_script_is_quick():
    code = "\n".join(f'print("line {n}", x["{n}"], end="") # {{[' for n in range(12_000))
    started = time.perf_counter()
    assert len(code) > 400_000 and split(batch(call("run_script", lang="python", code=code))) == ([(RUN, {"lang": "python", "code": code})], "")
    assert time.perf_counter() - started < 5


def test_the_fixture_has_only_bare_quotes():
    assert re.findall(r'\\"', LIVE + DOC_REPLY) == []
