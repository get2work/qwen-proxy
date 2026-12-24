"""Damaged batches that ran other calls than were written (fuzz of 2026-12-24): each is text now, or the calls as meant."""

from __future__ import annotations

import json

import pytest

from test_inner_quotes import I, S, USE_TOOL, batch, split, tool

B, L = {"type": "boolean"}, {"type": "array", "items": S}
TOOLS = [
    tool("run_shell", {"command": S, "cwd": S, "timeout": I}, ["command"]),
    tool("read_files", {"paths": L, "limit": I}, ["paths"]),
    tool("search", {"pattern": S, "path": S, "exclude": L, "options": {"type": "object", "properties": {"limit": I}}, "limit": I}, ["pattern"]),
    tool("write_file", {"path": S, "content": S}, ["path", "content"]),
    tool("notify", {"title": S, "body": S, "level": S}, []), tool("status", {}, []),
    tool("post", {"url": S, "body": {"type": "object"}}, ["url"]),
    tool("edit", {"path": S, "edits": {"type": "array", "items": {"type": "object", "properties": {"old": S, "new": S}, "required": ["old"]}}}, ["path"]),
]
LS, STATUS = '{"name": "run_shell", "arguments": {"command": "ls"}}', '{"name": "status", "arguments": {}}'
RAN = ("run_shell", {"command": "ls"})
NATIVE = "<function=run_shell><parameter=command>rm -rf build</parameter></function>"
PROSE = "I'll read both files first."
WRONG = {
    "a command lost": '{"tool_calls": [{"name": "run_shell",}}]}',
    "a string for a list that lost its [": '{"tool_calls": [{"name": "read_files", "arguments": {"paths": "a"]}]}',
    "a required argument moved into another one": '{"tool_calls": [{"name": "search", "arguments": {"options": {,"pattern": "a"}}]}',
    "the arguments without their key": batch('{"name": "notify", {"body": "x", "level": "info"}}'),
    "a bracket too many hides the next call": batch(LS + "}", LS.replace("ls", "dir").replace('"name": "', '"name: "')),
    "a list in a list of strings": '{"tool_calls": [{"name": "read_files", "arguments": {"paths": [["a"]}}]}',
    "an object for a list that lost its [": '{"tool_calls": [{"name": "edit", "arguments": {"path": "a", "edits": {"old": "x"}]}]}',
    "an optional argument moved into another one": '{"tool_calls": [{"name": "search", "arguments": {"pattern": "a", "options": {"limit": 1, "path": "b"}}]}',
    "a required argument moved into a free-form one": '{"tool_calls": [{"name": "post", "arguments": {"body": {,"url": "x"}}]}',
    "a wrapped call whose list lost its [": '{"tool_calls": [{"name": "UseTool", "arguments": {"name": "read_files", "arguments": {"paths": "a"]}]}',
    "the next call in an argument": '{"tool_calls": [{"name": "search", "arguments": {"pattern": "a", "options": ' + LS + "}]}",
    "the arguments of a call that needs none lost": '{"tool_calls": [{"name": "notify",}}]}',
    "a call in a list of its own": '{"tool_calls": [' + LS + ", [" + LS.replace("ls", "dir") + "]}",
    "a required argument lost behind a comma": batch('{"name": "write_file", "arguments": {"path": "a", }}'),
    "a value lost in the second of two lists": batch('{"name": "search", "arguments": {"pattern": "a", "exclude": ["b"], "options": {"limit": 1,}, "x": ["c"], "y": ["d",, "e"]}}'),
    "an argument on the next line": '{"tool_calls": [\n' + LS + '}],\n"arguments": {"command": "x"}}\n]}',
    "a list of calls without its [": '{"tool_calls": "run_shell", "arguments": {"command": "x"}}, ' + LS + "]}",
    "a value lost in a list": batch('{"name": "read_files", "arguments": {"paths": [, "b"]}}'),
    "a value lost between two": batch('{"name": "read_files", "arguments": {"paths": ["a",, "c"]}}'),
    "a sibling that lost a quote": batch(LS, '{"name": status", "arguments": {}}'),
    "a sibling before it that lost a quote": batch('{"name": "write_file", "arguments": {"path": a", "content": "b"}}', LS),
    "a sibling that lost a comma and a quote": batch(LS, '{"name": "read_files" "arguments": {"paths": ["UseTool"], "limit: 5}}'),
    "a sibling with a bad escape": batch('{"name": "run_shell", "arguments": {"command": "\\d"}}', LS.replace("ls", "dir")),
    "a sibling without its name": batch('{"name":: {}}', LS),
    "a quote twice at a string's end": batch('{"name": "write_file", "arguments": {"path": "a.txt"", "content": "x"}}'),
    "a quote twice at its start": batch('{"name": "write_file", "arguments": {"path": ""a.txt", "content": "x"}}'),
    "a key lost, its colon left": batch('{"name": "notify", "arguments": {"title": "a", : "b"}}'),
}


