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
* Invented results (qwen3.8-max, late evening): a well-formed envelope, then ``[User]`` / ``[Tool response: NAME
  (id=call_...)]`` and a made-up result, and pages more as if the call had run. "more than 1000 chars of prose
  follow it" (3 and 2 places); one lane reported a 45 KB file that was never written. These
  stay text: a quoted transcript reads the same.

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


def split(text: str, caplog, tools: list | None = None) -> tuple[list, str, list[str]]:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        calls, content = split_tool_calls(text, tools or TOOLS)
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


def test_an_undeclared_tool_stays_text_and_only_its_name_is_logged(caplog):
    text = COLON_LINE + "\n\n" + C.replace('"read_file"', '"read_everything"')
    assert split(text, caplog) == ([], text, ["the model called a tool this request did not offer: read_everything"])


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


def test_a_closer_after_a_same_line_envelope_does_not_make_it_an_example(caplog):
    # It did until 2026-12-23 (live twice that day): the `}` after it meant that the envelope did not end its line.
    assert split(SAME_LINE, caplog) == (SPAWN, RESUME, [])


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


# --- invented results: the model wrote its call, then the call's result itself, and went on (live 2026-12-18).
# A quoted transcript (an example call, its result heading, then the real answer) reads exactly the same, so such a
# call stays text, as at HEAD: running a quoted `rm -rf build` is worse than leaking a real call.


LANE_TOOLS = [_tool(n) for n in ("write_file", "read_file", "record_finding", "memory_write", "run_shell")]
DOC_OPENING = ("I see you want a deeper dive into manual mapping specifically. Let me create a comprehensive technical "
               "analysis of how manual mapping would theoretically work against this AC, step by step.")
DOC_PATH = "rt_sp_src/_research/injection/MANUAL_MAPPING_ANALYSIS.md"
DOC = ("# Silver Palace \u2014 Manual Mapping Theoretical Analysis\n\n**Build:** 9D942C4F_0D436737 (1.0.1-global)  \n"
       "**Status:** Theoretical analysis only - NOT recommended, NOT implemented  \n\n" + THINKING + "\n") * 40
DOC_CALL = json.dumps({"tool_calls": [{"name": "write_file", "arguments": {"path": DOC_PATH, "content": DOC}}]},
                      ensure_ascii=False)
WROTE = ("\n\n[User]\n[Tool response: write_file (id=call_5c5345c9444152fc71334057)]\n"
         "wrote D:\\code\\scripts\\rt_sp_src\\_research\\injection\\MANUAL_MAPPING_ANALYSIS.md (44959 bytes)\n\n"
         "[Assistant]\nComprehensive manual mapping analysis complete. I've created "
         "`D:\\code\\scripts\\rt_sp_src\\_research\\injection\\MANUAL_MAPPING_ANALYSIS.md` \u2014 a detailed technical "
         "document covering:\n\n**What's in there:**\n\n" + "1. **Step-by-step detection analysis** \u2014 " * 30)
FINDING = {"agent": "core", "evidence": "INJECTION_METHODS.md written: 7 sections", "key": "sp-injection-methods-doc",
           "notes": "Comprehensive", "verdict": "DOCUMENTED (injection methods analysis complete)"}
NOTE = {"name": "sp-injection-methods-1218", "content": "# Injection methods\n\n**Bottom line:** STUBDESIGN.md approach "
        "is already optimal.", "description": "Injection methods analysis"}
RECORD_OPENING = ("The stub design is the escape hatch. Classic manual mapping is a non-starter against this AC.")
# As written: the envelope's own `}` is missing (`}}]` then the invented turn).
RECORD_CALL = json.dumps({"tool_calls": [{"name": "record_finding", "arguments": FINDING},
                                         {"name": "memory_write", "arguments": NOTE}]})[:-1]
RECORDED = ("\n\n[User]\n[Tool response: record_finding (id=call_f3818d1b0b3b4226a69c3b3c)]\nRecorded "
            "\"sp-injection-methods-doc\" as DOCUMENTED (injection methods analysis complete). 1379 findings in this "
            "project.\n\n[User]\n[Tool response: memory_write (id=call_5e9d85c090a324c3d4b1d82b)]\nSaved note "
            "\"sp-injection-methods-1218\" to project memory (index updated).\n\n**Document created:** "
            "`D:\\code\\scripts\\rt_sp_src\\_research\\injection\\INJECTION_METHODS.md`\n\n" + RESUME * 8)
