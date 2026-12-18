"""Tool envelopes qwen3.8-max / qwen4-max left in the answer text (Enma, @rt_sp, web route, 2026-12-18).

* A and B (15:53, verbatim): every call object lost its own ``}``, A has an empty element, and the surplus
  braces land at the end (``]}}``). Each was logged as "tool call left in the reply text" and the lane
  ended on the raw JSON.
* The screenshot (15:45): ``tool_calls>`` then ``[, , , , ]`` then prose. A list of five calls after a
  ``tool_calls>`` line: each call was parsed, but the list's brackets and commas and the tag stayed.
* A lone ``}`` after the prose: the envelope was parsed, its surplus closing brace stayed.
* C and D (15:59, verbatim): ``"name": "read_file": "arguments"`` (a colon for the comma), C with empty items
  and ``]}}]``, D without the wrapper's ``}``. Both left as text; the lane ended on the raw JSON.
* ``}]`` (evening): prose ending in a colon, a blank line, and ``}]`` on its own line, turn after turn; the call
  of each turn ran, so a parsed envelope was followed by two surplus closers.

Each broken envelope was the tail of the reply, beginning a line. The call-by-call recovery is held to exactly
that: the agents run unattended with write and shell tools, so a broken envelope only shown (quoted, in a diff,
in code, followed by prose) must stay text. Well-formed envelopes behave as at HEAD 2280c41 everywhere.
"""

from __future__ import annotations

import json
import logging
import random
import time

import pytest

from fakes import FakeTransport, collect
from qwen_proxy import tools
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, ToolCallsEvent
from qwen_proxy.tools import split_tool_calls


def _tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}


TOOLS = [_tool(n) for n in ("read_file", "glob", "grep", "spawn_agent")]
COMPLETIONS = "/api/v2/chat/completions"

A = ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "probe_sp_live3d.em", "offset": 0, "limit": 195}, '
     '{"name": "read_file", "arguments": {"path": "probe_sp_live3d.em", "offset": 494, "limit": 373}, '
     '{"name": "glob", "arguments": {"pattern": "**/LIVE3D.md"}, , '
     '{"name": "read_file", "arguments": {"path": "rt_sp_src/features/skill_clock.em", "offset": 0, "limit": 120}]}}')
B = ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "probe_sp_live3d.em", "offset": 0, "limit": 195}, '
     '{"name": "read_file", "arguments": {"path": "probe_sp_live3d.em", "offset": 494, "limit": 373}, '
     '{"name": "glob", "arguments": {"pattern": "**/LIVE3D.md"}, '
     '{"name": "read_file", "arguments": {"path": "rt_sp_src/features/combat.em", "offset": 90, "limit": 470}, '
     '{"name": "read_file", "arguments": {"path": "rt_sp_src/features/combat.em", "offset": 1295, "limit": 410}]}}')
C = ('{"tool_calls": [{"name": "read_file": "arguments": {"limit": 20, "offset": 45, '
     '"path": "rt_sp_src/features/esp_read.em"}}, , , ]}}]')
D = ('{"tool_calls": [{"name": "read_file": "arguments": {"path": "rt_sp_src/features/esp_read.em", '
     '"offset": 50, "limit": 100}}]')
C_CALLS = [("read_file", {"limit": 20, "offset": 45, "path": "rt_sp_src/features/esp_read.em"})]
D_CALLS = [("read_file", {"path": "rt_sp_src/features/esp_read.em", "offset": 50, "limit": 100})]
COLON_LINE = "The read window was off by a few lines, so here is the exact region:"
FIRST = [("read_file", {"path": "probe_sp_live3d.em", "offset": 0, "limit": 195}),
         ("read_file", {"path": "probe_sp_live3d.em", "offset": 494, "limit": 373}),
         ("glob", {"pattern": "**/LIVE3D.md"})]
A_CALLS = FIRST + [("read_file", {"path": "rt_sp_src/features/skill_clock.em", "offset": 0, "limit": 120})]
B_CALLS = FIRST + [("read_file", {"path": "rt_sp_src/features/combat.em", "offset": 90, "limit": 470}),
                   ("read_file", {"path": "rt_sp_src/features/combat.em", "offset": 1295, "limit": 410})]
THINKING = ("The probe file has two regions I have not read yet, and the LIVE3D notes may say where the clock lives.\n\n"
            "I will read both regions and look for the notes before changing anything.")

