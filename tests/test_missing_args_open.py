"""One missing arguments opener in an otherwise complete standalone tool batch."""

import json

import pytest
from fastapi.testclient import TestClient

from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import split_tool_calls
from test_c_client import sse
from test_direct_object_response import unpack
from test_integration_chat import FakeQwen, fresh_state, qwen_sse  # noqa: F401 (fresh_state is autouse)
from test_mlx_repair import answer

PATTERN = "North Star|Green Hill|Anchor|store|readable"
ARGS = {"path": "docs/assets", "pattern": PATTERN, "max_results": 30}
PARAMS = {
    "type": "object", "required": ["pattern"],
    "properties": {
        "pattern": {"type": "string"}, "glob": {"type": "string"}, "path": {"type": "string"},
        "ignore_case": {"type": "boolean"}, "count_only": {"type": "boolean"},
        "max_results": {"type": "integer"}, "exclude": {"type": "array", "items": {"type": "string"}},
    },
}
GREP = {"type": "function", "function": {"name": "grep", "parameters": PARAMS}}
HEAD = '{"tool_calls": [{"name": "grep", "arguments": '
REPLY = HEAD + '"path": "docs/assets", "pattern": "North Star|Green Hill|Anchor|store|readable", "max_results": 30}}, , ]'


def check(name, args):
    assert name == "grep"
    assert args == ARGS
    assert type(args["max_results"]) is int


def test_missing_open_brace():
    calls, content = split_tool_calls(REPLY, [GREP])
    assert content == ""
    [call] = calls
    check(call.name, call.arguments)


def completion(reply, stream, tools=None, *, truncated=False):
    set_settings(Settings(port=8112, ui=False, mlx_mode="off"))
    if truncated:
        raw = sse(answer(reply, "typing"), {"choices": [{"finish_reason": "length"}]})
    else:
        raw = qwen_sse(reply[:len(HEAD)], reply[len(HEAD):-5], reply[-5:])
        raw = raw.removesuffix("data: [DONE]\n\n") + sse(answer())
    qwen = FakeQwen(raw)
    app = create_app(backend_factory=lambda: QwenClient(qwen))
    with TestClient(app, base_url="http://127.0.0.1") as http:
        response = http.post("/v1/chat/completions", json={
            "model": "qwen3.8-max", "stream": stream, "tools": tools or [GREP],
            "messages": [{"role": "user", "content": "Search docs/assets."}],
        })
    assert len(qwen.called("stream")) == 1
    return unpack(response, stream)


@pytest.mark.parametrize("stream", [False, True])
def test_completion_without_mlx(stream):
    content, calls, finish = completion(REPLY, stream)
    assert finish == "tool_calls"
    assert not content
    [call] = calls
    fn = call["function"]
    check(fn["name"], json.loads(fn["arguments"]))


@pytest.mark.parametrize("stream", [False, True])
def test_incomplete_list_stays_text_without_mlx(stream):
    assert completion(REPLY[:-1], stream) == (REPLY[:-1], [], "stop")


@pytest.mark.parametrize("tail", ["}}]", "}}]}", "} } , ] }", "}}, , , ]\n"])
def test_complete_members_and_list_with_or_without_outer_brace(tail):
    text = REPLY[:REPLY.index("}}")] + tail
    [call], content = split_tool_calls(text.replace(', "pattern"', ',\n"pattern"'), [GREP])
    assert content == ""
    check(call.name, call.arguments)


def stays(text, tools=None):
    assert split_tool_calls(text, [GREP] if tools is None else tools) == ([], text)


def test_every_cut_before_the_list_closes_stays_text():
    for end in range(1, len(REPLY)):
        stays(REPLY[:end])


@pytest.mark.parametrize("where", [
    '"@"', "'@'", "`@`", "> @", "    @", "Example: @", "Example:\n\n@", "Checking.\n\n@",
    "```json\n@\n```", "```\n@", "~~~json\n@", "@\nExample.", "[\n@\n]", '{"pattern":\n@}',
    "@]", "@}}", "@,", "@\n@",
])
def test_not_standalone(where):
    stays(where.replace("@", REPLY))