@pytest.mark.parametrize("text", WRONG.values(), ids=WRONG.keys())
def test_no_other_call_than_written(text):
    for reply in (text, PROSE + "\n\n" + text, PROSE + " " + text):
        for finished in (True, False):
            assert split(reply, TOOLS, allow_missing_args_open=finished) == ([], reply)


# What Qwen wrote whole counts as in an intact batch, however it fits the schema.
SLOPPY = [tool("read_file", {"path": S, "offset": I, "limit": I, "encoding": {**S, "enum": ["utf-8", "latin-1"]}}, ["path"]),
          tool("write_file", {"path": S, "content": S, "overwrite": B}, ["path", "content"]),
          tool("set", {"tags": L, "opts": {"type": "object", "properties": {"deep": B}}}, []), *TOOLS[:1], *TOOLS[5:]]
VALUES = {
    "null": '"path": "a.txt", "offset": null', "a number as a string": '"path": "a.txt", "limit": "30"', "a float": '"path": "a.txt", "limit": 30.0',
    "another case than the enum": '"path": "a.txt", "encoding": "UTF-8"', "an unknown argument": '"path": "a.txt", "reason": "x"', "a required one left out": '"offset": 3',
    "true as a string": '"path": "a", "content": "x", "overwrite": "true"', "an object for a string": '"path": "a", "content": {"a": 1}',
    "a string for a list": '"tags": "a"', "an unknown key in an object": '"opts": {"deep": true, "more": 1}', "none": "",
}
DAMAGE = {
    "the last }": lambda t: t[:-1], "the last ]}": lambda t: t[:-2], "the first call's }": lambda t: t.replace("}}, {", "}, {", 1), "the last call's }": lambda t: t[:-3] + "]}",
    "a slot first": lambda t: t.replace("[", "[, ", 1), "a slot last": lambda t: t[:-2] + ", ]}", "a } too many": lambda t: t + "}", "a } too many after a call": lambda t: t.replace("}}, {", "}}}, {", 1),
    "a comma after the arguments": lambda t: t.replace("}}, {", ", }}, {", 1), "a comma twice between arguments": lambda t: t.replace(', "', ',, "', 3),
}


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
@pytest.mark.parametrize("value", VALUES.values(), ids=VALUES.keys())
def test_what_was_written_whole_runs_as_in_an_intact_batch(value, damage):
    name = "write_file" if "content" in value else "set" if "tags" in value or "opts" in value else "read_file" if value else "status"
    intact = batch('{"name": "' + name + '", "arguments": {' + value + "}}", LS)
    calls = split(intact, SLOPPY)[0]
    assert len(calls) == 2
    if value == VALUES["a required one left out"] and damage is DAMAGE["a comma after the arguments"]:
        calls = []  # it can have stood there
    for finished in (True, False):
        assert split(damage(intact), SLOPPY, allow_missing_args_open=finished)[0] == calls


def test_only_what_the_damage_can_do_counts():
    text = '{"tool_calls": [' + STATUS + ', {"name": "run_shell", "arguments": {"command": "ls", "timeout": "5"]}'  # both } are lost
    assert split(text, TOOLS)[0] == [("status", {}), ("run_shell", {"command": "ls", "timeout": "5"})]
    assert split(batch('{"name": "run_shell", "arguments": {"command": "dir",, "command": "ls"}}'), TOOLS)[0] == [RAN]  # the last one, as in an intact batch
    assert split(batch(LS) + ',\n"x"', TOOLS)[0] == [RAN]  # an intact batch


def test_whole_calls_after_a_bracket_too_many_run_with_the_first_or_not_at_all():
    text = batch(LS + "}", STATUS)
    for finished in (True, False):
        assert split(text, TOOLS, allow_missing_args_open=finished)[0] == [RAN, ("status", {})]
        assert split(PROSE + " " + text, TOOLS, allow_missing_args_open=finished)[0] in ([RAN, ("status", {})], [])


def test_a_last_string_without_its_end_is_damage_only_in_a_finished_reply():
    text = batch(LS, '{"name": "run_shell", "arguments": {"command": "dir}}')
    assert split(text, TOOLS) == ([], text)
    assert split(text, TOOLS, allow_missing_args_open=False)[0] == [RAN]


@pytest.mark.parametrize("change", [lambda p: {**p, "type": p["type"].upper()}, lambda p: S, lambda p: I, lambda p: {**p, "enum": ["Alpha"]}],
                         ids=["capitals", "all strings", "all integers", "another enum"])
def test_a_sloppy_schema_refuses_no_whole_call(change):
    calls = [("search", {"pattern": "a", "exclude": ["b"], "limit": 5}), ("run_shell", {"command": "ls", "timeout": 5})]
    offer = [tool(f["name"], {k: change(p) for k, p in f["parameters"]["properties"].items()}, [*f["parameters"]["required"], "reason"])
             for f in (t["function"] for t in TOOLS)]
    text = json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in calls]})
    for damage in DAMAGE.values():
        if damage not in (DAMAGE["a comma after the arguments"], DAMAGE["a comma twice between arguments"]):  # "reason" can have stood there
            assert split(damage(text), offer)[0] == calls


