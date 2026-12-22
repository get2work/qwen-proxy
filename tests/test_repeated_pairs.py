"""Calls run together in one object, ``"name": X, "arguments": {...}, "name": Y, "arguments": {...}``: the ``}, {``
between them is missing (qwen3.8-max, 2026-12-21). All of the batch is recovered or none of it."""

import json
import logging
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
    '{"name": "read_file", "arguments": {"path": "z"}, "why": "x"}', '{"name": "read_file": "arguments": {"path": "z"}}',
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
    batch(item(A, B), item(D)).replace("}, {", gap) for gap in ("},, {", "} {", "}: {", "}, null, {")
] + [
    batch(item(A, B), item(D), tail=tail) for tail in (
        "", ",", ", ]", ", , ]}", "}", "}}", "]]", "]}}", "]}]", "]},", "]} done", "]}\nThen I compare them.",
        "], " + item(C) + "]}", "]}, " + item(C), "] " + item(C), ', "why": 1]}', '], "why": 1}')
] + [batch(item(A, B)).replace("[", "[, ", 1), batch(item(A, B)).replace("{", "{, ", 1),
     batch(item(A, B)).replace("{", '{"id": 1, ', 1)])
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
    COLON_LINE, THINKING, PRESS, BALANCED, "The two reads:\n\n- `a.em`\n- \"b.em\"",
    "The last read did not reach the failure. " + PROSE, "Here are the reads.\n" + PROSE,
])
def test_other_prose_before_the_batch_keeps_it_as_text(prose):
    stays(prose + "\n\n" + RUN)


@pytest.mark.parametrize("where", [
    *SHOWN.values(), "```json\n@\n```", "```json\n@", "```\n@", "```\nnotes\n\n@", "~~~json\n@", "~~~\nnotes\n\n@",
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


async def test_an_unfinished_answer_delivers_no_calls(check):
    text = PROSE + "\n\n" + LIVE
    await check(text, [], text, status="typing")


@pytest.mark.parametrize("text", [
    PROSE + "\n\n" + LIVE.replace('"context": 2', '"context": "2"'),
    PROSE + "\n\n" + batch(item(D), item(A, B), tail=""),
    "The broken output was:\n\n" + LIVE,
], ids=["bad-sibling", "open-list", "shown"])
async def test_a_rejected_batch_is_delivered_as_text(check, text):
    await check(text, [], text)
