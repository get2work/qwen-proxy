"""Lane D: tool-call parser behaviour table (spec §5)."""

import json
import logging
import re

import pytest

from qwen_proxy.contracts import ToolCall
from qwen_proxy.tools import PROSE_LIMIT, parse_tool_calls, split_tool_calls


def _tool(name, props):
    return {"type": "function", "function": {"name": name, "description": f"{name} tool",
                                             "parameters": {"type": "object", "properties": props}}}


TOOLS = [
    _tool("read_file", {"path": {"type": "string"}}),
    _tool("run_shell", {"command": {"type": "string"}, "timeout": {"type": "integer"}}),
    _tool("write_file", {"path": {"type": "string"}, "content": {"type": "string"}}),
    _tool("set_flags", {"flags": {"type": "object"}, "count": {"type": ["integer", "null"]}, "tags": {"type": "array"}}),
]

READ_A = {"path": "a.py"}
WRAP = '{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]}'
BARE = '{"name": "read_file", "arguments": {"path": "a.py"}}'
NATIVE = "<tool_call>\n<function=read_file>\n<parameter=path>\na.py\n</parameter>\n</function>\n</tool_call>"
PROSE = ("Este párrafo explica con calma lo que hace el módulo y por qué el cambio es seguro. "
         "This paragraph mixes English in, as models often do when they summarise. ")
LONG = (PROSE * 20)[: PROSE_LIMIT + 50]
SHORT = (PROSE * 20)[: PROSE_LIMIT - 50]

