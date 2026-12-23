"""A comma or colon missing in a tool batch: all of its calls run, or none, also when the batch is only shown."""

import json
import logging
import math
import re
import time

import pytest

from qwen_proxy.rollover import summary_problem
from qwen_proxy.tools import split_tool_calls
from test_inner_quotes import NOTES, OFFER, RUN, USE_TOOL, batch, call, completion, nested, split, stays, tool
from test_integration_chat import fresh_state  # noqa: F401 (autouse)

PROSE = "Two loops are left. I'll run the build now."
LS, COUNT = call("run_shell", command="ls", timeout=5), call("count", n=1)
TWO = [("run_shell", {"command": "ls", "timeout": 5}), ("count", {"n": 1})]
NO_COMMA = LS.replace('"ls", ', '"ls" ')
REPLY = PROSE + " " + batch(NO_COMMA, COUNT)


@pytest.mark.parametrize("stream", [False, True])
def test_both_calls_are_delivered(stream):
    assert completion(REPLY, stream) == (TWO, PROSE, "tool_calls")


@pytest.mark.parametrize("stream", [False, True])
def test_an_unfinished_answer_delivers_neither(stream):
    assert completion(REPLY, stream, finished=False) == ([], REPLY, "stop")


VALUES = {
    "two strings": [("grep", {"pattern": "a", "glob": "b"})],
    "text that looks like JSON": [("write_file", {"path": "a.md", "content": '{"a": 1 "b": 2} "x" "path": "y"\n]}, {"name": "count"\\'}), ("count", {"n": 1})],
    "numbers and strings": [("run_shell", {"timeout": 5, "command": "ls"}), ("run_shell", {"command": "dir", "timeout": 6})],
    "nested objects": [("set_notes", {"entries": [{"label": "a", "text": "b"}], "tags": ["x"]}), ("count", {"n": 1})],
    "three calls": [("count", {"n": 1}), ("run_shell", {"command": "ls"}), ("count", {"n": 2})],
    "a short name": [("run_script", {"lang": "python", "code": "print(1)\n", "cwd": "D:\\x", "timeout_ms": 5}), ("count", {"n": 1})],
}


@pytest.mark.parametrize("spaced", [True, False], ids=["spaced", "compact"])
@pytest.mark.parametrize("calls", VALUES.values(), ids=VALUES.keys())
def test_any_one_comma_or_colon_between_members_or_calls(calls, spaced, caplog):
    intact = json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in calls]}, separators=None if spaced else (",", ":"))
    want = [(RUN if n == "run_script" else n, a) for n, a in calls]
    marks = [m.start() for m in re.finditer(r'"(?:[^"\\]|\\.)*"|[,:]', intact) if m[0] in ",:"][1:]  # without its first colon it is no envelope
    for at in marks:
        for gap in ("", " ", "\n  "):
            text = intact[:at] + gap + intact[at + 1:]
            for before in ("", PROSE + " ", PROSE + "\n\n", "Let me read both files:\n\n"):
                assert split(before + text) == split(before + text + " \n") == split(before + intact) == (want, before.strip()), text
            assert split(text[:-1]) == (want, "")
            assert split(text.replace("]}", ", , ]}") if text.count("]}") == 1 else text) == (want, "")
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_between_the_name_and_the_arguments_and_in_other_shapes():
    for item in (NO_COMMA.replace('"ls" ', '"ls", ').replace('"run_shell", ', '"run_shell" '),
                 '{"id": "c1" "name": "run_shell", "arguments": {"command": "ls", "timeout": 5}}',
                 '{"type": "function", "function": {"name": "run_shell" "arguments": {"command": "ls", "timeout": 5}}}',
                 '{"arguments": {"command": "ls", "timeout": 5} "name": "run_shell"}'):
        assert split(batch(item, COUNT)) == (TWO, "")
        assert split(batch(COUNT, item)) == (TWO[::-1], "")


def test_a_call_in_use_tool():
    wrapped = '{"name": "UseTool", "arguments": ' + NO_COMMA + "}"
    assert split(batch(wrapped, COUNT)) == (TWO, "")
    args = {"name": "run_shell", "arguments": TWO[0][1]}
    assert split(batch(wrapped, COUNT), [USE_TOOL, *OFFER]) == ([("UseTool", args), TWO[1]], "")