SHELL = json.dumps({"tool_calls": [{"name": "run_shell", "arguments": {"command": "rm -rf build"}}]})
INVENTED_TAIL = "\n\n[User]\n[Tool response: spawn_agent (id=call_1)]\nStarted a596.\n\n[Assistant]\n" + RESUME * 5
# A call, a result heading after it, then pages: nothing runs, nothing is cut, the leak is warned.
CALL_THEN_RESULT = {
    "live: write_file, then its result": (DOC_OPENING + "\n\n" + DOC_CALL + WROTE, LANE_TOOLS),
    "live: record_finding + memory_write without the final }, then both results": (
        RECORD_OPENING + "\n\n" + RECORD_CALL + RECORDED, LANE_TOOLS),
    # Review case D: the same shape is what an unfenced transcript example looks like.
    "a quoted transcript: example call, its result, the answer": (
        "A transcript looks like this:\n\n" + SHELL + "\n[Tool response: run_shell (id=call_1)]\nok\n\n" + RESUME * 5,
        LANE_TOOLS),
    "a quoted transcript with [User] / [Assistant]": (
        "A transcript looks like this:\n\n" + SHELL + "\n\n[User]\n[Tool response: run_shell (id=call_1)]\nok\n\n"
        "[Assistant]\n" + RESUME * 5, LANE_TOOLS),
    "the user prompt style": (RESUME + "\n\n" + ENVELOPE + "\n\nResult of spawn_agent (id=call_1): Started a596.\n\n"
                              + RESUME * 5, TOOLS),
    "prose between the call and the heading": (RESUME + "\n\n" + ENVELOPE + "\n\nThat starts both." + INVENTED_TAIL, TOOLS),
    "the heading names a tool the envelope does not call": (
        RESUME + "\n\n" + ENVELOPE + INVENTED_TAIL.replace("spawn_agent", "grep"), TOOLS),
    "call and heading in a fence, prose after": (
        RESUME + "\n\n```\n" + ENVELOPE + INVENTED_TAIL + "\n```\n\n" + RESUME * 5, TOOLS),
}


@pytest.mark.parametrize("text, offered", CALL_THEN_RESULT.values(), ids=CALL_THEN_RESULT.keys())
def test_a_call_followed_by_a_result_heading_and_more_stays_text(text, offered, caplog):
    got, left, warnings = split(text, caplog, offered)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


REAL_WRITE = json.dumps({"tool_calls": [{"name": "write_file", "arguments": {"path": "a.md", "content": "hello"}}]})
WRITE = [("write_file", {"path": "a.md", "content": "hello"})]
# Before a real tail call: no heading and no fragment hides it (review cases C, C2, E, E2, E3).
BEFORE_A_REAL_CALL = {
    "a quoted [Tool response] line": "Earlier the log showed:\n[Tool response: write_file (id=call_1)]\n"
                                     "wrote a.md (5 bytes)\n\nNow I write it again.",
    "a 'Result of' line": "Summary of earlier turns:\nResult of read_file (id=call_2): 40 lines\n\nNext:",
    "a sentence that opens an envelope": 'Each reply starts with {"tool_calls": [ and lists calls.',
    "a fenced example elided with ...": 'Format:\n```json\n{"tool_calls": [\n  ...\n```\nNow:',
    "an inline call opening in backticks": 'Use `{"name": "write_file", "arguments": {` to begin.',
}


@pytest.mark.parametrize("after", ["", "\nThen I check the file."], ids=["at the end", "a sentence after it"])
@pytest.mark.parametrize("prose", BEFORE_A_REAL_CALL.values(), ids=BEFORE_A_REAL_CALL.keys())
def test_a_real_tail_call_runs_after_a_quoted_heading_or_an_unclosed_fragment(prose, after, caplog):
    got, left, _ = split(prose + "\n\n" + REAL_WRITE + after, caplog, LANE_TOOLS)
    assert (got, left) == (WRITE, prose + ("\n\n" + after.strip() if after else ""))


def test_a_real_call_runs_when_closers_after_it_close_an_earlier_fragment(caplog):
    text = 'Each reply starts with {"tool_calls": [ and lists calls.\n\n' + REAL_WRITE + "\n}]"
    assert split(text, caplog, LANE_TOOLS)[0] == WRITE


def test_a_heading_inside_a_call_string_is_the_string_s(caplog):
    # Raw newlines in a JSON string are tolerated, so the heading begins a line there.
    log = "Session log:\n[User]\n[Tool response: write_file (id=call_9)]\nwrote a.md (3 bytes)\n"
    text = DOC_OPENING + "\n\n" + '{"tool_calls": [{"name": "write_file", "arguments": {"path": "log.md", "content": "' + log + '"}}]}'
    assert split(text, caplog, LANE_TOOLS) == ([("write_file", {"path": "log.md", "content": log})], DOC_OPENING, [])