@pytest.mark.parametrize("before,after", [
    ('"tool_calls": [', '"tool_calls": [,'), ('"name":', '"tool":'), ('"arguments":', '"parameters":'),
    ('"grep",', '"grep", "name": "grep",'), ('"arguments":', '"arguments": {}, "arguments":'),
    ('"path": ', ''), ('"pattern": ', ''), ('"max_results": ', ''), ('"path":', '"paths":'),
    ('"pattern":', '"pattern": "Anchor", "pattern":'), ('"path":', r'"p\u0061th": "docs/assets", "path":'),
    ('"max_results": 30', '"max_results": "30"'), ('30', 'true'), ('30', '30.0'), ('30', 'null'),
    ('30', 'NaN'), ('30', '1e999'), ('30', '30,'), ('30', '30, "glob"'), ('30', '30, "glob":'),
    ('docs/assets', r'\ud800'), ('North Star', 'North\nStar'), ('}}', '}'), ('}}', '}}}'), ('}}', '},}'),
])
def test_no_other_repairs(before, after):
    stays(REPLY.replace(before, after))


def test_needs_exact_name_and_schema():
    stays(REPLY, [])
    stays(REPLY, [{"name": "grep"}])
    stays(REPLY.replace('"grep"', '"docs_grep"'), [{"name": "assets_docs_grep", "parameters": PARAMS}])
    for change in ({"type": "array"}, {"properties": {}}, {"required": "pattern"}, {"required": ["glob"]}):
        stays(REPLY, [{"name": "grep", "parameters": {**PARAMS, **change}}])
    stays(HEAD + '"path": "docs/assets"}}]')


NORMAL = json.dumps({"name": "grep", "arguments": {"pattern": "Anchor"}})


@pytest.mark.parametrize("text", [
    REPLY.replace("[{", "[" + NORMAL + ", {"),  # empty slots only allowed for the original single item
    HEAD.replace("[{", "[" + NORMAL + ", {") + '"pattern": "Anchor"}}]',  # duplicate would be deduplicated
    REPLY.replace(", , ]", ", null, " + NORMAL + "]}"),
    HEAD + '"pattern": [\n' + NORMAL + ']}}]', HEAD + '"pattern":\n' + NORMAL + '}}]',
    HEAD + '"pattern": "Anchor", "glob":\n' + NORMAL + '}}]',
    HEAD + '"pattern": "<function=grep></function>"',
])
def test_no_empty_siblings_or_nested_calls(text):
    stays(text)


def test_no_call_fields_or_nested_objects_even_if_declared():
    for key in ("name", "arguments", "id", "function", "tool_calls"):
        props = {**PARAMS["properties"], key: {"type": "string"}}
        stays(REPLY.replace('30}}', '30, ' + json.dumps(key) + ': "grep"}}'),
              [{"name": "grep", "parameters": {**PARAMS, "properties": props}}])
    props = {**PARAMS["properties"], "exclude": {"type": "array"}}
    stays(REPLY.replace('30}}', '30, "exclude": [' + NORMAL + ']}}'),
          [{"name": "grep", "parameters": {**PARAMS, "properties": props}}])


def test_calls_inside_a_string_are_data_and_optional_values_are_not_added():
    pattern = json.dumps({"name": "grep", "arguments": ARGS}) + "\n<function=grep></function>"
    text = HEAD + '"pattern": ' + json.dumps(pattern) + '}}]'
    [call], content = split_tool_calls(text, [GREP])
    assert (call.name, call.arguments, content) == ("grep", {"pattern": pattern}, "")
    stays(text[:-1])