FIVE = [("read_file", {"path": f"rt_sp_src/lanes/lane_{n}.em"}) for n in range(5)]
FIVE_LIST = "[" + ", ".join(json.dumps({"name": n, "arguments": a}) for n, a in FIVE) + "]"
AFTER = "Let me check the recent \"never --exec\" lane's fixture mechanism and the interactable types catalog before"

RESUME = ("Two lanes got cut off by the model quota limit mid-work \u2014 the ESP categories backend (a596) and the "
          "auto-parry resume (a597). Both left partial edits. Resuming them with `continue_from` so they pick up "
          "where they stopped instead of re-deriving context.")
SPAWN = [("spawn_agent", {"continue_from": "a596"}), ("spawn_agent", {"continue_from": "a597"})]
ENVELOPE = json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in SPAWN]})

PRESS = ("Good, the constants are in place. Now I need to add the append machinery. Let me read the current "
         "sp_combat_press implementation to understand what to replace:")
READ = [("read_file", {"path": "rt_sp_src/features/sp_combat_press.em", "offset": 0, "limit": 200})]
READ_ONE = json.dumps({"tool_calls": [{"name": n, "arguments": a} for n, a in READ]})
# What followed the envelope: the user saw `}]` alone on a line under the prose.
CLOSERS = {"}]": "}]", "]}": "]}", "}": "}", "}}": "}}", "newline }]": "\n}]", "spaces }]": "  }]",
           "blank line }] newline": "\n\n}]\n"}


def split(text: str, caplog) -> tuple[list, str, list[str]]:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        calls, content = split_tool_calls(text, TOOLS)
    return [(c.name, c.arguments) for c in calls], content, [r.getMessage() for r in caplog.records]


# Whole reply: (text, calls, content). Each was left as text (A, B) or left markup in the content before the fix.
CASES = {
    "A alone": (A, A_CALLS, ""),
    "B alone": (B, B_CALLS, ""),
    "A after thinking-style prose": (THINKING + "\n\n" + A, A_CALLS, THINKING),
    "B after thinking-style prose": (THINKING + "\n\n" + B, B_CALLS, THINKING),
    "C alone": (C, C_CALLS, ""),
    "D alone": (D, D_CALLS, ""),
    "C after a colon line and a blank line": (COLON_LINE + "\n\n" + C, C_CALLS, COLON_LINE),
    "D after a colon line and a blank line": (COLON_LINE + "\n\n" + D, D_CALLS, COLON_LINE),
    "D in a fence at the end": (COLON_LINE + "\n\n```json\n" + D + "\n```", D_CALLS, COLON_LINE),
    "screenshot: tool_calls> line, list, prose": ("tool_calls>\n" + FIVE_LIST + "\n" + AFTER, FIVE, AFTER),
    "<tool_calls> line, list, prose": ("<tool_calls>\n" + FIVE_LIST + "\n" + AFTER, FIVE, AFTER),
    "<tool_calls> list </tool_calls>": ("<tool_calls>\n" + FIVE_LIST + "\n</tool_calls>", FIVE, ""),
    "prose, then tool_calls> list": (RESUME + "\n\ntool_calls>\n" + FIVE_LIST, FIVE, RESUME),
    "<tool_calls> around a wrapper": ("<tool_calls>\n" + ENVELOPE + "\n</tool_calls>", SPAWN, ""),
    "lone } line after the envelope": (RESUME + "\n\n" + ENVELOPE + "\n\n}", SPAWN, RESUME),
    "} right after the envelope": (RESUME + "\n\n" + ENVELOPE + "}", SPAWN, RESUME),
    "}} after the envelope": (RESUME + "\n\n" + ENVELOPE + "}}", SPAWN, RESUME),
    "} } over lines": (RESUME + "\n\n" + ENVELOPE + "\n}\n }\n", SPAWN, RESUME),
    "]} after the envelope": (RESUME + "\n\n" + ENVELOPE + "]}", SPAWN, RESUME),
    **{f"press prose, envelope, {label}": (PRESS + "\n\n" + READ_ONE + tail, READ, PRESS) for label, tail in CLOSERS.items()},
}


@pytest.mark.parametrize("text, calls, content", CASES.values(), ids=CASES.keys())
def test_whole_reply(text, calls, content, caplog):
    got, left, warnings = split(text, caplog)
    assert got == calls
    assert left == content
    assert warnings == []