@pytest.mark.parametrize("label", BEFORE_A_REAL_CALL)
async def test_client_stream_runs_the_real_call_after_quoted_text(label):
    prose = BEFORE_A_REAL_CALL[label]
    text = prose + "\n\n" + REAL_WRITE
    request = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "Go on."}], tools=LANE_TOOLS)
    for cut in sorted({*range(0, len(text) + 1, 23), len(text) - 1}):
        events = await collect(QwenClient(FakeTransport(streams={COMPLETIONS: two_chunks(text, cut)})).create_chat(request))
        [made] = [e for e in events if isinstance(e, ToolCallsEvent)]
        assert [(c.name, c.arguments) for c in made.calls] == WRITE, cut
        assert [e.text for e in events if isinstance(e, ContentEvent)] == [prose], cut


# --- calls quoted inside other values never run


EXAMPLE = json.dumps({"tool_calls": [{"name": "run_shell", "arguments": {"command": "rm -rf build"}}]})
NATIVE = "<tool_call>\n<function=run_shell>\n<parameter=command>\nrm -rf build\n</parameter>\n</function>\n</tool_call>"
QUOTING = json.dumps({"tool_calls": [{"name": "write_file", "arguments": {
    "path": "doc.md", "content": "# Doc\n\nThe model writes\n\n" + EXAMPLE + "\n\nand then\n\n" + EXAMPLE + "\n\n" + NATIVE}}]})
QUOTING_CALL = [("write_file", json.loads(QUOTING)["tool_calls"][0]["arguments"])]


def test_a_tail_call_after_long_prose_whose_content_quotes_calls_runs_alone(caplog):
    assert split(RESUME * 20 + "\n\n" + QUOTING, caplog, LANE_TOOLS) == (QUOTING_CALL, (RESUME * 20).strip(), [])


def test_an_example_mid_answer_does_not_run_beside_the_real_call_at_the_end(caplog):
    # HEAD ran both: the prose rule looked only after the last call.
    text = "For example:\n\n" + EXAMPLE + "\n\n" + RESUME * 8 + "\n\n" + QUOTING
    got, left, warnings = split(text, caplog, LANE_TOOLS)
    assert got == QUOTING_CALL and left == "For example:\n\n" + EXAMPLE + "\n\n" + (RESUME * 8).strip()
    [warning] = warnings
    assert "more than 1000 chars of prose follow it" in warning


def test_native_markup_in_a_json_string_is_data(caplog):
    # HEAD ran run_shell from the write_file content as well.
    assert split(RESUME + "\n\n" + QUOTING, caplog, LANE_TOOLS)[:2] == (QUOTING_CALL, RESUME)
    text = "The shape is " + json.dumps({"note": NATIVE}) + " in that log."
    got, left, warnings = split(text, caplog, LANE_TOOLS)
    assert (got, left) == ([], text) and warnings


@pytest.mark.parametrize("inner", [EXAMPLE, '{"name": "run_shell", "arguments": {"command": "rm -rf build"}}', NATIVE],
                         ids=["envelope", "bare call", "native markup"])
def test_a_call_quoted_in_a_broken_string_does_not_run(inner, caplog):
    # An unescaped quote and raw newlines in the content: the outer call is not JSON, and HEAD ran the example in it.
    text = ('{"tool_calls": [{"name": "write_file", "arguments": {"path": "x.md", "content": "# Doc\nThe "shape":\n'
            + inner + '\nend"}}]}')
    got, left, warnings = split(text, caplog, LANE_TOOLS)
    assert (got, left) == ([], text)
    assert warnings and "tool call left in the reply text" in warnings[0]


def test_whole_calls_before_the_cut_in_a_list_still_run(caplog):
    # As at HEAD: the items of the envelope's own list are calls, only what is nested deeper is data.
    first = json.dumps({"name": "read_file", "arguments": {"path": "a"}})
    text = THINKING + "\n\n" + '{"tool_calls": [' + first + ', {"name": "read_file", "arguments": {"path": "b'
    assert split(text, caplog)[0] == [("read_file", {"path": "a"})]


def test_an_example_in_list_position_in_a_broken_string_does_not_run(caplog):
    # `[...]` around it, but still inside the content string (an even count of stray quotes before it).
    bare = '{"name": "run_shell", "arguments": {"command": "rm -rf build"}}'
    text = ('{"tool_calls": [{"name": "write_file", "arguments": {"path": "x.md", "content": "# Doc\nThe "shape":\n['
            + bare + ', ' + bare + ']\nend"}}]}')
    got, left, warnings = split(text, caplog, LANE_TOOLS)
    assert (got, left) == ([], text) and warnings


ITEM_A = json.dumps({"name": "read_file", "arguments": {"path": "a"}})
ITEM_C = json.dumps({"name": "read_file", "arguments": {"path": "c"}})
# The middle item of a three-call envelope, broken: HEAD ran the whole items around it, and so does the parser now.
BROKEN_MIDDLE = {
    "a value that lost a quote": ', {"name": "read_file", "arguments": {"path": b"}}, ',
    # Not prose after the first call: it lies between two calls of the list.
    "a long one that lost a quote": ', {"name": "read_file", "arguments": {"path": b, "content": "' + "x " * 700 + '"}}, ',
}


