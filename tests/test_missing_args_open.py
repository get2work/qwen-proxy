"""Missing arguments openers in an otherwise complete tool batch that ends the reply."""

import itertools
import json
import logging
import math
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
    '"@"', "'@'", "`@`", "> @", "    @", "Example: @", "Example:\n\n@", "Checking. @", "Checking.\n\n  @",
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
    HEAD + '"pattern": "Anchor"}}, ' + NORMAL + ', , ]',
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
    bad = batch(CATALOG, BROKEN, LOOKUP[:-2])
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
    "null", "", "{}", CATALOG[:-2], CATALOG + "}", CATALOG.replace('"a"', '"a",'),
    CATALOG.replace('"a"', '"a","query":"z"'), CATALOG.replace('"a"', '"a","other":0'),
    CATALOG.replace('"a"', 'false'), CATALOG.replace('"a"', r'"\ud800"'), CATALOG.replace('"a"', '1e999'),
    CATALOG.replace('"catalog"', '"unknown"'), CATALOG.replace('"arguments"', '"parameters"'),
    CATALOG.replace('"name"', '"tool"'), CATALOG.replace('"name"', '"id":"x","name"'),
    CATALOG.replace('"name"', '"name":"catalog","name"'), '{"name":"catalog","arguments":{}}',
    '{"name":"catalog"}', '{"name":"catalog","query":"a"}', '{"name":"catalog":{"query":"a"}}',
    '{"name":"catalog":"a"}', '{"function":' + CATALOG + '}', '{"name":"UseTool","arguments":' + CATALOG.replace("catalog", "unknown") + '}',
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
    for bad in (BROKEN[:-2], BROKEN + "}", BROKEN.replace("grep", "unknown"), BROKEN.replace("30", "true"),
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
    '"@"', "'@'", "`@`", "> @", "    @", "Checking.\n\n> @", "Example: @", "```json\n@\n```", "~~~json\n@",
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


# Live, 2026-12-22: the first call lost its own "}", every glob the "{" of its arguments and one "}".
SEARCH = {"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}}}
GLOB = {"type": "object", "required": ["pattern"], "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}}}
ANY = {"type": "object", "properties": {
    "text": {"type": "string"}, "n": {"type": "number"}, "on": {"type": "boolean"}, "none": {"type": "null"},
    "list": {"type": "array"}, "map": {"type": "object", "properties": {"text": {"type": "string"}}}}}
OFFER = [{"name": "memory_search", "parameters": SEARCH}, {"name": "glob", "parameters": GLOB}, {"name": "any", "parameters": ANY}]
PROSE = "Let me check what is left from the previous run, and whether the IDA MCP is still responsive."
LIVE = ('{"tool_calls": [{"name": "memory_search", "arguments": {"query": "demo analysis", "limit": 20}, '
        '{"name": "glob", "arguments": "pattern": "**/demo*/**"}, {"name": "glob", "arguments": "pattern": "**/*DEMO*"}, '
        '{"name": "glob", "arguments": "pattern": "_scratch/**/*demo*"}]}')
LIVE_CALLS = [("memory_search", {"query": "demo analysis", "limit": 20}), ("glob", {"pattern": "**/demo*/**"}),
              ("glob", {"pattern": "**/*DEMO*"}), ("glob", {"pattern": "_scratch/**/*demo*"})]


def split(text, tools=OFFER, **options):
    calls, content = split_tool_calls(text, tools, **options)
    assert len({c.id for c in calls}) == len(calls)
    return [(c.name, c.arguments) for c in calls], content


def written(call, shape):
    """A call as Qwen writes it: without the "{" of its arguments (``open``) and with one or two "}"."""
    head, args = json.dumps({"name": call[0], "arguments": call[1]}).split('"arguments": ', 1)
    return head + '"arguments": ' + (args[1:] if shape.startswith("open") else args)[:-1 if shape.endswith("1") else None]


@pytest.mark.parametrize("tail", ["]}", "]", "]\n}\n"])
def test_the_live_batch(tail, caplog):
    text = LIVE[:-2] + tail
    assert split(text) == (LIVE_CALLS, "")
    for gap in ("\n", "\n\n", "\r\n\r\n"):
        assert split(PROSE + gap + text) == (LIVE_CALLS, PROSE)
    assert not caplog.records
    assert split(PROSE + "\n\n" + text, allow_missing_args_open=False) == ([], PROSE + "\n\n" + text)


@pytest.mark.parametrize("stream", [False, True])
def test_the_live_batch_is_delivered_only_when_finished(stream):
    reply = PROSE + "\n\n" + LIVE
    content, calls, finish = completion(reply, stream, OFFER)
    assert (content, finish) == (PROSE, "tool_calls")
    assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == LIVE_CALLS
    for unfinished in (reply, reply[:-1], reply[:-2], reply[:-20]):
        assert completion(unfinished, stream, OFFER, truncated=True) == (unfinished, [], "stop")
    assert completion(reply[:-2], stream, OFFER) == (reply[:-2], [], "stop")


# Braces, stars, escaped quotes and whole batches in a string are data.
TRICKY = [
    ("glob", {"pattern": "src/{a,b}/**/*.{ts,tsx}", "path": "}, {"}),
    ("glob", {"pattern": 'say "}}]}" \\" \\', "path": "D:\\code\\"}),
    ("memory_search", {"query": LIVE + '\n{"name": "glob", "arguments": "pattern": "x"}}', "limit": 1}),
    ("any", {"text": "<function=glob></function>\n[Tool call: glob] Arguments: {}", "n": -1.5, "on": False, "none": None,
             "list": ["}", "{", 1, True, None, "\u2603"]}),
]


@pytest.mark.parametrize("calls", [TRICKY[:3], TRICKY[1:], [TRICKY[3], TRICKY[0]], TRICKY[2:3]])
def test_every_mix_of_damaged_and_whole_calls(calls):
    for shapes in itertools.product(("open1", "open2", "whole1", "whole2"), repeat=len(calls)):
        if not any(shape.startswith("open") for shape in shapes):
            continue
        for tail in ("]", "]}"):
            text = batch(*map(written, calls, shapes), tail=tail)
            assert split(text) == (calls, ""), shapes
            assert split(PROSE + "\n\n" + text) == (calls, PROSE), shapes
            assert split(text[:text.rindex("]")]) == ([], text[:text.rindex("]")]), shapes


def test_only_a_call_with_its_opener_may_hold_an_object():
    nested, opened = ("any", {"map": {"text": "a"}, "n": 1}), written(LIVE_CALLS[1], "open1")
    for shape in ("whole1", "whole2"):
        assert split(batch(written(nested, shape), opened)) == ([nested, LIVE_CALLS[1]], "")
    for shape in ("open1", "open2"):
        stays(batch(written(nested, shape), opened), OFFER)
        stays(batch(written(("any", {"list": [{"text": "a"}]}), shape), opened), OFFER)


@pytest.mark.parametrize("members", [
    '"pattern": "a", "pattern": "b"', r'"pattern": "a", "p\u0061ttern": "b"', '"pattern": "a", "name": "glob"',
    '"arguments": "pattern": "a"', '"arguments": "a"', '"tool_calls": "a", "pattern": "a"', '"pattern": "a", "id": "x"',
    '"pattern"', '"pattern":', '"pattern": "a",', '"pattern": "a" "path": "b"', '"pattern": "a": "path": "b"', '"a"', '', 'pattern: "a"',
    '"pattern": a', '"pattern": \'a\'', '"pattern": "a", "path"', '"pattern": "a", "b"', '"pattern": NaN', '"pattern": 1',
    '"pattern": "a", "why": 1', '"path": "a"', '"pattern": ["a"', '"pattern": "a"]', '"pattern": "a", {"path": "b"', '"pattern": "a\nb"',
    '"pattern":\u00a0"a"',
])
def test_a_bad_flat_item_rejects_the_whole_batch(members):
    bad, good = '{"name": "glob", "arguments": ' + members, written(LIVE_CALLS[1], "open1")
    for close in ("}", "}}"):
        for items in ([bad + close], [bad + close, good], [good, bad + close], [written(LIVE_CALLS[0], "whole1"), bad + close, good]):
            for before in ("", PROSE + "\n\n"):
                stays(before + batch(*items), OFFER)


def test_an_empty_or_missing_value_is_not_invented():
    offer = [*OFFER, {"name": "status", "parameters": {"type": "object", "properties": {}}}]
    good = written(LIVE_CALLS[1], "open1")
    assert split(batch('{"name": "status", "arguments": {}', good), offer) == ([("status", {}), LIVE_CALLS[1]], "")
    for bad in ('{"name": "status", "arguments": }', '{"name": "status", "arguments": }}', '{"name": "status"}',
                '{"name": "status", "arguments": ""}', '{"name": "status", "arguments": "{}"}', '{"name": "status", "arguments": null}'):
        stays(batch(bad, good), offer)
        stays(batch(good, bad), offer)


@pytest.mark.parametrize("tail", [
    "", "}", ",", ", ]", ", , ]}", "]]", "]}}", "]}]", "]},", "]} done", "]}\nThen I compare them.", "]}\n```", ', "why": 1]}',
    '], "why": 1}', "]}\n" + LIVE, "]</tool_calls>",
])
def test_nothing_may_follow_the_live_batch(tail):
    for before in ("", PROSE + "\n\n"):
        stays(before + LIVE[:-2] + tail, OFFER)


def test_identical_calls_are_one_call():
    """As in ordinary batches; every distinct call still runs."""
    a, b = LIVE_CALLS[1:3]
    whole, opened, short = written(a, "whole2"), written(a, "open2"), written(a, "open1")
    for items in ([opened, whole], [whole, opened], [short, short], [opened, short, written(a, "whole1")]):
        assert split(batch(*items)) == ([a], "")
        assert split(batch(items[0], written(b, "open1"), *items[1:])) == ([a, b], "")
        stays(batch(*items, tail=", , ]"), OFFER)
    both = ("glob", {"pattern": "a", "path": "b"})
    assert split(batch(written(both, "open1"), '{"name": "glob", "arguments": "path": "b", "pattern": "a"}')) == ([both], "")
    assert split(batch(whole, whole)) == ([a], "")


@pytest.mark.parametrize("prose", [
    PROSE, "Checking.", "Now let me check `a.em`:", "The scan is done.\n\n" + PROSE,
    "I need to see the notes. Let me search the memory and the scratch folder for leftovers.",
])
def test_an_announced_batch_runs(prose):
    assert split(prose + "\n\n" + LIVE) == (LIVE_CALLS, prose)


@pytest.mark.parametrize("where", [
    "Example:\n\n@", "The model wrote:\n\n@", "Let me show the format:\n@", "The broken output was:\n\nLet me read the file.\n\n@",
    PROSE + " @", PROSE + "\n\n> @", PROSE + "\n\n    @", PROSE + "\n\n- @", PROSE + "\n\n```json\n@\n```", PROSE + "\n\n```json\n@",
    "```\nnotes\n```\n\n" + PROSE + "\n\n@", PROSE + "\n\n[\n@\n]", PROSE + "\n\n@\n\n" + PROSE,
    # Another call before it would be left behind.
    PROSE + "\n\n" + batch(written(LIVE_CALLS[0], "whole2")) + "\n\n" + PROSE + "\n\n@",
    written(LIVE_CALLS[0], "whole2") + "\n\n" + PROSE + "\n\n@",
    "[Tool call: glob] (id=x)\nArguments: {\"pattern\": \"a\"}\n\n" + PROSE + "\n\n@", "<function=glob></function>\n\n" + PROSE + "\n\n@",
])
def test_a_shown_or_second_batch_stays_text(where):
    stays(where.replace("@", LIVE), OFFER)


@pytest.mark.parametrize("before", ["", PROSE, "- decision: keep the limit at 30\n" * 20], ids=["alone", "announced", "summary"])
def test_the_batch_is_no_summary_and_not_logged(before, caplog):
    singles = [batch(written(LIVE_CALLS[1], shape)) for shape in ("open1", "open2")]
    with caplog.at_level(logging.DEBUG):
        for text in (LIVE, LIVE[:-1], *singles):
            assert summary_problem(before + "\n\n" + text, OFFER) == "the reply contains a tool call"
    assert not caplog.records


# Live, 2026-12-22: four calls in UseTool, each without its own "}". One to three such calls ran before too.
EXEC = "mcp__ida_mcp__execute_python"
EXEC_TOOL = {"name": EXEC, "parameters": {"type": "object", "required": ["code"], "properties": {
    "code": {"type": "string"}, "timeout": {"type": "integer"}}}}
USE_TOOL = {"name": "UseTool", "parameters": {"type": "object", "required": ["name", "arguments"], "properties": {
    "name": {"type": "string"}, "arguments": {"type": "object", "description": "Its arguments.", "additionalProperties": True}}}}
CODE = ('\n# N: ] } , {\nresults = {}\nfor ea in [0x14590AE20, N]:\n    results[ea] = {"a": [f"{ea:#x} {[ea]}"], \'b\': "}, {"}\n'
        'print(json.dumps({"r": results}))  # {"name": "glob", "arguments": "pattern": "x"}]}\n')
INNER = [{"code": CODE.replace("N", str(n)), "timeout": 120} for n in range(10)]
IDA_PROSE = ("Continuing the ACAZS IDA analysis. The worker is responsive now \u2014 let me batch the high-value decompilations and "
             "function inventory in parallel before contention returns.")
PLAIN = "The weather in Lisbon is mild today."  # announces nothing


def wrapped(args, shape="whole1", name_first=False):
    call = {"name": EXEC, "arguments": args} if name_first else {"arguments": args, "name": EXEC}
    return written(("UseTool", call), shape)


@pytest.mark.parametrize("offer, kept", [([EXEC_TOOL, *OFFER], False), ([USE_TOOL, *OFFER], True), ([USE_TOOL, EXEC_TOOL], True)],
                         ids=["inner", "UseTool", "both"])
@pytest.mark.parametrize("name_first", [False, True])
def test_calls_in_use_tool_without_their_own_brace(offer, kept, name_first, caplog):
    for count in (1, 2, 3, 4, 10):
        want = [("UseTool", {"name": EXEC, "arguments": a}) if kept else (EXEC, a) for a in INNER[:count]]
        items = [wrapped(a, name_first=name_first) for a in INNER[:count]]
        for tail in ("] }", "]}", "]"):
            assert split(batch(*items, tail=tail), offer) == (want, "")
            for prose in (PLAIN, "Example:", IDA_PROSE):  # as after an intact batch, whatever the prose says
                text = prose + "\n\n" + batch(*items, tail=tail)
                assert split(text, offer) == (want, prose)
            if count > 3:
                assert not caplog.records
                assert split(text, offer, allow_missing_args_open=False) == ([], text)
                for end in (text.rindex("}", 0, text.rindex("]")), text.rindex('"timeout"')):
                    stays(text[:end], offer)
                caplog.clear()
        # The same as with every brace in place.
        assert split(batch(*(wrapped(a, "whole2", name_first) for a in INNER[:count])), offer) == (want, "")


def test_every_call_in_use_tool_must_check_out():
    items = [wrapped(a) for a in INNER[:4]]
    for bad in (wrapped({"timeout": 1}), wrapped({"code": 1}), wrapped({"code": "x", "why": 1}), items[0].replace(EXEC, "unknown"),
                items[0][:-1], items[0].replace('"timeout": 120', '"timeout": 120, "timeout": 1'), items[0] + ', "id": "x"'):
        stays(batch(*items, bad), [EXEC_TOOL, *OFFER])
        stays(batch(bad, *items), [EXEC_TOOL, *OFFER])
    for offer in ([EXEC_TOOL, {"name": "UseTool"}], [{"name": EXEC}], OFFER):
        stays(batch(*items), offer)
    # A damaged opener brings the guard back.
    stays("The model wrote:\n\n" + batch(*items, written(LIVE_CALLS[1], "open1")), [EXEC_TOOL, *OFFER])
    mixed = batch(*items, written(LIVE_CALLS[0], "whole2"), written(LIVE_CALLS[1], "open1"))
    assert split(mixed, [EXEC_TOOL, *OFFER]) == ([*((EXEC, a) for a in INNER[:4]), *LIVE_CALLS[:2]], "")


@pytest.mark.parametrize("at", [0, 2, 4])
@pytest.mark.parametrize("offer", [[EXEC_TOOL, *OFFER], [USE_TOOL, *OFFER]], ids=["inner", "UseTool"])
def test_a_rejected_batch_of_short_calls_never_releases_a_whole_one(offer, at, caplog):
    items = [wrapped(a) for a in INNER[:4]]
    items.insert(at, written(LIVE_CALLS[1], "whole2"))
    text = batch(*items)
    assert len(split(text, offer)[0]) == 5
    bad = batch(*items, '{"name": "unknown", "arguments": {}}')
    for reply in (bad, IDA_PROSE + "\n\n" + bad, bad + "\nDone.", text[:-2] + ", ",
                  text[:-2] + ', {"name": "glob", "arguments": {"pattern": "a'):
        for allowed in (True, False):
            assert split(reply, offer, allow_missing_args_open=allowed) == ([], reply)
        caplog.clear()
        assert summary_problem("- decision: keep it\n" * 40 + "\n" + reply, offer) == "the reply contains a tool call"
        assert not caplog.records
    assert split(text, offer, allow_missing_args_open=False) == ([], text)
    # The list closed, only the envelope's own "}" missing: three short calls are too many for the ordinary repair.
    three = [wrapped(a) for a in INNER[:3]] + [written(LIVE_CALLS[1], "whole2")]
    assert len(split(batch(*three, tail="]"), offer)[0]) == 4
    stays(batch(*three, '{"name": "unknown", "arguments": {}}', tail="]"), offer)


LONG = "\n" + "- more prose here\n" * 80
REAL = batch(written(("glob", {"pattern": "src/parser.py"}), "whole2"))
OTHER_TOOL = ['{"name": "UseTool", "arguments": {"arguments": {"q": %d}, "name": "mcp__other__thing"}' % n for n in range(5)]
UNKNOWN = '{"name": "nope", "arguments": {"pattern": "a"}'
REJECTED = {
    "not offered": batch(*OTHER_TOOL, tail="] }"), "one unknown": batch(*map(wrapped, INNER[:5]), UNKNOWN), "pretty": batch(*OTHER_TOOL).replace(", ", ",\n  "),
    "a null item": batch(*map(wrapped, INNER[:4]), "null", wrapped(INNER[4])), "empty slots": batch(*map(wrapped, INNER[:4]), UNKNOWN, tail=", , ]}"),
    "no final }": batch(*map(wrapped, INNER[:4]), UNKNOWN, tail="]"), "surplus }": batch(*map(wrapped, INNER[:4]), UNKNOWN, tail="]}}}}}}"),
}


@pytest.mark.parametrize("broken", REJECTED.values(), ids=REJECTED.keys())
@pytest.mark.parametrize("shown", [
    "It wrote:\n\n@", "It wrote:\n\n```json\n@\n```", "It wrote `@` again.", "`@`", "It wrote @, which is wrong.", 'It wrote "@" there.', "> @", "@\n\n@",
])
def test_a_rejected_short_batch_ends_where_it_closes(shown, broken):
    """What follows it is read as if it were not there (found in review)."""
    offer, before = [EXEC_TOOL, *OFFER], shown.replace("@", broken) + "\n\nLet me read the parser."
    for allowed in (True, False):
        assert split(before + "\n\n" + REAL, offer, allow_missing_args_open=allowed) == ([("glob", {"pattern": "src/parser.py"})], before)
        bare = shown.replace("@", broken) + "\n\n" + written(("glob", {"pattern": "src/parser.py"}), "whole2")
        assert split(bare, offer, allow_missing_args_open=allowed)[0] == [("glob", {"pattern": "src/parser.py"})]
        # Nothing in it runs.
        assert split(before, offer, allow_missing_args_open=allowed) == ([], before)


@pytest.mark.parametrize("broken", [
    # A lost quote turns strings inside out: the "]}" in the code is not the end.
    batch(*map(wrapped, INNER[:4]), wrapped(INNER[4]).replace('"code": "', '"code": '), UNKNOWN),
    batch(*map(wrapped, INNER[:4]), wrapped(INNER[4], name_first=True).replace('"arguments": {"code"', '"arguments": {code"'), UNKNOWN),
    batch(*map(wrapped, INNER[:4]), wrapped({"code": 'x"]} {"tool_calls": []}'}).replace('"code": "', '"code": '), UNKNOWN),
    batch(*map(wrapped, INNER[:4]), UNKNOWN, tail=""), batch(*map(wrapped, INNER[:4]), UNKNOWN, tail=', {"name": "glob'),
    batch(*map(wrapped, INNER[:4]), UNKNOWN + "]", written(LIVE_CALLS[1], "whole2")),
])
def test_a_rejected_short_batch_without_a_visible_end_takes_the_rest(broken):
    for reply in (broken, broken + "\n\n" + REAL):
        for allowed in (True, False):
            assert split(reply, [EXEC_TOOL, *OFFER], allow_missing_args_open=allowed) == ([], reply)


# Damage that puts a "]" or a quote in the wrong place: where the batch ends is a guess.
MARKUP = ("glob", {"pattern": "<function=glob>\n<parameter=pattern>\ninside\n</parameter>\n</function>", "path": 'x"]} {"name": "glob"'})
WHOLE = written(("glob", {"pattern": "whole"}), "whole2")
UNSURE = {
    "] for {": lambda t: t.replace('"arguments": {', '"arguments": {]', 1), "] for a colon": lambda t: t.replace('"pattern": ', '"pattern"] ', 1),
    "] in the name": lambda t: t.replace('"name": ', '"name"]: ', 1), "] for a quote": lambda t: t.replace('{"pattern"', '{]pattern"', 1),
    "] for the comma after it": lambda t: t + "] ", "]} after it": lambda t: t + "]} ", "] on its own line": lambda t: t + "]\n",
    "a lost opening quote": lambda t: t.replace('"pattern": "', '"pattern": ', 1), "a lost closing quote": lambda t: t.replace('", "path"', ', "path"', 1),
    "a lost key quote": lambda t: t.replace('"path"', 'path"', 1), "a [ too many": lambda t: t.replace('"path": ', '"path": [', 1),
}


@pytest.mark.parametrize("damage", UNSURE.values(), ids=UNSURE.keys())
@pytest.mark.parametrize("at", [4, 6])
def test_nothing_runs_out_of_a_batch_whose_end_is_not_certain(damage, at):
    """Not its items, not markup in its strings (live-like: a run_shell in an argument ran). The next call may be lost."""
    items = [UNKNOWN] + [wrapped(a) for a in INNER[:5]]
    items.insert(at, damage(written(MARKUP, "whole1")))
    for after in ([], [WHOLE], [written(MARKUP, "whole2"), WHOLE]):
        text = '{"tool_calls": [' + ", ".join([*items, *after]).replace("] , ", "] ").replace("]\n, ", "]\n").replace("]} , ", "]} ") + "]}"
        for reply in (text, "It wrote:\n\n```json\n" + text + "\n```\n\nLet me read on.\n\n" + REAL):
            for allowed in (True, False):
                calls, content = split(reply, [EXEC_TOOL, *OFFER], allow_missing_args_open=allowed)
                assert calls == [("glob", {"pattern": "src/parser.py"})] or (calls, content) == ([], reply)


@pytest.mark.parametrize("broken", REJECTED.values(), ids=REJECTED.keys())
def test_a_quoted_short_batch_is_a_summary_and_a_final_one_is_not(broken, caplog):
    offer, body = [EXEC_TOOL, *OFFER], "- decision: keep the limit at 30\n" * 60
    later = "\n" + "- then: the parser reads each batch as a whole\n" * 50
    with caplog.at_level(logging.DEBUG):
        for text in (body + "\n" + broken + "\n" + later, body + "\n```json\n" + broken + "\n```\n" + later, body + "\nIt wrote `" + broken + "` once.\n" + later,
                     body + "\nIt wrote `" + broken + "` once.\n"):
            assert summary_problem(text, offer) is None
        for text in (body + "\n" + broken, body + "\n" + broken + "\nThat is all."):
            assert summary_problem(text, offer) == "the reply contains a tool call"
    assert not caplog.records


@pytest.mark.parametrize("count", [1, 3, 4, 10])
def test_short_calls_run_only_where_an_intact_batch_does(count):
    offer = [EXEC_TOOL, *OFFER, {"name": "note", "parameters": {"type": "object", "properties": {"text": {"type": "string"}}}}]
    short, whole = (batch(*(wrapped(a, shape) for a in INNER[:count]), tail="] }") for shape in ("whole1", "whole2"))
    want = [(EXEC, a) for a in INNER[:count]]
    for shown in ('"@"', "'@'", "`@`", "Write `@` here.", PLAIN + " @ and so on.", "@" + LONG, PLAIN + "\n\n```json\n@\n```" + LONG,
                  "```\n@\n```" + LONG, "> @" + LONG):
        assert split(shown.replace("@", short), offer) == ([], shown.replace("@", short)), shown
        assert split(shown.replace("@", whole), offer) == ([], shown.replace("@", whole)), shown
    for encoded in (json.dumps(short), PLAIN + " " + json.dumps(short), json.dumps({"content": short}), json.dumps([short])):
        stays(encoded, offer)
    # In the string of another call.
    note = ("note", {"text": "It wrote:\n" + short + "\n"})
    for shape in ("whole1", "whole2"):
        assert split(PLAIN + "\n" + batch(written(note, shape)), offer) == ([note], PLAIN)
        assert split(batch(*[written(note, shape)] + [wrapped(a) for a in INNER[:count]]), offer) == ([note, *want], "")
    for place in ("@\nDone.", PLAIN + " @", "```json\n@\n```", PLAIN + "\n\n```json\n@\n```\nThat is all.", "- @", "@\n\n@"):
        got = split(place.replace("@", short), offer)
        assert got == split(place.replace("@", whole), offer) and got[0] == want, place


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("offer", [[EXEC_TOOL, *OFFER], [USE_TOOL, *OFFER]], ids=["inner", "UseTool"])
def test_four_calls_in_use_tool_are_delivered_only_when_finished(offer, stream):
    reply = IDA_PROSE + "\n\n" + batch(*map(wrapped, INNER[:4]), tail="] }")
    content, calls, finish = completion(reply, stream, offer)
    assert (content, finish) == (IDA_PROSE, "tool_calls")
    got = [json.loads(c["function"]["arguments"]) for c in calls]
    assert [c.get("arguments", c) for c in got] == INNER[:4]
    assert {c["function"]["name"] for c in calls} == {offer[0]["name"]}
    for unfinished in (reply, reply[:-1], reply[:-4], reply[:-30]):
        assert completion(unfinished, stream, offer, truncated=True) == (unfinished, [], "stop")
    assert summary_problem("- decision: keep it\n" * 40 + "\n" + reply, offer) == "the reply contains a tool call"


def test_a_large_batch_is_quick():
    calls = [("glob", {"pattern": f"**/{n}*", "path": "{" * (n % 7)}) for n in range(20_000)]
    text = PROSE + "\n\n" + batch(*(written(c, ("open1", "whole1", "open2", "whole2")[n % 4]) for n, c in enumerate(calls)))
    started = time.perf_counter()
    assert split(text) == (calls, PROSE)
    stays(text[:-2], OFFER)
    stays(text + " " * 200_000 + "x", OFFER)
    code = [{"code": CODE.replace("N", str(n)) * 40} for n in range(200)]
    assert split(IDA_PROSE + "\n\n" + batch(*map(wrapped, code)), [EXEC_TOOL]) == ([(EXEC, c) for c in code], IDA_PROSE)
    assert time.perf_counter() - started < 10


def test_repeated_envelope_openers_before_a_short_batch_are_quick():
    calls = [("glob", {"pattern": str(n)}) for n in range(5)]
    started = time.perf_counter()
    for tail, want in (("]}", calls), ("", [])):
        assert split('{"tool_calls": [\n' * 6_000 + batch(*(written(c, "whole1") for c in calls), tail=tail))[0] == want
    assert time.perf_counter() - started < 5  # 20 s when each opener is scanned to the end


@pytest.mark.parametrize("unit", [
    written(LIVE_CALLS[1], "open1") + ", ", written(LIVE_CALLS[1], "whole1") + ", ", '{"name": "glob", "arguments": ', '"a": "b", ',
    wrapped(INNER[0]) + ", ", '"', '\\"', "\\", '"a" ', " ", "\n", "}", "{", '{"', "[", ", ", '"arguments": "', '{"tool_calls": [',
], ids=repr)
def test_the_time_grows_with_the_length_only(unit):
    def took(size):
        hostile = unit * (size // len(unit))
        texts = [PROSE + "\n\n" + batch(written(LIVE_CALLS[1], "open1"), hostile),
                 PROSE + "\n\n" + batch(written(LIVE_CALLS[1], "open1"), '{"name": "glob", "arguments": "pattern": ' + hostile)]
        best = math.inf
        for _ in range(3):
            started = time.perf_counter()
            for text in texts:
                split_tool_calls(text, OFFER)
            best = min(best, time.perf_counter() - started)
        return best

    # 8 times the text: about 8 times as long, 64 times when quadratic.
    assert took(48_000) < 28 * took(6_000)