def test_a_missing_colon():
    for item in (LS.replace('"arguments": ', '"arguments" '), LS.replace('"name": ', '"name" '), LS.replace('"timeout": ', '"timeout"')):
        assert split(PROSE + " " + batch(item, COUNT)) == (TWO, PROSE)
        assert split(batch(COUNT, item)) == (TWO[::-1], "")
        stays(PROSE + " " + batch(item, item.replace("ls", "dir"), COUNT))
        assert split(batch(item, COUNT), allow_missing_args_open=False) == ([], batch(item, COUNT))
    item = nested("set_notes", {"entries": [{"label": "a", "text": "b"}]}).replace('"text": ', '"text" ')
    assert split(batch(item, COUNT)) == ([("set_notes", {"entries": [{"label": "a", "text": "b"}]}), TWO[1]], "")


# Nothing of these runs, whole calls beside the damaged one included.
REFUSED = {
    "a key where a value belongs": call("grep", pattern="glob", glob="b").replace('"pattern": ', '"pattern" '),
    "a key where a value belongs, in a list": nested("set_notes", {"entries": [{"label": "text", "text": "b"}]}).replace('"label": ', '"label" '),
    "a key where the name belongs": LS.replace('"name": "run_shell"', '"name" "arguments"'),
    "a comma for the colon": LS.replace('"command": ', '"command", '),
    "a key without a value": LS.replace(': "ls"', ""),
    "a comma and the colon of the next key": LS.replace('"run_shell", "arguments": ', '"run_shell" "arguments" '),
    "the same on a new line": LS.replace('"run_shell", "arguments": ', '"run_shell"\n "arguments"\n '),
    "the same between arguments": LS.replace('"ls", "timeout": ', '"ls" "timeout" '),
    "a comma and a colon": LS.replace('"run_shell", ', '"run_shell" ').replace('"timeout": ', '"timeout" '),
    "two commas in one call": call("run_script", lang="python", code="x", timeout_ms=5).replace(", ", " "),
    "a comma and a brace": NO_COMMA[:-1],
    "a comma, then a colon": LS.replace('"ls", "timeout": ', '"ls" "timeout": 5, "x" '),
    "a comma, then a bare word": LS.replace('"ls", "timeout": 5', '"ls" "timeout": five'),
    "a comma, then a bare quote": call("run_shell", timeout=5, command='say "hi" now').replace("5, ", "5 "),
    "not offered": NO_COMMA.replace("run_shell", "nope"),
    "an unknown key": LS.replace('"ls", "timeout"', '"ls" "zzz"'),
    "a wrong type": NO_COMMA.replace("5", '"5"'),
    "a missing argument": call("write_file", path="a", x="b").replace('"a", "x"', '"a" "path"'),
    "a key twice": LS.replace('"ls", "timeout": 5', '"ls" "command": "dir"'),
    "a key beside the arguments": LS.replace('{"command"', '{"command": "ls"} "timeout": 5, "x": {"command"'),
    "a lone surrogate": NO_COMMA.replace("ls", "\\ud800"),
    "no number": NO_COMMA.replace("5", "NaN"),
}


@pytest.mark.parametrize("item", REFUSED.values(), ids=REFUSED.keys())
def test_all_of_a_batch_or_nothing(item):
    for text in (batch(item), batch(item, COUNT), batch(item, COUNT, LS)):
        for before in ("", PROSE + " ", PROSE + "\n\n"):
            stays(before + text)
            stays(before + text + "\n\nThat is all.")


def test_no_call_of_the_batch_runs_when_the_comma_is_in_a_later_one():
    for item in ("two commas in one call", "not offered", "a wrong type"):
        stays(batch(COUNT, REFUSED[item]))
        stays(batch(COUNT, REFUSED[item], LS))
    assert split(batch(NO_COMMA, COUNT), allow_missing_args_open=False) == ([], batch(NO_COMMA, COUNT))
    assert split(batch(NO_COMMA, NO_COMMA.replace("ls", "dir"))) == ([], batch(NO_COMMA, NO_COMMA.replace("ls", "dir")))