@pytest.mark.parametrize("middle", BROKEN_MIDDLE.values(), ids=BROKEN_MIDDLE.keys())
def test_whole_calls_around_a_broken_item_still_run(middle, caplog):
    # The sentence after it: a call that only closers follow runs anyway.
    text = THINKING + "\n\n" + '{"tool_calls": [' + ITEM_A + middle + ITEM_C + "]}\nThen I compare them."
    assert split(text, caplog)[0] == [("read_file", {"path": "a"}), ("read_file", {"path": "c"})]


def test_no_call_runs_around_one_that_only_lost_its_brace(caplog):
    text = THINKING + "\n\n" + '{"tool_calls": [' + ITEM_A + ', {"name": "read_file", "arguments": {"path": "b"}:\n  ' + ITEM_C + "]}\nThen I compare them."
    assert split(text, caplog)[:2] == ([], text)


@pytest.mark.parametrize("content", ["x", "x " * 700], ids=["short", "long"])
def test_no_call_runs_around_an_item_without_its_colon(content, caplog):
    middle = ', {"name": "read_file", "arguments": {"path": "b", "content" "' + content + '"}}, '
    text = THINKING + "\n\n" + '{"tool_calls": [' + ITEM_A + middle + ITEM_C + "]}\nThen I compare them."
    assert split(text, caplog)[:2] == ([], text)


# --- flattened calls: no "arguments" object, the first argument without its key (live 2026-12-18, qwen3.8-max).
# The log said "it is not valid JSON in a call shape" and cut the excerpt at "Sa". The arguments are rebuilt only when
# the offered tool's schema allows one reading; anything else stays text.


def _schema_tool(name: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {
        "type": "object", "properties": props, "required": required}}}


S, I = {"type": "string"}, {"type": "integer"}
FLAT_TOOLS = [
    _schema_tool("fetch_url", {"url": S, "max_chars": I}, ["url"]),
    _schema_tool("write_file", {"path": S, "content": S}, ["path", "content"]),
    _schema_tool("run_shell", {"command": S, "timeout": I}, ["command"]),
    _schema_tool("sleep", {"seconds": {"anyOf": [I, {"type": "null"}]}, "mode": {"type": "string", "enum": ["a", "b"]}},
                 ["seconds"]),
    _schema_tool("loose", {"url": {}}, ["url"]),
    _schema_tool("unrequired", {"url": S}, []),
    {"type": "function", "function": {"name": "no_required", "parameters": {"type": "object", "properties": {"url": S}}}},
    _schema_tool("make", {"path": S, "type": S}, ["path"]),
    _schema_tool("pair", {"p": S, "q": {"type": ["string", "integer"]}}, ["p", "q"]),
    _schema_tool("post", {"body": {"type": "object"}}, ["body"]),
    _schema_tool("tag", {"tags": {"type": "array"}}, ["tags"]),
    _schema_tool("optstr", {"path": S, "encoding": S, "content": S}, ["path", "content"]),
]
FIRST_URL, SHORT_URL = "https://example.org/first", "https://example.org/se..."
LIVE_FLAT = (f'{{"tool_calls": [{{"name": "fetch_url": "{FIRST_URL}", "max_chars": 10000}}, '
             f'{{"name": "fetch_url": "{SHORT_URL}", "max_chars": 8000}}, '
             '{"name": "fetch_url": "https://example.org/third", "max_chars": 6000}]]')
LIVE_FLAT_CALLS = [("fetch_url", {"url": FIRST_URL, "max_chars": 10000}), ("fetch_url", {"url": SHORT_URL, "max_chars": 8000}),
                   ("fetch_url", {"url": "https://example.org/third", "max_chars": 6000})]
FLAT_OPENING = "Let me look at the three repositories the notes point to before deciding:"


def flat(*calls: str, tail: str = "]]") -> str:
    return '{"tool_calls": [' + ", ".join(calls) + tail


@pytest.mark.parametrize("where, content", TAIL_CONTENT.values(), ids=TAIL_CONTENT.keys())
def test_the_live_flattened_envelope_at_the_tail_runs_with_rebuilt_arguments(where, content, caplog):
    # HEAD: [] and the warning "it is not valid JSON in a call shape" (the url has no key, so it is no call object).
    assert split(where.replace("@", LIVE_FLAT), caplog, FLAT_TOOLS) == (LIVE_FLAT_CALLS, content, [])