CASES = [
    # --- JSON wrapper and bare objects
    ("wrapper alone", WRAP, [("read_file", READ_A)]),
    ("bare alone", BARE, [("read_file", READ_A)]),
    ("wrapper with two calls",
     '{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}, '
     '{"name": "run_shell", "arguments": {"command": "ls", "timeout": 5}}]}',
     [("read_file", READ_A), ("run_shell", {"command": "ls", "timeout": 5})]),
    ("many calls, no limit",
     json.dumps({"tool_calls": [{"name": "read_file", "arguments": {"path": f"{i}.py"}} for i in range(12)]}),
     [("read_file", {"path": f"{i}.py"}) for i in range(12)]),
    ("spanish lead-in then call", "Voy a leer el archivo ahora mismo:\n" + WRAP, [("read_file", READ_A)]),
    ("unicode arguments", '{"name": "write_file", "arguments": {"path": "ñandú.txt", "content": "¿Qué tal? 日本"}}',
     [("write_file", {"path": "ñandú.txt", "content": "¿Qué tal? 日本"})]),
    ("json fence", "```json\n" + WRAP + "\n```", [("read_file", READ_A)]),
    ("indented at line start", "Steps:\n    " + BARE, [("read_file", READ_A)]),
    ("parameters key", '{"name": "read_file", "parameters": {"path": "a.py"}}', [("read_file", READ_A)]),
    ("tool key", '{"tool": "read_file", "arguments": {"path": "a.py"}}', [("read_file", READ_A)]),
    ("openai function shape",
     '{"id": "x", "type": "function", "function": {"name": "read_file", "arguments": "{\\"path\\": \\"a.py\\"}"}}',
     [("read_file", READ_A)]),
    ("string arguments decoded", '{"name": "read_file", "arguments": "{\\"path\\": \\"a.py\\"}"}', [("read_file", READ_A)]),
    ("wrapper item without arguments", '{"tool_calls": [{"name": "read_file"}]}', [("read_file", {})]),
    ("whole reply a json list", "[" + BARE + ", " + '{"name": "run_shell", "arguments": {"command": "dir"}}' + "]",
     [("read_file", READ_A), ("run_shell", {"command": "dir"})]),
    ("fenced json list", "```\n[\n  " + BARE + "\n]\n```", [("read_file", READ_A)]),
    ("after a > character", "<answer>" + BARE + "</answer>", [("read_file", READ_A)]),
    ("raw newline inside a string", '{"name": "write_file", "arguments": {"path": "b", "content": "x\ny"}}',
     [("write_file", {"path": "b", "content": "x\ny"})]),
    ("braces inside strings", '{"name": "run_shell", "arguments": {"command": "echo \\"}{\\" {x}"}}',
     [("run_shell", {"command": 'echo "}{" {x}'})]),
    # --- lenient JSON
    ("trailing commas", '{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py",},},],}',
     [("read_file", READ_A)]),
    ("one missing final brace", WRAP[:-1], [("read_file", READ_A)]),
    ("bare missing final brace", BARE[:-1], [("read_file", READ_A)]),
    ("two missing braces: wrapper lost, inner line-start call kept",
     '{"tool_calls": [\n' + BARE + "\n", [("read_file", READ_A)]),
    ("unterminated string", '{"name": "read_file", "arguments": {"path": "a.py', []),
    ("not json at all", "{this is not json}", []),
    # --- rejections
    ("unknown tool name", '{"name": "delete_all", "arguments": {}}', []),
    ("wrapper mixing known and unknown", '{"tool_calls": [{"name": "nope", "arguments": {}}, ' + BARE + "]}",
     [("read_file", READ_A)]),
    ("arguments not a dict", '{"name": "read_file", "arguments": ["a.py"]}', []),
    ("bare object needs arguments", '{"name": "read_file"}', []),
    ("extra keys mean not a call", '{"name": "read_file", "arguments": {"path": "a"}, "reason": "x"}', []),
    ("mid-sentence example skipped", "You could send " + BARE + " to read it.", []),
    ("inline code example skipped", "Use `" + BARE + "` for that.", []),
    ("after a colon on the same line", "Example: " + BARE, []),
    ("nested inside another object skipped whole", '{"example": ' + BARE + "}", []),
    ("nested on its own line still skipped whole", '{"example":\n' + BARE + "\n}", []),
    ("plain prose", "No hace falta ninguna herramienta. Todo está bien.", []),
    ("empty text", "", []),
    # --- legacy history form
    ("legacy form", '[Tool call: read_file] (id=call_1)\nArguments: {"path": "a.py"}', [("read_file", READ_A)]),
    ("legacy without id", '[Tool call: run_shell]\nArguments: {"command": "ls"}', [("run_shell", {"command": "ls"})]),
    ("legacy unknown name", '[Tool call: nope] (id=1)\nArguments: {"path": "a.py"}', []),
    # --- native markup
    ("native", NATIVE, [("read_file", READ_A)]),
    ("native without outer tags", "<function=read_file>\n<parameter=path>\na.py\n</parameter>\n</function>",
     [("read_file", READ_A)]),
    ("native one-line", "<tool_call><function=read_file><parameter=path>a.py</parameter></function></tool_call>",
     [("read_file", READ_A)]),
    ("native keeps inner whitespace beyond one layout char",
     "<tool_call><function=write_file><parameter=path>b</parameter><parameter=content>\n\n  x = 1\n\n</parameter>"
     "</function></tool_call>",
     [("write_file", {"path": "b", "content": "\n  x = 1\n"})]),
    ("native integer typed", "<function=run_shell><parameter=command>\nls -la\n</parameter>"
     "<parameter=timeout>\n30\n</parameter></function>", [("run_shell", {"command": "ls -la", "timeout": 30})]),
    ("native string stays string even if numeric", "<function=read_file><parameter=path>\n42\n</parameter></function>",
     [("read_file", {"path": "42"})]),
    ("native object/array/nullable typed",
     '<function=set_flags><parameter=flags>{"a": true}</parameter><parameter=count>\n7\n</parameter>'
     '<parameter=tags>["x", "y"]</parameter></function>',
     [("set_flags", {"flags": {"a": True}, "count": 7, "tags": ["x", "y"]})]),
    ("native undeclared param: json if it parses else text",
     "<function=read_file><parameter=path>a</parameter><parameter=n>3</parameter>"
     "<parameter=note>hola mundo</parameter></function>",
     [("read_file", {"path": "a", "n": 3, "note": "hola mundo"})]),
    ("native missing </parameter>", "<function=read_file><parameter=path>\na.py\n</function>", [("read_file", READ_A)]),
    ("native unknown tool", "<tool_call><function=rm><parameter=x>1</parameter></function></tool_call>", []),
    ("native mid-sentence still counts", "Sure, " + NATIVE + " done", [("read_file", READ_A)]),
    ("native containing json is not parsed twice",
     "<function=write_file><parameter=path>c.json</parameter><parameter=content>\n" + BARE + "\n</parameter></function>",
     [("write_file", {"path": "c.json", "content": BARE})]),
    ("two native calls", NATIVE + "\n" + NATIVE.replace("a.py", "b.py"), [("read_file", READ_A), ("read_file", {"path": "b.py"})]),
    # --- mixed forms, order and dedupe
    ("native then json, by position", NATIVE + "\n" + '{"name": "run_shell", "arguments": {"command": "ls"}}',
     [("read_file", READ_A), ("run_shell", {"command": "ls"})]),
    ("json then native, by position", '{"name": "run_shell", "arguments": {"command": "ls"}}\n' + NATIVE,
     [("run_shell", {"command": "ls"}), ("read_file", READ_A)]),
    ("duplicate json calls deduped", WRAP + "\n" + BARE, [("read_file", READ_A)]),
    ("duplicate across native and json deduped", NATIVE + "\n" + BARE, [("read_file", READ_A)]),
    ("same name different args kept", BARE + "\n" + BARE.replace("a.py", "b.py"),
     [("read_file", READ_A), ("read_file", {"path": "b.py"})]),
    ("dedupe ignores key order", '{"name": "run_shell", "arguments": {"command": "ls", "timeout": 1}}\n'
     '{"name": "run_shell", "arguments": {"timeout": 1, "command": "ls"}}', [("run_shell", {"command": "ls", "timeout": 1})]),
    # --- prose guard
    ("prose before a call never counts", LONG + "\n" + WRAP, [("read_file", READ_A)]),
    ("short prose after json call kept", WRAP + "\n" + SHORT, [("read_file", READ_A)]),
    ("long prose after json call drops it", WRAP + "\n" + LONG, []),
    ("long prose after native call kept", NATIVE + "\n" + LONG, [("read_file", READ_A)]),
    ("long prose drops json but keeps native", NATIVE + "\n" + BARE.replace("a.py", "z.py") + "\n" + LONG,
     [("read_file", READ_A)]),
    ("call markup after the call is not prose",
     WRAP + "\n" + json.dumps({"tool_calls": [{"name": "write_file", "arguments": {"path": "b", "content": "x = 1\n" * 300}}]}),
     [("read_file", READ_A), ("write_file", {"path": "b", "content": "x = 1\n" * 300})]),
    ("long native content after json is not prose",
     WRAP + "\n<function=write_file><parameter=path>b</parameter><parameter=content>" + "y\n" * 800 + "</parameter></function>",
     [("read_file", READ_A), ("write_file", {"path": "b", "content": "y\n" * 799 + "y"})]),
    # --- fenced example rule
    ("fenced call followed by long prose is an example", "```json\n" + WRAP + "\n```\n" + LONG, []),
    ("fenced call followed by short prose kept", "```json\n" + WRAP + "\n```\n" + SHORT, [("read_file", READ_A)]),
    ("fenced example ignored, later real call kept",
     "Formato:\n```json\n" + BARE.replace("a.py", "example.py") + "\n```\n" + LONG + "\n" + WRAP,
     [("read_file", READ_A)]),
    ("fenced call then fenced long call: markup is not prose",
     "```json\n" + WRAP + "\n```\n```json\n"
     + json.dumps({"tool_calls": [{"name": "write_file", "arguments": {"path": "b", "content": "x\n" * 700}}]}) + "\n```",
     [("read_file", READ_A), ("write_file", {"path": "b", "content": "x\n" * 700})]),
    ("unclosed fence has no prose after it", "```json\n" + WRAP, [("read_file", READ_A)]),
]