def test_a_batch_that_already_ran_whole_gives_the_same_calls():
    for text in (batch(LS + COUNT), batch(LS + " " + COUNT, tail=", ]")):
        for allowed in (True, False):
            assert split(text, allow_missing_args_open=allowed) == (TWO, "")
            stays(text + "}"[text.endswith("}"):] + "\n\nThat is all.")
    for text in (batch(LS + "\n" + COUNT), batch(LS + "\n  " + COUNT, tail=", ]")):
        for allowed in (True, False):
            assert split(text, allow_missing_args_open=allowed) == (TWO, "")
            # Whole calls that only lack the commas between them, wherever a whole batch runs.
            assert split(text + "}"[text.endswith("}"):] + "\n\nThat is all.", allow_missing_args_open=allowed) == (TWO, "That is all.")
            assert split("> " + text, allow_missing_args_open=allowed)[0] == TWO
        assert split(PROSE + " " + batch(LS + "\n" + COUNT), allow_missing_args_open=allowed) == (TWO, PROSE)
    # On one line the second one was lost.
    text = PROSE + " " + batch(LS + " " + COUNT)
    assert split(text) == (TWO, PROSE) and split(text, allow_missing_args_open=False) == ([], text)
    stays("It wrote `" + batch(LS + " " + COUNT) + "` once.")
    stays(PROSE + " " + batch(LS + " " + COUNT) + "\nNote the comma.\n")


def test_a_call_without_arguments_does_not_run_on_its_own_in_an_unfinished_answer():
    text = batch(LS + '\n{"name": "count"}')
    earlier = batch('{"name": "count", "arguments": {"n": 1}, "name": "count", "arguments": {"n": 2}}', LS)  # guarded, stays text
    assert not any(args == {} for _, args in split(earlier + "\n\n" + text, allow_missing_args_open=False)[0])


def test_a_batch_damaged_in_several_ways_still_takes_the_rest_of_the_reply():
    twice = '{"name": "count", "arguments": {"n": 1}, "name": "count", "arguments": {"n": 2}}'
    text = '{"tool_calls": [7 ' + twice + ' {"name": "count": {"n": 3}}]\nand\n[' + COUNT + "]"
    stays(text)


@pytest.mark.parametrize("item", [NO_COMMA, REFUSED["a comma and the colon of the next key"], LS.replace('"arguments": ', '"arguments" ')])
def test_no_call_of_a_batch_without_an_end_runs(item):
    for tail in ("", "]", ', {"name": "cou', ', {"name": "count", "arguments": {"n": '):
        text = '{"tool_calls": [' + item + ", " + COUNT + tail
        for whole in (text + "\n" + text, "\n".join([text] * 3), "Example:\n\n" + text):
            stays(whole)
        if tail != "]":  # one that lacks only its last } is not cut
            stays(text)
            stays(PROSE + "\n\n" + text)
    # A mention of the start holds nothing, and a whole batch after a cut one still runs.
    mention = 'It starts with {"tool_calls": [{"name" and so on.\n\n'
    assert split(mention + batch(LS))[0] == TWO[:1] and split(mention + COUNT)[0] == TWO[1:]
    assert split('{"tool_calls": [' + item + ", " + COUNT + "\n\nLet me retry.\n\n" + batch(LS))[0] == TWO[:1]


def test_no_call_beside_a_list_without_its_comma_runs():
    for tags in ('["a" "b"]', '["a", "b" "c", "d"]', '["a" 1]', '[{"x": 1} {"y": 2}]'):
        item = '{"name": "set_notes", "arguments": {"tags": ' + tags + "}}"
        for text in (batch(item, COUNT), batch(COUNT, item), "Example:\n\n" + batch(item, COUNT)):
            stays(text)


def test_a_comma_in_a_list_is_not_put_back():
    for item in (nested("set_notes", {"tags": ["a", "b"]}).replace('"a", ', '"a" '),
                 nested("set_notes", {"entries": [{"label": "a", "text": "b"}, {"label": "c", "text": "d"}]}).replace("}, {", "} {")):
        assert not any(name == "set_notes" for name, _ in split(batch(item, COUNT))[0])


SHOWN = ["`@`", "'@'", '"@"', "It wrote @ here.", "It wrote `@` and stopped.", "The model wrote:\n\n> @", "> @", "- @", "The shapes:\n\n- @", "1. @", "Example:\n\n@",
         "Example: @", "Let me show the format:\n\n@", "The model wrote this. @", "Do not run this:\n\n@", "The patch:\n\n```diff\n+@\n```", "+@", "```json\n@\n```",
         "```json\n@", "Let me read it.\n\n```json\n@\n```", "~~~\n@\n~~~", "const reply = {\n@\n}", "[\n@\n]", "@\nNote the comma that is missing.", "@\n\n" + "word " * 250,
         "@,", "@\n@", "The model wrote this:\n\nIt broke.\n\n@"]