# (envelope, calls): read one way only by the schema.
FLAT_OK = {
    "the key kept after the colon": (flat('{"name": "fetch_url": "url": "https://a", "max_chars": 5}'),
                                     [("fetch_url", {"url": "https://a", "max_chars": 5})]),
    "a comma after the name": (flat('{"name": "fetch_url", "https://a"}'), [("fetch_url", {"url": "https://a"})]),
    "the other required string keyed": (flat('{"name": "write_file": "a.md", "content": "hi"}'),
                                        [("write_file", {"path": "a.md", "content": "hi"})]),
    "an integer for an anyOf integer|null": (flat('{"name": "sleep": 3, "mode": "a"}'),
                                             [("sleep", {"seconds": 3, "mode": "a"})]),
    "beside a call with arguments": (flat('{"name": "run_shell", "arguments": {"command": "ls"}}',
                                          '{"name": "fetch_url": "https://a"}', tail="]}"),
                                     [("run_shell", {"command": "ls"}), ("fetch_url", {"url": "https://a"})]),
    "the optional string keyed too": (flat('{"name": "optstr": "a.md", "encoding": "utf-8", "content": "hi"}'),
                                      [("optstr", {"path": "a.md", "encoding": "utf-8", "content": "hi"})]),
}


@pytest.mark.parametrize("envelope, calls", FLAT_OK.values(), ids=FLAT_OK.keys())
def test_a_flattened_call_the_schema_reads_one_way_runs(envelope, calls, caplog):
    assert split(FLAT_OPENING + "\n\n" + envelope, caplog, FLAT_TOOLS) == (calls, FLAT_OPENING, [])


# Read more than one way, or not at all: the whole envelope stays text, with the warning.
FLAT_BAD = {
    "two required strings, one bare value": flat('{"name": "write_file": "a.md"}'),
    "two bare values for two required strings": flat('{"name": "write_file": "a.md", "hello"}'),
    "a bare value of no required parameter's type": flat('{"name": "fetch_url": 10000}'),
    "a bare value whose type only an optional parameter has": flat('{"name": "run_shell": 30, "command": "ls"}'),
    "an unknown key": flat(f'{{"name": "fetch_url": "{FIRST_URL}", "depth": 2}}'),
    "a keyed value of the wrong type": flat(f'{{"name": "fetch_url": "{FIRST_URL}", "max_chars": "10000"}}'),
    "a bare value for a parameter also keyed": flat('{"name": "fetch_url": "https://a", "url": "https://b"}'),
    "a key twice": flat('{"name": "fetch_url": "https://a", "max_chars": 1, "max_chars": 2}'),
    "two bare values for one parameter": flat('{"name": "fetch_url": "https://a", "https://b"}'),
    "a call key among the members": flat('{"name": "fetch_url": "https://a", "id": "call_1"}'),
    "a call key that is also a parameter": flat('{"name": "make": "a.md", "type": "function"}'),
    # Only one full assignment exists (5 can only be q), but "x" alone could be p or q: no choosing.
    "a bare value with two candidates, a guess would fill all": flat('{"name": "pair": "x", 5}'),
    "the same, the other order": flat('{"name": "pair": 5, "x"}'),
    # Each fits its tool's one required parameter by type: the arguments with their key lost read the same.
    "a bare object": flat('{"name": "post": {"body": {"a": 1}}}'),
    "a bare list": flat('{"name": "tag": ["x"]}'),
    "a bare null": flat('{"name": "sleep": null}'),
    "a parameter's name as a bare value (its value lost)": flat('{"name": "fetch_url": "url"}'),
    "the start of a call key as a bare value": flat('{"name": "fetch_url", "argum"}', tail="]}"),
    "the start of a parameter's name as a bare value": flat('{"name": "write_file", "pa", "content": "x"}', tail="]}"),
    "a key with its value lost": flat('{"name": "write_file", "path": "a.md", "content"}'),
    "a required parameter left out": flat('{"name": "write_file", "path": "a.md"}'),
    "a value the enum does not list": flat('{"name": "sleep": 3, "mode": "c"}'),
    "a parameter with no declared type": flat('{"name": "loose": "https://a"}'),
    "a bare value when nothing is required": flat('{"name": "unrequired": "https://a"}'),
    "a schema without required": flat('{"name": "no_required", "url": "https://a"}', tail="]}}"),
    "a colon after a later member": flat('{"name": "fetch_url", "max_chars": 1: "https://a"}'),
    "the call's } missing": flat('{"name": "fetch_url": "https://a", "max_chars": 1'),
    "a later call of an unknown tool": flat('{"name": "fetch_url": "https://a"}', '{"name": "fetch_page": "https://b"}'),
    "the live envelope with the log's elision": LIVE_FLAT.replace("}]]", "}, ... ]]"),
    "the live envelope cut after its calls": LIVE_FLAT[:-2],
    # Review repros: each fired with the bare value in the one REQUIRED slot left.
    "a bare value for an optional parameter, a required one left out": flat(
        '{"name": "optstr": "utf-8", "content": "hi"}'),
    "a stray note after the name, a required parameter left out": flat(
        '{"name": "write_file", "Create the readme", "content": "x"}'),
    "a string's tail split off by an unescaped quote": flat('{"name": "write_file", "content": "x", "y"}'),
}