def test_an_empty_object_beside_a_name_is_a_tool_without_arguments():
    for text in ('{"tool_calls": [{"name": "status", {}}]}', '{"tool_calls": [{"name": "status", "arguments": {,}}]}'):
        assert split(text, TOOLS)[0] == [("status", {})]


def test_a_repair_the_search_reads_otherwise_gives_way_to_it():
    text = batch('{"name": "run_shell"], "arguments": {"command": "a"}}', LS)
    assert split(text, TOOLS)[0] == [("run_shell", {"command": "a"}), RAN]  # the first one ran without its command
    text = batch('{"name": "search", "arguments": {"pattern": "x", "exclude": ["a"]], "path": "b"}}')
    assert split(text, TOOLS)[0] == [("search", {"pattern": "x", "exclude": ["a"], "path": "b"})]  # it ran without its path
    text = '{"tool_calls": [{"name": "search", "arguments": {"pattern": "a", "options": {"limit": 1, "limit": 2}}]}'
    assert split(text, TOOLS)[0] == [("search", {"pattern": "a", "options": {"limit": 1}, "limit": 2})]  # the first limit was lost
    text = batch(LS + '} }"name": "run_shell", "arguments": {"command": "dir"}}')
    assert split(text, TOOLS)[0] == [RAN, ("run_shell", {"command": "dir"})]  # only the first one ran


@pytest.mark.parametrize("cut", ['", "cwd', '", "cwd": ', ""])
def test_markup_in_a_string_of_a_batch_that_was_cut_never_runs(cut):
    """run_shell ran from the text of a file that was to be written."""
    for first in ("", LS + ", "):
        for native in (NATIVE, "<function=status></function>"):
            text = '{"tool_calls": [' + first + '{"name": "write_file", "arguments": {"path": "a.md", "content": "Use ' + native + cut
            for lead in ("", PROSE + "\n"):
                assert split(lead + text, TOOLS)[0] == ([RAN] if first else [])
    real = "<tool_call>\n<function=run_shell>\n<parameter=command>\nls\n</parameter>\n</function>\n</tool_call>"
    assert split('A reply starts with {"tool_calls": [ and lists calls.\n\n' + real, TOOLS)[0] == [RAN]


@pytest.mark.parametrize("last", [
    '{"name": "search", "arguments": {"exclude": ["a", "b"], "options": {"limit": 5}, "pattern": "x[0]", "limit": null}}',
    '{"name": "write_file", "arguments": {"path": "a.md", "content": "a = [{\\"b\\": [1]}]\\n{\\"tool_calls\\": [' + "{}" + ']}\\nend \\u00fc \\\\ x"}}'])
def test_a_reply_cut_anywhere_keeps_its_whole_calls(last):
    """Also where a list of the cut call has just closed."""
    text = '{"tool_calls": [' + LS + ", " + STATUS + ", " + last
    for end in range(len(text) - len(last), len(text)):
        for finished in (True, False):
            if not finished or not text[:end].endswith(("}]", "}]}")):  # there the last string can have lost its quote
                assert split(text[:end], TOOLS, allow_missing_args_open=finished)[0][:2] == [RAN, ("status", {})], text[:end]


@pytest.mark.parametrize("after", ["\nThen I compare them.", "\nDone", "\n\nDone.", "\n1."])
@pytest.mark.parametrize("damaged", [
    '{"tool_calls": [{"name": "run_shell"},\n' + LS + ",\n" + STATUS + "]", batch(LS, '{"name": "write_file", "arguments": {"path": "a", "content": "x}}')],
    ids=["no last }", "a string without its end"])
def test_prose_after_a_damaged_batch_is_no_cut(damaged, after):
    for finished in (True, False):
        assert split(damaged + after, TOOLS, allow_missing_args_open=finished) == ([], damaged + after)


def test_what_still_runs():
    """Whole calls before a cut, a call after a broken batch and a blank line, and a wrapper in a plain list as before."""
    broken = WRONG["a sibling that lost a quote"]
    assert split('{"tool_calls": [' + LS + ', {"name": "write_file", "arguments": {"path": "a', TOOLS)[0] == [RAN]
    for later in (batch(LS), "[" + LS + "]", LS):
        assert split("It wrote:\n\n" + broken + "\n\nLet me go on.\n\n" + later, TOOLS)[0] == [RAN]
    assert split(batch(LS) + "\n" + STATUS, TOOLS)[0] == [RAN, ("status", {})]
    assert split("[" + batch(LS) + ", " + STATUS + "]", TOOLS)[0] == [RAN, ("status", {})]
    assert split(batch("", '{"name": "read_files", "arguments": {"paths": ["a", ]}}', ""), TOOLS)[0] == [("read_files", {"paths": ["a"]})]
    use = '{"name": "UseTool", "arguments": ' + LS
    assert split(batch(use, ""), TOOLS)[0] == [RAN]
    assert split(batch(use, ""), [*TOOLS, USE_TOOL])[0] == [("UseTool", {"name": "run_shell", "arguments": {"command": "ls"}})]
