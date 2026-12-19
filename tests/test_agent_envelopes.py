"""A keyed call is never an empty call, or a reason to return just its siblings."""

import json

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, ToolCallsEvent
from test_tool_leak_tag import COMPLETIONS, SHOWN, _schema_tool, split, two_chunks

S = {"type": "string"}
AGENT = _schema_tool("spawn_agent", {
    "agent": {"type": "string", "enum": ["reviewer", "editor"]}, "task": S,
    "detach": {"type": "boolean", "default": True}, "files": {"type": "array", "items": S},
    "budget": {"type": "number"}, "turns": {"type": "integer"},
    "context": {"anyOf": [{"type": "string", "enum": ["poem", "notes"]}, {"type": "null"}]},
}, ["agent", "task"])
TOOLS = [AGENT, _schema_tool("lookup", {"query": S}, ["query"]), _schema_tool("ping", {}, [])]
A = {"agent": "reviewer", "task": "Review fictional poem A", "detach": False}
B = {"agent": "editor", "task": "Edit fictional poem B", "files": ["poem B", "notes"], "budget": 1.25, "turns": 2}
NAME = {"name": "spawn_agent"}
FIRST = {"name": "lookup", "arguments": {"query": "one"}}
LOOKUP = ("lookup", FIRST["arguments"])
FLAT = {**NAME, **A}
INNER = {"function": {**NAME, **B}}
OUTER = {"function": NAME, "arguments": A}
DIRECT = '{"name":"lookup":{"query":"one"}}'


def batch(*items):
    return '{"tool_calls":[' + ",".join(item if isinstance(item, str) else json.dumps(item) for item in items) + "]}"


def stays(text, caplog, offered=TOOLS):
    got, left, warnings = split(text, caplog, offered)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


@pytest.mark.parametrize("item,args", [(FLAT, A), (INNER, B), (OUTER, A),
                                       ({"id": "call_B", "type": "function", **INNER}, B)])
def test_preserves_keyed_arguments_and_all_siblings(item, args, caplog):
    want = ("spawn_agent", args)
    assert split(batch(item), caplog, TOOLS) == ([want], "", [])
    assert split("Ready.\n\n" + batch(FIRST, item), caplog, TOOLS) == ([LOOKUP, want], "Ready.", [])
    assert split(batch(item, FIRST), caplog, TOOLS) == ([want, LOOKUP], "", [])


def test_distinct_calls_stay_distinct_and_no_defaults_are_added(caplog):
    text = batch(FLAT, INNER, {"function": {"name": "ping"}})
    want = [("spawn_agent", A), ("spawn_agent", B), ("ping", {})]
    assert split(text, caplog, TOOLS) == (want, "", [])


@pytest.mark.parametrize("bad", [
    {**FLAT, "arguments": B}, {**OUTER, "function": {**NAME, "arguments": B}},
    {**INNER, "arguments": A}, {**OUTER, "parameters": B}, {**INNER, "task": "Other"},
    {**INNER, "name": "lookup"}, {**FLAT, "tool": "ping"}, {**FLAT, "note": "extra"},
    {**NAME, "agent": "editor"}, {**FLAT, "agent": "reader"}, {**FLAT, "detach": 0}, {**FLAT, "context": "other"},
    {**FLAT, "files": [False]}, {**FLAT, "budget": True}, {**FLAT, "turns": 1.5},
    {**OUTER, "arguments": "bad"}, {**OUTER, "arguments": None}, {**OUTER, "arguments": {}},
    {**NAME, "function": "lookup", "arguments": A}, {"function": {**NAME, "arguments": "bad"}},
    {**NAME, "arguments": None}, json.dumps(INNER)[:-1] + ',"function":{"name":"spawn_agent"}}',
    {"function": {**NAME, "task": "Review"}}, {"function": {**NAME, "arguments": {}, **A}},
    json.dumps(FLAT).replace('"task":', '"t\\u0061sk":"Other","task":'),
    json.dumps(OUTER).replace('"detach":', '"detach":true,"detach":'),
    json.dumps(FLAT).replace('"detach": false', '"budget": 1e999'),
])
def test_no_guessing_or_partial_batch(bad, caplog):
    stays(batch(FIRST, bad), caplog)
    stays(batch(bad, FIRST), caplog)


@pytest.mark.parametrize("bad", [None, {"name": "missing", "arguments": {}},
                                 {"name": "lookup", "arguments": {"query": False}},
                                 {"name": "lookup", "arguments": {"query": "one", "other": 0}}, NAME])
def test_every_sibling_must_check_out(bad, caplog):
    stays(batch(INNER, bad), caplog)