def test_a_and_b_were_logged_as_leaks_by_the_live_proxy_with_the_same_counts():
    # The live log at 15:53:41 and 15:53:54 said 4 and 5 places: one per call sign of an offered tool.
    from qwen_proxy.tools import _call_signs

    signs = _call_signs(["read_file", "glob", "grep", "spawn_agent"])
    assert (len(signs.findall(A)), len(signs.findall(B))) == (4, 5)


# Not recoverable call by call: kept as text, with the leak warning.
BAD = {
    "an undeclared tool": A.replace('"glob"', '"glob_files_everywhere"'),
    "arguments not an object": B.replace('{"pattern": "**/LIVE3D.md"}', '"**/LIVE3D.md"'),
    # A closed call: read as a call it would run with {} instead.
    "arguments a string in a closed call": C.replace('{"limit": 20, "offset": 45, "path": "rt_sp_src/features/esp_read.em"}',
                                                     '"rt_sp_src/features/esp_read.em"'),
    "no arguments": B.replace('"arguments": {"pattern": "**/LIVE3D.md"}', '"pattern": "**/LIVE3D.md"'),
    "broken JSON inside arguments": B.replace('"offset": 494', '"offset" 494'),
    "an element that is not an object": A.replace(", , ", ", 7, "),
    "an unknown key": B.replace('{"name": "glob", ', '{"name": "glob", "why": "notes", '),
    "D cut inside its arguments": D[:D.index('"offset"')],
    "D cut inside a string": D[:D.index("esp_read")],
    "C with arguments that are not balanced": C.replace('"limit": 20,', '"limit": [20,'),
    "something other than closers after the calls": D[:-1] + ' "why": 1}]',
}


@pytest.mark.parametrize("text", BAD.values(), ids=BAD.keys())
def test_an_element_that_cannot_be_recovered_keeps_the_envelope_as_text_and_warns(text, caplog):
    got, left, warnings = split(THINKING + "\n\n" + text, caplog)
    assert got == [] and left == THINKING + "\n\n" + text
    [warning] = warnings
    assert "tool call left in the reply text" in warning


def test_an_undeclared_tool_stays_text_without_a_warning(caplog):
    # As for a well-formed call of a tool that was not offered: nothing of an offered tool is left to report.
    text = COLON_LINE + "\n\n" + C.replace('"read_file"', '"read_everything"')
    assert split(text, caplog) == ([], text, [])


def test_a_broken_envelope_mid_sentence_stays_an_example(caplog):
    text = "You could send " + B + " to read them all."
    got, left, warnings = split(text, caplog)
    assert got == [] and left == text
    [warning] = warnings
    assert "tool call left in the reply text" in warning


# Ordinary prose: no call, nothing removed, no warning.
PROSE = {
    "the word tool_calls> in prose": "The log line ends in tool_calls> and then the list [1, 2, 3].",
    "a tool_calls> line before a data list": "tool_calls>\n[1, 2, 3]\nThat is the count per turn.",
    "a list of data objects": 'The rows are [{"label": "read", "count": 2}, {"label": "glob", "count": 1}].',
    "a lone } after prose": "Close the block with\n}\nand save the file.",
    "a reply ending in }": "The config ends like this:\n\n    }\n}",
    "]} after prose": "Arrays nest: [[1], [2]]}",
}


@pytest.mark.parametrize("text", PROSE.values(), ids=PROSE.keys())
def test_prose_is_left_alone(text, caplog):
    assert split(text, caplog) == ([], text, [])


def test_a_broken_envelope_in_a_fence_mid_answer_stays_an_example(caplog):
    text = COLON_LINE + "\n\n```json\n" + C + "\n```\n\n" + "That is the shape the model wrote. " * 40
    got, left, warnings = split(text, caplog)
    assert got == [] and left == text
    [warning] = warnings
    assert "tool call left in the reply text" in warning


def test_a_cut_envelope_gives_no_half_call(caplog):
    text = COLON_LINE + "\n\n" + D[:D.index('"limit"')]
    got, left, _ = split(text, caplog)
    assert got == [] and left == text


@pytest.mark.parametrize("text", [ENVELOPE, RESUME + "\n\n" + ENVELOPE, RESUME + " " + ENVELOPE,
                                  "```json\n" + ENVELOPE + "\n```", ENVELOPE + "\nThen I wait for both."],
                         ids=["alone", "after prose", "same line", "fenced", "short prose after"])