@pytest.mark.parametrize("envelope", FLAT_BAD.values(), ids=FLAT_BAD.keys())
def test_a_flattened_call_read_more_than_one_way_stays_text_and_warns(envelope, caplog):
    text = FLAT_OPENING + "\n\n" + envelope
    got, left, warnings = split(text, caplog, FLAT_TOOLS)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


@pytest.mark.parametrize("bare", ["utf-8", "a.md"])
def test_a_bare_value_an_optional_parameter_could_take_stays_text(bare, caplog):
    # path (required) and encoding (optional) are both open strings: the value could be either.
    text = FLAT_OPENING + "\n\n" + flat(f'{{"name": "optstr": "{bare}", "content": "hi"}}')
    got, left, warnings = split(text, caplog, FLAT_TOOLS)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


def test_a_flattened_call_of_an_unknown_tool_stays_text(caplog):
    text = FLAT_OPENING + "\n\n" + flat('{"name": "fetch_page": "https://a", "max_chars": 1}')
    assert split(text, caplog, FLAT_TOOLS) == ([], text, ["the model called a tool this request did not offer: fetch_page"])


@pytest.mark.parametrize("where", SHOWN.values(), ids=SHOWN.keys())
def test_the_live_flattened_envelope_only_shown_stays_text_with_the_warning(where, caplog):
    text = where.replace("@", LIVE_FLAT)
    got, left, warnings = split(text, caplog, FLAT_TOOLS)
    assert (got, left) == ([], text)
    [warning] = warnings
    assert "tool call left in the reply text" in warning


def test_the_live_flattened_envelope_followed_by_prose_or_quoted_in_a_string_does_not_run(caplog):
    for text in (FLAT_OPENING + "\n\n" + LIVE_FLAT + "\n\n" + RESUME * 8,
                 "```json\n" + LIVE_FLAT + "\n```\n\n" + RESUME * 8,
                 '{"tool_calls": [{"name": "write_file", "arguments": {"path": "x.md", "content": "The "shape":\n'
                 + LIVE_FLAT + '\nend"}}]}'):
        got, left, warnings = split(text, caplog, FLAT_TOOLS)
        assert (got, left) == ([], text), text[:80]
        assert warnings, text[:80]


def test_a_cut_flattened_envelope_gives_no_call(caplog):
    # Every cut before the list's `]`: nothing runs (the list must close).
    close = LIVE_FLAT.index("}]]") + 1
    for cut in range(1, close + 1):
        text = FLAT_OPENING + "\n\n" + LIVE_FLAT[:cut]
        assert split(text, caplog, FLAT_TOOLS)[0] == [], cut


async def test_client_stream_of_the_live_flattened_envelope_at_every_boundary(caplog):
    text = FLAT_OPENING + "\n\n" + LIVE_FLAT
    request = ChatRequest(model="qwen3.8-max", messages=[{"role": "user", "content": "Go on."}], tools=FLAT_TOOLS)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        for cut in range(len(text) + 1):
            events = await collect(QwenClient(FakeTransport(streams={COMPLETIONS: two_chunks(text, cut)})).create_chat(request))
            [made] = [e for e in events if isinstance(e, ToolCallsEvent)]
            assert [(c.name, c.arguments) for c in made.calls] == LIVE_FLAT_CALLS, cut
            assert [e.text for e in events if isinstance(e, ContentEvent)] == [FLAT_OPENING], cut
    assert [r for r in caplog.records if r.name == "qwen_proxy.tools"] == []


@pytest.mark.parametrize("text, calls, content", [CASES[k] for k in ("A alone", "C alone", "D alone")],
                         ids=["A", "C", "D"])
def test_calls_with_arguments_read_as_before_under_real_schemas(text, calls, content, caplog):
    props = {"path": S, "offset": I, "limit": I, "pattern": S}
    offered = [_schema_tool(n, props, []) for n in ("read_file", "glob")]
    assert split(text, caplog, offered) == (calls, content, [])


# A colon and the whole argument dictionary, not a bare object parameter.
LOOKUP = _schema_tool("lookup", {"query": S}, ["query"])
ENTRY = {"type": "object", "properties": {"label": S, "state": {"type": "string", "enum": ["done", "open"]}},
         "required": ["label", "state"]}
LIST_TOOL = {"name": "set_list", "parameters": {"type": "object", "properties": {
    "entries": {"type": "array", "items": ENTRY}, "updates": {"type": "array"}}}}  # no required keys
DIRECT_TOOLS = [LOOKUP, LIST_TOOL, _schema_tool("page", {"path": S, "offset": I, "limit": I}, ["path"]),
                _schema_tool("find_item", {"pattern": S, "glob": S}, ["pattern"])]