@pytest.mark.parametrize("item", [FLAT, INNER, OUTER])
def test_only_a_complete_unfenced_tail(item, caplog):
    text = batch(item, FIRST)
    for where in [*SHOWN.values(), "```json\n@\n```", "~~~json\n@", "Example:\n@", "@\nDone.", "@}", "[\n\n@"]:
        stays(where.replace("@", text), caplog)
    for broken in (text[:-1], text[:-2], text[:-3], text.replace('},{', '},,{'), text.replace('},{', '} {'),
                   text.replace('},{', '},{"bad":,},{'), text[:-2] + ',null]}'):
        stays(broken, caplog)
    for cut in range(len(json.dumps(item)) + len('{"tool_calls":['), len(text) - 1):
        stays(text[:cut], caplog)


def test_a_quoted_call_is_data_and_cannot_revive_an_earlier_example(caplog):
    args = {**A, "context": None, "task": batch(FIRST) + "\n<function=lookup></function>"}
    text = batch({**NAME, **args})
    assert split(text, caplog, TOOLS) == ([("spawn_agent", args)], "", [])
    stays("```json\n" + batch(FIRST) + "\n```\n\n" + text.replace("lookup", "word" * 300), caplog)


def test_duplicate_list_and_a_cut_in_the_last_member_cannot_hide_a_call(caplog):
    stays(batch(FLAT)[:-1] + ',"tool_calls":[' + json.dumps(FIRST) + ']}', caplog)
    for item in (FLAT, INNER, OUTER):
        text = batch(FIRST, item)
        stays(text[:text.index("poem")], caplog)


def test_exact_offered_name_and_schema_required(caplog):
    for offered in ([{"name": "spawn_agent"}], [{**AGENT["function"], "name": "team_spawn_agent"}]):
        stays(batch(FIRST, INNER), caplog, [*TOOLS[1:], *offered])


def test_ordinary_calls_keep_their_existing_rules(caplog):
    wrapped = {"name": "UseTool", "arguments": FIRST}
    canonical = {"function": {**NAME, "arguments": json.dumps(A)}}
    text = "```json\n" + batch(wrapped, canonical, {"name": "ping"}) + "\n```"
    assert split(text, caplog, TOOLS) == ([LOOKUP, ("spawn_agent", A), ("ping", {})], "", [])


@pytest.mark.parametrize("key,extra", [("id", {}), ("type", {}), ("label", {"options": {"type": "object"}}),
                                        ("label", {"note": {"anyOf": [S, {"type": "null"}]}})])
def test_named_arguments_are_not_metadata_or_a_bare_object(key, extra, caplog):
    offered = [*TOOLS, _schema_tool("tag", {key: S, **extra}, [key])]
    normal = {"name": "tag", "arguments": {key: "one"}}
    want = ("tag", {key: "one"})
    assert split(batch(DIRECT, normal), caplog, offered) == ([LOOKUP, want], "", [])
    assert split(batch(normal, DIRECT), caplog, offered) == ([want, LOOKUP], "", [])
    reversed_keys = {"arguments": {key: "one"}, "name": "tag"}
    assert split(batch(DIRECT, reversed_keys), caplog, offered) == ([LOOKUP, want], "", [])
    if key in ("id", "type"):
        stays(batch(FIRST, {"name": "tag", key: "one"}), caplog, offered)
    stays(batch(DIRECT, {"name": "tag", "arguments": {key: False}}), caplog, offered)
    stays(batch(DIRECT, {"name": "tag", "arguments": {key: "one", "unknown": 1}}), caplog, offered)
    stays(batch(DIRECT, '{"name":"tag":' + json.dumps({key: "one"}) + '}'), caplog, offered)


def test_direct_and_keyed_siblings_are_checked_together(caplog):
    want = [LOOKUP, ("spawn_agent", B), ("spawn_agent", A)]
    assert split(batch(DIRECT, INNER, OUTER), caplog, TOOLS) == (want, "", [])
    stays(batch(DIRECT, INNER, {**OUTER, "arguments": {**A, "files": [1]}}), caplog)
    stays(batch(DIRECT, json.dumps(FIRST).replace('"query":', '"query":"two","query":')), caplog)


BARE = '{"name":"lookup":"two"}'
COLON = '{"name":"lookup":"arguments":{"query":"two"}}'
SECOND = ("lookup", {"query": "two"})
ENCODED = {"id": "call_B", "type": "function", "function": {"name": "lookup", "arguments": ' {"query":"two"} '}}


@pytest.mark.parametrize("item", [BARE, COLON])
def test_mixed_keyed_batch_requires_each_complete_checked_call(item, caplog):
    want = ("spawn_agent", A)
    assert split(batch(item, FLAT), caplog, TOOLS) == ([SECOND, want], "", [])
    assert split(batch(FLAT, item), caplog, TOOLS) == ([want, SECOND], "", [])
    text = batch(FLAT, item)
    for bad in (text[:-1], text.replace('},{', '},,{'), text.replace('},{', '} {'), text + '}',
                batch(item, {**FLAT, "files": [True]}), batch(FLAT, item, {**FIRST, "arguments": {}}),
                batch(FLAT, item, {**NAME, "task": "missing"}), "Example:\n\n" + text, "```json\n" + text + "\n```"):
        stays(bad, caplog)