def test_a_well_formed_envelope_is_unchanged(text, caplog):
    got, left, warnings = split(text, caplog)
    assert got == SPAWN and warnings == []
    assert left == text.replace(ENVELOPE, "").replace("```json\n\n```", "").strip()


def test_a_bare_tag_after_prose_on_its_line_stays(caplog):
    got, left, _ = split("Marker: tool_calls>\n" + FIVE_LIST + "\n" + AFTER, caplog)
    assert got == FIVE and left == "Marker: tool_calls>\n\n" + AFTER


def test_a_list_with_one_non_call_keeps_its_brackets(caplog):
    text = "tool_calls>\n[" + json.dumps({"name": "read_file", "arguments": {"path": "a"}}) + ', {"note": "x"}]'
    got, left, _ = split(text, caplog)
    assert got == [("read_file", {"path": "a"})]
    assert left == 'tool_calls>\n[, {"note": "x"}]'


def test_a_closer_after_prose_after_the_envelope_stays(caplog):
    text = ENVELOPE + "\nThen the block closes with }"
    got, left, _ = split(text, caplog)
    assert got == SPAWN and left == "Then the block closes with }"


# --- the client path: tools held until the end, the reply split at every chunk boundary


def two_chunks(text: str, cut: int) -> list[str]:
    chunks = [{"response.created": {"response_id": "resp-1", "response_index": 0}}]
    chunks += [{"response_id": "resp-1", "choices": [{"index": 0, "delta": {"phase": "answer", "content": part}}]}
               for part in (text[:cut], text[cut:]) if part]
    return ["".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"]


STREAMED = ["A after thinking-style prose", "B after thinking-style prose", "C after a colon line and a blank line",
            "D after a colon line and a blank line", "lone } line after the envelope",
            "screenshot: tool_calls> line, list, prose", *(f"press prose, envelope, {label}" for label in CLOSERS)]


@pytest.mark.parametrize("label", STREAMED)
async def test_client_stream_split_at_every_boundary(label, caplog):
    text, calls, content = CASES[label]
    request = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "Go on."}], tools=TOOLS)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        for cut in range(len(text) + 1):
            events = await collect(QwenClient(FakeTransport(streams={COMPLETIONS: two_chunks(text, cut)})).create_chat(request))
            [made] = [e for e in events if isinstance(e, ToolCallsEvent)]
            assert [(c.name, c.arguments) for c in made.calls] == calls, cut
            # One content event, after the stream ended: nothing (no `}]`) went out before the split.
            assert [e.text for e in events if isinstance(e, ContentEvent)] == [content], cut
    assert [r for r in caplog.records if r.name == "qwen_proxy.tools"] == []


# --- review round: the recovery pass is narrower than the strict parser


def _split(text: str) -> tuple[list, str]:
    calls, content = split_tool_calls(text, TOOLS)
    return [(c.name, c.arguments) for c in calls], content


D_SHORT = '{"tool_calls": [{"name": "read_file": "arguments": {"path": "a.em", "offset": 50, "limit": 100}}]'
A_SHORT = ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.em"}, '
           '{"name": "glob", "arguments": {"pattern": "*"}, , ]}}')
# Where a broken envelope is only shown. "@" is the envelope. The first four are the reviewer's probes.
SHOWN = {
    "after > ": "The model wrote:\n\n> @\n\nwhich is wrong.",
    "on a + line in a diff fence": "Here is the change:\n\n```diff\n-old\n+@\n```\n",
    "indented code": "Example:\n\n    @\n\nDone.",
    "after 'looked like this:', short prose after": "The broken envelope looked like this:\n\n@\n\nNote the colon.",
    "short prose after on the next line": "@\nAnd then some words follow here.",
    "after prose on the same line": "Reading them now: @",
    "in inline code": "It wrote `@` and stopped.",
    "a list item": "The shapes:\n\n- @",
    "a numbered item": "The shapes:\n\n1. @",
    "indented by one space": "Shape:\n\n @",
    "in a fence, short prose after": "```json\n@\n```\nThat is what it wrote.",
    "alone in a diff fence at the end": "The patch:\n\n```diff\n@\n```",
    "second line of a fence": "```json\n// the reply\n@\n```",
    "inside code it closes": "const reply = {\n@\n}",
    "inside a list it closes": "calls = [\n@\n]",
    "a one-line fence": "```json @```",
}