@pytest.mark.parametrize("where", SHOWN)
def test_no_call_of_a_shown_batch_runs(where):
    for item in (NO_COMMA, LS.replace('"run_shell", ', '"run_shell" '), LS.replace('"arguments": ', '"arguments" '), REFUSED["two commas in one call"]):
        for text in (batch(item, COUNT), batch(COUNT, item), batch(COUNT, item, call("count", n=2))):
            stays(where.replace("@", text))


ONE_LOST = {"comma": NO_COMMA, "colon": LS.replace('"timeout": ', '"timeout" '), "comma after the name": LS.replace('"run_shell", ', '"run_shell" ')}
# Prose that reports the batch, or says nothing of a call (review, 2026-12-23).
REPORTS = [
    "The previous reply was rejected because it looked like this.", "The parser refused this reply.", "This is what the model sent before.",
    "It was missing a comma.", "Earlier I sent this and it failed.", "The log contains the following.", "That reply had a syntax error.",
    "My last message was not valid JSON.", "The proxy logged a warning about this batch.", "You asked what the broken call looked like.",
    "I see the problem now.", "The command was never executed.", "Do not run the following.", "Below is the reply as the model wrote it.",
    "The test feeds the parser this input.", "A missing comma makes the batch invalid.", "This would delete the build folder.",
    "The user pasted this output.", "The fixture in the test reads as follows.", "I will not run it again.", "That was the bad one."]


@pytest.mark.parametrize("lead", REPORTS)
def test_a_reported_batch_stays_text(lead):
    for item in ONE_LOST.values():
        for gap in ("\n\n", "\n", " "):
            for text in (batch(item), batch(item, COUNT)):
                stays(lead + gap + text)
                stays("Let me run the build.\n\n" + lead + gap + text)
    stays(lead + " " + batch(LS + " " + COUNT))  # at the start of a line these whole calls run, as before


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("item", ONE_LOST.values(), ids=ONE_LOST.keys())
@pytest.mark.parametrize("lead", [REPORTS[0], REPORTS[3], REPORTS[-1]])
def test_a_reported_batch_is_delivered_as_text(lead, item, stream):
    reply = lead + "\n\n" + batch(item)
    assert completion(reply, stream) == ([], reply, "stop")


@pytest.mark.parametrize("after", ["That is what I sent before.", "It was missing a comma.", "Let me run it again.", "```", "(rejected)"])
def test_a_batch_with_text_after_it_stays_text(after):
    for lead in ("", "I'll run the build now.\n\n"):
        for item in ONE_LOST.values():
            for gap in ("\n\n", "\n", " "):
                stays(lead + batch(item) + gap + after)


@pytest.mark.parametrize("lead", ["", "I'll run the build now.", "Let me check the file:", "Running the tests.", "The build folder is stale. Let me run it again.",
                                  "I see the problem now.\n\nLet me check the file."])
def test_an_announced_batch_is_still_repaired(lead):
    for item in ONE_LOST.values():
        for gap in ("\n\n", "\n", " "):
            assert split(lead + gap + batch(item, COUNT)) == (TWO, lead)


def test_prose_before_an_earlier_call_counts_too():
    earlier, bad = batch(call("run_shell", command="dir")), batch(NO_COMMA, COUNT)
    dir_call = ("run_shell", {"command": "dir"})
    assert split("Let me run both.\n\n" + earlier + "\n\n" + bad) == ([dir_call, *TWO], "Let me run both.")
    for text in ("That was the bad one.\n\n" + earlier + "\n\n" + bad, "Let me run it.\n\n" + earlier + "\n\nThat was the bad one.\n\n" + bad,
                 earlier + '\n\n{"error": "rejected"}\n\n' + bad):
        assert split(text)[0] == [dir_call] and split(text)[1].endswith(bad)


def test_a_batch_in_the_string_of_another_does_not_run():
    inner = batch(NO_COMMA, COUNT)
    for quoted in (inner, json.dumps(inner)[1:-1]):
        for outer in (batch('{"name": "write_file", "arguments": {"path": "a", "content": "# Doc\n' + quoted + '\nend"}}'),
                      batch('{"name": "write_file", "arguments": {"path" "a", "content": "# Doc\n' + quoted + '"}}'),
                      '{"tool_calls": [{"name": "write_file", "arguments": {"path": "a", "content": "# Doc\n' + quoted):
            got = split(outer)[0]
            assert not any(name in ("run_shell", "count") for name, _ in got), outer