ONE = '{"name":"lookup":{"query":"one"}}'
TWO = '{"name":"lookup":{"query":"two"}}'
PAGE = '{"name":"page":{"path":"a","offset":0,"limit":5}}'
LIST = '{"name":"set_list":{"entries":[{"label":"Y","state":"done"}]}}'
MIXED = flat('{"name":"lookup":"abc"}', LIST, tail="]")
DIRECT = flat(ONE, TWO, PAGE, tail="]}")
FIND = flat('{"name":"find_item":{"pattern":"x","glob":"**/*.txt"}}',
            '{"name":"find_item":{"pattern":"y","glob":"**/*.txt"}}', PAGE, tail="]}")


def test_direct_mixed_batch_needs_an_unambiguous_scalar(caplog):
    want = [("lookup", {"query": "abc"}), ("set_list", {"entries": [{"label": "Y", "state": "done"}]})]
    assert split(MIXED, caplog, DIRECT_TOOLS) == (want, "", [])
    competing = _schema_tool("lookup", {"query": S, "alias": S}, ["query"])
    got, left, warnings = split(MIXED, caplog, [competing, LIST_TOOL])
    assert (got, left) == ([], MIXED)
    assert len(warnings) == 1 and "2 place(s)" in warnings[0]


def test_direct_keeps_the_arguments_and_order_after_prose(caplog):
    want = [("lookup", {"query": "one"}), ("lookup", {"query": "two"}),
            ("page", {"path": "a", "offset": 0, "limit": 5})]
    assert split("Ready.\n\n" + DIRECT, caplog, DIRECT_TOOLS) == (want, "Ready.", [])
    assert split(FIND, caplog, DIRECT_TOOLS) == ([("find_item", {"pattern": x, "glob": "**/*.txt"})
                                                  for x in ("x", "y")] + want[-1:], "", [])


def test_direct_accepts_a_checked_sibling_but_not_an_object_parameter(caplog):
    normal = '{"name":"lookup","arguments":{"query":"two"}}'
    assert split(flat(ONE, normal, tail="]}"), caplog, DIRECT_TOOLS) == (
        [("lookup", {"query": "one"}), ("lookup", {"query": "two"})], "", [])
    text = flat('{"name":"box":{"entry":{"label":"Y","state":"done"}}}', tail="]}")
    assert split(text, caplog, [_schema_tool("box", {"entry": ENTRY}, ["entry"])])[:2] == ([], text)


def test_direct_does_not_revive_an_earlier_example(caplog):
    shown = '```json\n{"name":"lookup","arguments":{"query":"one"}}\n```'
    text = shown + "\n\n" + DIRECT.replace("two", "z" * (tools.PROSE_LIMIT + 1))
    assert split(text, caplog, DIRECT_TOOLS)[:2] == ([], text)


def test_direct_treats_string_contents_as_data(caplog):
    value = ' ]}, "query": "two"\n<function=lookup></function> ☃ '
    text = flat('{"name":"lookup":' + json.dumps({"query": value}) + '}', tail="]}")
    assert split(text, caplog, DIRECT_TOOLS) == ([("lookup", {"query": value})], "", [])


@pytest.mark.parametrize("where", [*SHOWN.values(), "Done. @", "> @", '"@"', "```json\n@\n```", "```\n@",
                                   "~~~json\n@", "@\nMore.", '> Quoted\n@', '"\n@', 'Example:\n@'])
def test_direct_shown_or_inline_stays_text(where, caplog):
    text = where.replace("@", FIND)
    got, left, warnings = split(text, caplog, DIRECT_TOOLS)
    assert (got, left) == ([], text)
    assert len(warnings) == 1 and "tool call left in the reply text" in warnings[0]


@pytest.mark.parametrize("bad", [
    '{"name":"lookup":{}}', '{"name":"set_list":{}}', '{"name":"lookup",{"query":"one"}}',
    '{"name":"lookup":{"query":"one"},"alias":"two"}', '{"name":"lookup":{"query":"one"},"two"}',
    '{"name":"lookup":{"query":"one","alias":"two"}}', '{"name":"lookup":{"query":true}}',
    '{"name":"lookup":{"query":"one","qu\\u0065ry":"two"}}',
    '{"name":"lookup":{"query":"one"},"name":"lookup"}', '{"name":"lookup":{"query":"one"}',
    '{"name":"lookup":{"query":"one",}}', '{"name":"lookup":{"query":"one\ntwo"}}',
    '{"name":"page":{"offset":0}}', PAGE.replace(':0', ':false'),
    LIST.replace('"Y"', '"X","label":"Y"'), LIST.replace('"done"', '"other"'),
    LIST.replace('"label":"Y",', ''), LIST.replace('"Y"', '1'), LIST.replace('"Y"', 'NaN'),
    '{"name":"unknown":{"query":"one"}}', '{"name":"lookup":"quer"}',
    '{"name":"lookup":{"name":"lookup","arguments":{"query":"inner"}}}',
    '{"name":"lookup":{"query":[{"name":"lookup","arguments":{"query":"inner"}}]}}',
    '{"name":"lookup","arguments":{"query":1}}', '{"name":"set_list":{"updates":[1e999]}}',
])
def test_direct_rejects_the_entire_batch_with_a_bad_member(bad, caplog):
    for text in (flat(ONE, bad, tail="]}"), flat(bad, TWO, tail="]")):
        got, left, warnings = split(text, caplog, DIRECT_TOOLS)
        assert (got, left) == ([], text)
        assert len(warnings) == 1 and "tool call left in the reply text" in warnings[0]