QUERY = {"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}}}
TOOLS = [GREP, {"name": "catalog", "parameters": QUERY}, {"name": "lookup", "parameters": QUERY}]
BROKEN = '{"name":"grep","arguments":"path":"docs","pattern":"one|two","max_results":30}}'
CATALOG = '{"name":"catalog","arguments":{"query":"a"}}'
LOOKUP = '{"name":"lookup","arguments":{"query":"b"}}'
EXPECTED = {BROKEN: ("grep", {"path": "docs", "pattern": "one|two", "max_results": 30}),
            CATALOG: ("catalog", {"query": "a"}), LOOKUP: ("lookup", {"query": "b"})}


def batch(*items, tail="]}"):
    return '{"tool_calls":[' + ", ".join(items) + tail


@pytest.mark.parametrize("slot", range(3))
@pytest.mark.parametrize("tail", ["]", "]}"])
def test_entire_batch_in_written_order(slot, tail):
    items = [CATALOG, LOOKUP]
    items.insert(slot, BROKEN)
    text = batch(*items, tail=tail)
    calls, content = split_tool_calls(text, TOOLS)
    assert ([(c.name, c.arguments) for c in calls], content) == ([EXPECTED[item] for item in items], "")
    assert len({c.id for c in calls}) == 3


@pytest.mark.parametrize("stream", [False, True])
def test_three_calls_not_two_and_no_residual_text(stream):
    text = batch(BROKEN, CATALOG, LOOKUP, tail="]")
    content, calls, finish = completion(text, stream, TOOLS)
    assert finish == "tool_calls" and not content
    assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == list(EXPECTED.values())
    assert len({c["id"] for c in calls}) == 3
    bad = batch(CATALOG, BROKEN, LOOKUP[:-1])
    assert completion(bad, stream, TOOLS) == (bad, [], "stop")


ESCAPED = batch(CATALOG, LOOKUP, BROKEN.replace('"path"', r'"p\u0061th"'))


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("cut", [0, 1, 2, 5, 6])
def test_cut_in_first_key_escape_keeps_siblings_as_text(stream, cut):
    text = ESCAPED[:ESCAPED.index(r'\u0061') + cut]
    assert completion(text, stream, TOOLS, truncated=True) == (text, [], "stop")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("text,truncated,items", [
    (ESCAPED, False, [CATALOG, LOOKUP, BROKEN]),
    (batch(CATALOG, LOOKUP), True, [CATALOG, LOOKUP]),
], ids=["finished-escape", "ordinary-siblings"])
def test_first_key_escape_preserves_call_order(stream, text, truncated, items):
    content, calls, finish = completion(text, stream, TOOLS, truncated=truncated)
    assert finish == "tool_calls" and not content
    assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == [
        EXPECTED[item] for item in items
    ]


@pytest.mark.parametrize("text,want", [
    (REPLY.replace(", , ]", ", " + NORMAL + "]}"), [ARGS, {"pattern": "Anchor"}]),
    (batch(NORMAL, '{"name":"grep","arguments":"pattern":"second"}}'),
     [{"pattern": "Anchor"}, {"pattern": "second"}]),
])
def test_same_tool_with_different_explicit_arguments(text, want):
    calls, content = split_tool_calls(text, [GREP])
    assert not content
    assert [(c.name, c.arguments) for c in calls] == [("grep", args) for args in want]


@pytest.mark.parametrize("bad", [
    BROKEN, "null", "", "{}", CATALOG[:-1], CATALOG.replace('"a"', '"a",'),
    CATALOG.replace('"a"', '"a","query":"z"'), CATALOG.replace('"a"', '"a","other":0'),
    CATALOG.replace('"a"', 'false'), CATALOG.replace('"a"', r'"\ud800"'), CATALOG.replace('"a"', '1e999'),
    CATALOG.replace('"catalog"', '"unknown"'), CATALOG.replace('"arguments"', '"parameters"'),
    CATALOG.replace('"name"', '"tool"'), CATALOG.replace('"name"', '"id":"x","name"'),
    CATALOG.replace('"name"', '"name":"catalog","name"'), '{"name":"catalog","arguments":{}}',
    '{"name":"catalog"}', '{"name":"catalog","query":"a"}', '{"name":"catalog":{"query":"a"}}',
    '{"name":"catalog":"a"}', '{"function":' + CATALOG + '}', '{"name":"UseTool","arguments":' + CATALOG + '}',
    json.dumps({"name": "catalog", "arguments": json.dumps({"query": "a"})}),
    BROKEN.replace('"path":"docs",', '"docs",'), BROKEN.replace('"max_results":30', '30'),
    BROKEN.replace('"path"', '"glob"').replace('"pattern"', '"extra"'),
    BROKEN.replace('"one|two"', '[' * 1500 + '1' + ']' * 1500),
])
def test_invalid_sibling_never_releases_the_others(bad):
    stays(batch(bad, BROKEN, LOOKUP), TOOLS)
    stays(batch(LOOKUP, BROKEN, bad), TOOLS)
    stays(batch(BROKEN, bad, LOOKUP), TOOLS)


def test_invalid_malformed_item_or_offer_rejects_whole_batch():
    for bad in (BROKEN[:-1], BROKEN.replace("grep", "unknown"), BROKEN.replace("30", "true"),
                BROKEN.replace('"path":', ''), BROKEN.replace('"path":', '"path"'), BROKEN.replace('"path"', 'path'),
                BROKEN.replace('"arguments"', r'"argum\u0065nts"'), BROKEN.replace('"max_results":30', '30'),
                BROKEN.replace('"pattern":', '"pattern":"a","pattern":')):
        stays(batch(CATALOG, bad, LOOKUP), TOOLS)
    for tools in (TOOLS[:-1], TOOLS + [GREP], TOOLS + [TOOLS[-1]], TOOLS[:-1] + [{"name": "lookup"}],
                  [{**GREP, "type": "unknown"}, *TOOLS[1:]]):
        stays(batch(CATALOG, BROKEN, LOOKUP), tools)
    stays(batch(CATALOG, BROKEN, LOOKUP.replace('"lookup"', '"find_item"')),
          TOOLS + [{"name": "some_find_item", "parameters": QUERY}])


@pytest.mark.parametrize("where", [
    '"@"', "'@'", "`@`", "> @", "    @", "Checking.\n\n@", "Example: @", "```json\n@\n```", "~~~json\n@",
    "@\nMore.", "[\n@\n]", '{"pattern":\n@}', "@\n@", "@\n" + batch(LOOKUP), batch(LOOKUP) + "\n@",
    "<tool_call>\n@", "@\n<function=grep></function>", "@,", "@}", '"arguments":"example":\n@',
])
def test_no_split_nested_or_shown_batch(where):
    stays(where.replace("@", batch(CATALOG, BROKEN, LOOKUP)), TOOLS)


def test_no_inferred_separators_or_partial_tail():
    for text in (batch(BROKEN, CATALOG, LOOKUP), batch(CATALOG, BROKEN, LOOKUP), batch(CATALOG, LOOKUP, BROKEN)):
        for gap in ("", ",,", ":", ",null,", ",\u00a0"):
            stays(text.replace("}, {", "}" + gap + "{"), TOOLS)
        for cut in range(text.index('"path":') + 1, text.rindex("]") + 1):
            stays(text[:cut], TOOLS)


def test_disabled_keeps_broken_batch_whole_but_does_not_disable_standard_calls():
    for text in (REPLY, batch(BROKEN, CATALOG), batch(CATALOG, BROKEN, LOOKUP), batch(LOOKUP, BROKEN)):
        assert split_tool_calls(text, TOOLS, allow_missing_args_open=False) == ([], text)
    calls, content = split_tool_calls(batch(CATALOG, LOOKUP), TOOLS, allow_missing_args_open=False)
    assert ([(c.name, c.arguments) for c in calls], content) == ([EXPECTED[CATALOG], EXPECTED[LOOKUP]], "")


def test_markup_inside_either_item_is_data():
    value = batch(BROKEN, LOOKUP) + '\n<function=grep></function> [Tool call: grep] Arguments: {}'
    ordinary = CATALOG.replace('"a"', json.dumps(value))
    broken = BROKEN.replace('"one|two"', json.dumps(value))
    calls, content = split_tool_calls(batch(ordinary, broken), TOOLS)
    assert ([(c.name, c.arguments) for c in calls], content) == ([
        ("catalog", {"query": value}), ("grep", {**EXPECTED[BROKEN][1], "pattern": value})], "")
    stays(json.dumps(batch(broken, ordinary)), TOOLS)
    stays(batch(broken, ordinary, "null"), TOOLS)
    stays(batch(BROKEN, CATALOG.replace('"a"', batch(LOOKUP))), TOOLS)
    [call], content = split_tool_calls(batch(ordinary), TOOLS, allow_missing_args_open=False)
    assert (call.name, call.arguments, content) == ("catalog", {"query": value}, "")
