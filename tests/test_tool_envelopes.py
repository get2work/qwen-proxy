"""Tool-call envelopes Qwen wrote that the parser rejected, so the call reached the client as text (2026-12-17).

Captured verbatim: empty array slots before the call, an undeclared ``UseTool`` wrapper nesting the real call in
its ``arguments``, and a bare ``<tool_call>`` tag left on its own line.
"""

from __future__ import annotations

import json
import logging

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, ToolCallsEvent
from qwen_proxy.tools import _loads, split_tool_calls, tool_prompt
from test_fix_tool_leak import COMPLETIONS, qwen_stream

EXEC = "mcp__ida_mcp__execute_python"
RUN = "mcp__road_tip__salute_run_script"
RUN_TOOL = {"type": "function", "function": {"name": RUN, "description": "Run a script.", "parameters": {
    "type": "object", "properties": {"lang": {"type": "string"}, "code": {"type": "string"},
                                      "timeout_ms": {"type": "integer"}}, "required": ["lang", "code"]}}}
TOOLS = [RUN_TOOL,
    {"type": "function", "function": {"name": EXEC, "description": "Run Python in IDA.", "parameters": {
        "type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}},
    {"type": "function", "function": {"name": "list_functions", "description": "List functions.",
                                      "parameters": {"type": "object", "properties": {}}}},
]
PRINT = [(EXEC, {"code": "print(1)"})]
CALL = '{"name": "mcp__ida_mcp__execute_python", "arguments": {"code": "print(1)"}}'
CALL2 = '{"name": "mcp__ida_mcp__execute_python", "arguments": {"code": "print(2)"}}'
BOTH = PRINT + [(EXEC, {"code": "print(2)"})]
PROSE = "Let me look at the database first."

# The captures, verbatim.
CAPTURE_1 = ('{"tool_calls": [, {"name": "UseTool", "arguments": {"name": "mcp__ida_mcp__execute_python", '
             '"arguments": {"code": "print(1)"}}}]}')
CAPTURE_2 = ('{"tool_calls": [, , {"name": "UseTool", "arguments": {"name": "mcp__ida_mcp__execute_python", '
             '"arguments": {"code": "print(1)"}}}]}')
CAPTURE_3 = PROSE + "\n<tool_call>\nThe function list comes next.\n<tool_call>"
# Plain and wrapped calls in one array, and a declared name with its client prefix left off.
CAPTURE_4 = ('{"tool_calls": [{"name": "run_script", "arguments": {"lang": "python", "code": "print(1)", '
             '"timeout_ms": 60000}}, {"name": "UseTool", "arguments": {"name": "mcp__ida_mcp__execute_python", '
             '"arguments": {"code": "print(2)"}}}, {"name": "UseTool", "arguments": {"name": '
             '"mcp__ida_mcp__execute_python", "arguments": {"code": "print(3)"}}}]}')
CAPTURE_4_CALLS = [(RUN, {"lang": "python", "code": "print(1)", "timeout_ms": 60000}),
                   (EXEC, {"code": "print(2)"}), (EXEC, {"code": "print(3)"})]
RUN_ARGS = '{"lang": "python", "code": "print(1)"}'
RAN = [(RUN, {"lang": "python", "code": "print(1)"})]
# Captures 1 and 2 as Qwen really wrote them: the wrapper opens three objects and closes two.
CAPTURE_1_SHORT = CAPTURE_1.replace("}}}]}", "}}]}")
CAPTURE_2_SHORT = CAPTURE_2.replace("}}}]}", "}}]}")
# Live 2026-12-17 (user's proxy log), verbatim: one } short, then empty slots before the ].
LIVE_1 = (r'''{"tool_calls": [{"name": "UseTool", "arguments": {"name": "mcp__ida_mcp__execute_python", "arguments": '''
          r'''{"instance_id": "4d2eb8da14a8", "code": "import ida_hexrays\nfor ea in (0x14590AE20,0x14592DD80):\n '''
          r'''print('==== %X ===='%ea)\n try: print(ida_hexrays.decompile(ea))\n except Exception as e: '''
          r'''print('ERR',e)"}}, , ]}''')
LIVE_1_ARGS = {"instance_id": "4d2eb8da14a8", "code": "import ida_hexrays\nfor ea in (0x14590AE20,0x14592DD80):\n "
               "print('==== %X ===='%ea)\n try: print(ida_hexrays.decompile(ea))\n except Exception as e: "
               "print('ERR',e)"}
LIVE_2 = (r'''{"tool_calls": [{"name": "UseTool", "arguments": {"name": "mcp__ida_mcp__execute_python", "arguments": '''
          r'''{"instance_id": "4d2eb8da14a8", "code": "import ida_hexrays\nprint(1)"}}, ]}''')
LIVE_2_ARGS = {"instance_id": "4d2eb8da14a8", "code": "import ida_hexrays\nprint(1)"}
USE_TOOL = {"type": "function", "function": {"name": "UseTool", "description": "Use a tool.", "parameters": {
    "type": "object", "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}}}}}


def wrap(inner: str, name: str = "UseTool") -> str:
    return '{"name": "' + name + '", "arguments": ' + inner + "}"


def envelope(*items: str) -> str:
    return '{"tool_calls": [' + ", ".join(items) + "]}"


# (id, reply text, calls, visible text). Every row was mis-parsed or left text behind before the fix.
SHAPES = [
    ("capture 1: empty slot + UseTool wrapper", CAPTURE_1, PRINT, ""),
    ("capture 2: two empty slots + UseTool wrapper", CAPTURE_2, PRINT, ""),
    ("capture 1 after prose", PROSE + "\n" + CAPTURE_1, PRINT, PROSE),
    ("capture 3: bare <tool_call> twice, no call", CAPTURE_3, [], PROSE + "\nThe function list comes next."),
    ("indented bare tag between paragraphs", PROSE + "\n\n  <tool_call>  \n\nThen more.", [], PROSE + "\n\nThen more."),
    ("empty slot first", PROSE + "\n" + envelope(", " + CALL), PRINT, PROSE),
    ("empty slot between calls", PROSE + "\n" + envelope(CALL, "", CALL2), BOTH, PROSE),
    ("two empty slots last", envelope(CALL, "", ""), PRINT, ""),
    ("comma right after the call's {", envelope('{, "name": "' + EXEC + '", "arguments": {"code": "print(1)"}}'),
     PRINT, ""),
    ("double comma between keys", envelope('{"name": "' + EXEC + '",, "arguments": {"code": "print(1)"}}'), PRINT, ""),
    ("comma before the tool_calls key", '{, "tool_calls": [' + CALL + "]}", PRINT, ""),
    ("empty slot + trailing commas everywhere", '{"tool_calls": [, {"name": "' + EXEC
     + '", "arguments": {"code": "print(1)",},}, ],}', PRINT, ""),
    ("wrapper nesting a declared tool, no envelope", wrap(CALL), PRINT, ""),
    ("wrapper in an envelope, no empty slot", PROSE + "\n" + envelope(wrap(CALL)), PRINT, PROSE),
    ("wrapper with another name", envelope(wrap(CALL, "invoke_tool")), PRINT, ""),
    ("two levels of wrapper", envelope(wrap(wrap(CALL, "Invoke"))), PRINT, ""),
    ("wrapper nesting the OpenAI function shape", envelope(wrap('{"function": ' + CALL + "}")), PRINT, ""),
    ("wrapper nesting a call with empty arguments", envelope(wrap('{"name": "list_functions", "arguments": {}}')),
     [("list_functions", {})], ""),
    ("wrapper whose arguments are a JSON string", envelope(wrap(json.dumps(CALL))), PRINT, ""),
    ("wrapped call whose arguments are a JSON string",
     envelope(wrap('{"name": "' + EXEC + '", "arguments": ' + json.dumps('{"code": "print(1)"}') + "}")), PRINT, ""),
    ("wrapped call next to a direct one", envelope(wrap(CALL), CALL2), BOTH, ""),
    ("capture 4: plain + wrapped calls, short name", CAPTURE_4, CAPTURE_4_CALLS, ""),
    ("capture 4 after prose", PROSE + "\n" + CAPTURE_4, CAPTURE_4_CALLS, PROSE),
    ("short name", envelope('{"name": "run_script", "arguments": ' + RUN_ARGS + "}"), RAN, ""),
    ("short name keeping part of the prefix", envelope('{"name": "salute_run_script", "arguments": ' + RUN_ARGS + "}"),
     RAN, ""),
    ("short name after a double underscore", envelope('{"name": "execute_python", "arguments": {"code": "print(1)"}}'),
     PRINT, ""),
    ("short name inside a wrapper", envelope(wrap('{"name": "execute_python", "arguments": {"code": "print(1)"}}')),
     PRINT, ""),
    ("short name, bare object", '{"name": "run_script", "arguments": ' + RUN_ARGS + "}", RAN, ""),
    ("bare tag line beside a call leaves no blank line", PROSE + "\n<tool_call>\nThen more.\n" + envelope(CALL),
     PRINT, PROSE + "\nThen more."),
    ("short name in native markup", "<tool_call>\n<function=run_script>\n<parameter=lang>\npython\n</parameter>\n"
     "<parameter=code>\nprint(1)\n</parameter>\n</function>\n</tool_call>", RAN, ""),
    ("capture 1 as written: one } short", CAPTURE_1_SHORT, PRINT, ""),
    ("capture 2 as written: one } short", CAPTURE_2_SHORT, PRINT, ""),
    ("live 1: one } short, two empty slots", LIVE_1, [(EXEC, LIVE_1_ARGS)], ""),
    ("live 2: one } short, one empty slot", LIVE_2, [(EXEC, LIVE_2_ARGS)], ""),
    ("live 1 after prose", PROSE + "\n" + LIVE_1, [(EXEC, LIVE_1_ARGS)], PROSE),
    ("live 2 with prose after it", LIVE_2 + "\n" + PROSE, [(EXEC, LIVE_2_ARGS)], PROSE),
    ("missing ]", '{"tool_calls": [' + CALL + "}", PRINT, ""),
    ("missing ] and }", PROSE + "\n" + '{"tool_calls": [' + CALL, PRINT, PROSE),
    ("missing } before the comma between two calls", envelope(CALL[:-1], CALL2), BOTH, ""),
    ("three missing brackets", '{"tool_calls": [' + CALL[:-2] + "]", PRINT, ""),
    ("brackets inside a string are not counted",
     envelope('{"name": "' + EXEC + '", "arguments": {"code": ' + json.dumps('d = {"a": [1, {2\\"}]') + "}"),
     [(EXEC, {"code": 'd = {"a": [1, {2\\"}]'})], ""),
]


@pytest.mark.parametrize("text, calls, content", [s[1:] for s in SHAPES], ids=[s[0] for s in SHAPES])
def test_envelope_shapes_parse_and_leave_no_text(text, calls, content, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        got, visible = split_tool_calls(text, TOOLS)
    assert [(c.name, c.arguments) for c in got] == calls
    assert visible == content
    for leftover in ("tool_calls", "UseTool", "<tool_call>", "</tool_call>", "[,", ", ,"):
        assert leftover not in visible
    assert not caplog.records


# The live log's warning (1 place, excerpt from the start) shows the client offered UseTool and not the IDA tool.
@pytest.mark.parametrize("tools", [TOOLS + [USE_TOOL], [RUN_TOOL, USE_TOOL]], ids=["both declared", "as live"])
@pytest.mark.parametrize("text, args", [(LIVE_1, LIVE_1_ARGS), (LIVE_2, LIVE_2_ARGS)], ids=["live 1", "live 2"])
def test_live_captures_with_use_tool_declared_keep_the_wrapper(text, args, tools, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        got, visible = split_tool_calls(text, tools)
    assert [(c.name, c.arguments) for c in got] == [("UseTool", {"name": EXEC, "arguments": args})]
    assert visible == "" and not caplog.records


def test_arguments_as_a_json_string_still_parse():
    # Worked before the fix too; a guard for the unwrapping that now runs first.
    text = envelope('{"name": "' + EXEC + '", "arguments": ' + json.dumps('{"code": "print(1)"}') + "}")
    got, visible = split_tool_calls(text, TOOLS)
    assert [(c.name, c.arguments) for c in got] == PRINT and visible == ""


def warnings(text: str, caplog, tools: list = TOOLS) -> tuple[list, str, list[str]]:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        got, visible = split_tool_calls(text, tools)
    return got, visible, [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_wrapper_nesting_an_undeclared_tool_is_dropped_with_a_warning(caplog):
    text = envelope(wrap('{"name": "run_shell", "arguments": {"command": "dir"}}'))
    got, visible, [message] = warnings(text, caplog)
    assert got == [] and visible == text
    assert "UseTool -> run_shell" in message and "not an offered tool" in message


def test_three_levels_of_wrapper_are_not_unwrapped(caplog):
    text = envelope(wrap(wrap(wrap(CALL, "C"), "B"), "A"))
    got, visible, [message] = warnings(text, caplog)
    assert got == [] and visible == text
    assert "A -> B -> C" in message  # one warning, not a second "left in the reply text" one


def test_dropped_wrapper_beside_a_good_call_keeps_the_good_one(caplog):
    text = envelope(CALL, wrap('{"name": "run_shell", "arguments": {"command": "dir"}}'))
    got, visible, [message] = warnings(text, caplog)
    assert [(c.name, c.arguments) for c in got] == PRINT and visible == ""
    assert "UseTool -> run_shell" in message


def test_declared_tool_with_call_shaped_arguments_is_not_unwrapped():
    text = envelope('{"name": "' + EXEC + '", "arguments": {"name": "list_functions", "arguments": {}}}')
    got, _ = split_tool_calls(text, TOOLS)
    assert [(c.name, c.arguments) for c in got] == [(EXEC, {"name": "list_functions", "arguments": {}})]


# --- shortened names


def test_a_resolved_short_name_is_logged_at_info(caplog):
    with caplog.at_level(logging.INFO, logger="qwen_proxy.tools"):
        got, _ = split_tool_calls(envelope('{"name": "run_script", "arguments": ' + RUN_ARGS + "}"), TOOLS)
    assert [(c.name, c.arguments) for c in got] == RAN
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, f"tool name 'run_script' resolved to '{RUN}'")]


def test_an_ambiguous_short_name_is_not_resolved(caplog):
    other = {"type": "function", "function": {"name": "mcp__other__run_script", "parameters": {"type": "object"}}}
    text = envelope('{"name": "run_script", "arguments": ' + RUN_ARGS + "}")
    with caplog.at_level(logging.INFO, logger="qwen_proxy.tools"):
        got, visible = split_tool_calls(text, [RUN_TOOL, other])
    assert got == [] and visible == text
    assert not [r for r in caplog.records if "resolved" in r.getMessage()]


def test_an_exact_declared_name_wins_over_a_suffix_match(caplog):
    exact = {"type": "function", "function": {"name": "run_script", "parameters": {"type": "object"}}}
    with caplog.at_level(logging.INFO, logger="qwen_proxy.tools"):
        got, _ = split_tool_calls(envelope('{"name": "run_script", "arguments": ' + RUN_ARGS + "}"), [RUN_TOOL, exact])
    assert [c.name for c in got] == ["run_script"]
    assert not caplog.records


def test_a_name_that_is_no_suffix_is_not_resolved():
    text = envelope('{"name": "un_script", "arguments": ' + RUN_ARGS + "}")
    assert split_tool_calls(text, TOOLS) == ([], text)


@pytest.mark.parametrize("name", ["script", "file", "functions", "_script"])
def test_a_one_word_short_name_is_not_resolved(name):
    tools = TOOLS + [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
    text = envelope('{"name": "' + name + '", "arguments": {"path": "x"}}')
    assert split_tool_calls(text, tools) == ([], text)


# --- plain data that names a tool is not a wrapped call (review 2026-12-17)


REVIEW_TOOLS = [{"type": "function", "function": {"name": RUN, "parameters": {
                    "type": "object", "properties": {"code": {"type": "string"}}}}},
                {"type": "function", "function": {"name": "read_file", "parameters": {
                    "type": "object", "properties": {"path": {"type": "string"}}}}}]


@pytest.mark.parametrize("text", [
    '{"name": "lookup", "arguments": {"name": "script"}}',
    '{"tool_calls":[{"name":"create_user","arguments":{"name":"read_file"}}]}',
    envelope(wrap('{"name": "read_file"}')),
    envelope(wrap('{"name": "read_file", "arguments": "not json"}')),
    envelope(wrap('{"name": "read_file", "arguments": null}')),
    envelope(wrap('{"name": "read_file", "arguments": "[1, 2]"}')),
    envelope(wrap('{"name": "read_file", "parameters": {"path": "a"}}')),
], ids=["bare object, name field", "envelope, name field", "wrapper, inner call without arguments",
        "inner arguments not JSON", "inner arguments null", "inner arguments a JSON list", "inner parameters"])
def test_a_name_field_in_arguments_is_not_unwrapped(text):
    assert split_tool_calls(text, REVIEW_TOOLS) == ([], text)


def test_an_inner_call_with_arguments_as_a_json_object_string_is_unwrapped():
    text = envelope(wrap('{"name": "read_file", "arguments": ' + json.dumps('{"path": "a"}') + "}"))
    got, visible = split_tool_calls(text, REVIEW_TOOLS)
    assert [(c.name, c.arguments) for c in got] == [("read_file", {"path": "a"})] and visible == ""


# --- prose and examples are left alone


@pytest.mark.parametrize("text", [
    'The response body was:\n{"items": [, 1], "total": 2,}\nwhich the client rejected.',
    "Arrays in JS can have holes: [1, , 2].",
    '{"name": "build", "arguments": {"verbose": true}}',
    "I typed <tool_call> by mistake in the doc, inline.",
], ids=["JSON with an empty slot", "JS array with a hole", "undeclared bare object", "inline tag in prose"])
def test_ordinary_text_is_not_rewritten(text, caplog):
    got, visible, logged = warnings(text, caplog)
    assert got == [] and visible == text and logged == []


HERMES_EXAMPLE = ('Qwen writes calls like this:\n\n```\n<tool_call>\n{"name": "get_weather", "arguments": '
                  '{"city": "Paris"}}\n</tool_call>\n```\n\nThat is the Hermes format.')


@pytest.mark.parametrize("text", [
    HERMES_EXAMPLE,
    "The tags are:\n<tool_call>\n</tool_call>\nand nothing else.",
    PROSE + "\n<tool_call>\n</tool_call>",
    PROSE + "\n</tool_call>\n",
    "Open it with:\n```\n<tool_call>\n```\nand close it later.",
    "An unclosed fence:\n```xml\n<tool_call>\n",
    "A pair:\n<tool_call>\nsomething\n</tool_call>\ndone.",
], ids=["fenced Hermes example", "tag pair in prose", "empty pair", "lone closing tag", "lone opener in a fence",
        "opener in an unclosed fence", "pair around text"])
def test_tool_call_tags_that_are_not_a_leak_stay(text):
    assert split_tool_calls(text, REVIEW_TOOLS) == ([], text)


def test_a_lone_opener_is_stripped_beside_a_paired_example():
    text = PROSE + "\n<tool_call>\nThe tags are:\n<tool_call>\n</tool_call>\nend."
    assert split_tool_calls(text, REVIEW_TOOLS) == ([], PROSE + "\nThe tags are:\n<tool_call>\n</tool_call>\nend.")


def test_slot_repair_is_limited_to_the_envelope():
    assert _loads('{"items": [, 1], "total": 2}') is None
    assert _loads('{"tool_calls": [, {"name": "x"}]}') == {"tool_calls": [{"name": "x"}]}
    assert _loads('{"total": 2,}') == {"total": 2}  # trailing commas stay tolerated everywhere


def test_capture_mid_sentence_is_an_example(caplog):
    text = "Never write " + CAPTURE_1 + " in a reply."
    got, visible, [message] = warnings(text, caplog)
    assert got == [] and visible == text and "mid-sentence" in message


def test_more_than_three_missing_brackets_stay_text(caplog):
    text = PROSE + "\n" + '{"tool_calls": [' + CALL[:-2]  # }}]} missing
    got, visible, [message] = warnings(text, caplog)
    assert got == [] and visible == text and "not valid JSON" in message


@pytest.mark.parametrize("text", [
    PROSE + "\n" + '{"name": "' + EXEC + '", "arguments": {"rows": [{"a": 1]}}',
    PROSE + "\n" + '{"items": [{"id": 1], "total": 2}\nwhich the client rejected.',
], ids=["bare call with a missing }", "plain data with a missing }"])
def test_unbalanced_json_outside_an_envelope_is_not_repaired(text, caplog):
    got, visible, logged = warnings(text, caplog)
    assert got == [] and visible == text
    assert all("not valid JSON" in m for m in logged)


def test_broken_declared_call_still_warns(caplog):
    text = envelope('{"name": "' + EXEC + '", "arguments": {"code": "a" "b"}}')
    got, visible, [message] = warnings(text, caplog)
    assert got == [] and visible == text and "not valid JSON" in message


CUT = '{"tool_calls": [{"name": "' + EXEC + '"'


@pytest.mark.parametrize("text", [
    CUT, CUT + ",", CUT + ", ", CUT + ', "arguments"', CUT + ', "arguments": ', CUT + ', "arguments": {',
    CUT + ', "arguments": {"code": "print(1)"', CUT + ', "arguments": {"code": "print(1)",',
    CUT + ', "arguments": {"code": "pri', CUT + ', "arguments": {"rows": [1, 2',
    '{"tool_calls": [{"function": {"name": "' + EXEC + '",',
    CUT + "}", CUT + "},", '{"tool_calls": [{"function": {"name": "' + EXEC + '"}}',
], ids=["after the name", "after the name's comma", "after the comma and a space", "after the arguments key",
        "after the arguments colon", "after the arguments {", "after an argument", "after an argument's comma",
        "inside an argument string", "inside an argument list", "function shape after the name",
        "a closed call with no arguments", "and a comma", "function shape with no arguments"])
def test_a_call_cut_before_its_arguments_are_complete_stays_text(text, caplog):
    text = PROSE + "\n" + text
    got, visible, logged = warnings(text, caplog)
    assert got == [] and visible == text and logged


def test_a_cut_second_call_with_no_arguments_stays_text(caplog):
    got, visible, logged = warnings(PROSE + "\n" + '{"tool_calls": [' + CALL + ', {"name": "' + EXEC + '"}', caplog)
    assert [(c.name, c.arguments) for c in got] == PRINT and visible.endswith('{"name": "' + EXEC + '"}') and logged


@pytest.mark.parametrize("text", [
    '{"tool_calls": [{"name": "' + EXEC + '"}]}', '{"tool_calls": [{"function": {"name": "' + EXEC + '"}}]}',
], ids=["name only", "function shape, name only"])
def test_a_whole_envelope_with_no_arguments_is_a_call_as_before(text, caplog):
    got, visible, logged = warnings(PROSE + "\n" + text, caplog)
    assert [(c.name, c.arguments) for c in got] == [(EXEC, {})] and visible == PROSE and not logged


NO_ARGS = [*TOOLS, *({"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}
                    for name in ("list_databases", "run_shell"))]


@pytest.mark.parametrize("text, calls", [
    ('{"tool_calls": [{"name": "list_databases"}]', [("list_databases", {})]),
    ('{"tool_calls": [{"name": "list_databases"}]  ', [("list_databases", {})]),
    ('{"tool_calls": [{"function": {"name": "list_databases"}}]', [("list_databases", {})]),
    ('{"tool_calls": [' + CALL + ', {"name": "list_databases"}]', PRINT + [("list_databases", {})]),
    ('{"tool_calls": [{"name": "list_databases"}, {"name": "run_shell"}]',
     [("list_databases", {}), ("run_shell", {})]),
], ids=["one call", "trailing spaces", "function shape", "second call with no arguments", "no call has arguments"])
def test_a_closed_list_missing_only_the_final_brace_is_completed(text, calls, caplog):
    # The model dropped the last "}" after a finished list: d970c62 made these calls, tools with no arguments are real.
    got, visible, logged = warnings(PROSE + "\n" + text, caplog, NO_ARGS)
    assert [(c.name, c.arguments) for c in got] == calls and visible == PROSE and not logged


@pytest.mark.parametrize("text", [
    '{"tool_calls": [{"name": "run_shell"}', '{"tool_calls": [{"name": "run_shell"',
    '{"tool_calls": [{"name": "run_shell",', '{"tool_calls": [{"name": "list_databases"}, {"name": "run_shell"}',
    '{"tool_calls": [{"name": "list_databases"}], "extra": {',
], ids=["closed call", "after the name", "after the comma", "second closed call", "an outer value left open"])
def test_a_cut_inside_the_list_with_no_arguments_stays_text(text, caplog):
    text = PROSE + "\n" + text
    got, visible, logged = warnings(text, caplog, NO_ARGS)
    assert got == [] and visible == text and logged


@pytest.mark.parametrize("text", [
    CUT + ', "arguments": {"code": "print(1)"}', CUT + ', "arguments": ' + json.dumps('{"code": "print(1)"}'),
    '{"tool_calls": [{"arguments": {"code": "print(1)"}, "name": "' + EXEC + '"',
    '{"tool_calls": [{"function": {"name": "' + EXEC + '", "arguments": {"code": "print(1)"}}',
], ids=["arguments object", "arguments string", "name after the arguments", "function shape"])
def test_a_call_cut_after_its_arguments_is_closed(text, caplog):
    got, visible, logged = warnings(PROSE + "\n" + text, caplog)
    assert [(c.name, c.arguments) for c in got] == PRINT and visible == PROSE and not logged


def reference_scan(text: str, start: int) -> tuple[int, int] | None:
    """_scan_object as it was before the scan table: one walk from ``start``."""
    depth, in_string, escaped = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1, 0
    return None if in_string else (len(text), depth)


@pytest.mark.parametrize("text", ['{"a": {}}', '{"a": {', '{"a": {"cut'])
def test_the_scan_table_waits_for_a_second_distinct_start(text):
    from qwen_proxy.tools import _Scanner

    scanner = _Scanner(text)
    for _ in range(2):
        assert scanner.object_end(0) == reference_scan(text, 0)
        assert scanner._pos is None
    inner = text.index("{", 1)
    assert scanner.object_end(inner) == reference_scan(text, inner)
    assert scanner._pos is not None


def test_the_scan_table_answers_like_a_scan_from_each_start():
    import random

    from qwen_proxy.tools import _Scanner

    rng = random.Random(4)
    for _ in range(3000):
        text = "".join(rng.choice('{{}}""\\\\a[ ') for _ in range(rng.randint(1, 40)))
        scanner = _Scanner(text)
        for start, ch in enumerate(text):
            if ch == "{":
                assert scanner.object_end(start) == reference_scan(text, start), (text, start)


SLOW = {  # each took 10-40 s before the scans were made linear (2026-12-18)
    "unclosed envelope, braces in a string":
        '{"tool_calls": [{"name": "' + EXEC + '", "arguments": {"code": "' + "x{[" * 70_000,
    "unclosed envelope, escaped quotes and braces": '{"tool_calls": [{"name": "' + EXEC
                                                    + '", "arguments": {"code": "' + 'a\\"{b' * 42_000,
    "unclosed envelopes": '{"tool_calls": [ "a", \n' * 9_000,
    "one-brace-short envelopes": ('{"tool_calls": [{"name": "' + EXEC + '", "arguments": {"code": "' + "y" * 40
                                  + '"}\n') * 2_000,
    "unclosed plain objects": '{"a": ' * 35_000,
}


@pytest.mark.parametrize("text", list(SLOW.values()), ids=list(SLOW))
def test_a_long_unclosed_reply_is_parsed_quickly(text):
    import time

    assert len(text) >= 200_000
    started = time.perf_counter()
    split_tool_calls(text, TOOLS)
    assert time.perf_counter() - started < 3.0


# --- the whole client path


@pytest.mark.parametrize("text, prose, expected", [
    (CAPTURE_1, "", PRINT), (CAPTURE_2, "", PRINT), (PROSE + "\n" + CAPTURE_1, PROSE, PRINT),
    (CAPTURE_4, "", CAPTURE_4_CALLS), (LIVE_1, "", [(EXEC, LIVE_1_ARGS)]), (LIVE_2, "", [(EXEC, LIVE_2_ARGS)]),
], ids=["capture 1", "capture 2", "capture 1 after prose", "capture 4", "live 1", "live 2"])
async def test_client_streaming_returns_the_unwrapped_call(text, prose, expected, caplog):
    transport = FakeTransport(streams={COMPLETIONS: qwen_stream(text)})
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "Print 1 in IDA."}], tools=TOOLS)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        events = await collect(QwenClient(transport).create_chat(request))
    [calls] = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [(c.name, c.arguments) for c in calls.calls] == expected
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == prose
    assert not caplog.records


async def test_client_streaming_strips_a_bare_tag():
    transport = FakeTransport(streams={COMPLETIONS: qwen_stream(CAPTURE_3)})
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "List them."}], tools=TOOLS)
    events = await collect(QwenClient(transport).create_chat(request))
    assert not [e for e in events if isinstance(e, ToolCallsEvent)]
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == PROSE + "\nThe function list comes next."


# --- the instructions


def test_prompt_states_the_exact_name_rule():
    prompt = tool_prompt(TOOLS)
    assert "Its name is one of the tool names listed below, spelled as listed" in prompt
    assert "no wrapper object" in prompt and "nested inside another call" in prompt
    assert "one JSON object in the tool_calls array" in prompt
    assert "any number of calls" in prompt