@pytest.mark.parametrize("text, expected", [c[1:] for c in CASES], ids=[c[0] for c in CASES])
def test_parse_table(text, expected):
    calls = parse_tool_calls(text, TOOLS)
    assert [(c.name, c.arguments) for c in calls] == expected


def test_case_ids_are_unique():
    assert len({c[0] for c in CASES}) == len(CASES)


def test_no_tools_means_no_calls():
    assert parse_tool_calls(WRAP, []) == []
    assert split_tool_calls(WRAP, []) == ([], WRAP)


def test_bare_tool_shape_is_accepted():
    assert parse_tool_calls(BARE, [{"name": "read_file"}])[0].arguments == READ_A


def test_ids_are_openai_shaped_and_unique():
    calls = parse_tool_calls(WRAP + "\n" + BARE.replace("a.py", "b.py"), TOOLS)
    assert all(isinstance(c, ToolCall) and re.fullmatch(r"call_[0-9a-f]{24}", c.id) for c in calls)
    assert len({c.id for c in calls}) == 2
    assert parse_tool_calls(WRAP, TOOLS)[0].id != parse_tool_calls(WRAP, TOOLS)[0].id
    item = calls[0].to_openai(index=0)
    assert json.loads(item["function"]["arguments"]) == READ_A


@pytest.mark.parametrize("text", [WRAP + "\n" + LONG, "```json\n" + WRAP + "\n```\n" + LONG], ids=["trailing", "fenced"])
def test_guards_log_a_warning(text, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        assert parse_tool_calls(text, TOOLS) == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_prose_limit_boundary():
    tail = "a" * PROSE_LIMIT
    assert parse_tool_calls(WRAP + "\n" + tail, TOOLS)
    assert parse_tool_calls(WRAP + "\n" + tail + "a", TOOLS) == []


# --- content without markup

CONTENT_CASES = [
    ("call only", WRAP, ""),
    ("prose then native", "Voy a leer el archivo.\n" + NATIVE, "Voy a leer el archivo."),
    ("prose around json", "Primero:\n" + BARE + "\nLuego sigo.", "Primero:\n\nLuego sigo."),
    ("fenced call leaves no empty fence", "Leyendo:\n```json\n" + WRAP + "\n```", "Leyendo:"),
    ("unknown native markup is stripped", "Hola <tool_call><function=rm><parameter=x>1</parameter></function></tool_call>",
     "Hola"),
    ("json in tool_call tags", "<tool_call>\n" + BARE + "\n</tool_call>", ""),
    ("legacy form removed", 'Ok.\n[Tool call: read_file] (id=7)\nArguments: {"path": "a.py"}', "Ok."),
    ("example stays in content", "Example: " + BARE, "Example: " + BARE),
]


@pytest.mark.parametrize("text, content", [c[1:] for c in CONTENT_CASES], ids=[c[0] for c in CONTENT_CASES])
def test_split_content_has_no_markup(text, content):
    _, got = split_tool_calls(text, TOOLS)
    assert got == content
    assert "<tool_call" not in got and "<function=" not in got and "<parameter=" not in got


def test_split_without_calls_returns_text_unchanged():
    text = "  Nada que hacer.\n\n\n\nFin.  "
    assert split_tool_calls(text, TOOLS) == ([], text)


def test_split_keeps_examples_dropped_by_the_prose_guard():
    text = WRAP + "\n" + LONG
    calls, content = split_tool_calls(text, TOOLS)
    assert calls == [] and content == text