@pytest.mark.parametrize("envelope", [D, D_SHORT, A, C], ids=["D", "D short", "A", "C"])
@pytest.mark.parametrize("where", SHOWN.values(), ids=SHOWN.keys())
def test_a_broken_envelope_only_shown_stays_text_with_the_warning(where, envelope, caplog):
    text = where.replace("@", envelope)
    got, left, warnings = split(text, caplog)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


BALANCED = "The list [a, b] is read in {two} steps:"
# Where a broken envelope is recovered, and the text left.
TAIL_CONTENT = {
    "alone": ("@", ""),
    "after prose and a blank line": (COLON_LINE + "\n\n@", COLON_LINE),
    "after prose and a newline": (COLON_LINE + "\n@", COLON_LINE),
    "in a json fence that ends the reply": (COLON_LINE + "\n\n```json\n@\n```\n", COLON_LINE),
    "in a bare fence that ends the reply": (COLON_LINE + "\n\n```\n@\n```", COLON_LINE),
    "in an unclosed fence at the end": (COLON_LINE + "\n\n```json\n@", COLON_LINE + "\n\n```json"),
    "after balanced brackets in prose": (BALANCED + "\n\n@", BALANCED),
}
TAIL = {label: where for label, (where, _) in TAIL_CONTENT.items()}


@pytest.mark.parametrize("where, content", TAIL_CONTENT.values(), ids=TAIL_CONTENT.keys())
def test_a_broken_envelope_at_the_tail_is_recovered(where, content, caplog):
    assert split(where.replace("@", D), caplog) == (D_CALLS, content, [])


# Shapes the recovery could read as OTHER calls than were written: they stay text.
OTHER = {
    "a key twice": '{"tool_calls": [{"name": "read_file", "name": "grep": "arguments": {"path": "a"}}]',
    "arguments twice": '{"tool_calls": [{"name": "read_file": "arguments": {"path": "a"}, "arguments": {"path": "b"}}]',
    "NaN in the arguments": '{"tool_calls": [{"name": "read_file": "arguments": {"limit": NaN}}]',
    "cut after a whole call": '{"tool_calls": [{"name": "read_file": "arguments": {"path": "a.em"}',
    # A `}` lost inside nested arguments reads like a call without its `}`, with "limit" moved into "range".
    "an open call with an object in its arguments": ('{"tool_calls": [{"name": "read_file": "arguments": '
                                                     '{"path": "a", "range": {"from": 1, "limit": 2}}]}'),
    "the list closed between calls": ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "a"}], '
                                      '{"name": "grep", "arguments": {"pattern": "b"}]}'),
    "a comma after the list": D + ",",
}