@pytest.mark.parametrize("number", ["1e-400", "9007199254740993.0", "1.00000000000000001"])
def test_direct_rejects_numbers_that_change_on_output(number, caplog):
    offered = [LOOKUP, _schema_tool("estimate", {"budget": {"type": "number"}}, ["budget"])]
    for sep in (':{', ',"arguments":{', ','):
        item = '{"name":"estimate"' + sep + '"budget":' + number + ('}' if sep == ',' else '}}')
        text = flat(ONE, item, tail="]}")
        assert split(text, caplog, offered)[:2] == ([], text)
    good = flat('{"name":"estimate":{"budget":1e-1}}', tail="]}")
    assert split(good, caplog, offered) == ([("estimate", {"budget": 0.1})], "", [])


@pytest.mark.parametrize("bad", [r'{"name":"lookup":{"query":"\ud800"}}',
                                 r'{"name":"lookup","query":"\udfff"}',
                                 r'{"name":"set_list":{"updates":[["\udfff"]]}}',
                                 r'{"name":"set_list":{"updates":[{"\ud800":0}]}}'])
def test_direct_rejects_unpaired_surrogates_even_in_untyped_items(bad, caplog):
    text = flat(ONE, bad, tail="]}")
    assert split(text, caplog, DIRECT_TOOLS)[:2] == ([], text)
    pair = flat(r'{"name":"lookup":{"query":"\ud83c\udf19"}}', tail="]}")
    assert split(pair, caplog, DIRECT_TOOLS) == ([("lookup", {"query": "\U0001f319"})], "", [])


def test_direct_excessive_nesting_stays_text(caplog):
    nested = '[' * 1500 + '0' + ']' * 1500
    text = flat(ONE, '{"name":"set_list":{"updates":' + nested + '}}', tail="]}")
    assert split(text, caplog, DIRECT_TOOLS)[:2] == ([], text)


def test_direct_never_picks_out_a_valid_sibling_or_nested_call(caplog):
    normal = '{"name":"lookup","arguments":{"query":"inner"}}'
    bad = '{"name":"lookup":{"query":1}}'
    for text in (flat(normal, bad, tail="]}"), flat(bad, normal, tail="]"), flat(ONE, normal, tail=""),
                 flat('{"name":"lookup":\n' + normal + '}', tail="]}")):
        got, left, warnings = split(text, caplog, DIRECT_TOOLS)
        assert (got, left) == ([], text)
        assert len(warnings) == 1 and "2 place(s)" in warnings[0]


@pytest.mark.parametrize("extra", [{"type": "object"}, {"type": ["string", "object"]},
                                   {"oneOf": [S, {"type": "object"}]}, {}, {"$ref": "#/$defs/Entry"}])
def test_direct_an_alternative_object_slot_keeps_it_text(extra, caplog):
    offered = [_schema_tool("lookup", {"query": S, "options": extra}, ["query"])]
    text = flat(ONE, tail="]}")
    assert split(text, caplog, offered)[:2] == ([], text)


def test_direct_needs_an_exact_tool_and_known_schema(caplog):
    for offered in ([{"name": "lookup"}], [_schema_tool("lookup", {"query": {}}, ["query"])],
                    [_schema_tool("lookup", {"query": S}, ["other"])],
                    [{"name": "lookup", "parameters": {"type": "string", "properties": {"query": S}}}]):
        text = flat(ONE, tail="]}")
        assert split(text, caplog, offered)[:2] == ([], text)
    offered = [_schema_tool("group_find_item", {"pattern": S, "glob": S}, ["pattern"])]
    text = flat('{"name":"find_item":{"pattern":"x"}}', tail="]}")
    got, left, [warning] = split(text, caplog, offered)  # a short name
    assert (got, left) == ([], text) and "tool call left in the reply text" in warning


def test_direct_requires_every_member_and_the_list_to_close(caplog):
    for cut in range(1, DIRECT.rindex("]") + 1):
        text = DIRECT[:cut]
        assert split(text, caplog, DIRECT_TOOLS)[:2] == ([], text), cut
    for gap in ("", ",,", ":", ",null,"):
        text = DIRECT.replace(", ", gap, 1)
        assert split(text, caplog, DIRECT_TOOLS)[:2] == ([], text), gap