def test_other_calls_of_the_reply_run_as_before():
    later = batch(call("run_shell", command="dir"))
    dir_call = ("run_shell", {"command": "dir"})
    assert split(batch(NO_COMMA, COUNT) + "\n\n" + later)[0] == [dir_call]  # it does not end the reply
    assert split(later + "\n\n" + batch(NO_COMMA, COUNT))[0] == [dir_call, *TWO]
    for item in ("two commas in one call", "not offered", "a comma, then a bare quote"):
        assert split(batch(REFUSED[item], COUNT) + "\n\n" + later)[0] == [dir_call]
        assert split(later + "\n\n" + batch(REFUSED[item], COUNT))[0] == [dir_call]


def test_other_damage_still_releases_the_other_call():
    for broken in (LS.replace('"ls"', '"\\d"'), LS.replace('"ls"', "'ls'"), LS.replace("run_shell", "nope")):
        assert split(batch(broken, COUNT))[0] == [("count", {"n": 1})]


@pytest.mark.parametrize("text", [batch(NO_COMMA, COUNT), batch(REFUSED["two commas in one call"], COUNT)], ids=["recovered", "refused"])
def test_the_batch_is_no_summary(text, caplog):
    body = "- decision: keep the limit at 30\n" * 30
    with caplog.at_level(logging.DEBUG):
        assert summary_problem(body + "\n" + text, OFFER) == "the reply contains a tool call"
        assert summary_problem(body + "\nIt wrote `" + text + "` once.\n" + body * 2, OFFER) is None
    assert "ls" not in " ".join(r.getMessage() for r in caplog.records if r.name == "qwen_proxy.tools")


def test_one_warning_for_a_batch_that_stays_text(caplog):
    text = batch(REFUSED["two commas in one call"].replace(RUN, "run_script"), call("run_script", lang="python", code="secret"))
    for reply in (batch(NO_COMMA, LS.replace("ls", "dir"), NO_COMMA), text):
        caplog.clear()
        assert split(reply)[0] == []
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert "comma" in warning and "secret" not in warning


# --- a lost } that two places can take

COPY = tool("copy_lines", {"path": {"type": "string"}, "limit": {"type": "integer"}, "range": {"type": "object", "required": ["from"], "properties": {
    "from": {"type": "integer"}, "to": {"type": "integer"}, "limit": {"type": "integer"}}}}, ["path"])


def test_a_lost_brace_with_two_places_stays_text():
    item = '{"name": "copy_lines", "arguments": {"path": "a", "range": {"from": 1, "to": 2, "limit": 5}}'
    for text in (batch(item), batch(item, COUNT), batch(COUNT, item), PROSE + " " + batch(item, COUNT)):
        assert split(text, [COPY, *OFFER]) == ([], text)
    args = {"path": "a", "range": {"from": 1, "to": 2, "limit": 5}}
    for text in (batch(item + "}"), batch(item + "}", tail="]"), batch(item + "}", tail=", , ]")):
        assert split(text, [COPY, *OFFER]) == ([("copy_lines", args)], "")
    # With one place it runs: "to" is no parameter of the call.
    one = item.replace(', "limit": 5', "")
    assert split(batch(one, COUNT), [COPY, *OFFER]) == ([("copy_lines", {"path": "a", "range": {"from": 1, "to": 2}}), TWO[1]], "")


@pytest.mark.parametrize("unit", [NO_COMMA + ", ", LS + " ", LS, '"a": 1 ', '"a" "b": ', '"a" 1 ', LS.replace('"arguments": ', '"arguments" ') + ", ", batch(NO_COMMA) + "\n", batch(NO_COMMA + COUNT) + "\n",
                                  '{"tool_calls": [{"name": "run_shell" ', '{"name": "x" "arguments": {', '"', "\n"], ids=repr)
def test_the_time_grows_with_the_length_only(unit):
    def took(size):
        texts = [before + unit * (size // len(unit)) + tail for before in ("", '{"tool_calls": [', batch(NO_COMMA[:-2] + ", ", tail=""))
                 for tail in ("", "]}", "}}]}")]
        best = math.inf
        for _ in range(3):
            started = time.perf_counter()
            for text in texts:
                split_tool_calls(text, [*OFFER, NOTES])
            best = min(best, time.perf_counter() - started)
        return best

    assert took(48_000) < 28 * took(6_000)