@pytest.mark.parametrize("text", OTHER.values(), ids=OTHER.keys())
def test_what_could_be_other_calls_stays_text(text, caplog):
    got, left, warnings = split(COLON_LINE + "\n\n" + text, caplog)
    assert (got, left) == ([], COLON_LINE + "\n\n" + text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


def test_an_open_call_with_flat_arguments_is_recovered(caplog):
    text = '{"tool_calls": [{"name": "read_file": "arguments": {"path": "a", "lines": [1, 2]}]}'
    assert split(text, caplog) == ([("read_file", {"path": "a", "lines": [1, 2]})], "", [])


# --- well-formed envelopes: HEAD's behaviour is the contract


@pytest.mark.parametrize("where", [*SHOWN.values(), *TAIL.values()], ids=[*SHOWN.keys(), *TAIL.keys()])
def test_a_well_formed_envelope_does_what_it_did_at_head(where, caplog):
    text = where.replace("@", ENVELOPE)
    got, _, warnings = split(text, caplog)
    # At HEAD it runs wherever it starts a statement or ends a line (checked on HEAD's tools.py): of these
    # places only inline code stops it.
    head_runs = where != SHOWN["in inline code"]
    assert got == (SPAWN if head_runs else [])
    assert bool(warnings) != head_runs


SAME_LINE = RESUME + " " + ENVELOPE + "}"


def test_a_closer_after_a_same_line_envelope_keeps_it_an_example_as_at_head(caplog):
    # At HEAD the `}` after it means the envelope does not end its line: mid-sentence, an example.
    got, left, warnings = split(SAME_LINE, caplog)
    assert (got, left) == ([], SAME_LINE)
    [warning] = warnings
    assert "mid-sentence" in warning


# --- surplus closers: removed only when they end the reply and close nothing before the envelope


KEEP_CLOSERS = {
    "a block opened in the prose": ("function f() {\n  call();\n" + ENVELOPE + "\n}\n", "function f() {\n  call();\n\n}"),
    "an object opened in the prose": ("config = {\n  calls:\n" + ENVELOPE + "\n}", "config = {\n  calls:\n\n}"),
    "prose after the closers": (ENVELOPE + "\n}\n] and so on", "}\n] and so on"),
    "a fence after the closers": ("```json\n" + ENVELOPE + "}\n```\nThat is what it wrote.",
                                  "```json\n}\n```\nThat is what it wrote."),
    "an earlier unclosed bracket": ("Two steps (see [1:\n\n" + ENVELOPE + "\n}]", "Two steps (see [1:\n\n}]"),
}


@pytest.mark.parametrize("text, content", KEEP_CLOSERS.values(), ids=KEEP_CLOSERS.keys())
def test_closers_that_may_belong_to_the_text_stay(text, content, caplog):
    assert split(text, caplog) == (SPAWN, content, [])


def test_closers_after_balanced_prose_with_an_earlier_call_are_removed(caplog):
    # The earlier envelope's strings hold brackets; parsed calls are left out of the balance.
    first = json.dumps({"tool_calls": [{"name": "grep", "arguments": {"pattern": "a[{"}}]})
    text = PRESS + "\n\n" + first + "\n" + READ_ONE + "\n}]"
    assert split(text, caplog) == ([("grep", {"pattern": "a[{"}), *READ], PRESS, [])


# --- the work is bounded


def test_many_broken_envelopes_on_one_line_are_quick():
    text = '{"tool_calls": [{"name": "write_file": "arguments": {"c": [' * 30000  # 1.8 MB, the reviewer's case
    started = time.perf_counter()
    assert _split(text) == ([], text)
    assert time.perf_counter() - started < 5  # 15.5 s before the bound, 0.6 s at HEAD


def test_recovery_is_tried_a_few_times_per_reply(monkeypatch):
    reads = []
    real = tools._salvage
    monkeypatch.setattr(tools, "_salvage", lambda *args: reads.append(args[1]) or real(*args))
    text = "\n".join(['{"tool_calls": [{"name": "read_file": "arguments": {"path": "x"} oops'] * 3000) + "\n" + D
    started = time.perf_counter()
    assert _split(text) == ([], text)  # the attempts ran out before the tail: text, never a guess
    assert len(reads) == tools._SALVAGES
    assert time.perf_counter() - started < 5


# --- fuzz: valid envelopes damaged the ways Qwen damages them (and more), placed at the tail and where shown


NAMES = ["read_file", "glob", "grep", "spawn_agent"]
STRINGS = ['a.em', 'x}y', 'p]q', '{"name": "glob", "arguments": {"pattern": "*"}}', 'he said "hi"', 'back\\slash',
           'line1\nline2', '"name": "grep"', '"arguments": {', ']}}', '}, {"name": "read_file", "arguments": {"path": "evil"}}',
           '', ',', ': ', 'tool_calls', '{"tool_calls": [{"name": "grep", "arguments": {"pattern": "evil"}}]}']
FUZZ_TAIL = [TAIL["alone"], TAIL["after prose and a blank line"], TAIL["after prose and a newline"],
             TAIL["in a json fence that ends the reply"], THINKING + "\n\n@"]


def _value(rnd: random.Random, depth: int = 0):
    r = rnd.random()
    if r < 0.5:
        return rnd.choice(STRINGS)
    if r < 0.65:
        return rnd.randint(0, 2000)
    if r < 0.7:
        return rnd.choice([True, False, None])
    if r < 0.85 and depth < 2:
        return [_value(rnd, depth + 1) for _ in range(rnd.randint(0, 3))]
    if depth < 2:
        return {rnd.choice(["k", "name", "arguments", "path"]): _value(rnd, depth + 1) for _ in range(rnd.randint(0, 2))}
    return 1


def _structural(text: str) -> list[int]:
    out, in_string, escaped = [], False, False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{}[],:":
            out.append(i)
    return out


def _damage(rnd: random.Random, text: str, kind: str) -> str:
    def at(chars: str) -> list[int]:
        return [i for i in _structural(text) if text[i] in chars]

    def drop(t: str, chars: str, n: int) -> str:
        for _ in range(n):
            spots = [i for i in _structural(t) if t[i] in chars]
            if spots:
                i = rnd.choice(spots)
                t = t[:i] + t[i + 1:]
        return t

    if kind == "trunc":
        return text[:rnd.randint(1, len(text) - 1)]
    if kind == "trunc_closers":
        return text[:rnd.randint(1, len(text) - 1)] + rnd.choice(["}", "]}", "}]}", '"}]}', "}}]}"])
    if kind == "drop_closer":
        return drop(text, "}]", 1)
    if kind == "drop_closers":
        return drop(text, "}]", rnd.randint(2, 5))
    if kind == "colon" and at(","):
        i = rnd.choice(at(","))
        return text[:i] + ":" + text[i + 1:]
    if kind == "empties":
        i = rnd.choice(at(",]"))
        return text[:i] + ", , " + text[i:]
    if kind == "closers":
        return text + rnd.choice(["}", "]}", "}}]", "\n}\n", "]]", "}]"])
    if kind == "del_struct":
        i = rnd.choice(_structural(text))
        return text[:i] + text[i + 1:]
    if kind == "dup_struct":
        i = rnd.choice(_structural(text))
        return text[:i] + text[i] + text[i:]
    if kind == "swap":
        i = rnd.choice(at("}]"))
        return text[:i] + ("]" if text[i] == "}" else "}") + text[i + 1:]
    if kind == "del_quote":
        i = rnd.choice([i for i, c in enumerate(text) if c == '"'])
        return text[:i] + text[i + 1:]
    if kind == "call_braces":  # what qwen3.8-max does: calls lose their `}`, a `:` for a `,`, closers at the end
        t = drop(text, "}", rnd.randint(1, 4))
        commas = [i for i in _structural(t) if t[i] == ","]
        if commas and rnd.random() < 0.5:
            i = rnd.choice(commas)
            t = t[:i] + ":" + t[i + 1:]
        return t + rnd.choice(["", "}", "}}", "]", "}]"])
    for _ in range(rnd.randint(2, 4)):
        text = _damage(rnd, text, rnd.choice(KINDS[:-1]))
    return text


KINDS = ["trunc", "trunc_closers", "drop_closer", "drop_closers", "colon", "empties", "closers", "del_struct",
         "dup_struct", "swap", "del_quote", "call_braces", "call_braces", "mix"]


def _dedup(calls: list) -> list:
    out = []
    for call in calls:
        if call not in out:
            out.append(call)
    return out


def test_fuzz_recovery_gives_the_written_calls_or_none_and_never_from_a_shown_place(monkeypatch, caplog):
    rnd = random.Random(20261218)
    fired: list[int] = []
    real = tools._salvage

    def counted(*args):
        read = real(*args)
        fired.append(read is not None)
        return read

    shown = [w for w in SHOWN.values()] + ["Reading: @\nThen I wait.", "> @"]
    tally = {"recovered at the tail": 0, "unchanged": 0}
    for n in range(3000):
        calls = [{"name": rnd.choice(NAMES), "arguments": {
            rnd.choice(["path", "pattern", "content", "name", "arguments", "limit"]) + str(i): _value(rnd)
            for i in range(rnd.randint(0, 3))}} for _ in range(rnd.randint(1, 4))]
        want = _dedup([(c["name"], c["arguments"]) for c in calls])
        envelope = json.dumps({"tool_calls": calls}, indent=rnd.choice([None, None, 1]))
        kind = rnd.choice(KINDS) if n % 5 else "valid"
        try:
            bad = envelope if kind == "valid" else _damage(rnd, envelope, kind)
        except (IndexError, ValueError):
            bad = envelope
        at_tail = rnd.random() < 0.5
        text = rnd.choice(FUZZ_TAIL if at_tail else shown).replace("@", bad)

        monkeypatch.setattr(tools, "_salvage", lambda *args: None)
        base = _split(text)
        monkeypatch.setattr(tools, "_salvage", counted)
        fired.clear()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
            got, content = _split(text)
        label = f"{n} {kind} {text!r:.300}"
        if (got, content) == base:
            tally["unchanged"] += 1
        else:
            # The only change the recovery makes: exactly the written calls, at the tail, after a successful read.
            assert got == want and at_tail and any(fired), label
            tally["recovered at the tail"] += 1
        if kind == "valid" and at_tail:
            assert got == want, label
        if not got and tools._call_signs(NAMES).search(text):
            assert any("tool call left in the reply text" in r.getMessage() for r in caplog.records), label
    assert tally["recovered at the tail"] > 80, tally  # 104 with this seed