def test_mixed_keyed_batch_never_guesses_a_slot_or_repairs_an_argument(caplog):
    competing = _schema_tool("lookup", {"query": S, "alias": S}, ["query"])
    stays(batch(BARE, FLAT), caplog, [AGENT, competing])
    for bad in (COLON.replace('"two"', 'false'), COLON.replace('"query":', '"query":"one","query":'),
                COLON[:-1], BARE.replace('"two"', '"quer"'), BARE.replace('"two"', '"two","query":"one"')):
        stays(batch(FLAT, bad), caplog)


@pytest.mark.parametrize("item,want", [(DIRECT, LOOKUP), (FLAT, ("spawn_agent", A))])
def test_encoded_sibling_must_be_one_strict_dictionary(item, want, caplog):
    assert split(batch(ENCODED, item), caplog, TOOLS) == ([SECOND, want], "", [])
    assert split(batch(item, ENCODED), caplog, TOOLS) == ([want, SECOND], "", [])
    for raw in ('null', '[]', '{}', '{"query":1}', '{"query":"two",}', '{"query":"two"} {}',
                r'{"query":"one","qu\u0065ry":"two"}', r'{"query":"\udfff"}', '"{}"'):
        invalid = {**ENCODED, "function": {"name": "lookup", "arguments": raw}}
        stays(batch(item, invalid), caplog)
        stays(batch(invalid, item), caplog)


@pytest.mark.parametrize("prefix", ["Example only. Do not run this:", "Example:", "A sample response.",
                                    "Do not execute.", "Don't run this.", "Quoted output:", "> Earlier reply.",
                                    '"', "The model wrote:", "Example:\n\nReady.", "Checking an example.",
                                    "Checking without running anything.", "Checking for illustration only."])
def test_blank_lines_do_not_turn_a_demonstration_into_a_call(prefix, caplog):
    for item in (DIRECT, FLAT, INNER, OUTER):
        stays(prefix + "\n\n" + batch(item), caplog)


def test_direct_agent_example_is_data_after_a_blank_line(caplog):
    offered = [_schema_tool("spawn_agent", {"agent": S, "task": S}, ["agent", "task"])]
    args = {"agent": "editor", "task": "Check fictional poem A"}
    text = batch('{"name":"spawn_agent":' + json.dumps(args) + '}')
    assert split(text, caplog, offered) == ([("spawn_agent", args)], "", [])
    stays("Example only. Do not run this:\n\n" + text, caplog, offered)


@pytest.mark.parametrize("prefix", ["Ready.", "Checking.", "I'll check the notes now.", "Let me look up both entries."])
def test_plain_action_paragraph_still_allows_recovery(prefix, caplog):
    text = prefix + "\n\n" + batch(DIRECT, FLAT)
    assert split(text, caplog, TOOLS) == ([LOOKUP, ("spawn_agent", A)], prefix, [])


def test_direct_without_keyed_items_still_allows_a_missing_outer_brace(caplog):
    assert split(batch(DIRECT)[:-1], caplog, TOOLS) == ([LOOKUP], "", [])
    assert split(batch(BARE, DIRECT)[:-1], caplog, TOOLS) == ([SECOND, LOOKUP], "", [])


@pytest.mark.parametrize("closed", [False, True])
async def test_direct_sibling_does_not_make_the_keyed_outer_brace_optional(closed):
    text = batch(FLAT, DIRECT, BARE)
    if not closed:
        text = text[:-1]
    request = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "Review the poems."}], tools=TOOLS)
    transport = FakeTransport(streams={COMPLETIONS: two_chunks(text, len(text) - 1)})
    events = await collect(QwenClient(transport).create_chat(request))
    made = [e for e in events if isinstance(e, ToolCallsEvent)]
    content = "".join(e.text for e in events if isinstance(e, ContentEvent))
    if not closed:
        assert not made
        assert content == text
    else:
        [event] = made
        assert [(c.name, c.arguments) for c in event.calls] == [("spawn_agent", A), LOOKUP, SECOND]
        assert content == ""


async def test_client_holds_the_batch_until_the_end():
    text = "Checking.\n\n" + batch(FIRST, INNER, OUTER)
    request = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "Review the poems."}], tools=TOOLS)
    transport = FakeTransport(streams={COMPLETIONS: two_chunks(text, text.index("files"))})
    events = await collect(QwenClient(transport).create_chat(request))
    [made] = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [(c.name, c.arguments) for c in made.calls] == [LOOKUP, ("spawn_agent", B), ("spawn_agent", A)]
    assert [e.text for e in events if isinstance(e, ContentEvent)] == ["Checking."]
