"""QWEN_PROXY_ROLLOVER=summary (rollover.py): the tail keeps tool calls with their results, the reduced chat fits the
cap with room to grow, the summary pair reads the same in both prompt styles, every failure falls back to the whole
history with one WARNING, and a chat cache record stored with the reduced size is found by the next turn."""

from __future__ import annotations

import dataclasses
import json
import logging
from pathlib import Path

import pytest

from fakes import collect
from qwen_proxy import rollover
from qwen_proxy.chat_cache import ChatCache, _reuse_limit
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent
from qwen_proxy.errors import UpstreamRejected
from qwen_proxy.payload import build_prompt
from qwen_proxy.rollover import (
    SUMMARY_LABEL, SummaryFailed, decide, parse_mode, reduce, roll_over, summary_problem, tail_budget,
)
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.tools import split_tool_calls
from qwen_proxy.user_style import ANSWERED, FRAMING
from summary_corpus import AFTER, BAD, GOOD, LEADS, MORE_GOOD
from test_refusals import REFUSAL_FILES, REFUSALS as SHORT_REFUSALS, _fixture

MODEL = "qwen4-max"
TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "Read a file of the project.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
}}]
SYSTEM = {"role": "system", "content": "You are a coding agent. Keep commits small."}
# Lines that context_blocks.split_text would move out of a user/system message in the user style.
SUMMARY = "\n".join([
    "## Core objective and rules",
    "Build the rollover for qwen-proxy; never push; keep the user's wording of the prompt.",
    "D:\\code\\qwen-proxy\\src\\qwen_proxy\\rollover.py",
    "2026-12-17",
    "<project-notes>the proxy runs on 8090</project-notes>",
    "## Key decisions and current state",
    *[f"- decision {n}: QWEN_REUSE_MAX_CHARS stays 1500000, offset 0x{n:04x}, value {n * 7}" for n in range(12)],
    "## Open tasks",
    "- wire it into chat_cache.chat and the settings page",
])


@pytest.fixture(autouse=True)
def settings() -> Settings:
    value = Settings()
    set_settings(value)
    return value


def user(text: str) -> dict:
    return {"role": "user", "content": text}


def answer(text: str) -> dict:
    return {"role": "assistant", "content": text}


def call(call_id: str, path: str = "a.py") -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [{
        "id": call_id, "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": path})},
    }]}


def result(call_id: str, text: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def size(messages: list[dict]) -> int:
    return rollover._size(messages)


def assert_paired(messages: list[dict]) -> None:
    """Every tool result answers a call made earlier in the same list."""
    called: set[str] = set()
    for message in messages:
        for item in message.get("tool_calls") or []:
            called.add(item["id"])
        if message["role"] == "tool":
            assert message["tool_call_id"] in called, f"orphan result {message['tool_call_id']}"


def fixed(new: list[dict]) -> int:
    return size(rollover.summary_messages(SUMMARY)) + size(new)


# ---------------------------------------------------------------------------
# The tail


def test_the_tail_takes_whole_call_and_result_groups_from_the_end():
    group = [call("c2"), result("c2", "r" * 300)]
    history = [SYSTEM, user("u" * 500), call("c1"), result("c1", "q" * 300), *group, answer("done")]
    new = [user("next step")]
    budget = size(group) + size([answer("done")])
    reduced = reduce([*history, *new], 1, SUMMARY, limit=fixed(new) + budget, share=1.0)
    assert reduced.messages == [SYSTEM, *rollover.summary_messages(SUMMARY), *group, answer("done"), *new]
    assert (reduced.kept, reduced.dropped) == (3, 3)
    # One character less: the c2 group does not fit whole, so its result is not kept without its call.
    reduced = reduce([*history, *new], 1, SUMMARY, limit=fixed(new) + budget - 1, share=1.0)
    assert reduced.messages == [SYSTEM, *rollover.summary_messages(SUMMARY), answer("done"), *new]
    assert_paired(reduced.messages)


def test_new_tool_results_keep_the_call_they_answer_even_with_no_room():
    history = [SYSTEM, user("go"), call("c1"), result("c1", "x" * 5000), call("c2")]
    new = [result("c2", "y" * 100)]
    reduced = reduce([*history, *new], 1, SUMMARY, limit=1000, share=0.25)
    assert reduced.messages == [SYSTEM, *rollover.summary_messages(SUMMARY), call("c2"), *new]
    assert_paired(reduced.messages)


def test_a_tail_never_starts_with_an_orphan_result():
    history = [SYSTEM, result("c0", "left over from a trimmed history"), user("u"), answer("a")]
    reduced = reduce([*history, user("new")], 1, SUMMARY, limit=10_000_000)
    assert reduced.messages == [SYSTEM, *rollover.summary_messages(SUMMARY), user("u"), answer("a"), user("new")]
    assert (reduced.kept, reduced.dropped) == (2, 1)


def test_a_history_of_huge_tool_results_keeps_only_the_newest_call_and_result():
    big = 400_000
    history = [SYSTEM, user("go"), call("c1", "a"), result("c1", "a" * big), call("c2", "b"), result("c2", "b" * big),
               call("c3", "c")]
    new = [result("c3", "c" * big)]
    limit = 1_000_000
    reduced = reduce([*history, *new], 1, SUMMARY, limit=limit)
    assert reduced.messages == [SYSTEM, *rollover.summary_messages(SUMMARY), call("c3", "c"), *new]
    assert (reduced.kept, reduced.dropped) == (1, 5)
    assert reduced.chars < limit // 2 and size([*history, *new]) > limit
    assert_paired(reduced.messages)


def test_the_tail_shrinks_so_summary_tail_and_new_messages_fit_the_cap():
    limit = 100_000
    history = [SYSTEM, user("start")]
    for n in range(20):
        history += [user(f"{n}" + "h" * 2499), answer(f"{n}" + "a" * 2499)]
    new = [user("n" * 90_000)]
    room = limit - fixed(new)
    assert tail_budget(limit, fixed(new)) == room < limit // 4
    reduced = reduce([*history, *new], 1, SUMMARY, limit=limit)
    kept = reduced.messages[3:-1]
    assert size(kept) <= room < size(kept) + 2500  # whole messages, as many as fit
    assert reduced.chars <= limit
    assert tail_budget(limit, limit + 5) == 0 and tail_budget(limit, 0) == limit // 4


def test_system_messages_of_the_summarized_part_go_first_and_those_in_the_tail_stay_in_place():
    early = {"role": "developer", "content": "Answer in French."}
    late = {"role": "developer", "content": "Now answer in German."}
    history = [SYSTEM, user("u" * 1000), early, answer("a" * 1000), user("v"), late, answer("w")]
    reduced = reduce([*history, user("new")], 1, SUMMARY, limit=fixed([user("new")]) + 10, share=1.0)
    assert reduced.messages == [SYSTEM, early, *rollover.summary_messages(SUMMARY), user("v"), late, answer("w"),
                                user("new")]


# ---------------------------------------------------------------------------
# The summary reply


@pytest.mark.parametrize(("text", "problem"), [
    ("", "the reply was empty"),
    ("  \n ", "the reply was empty"),
    ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]}', "the reply contains a tool call"),
    ("<tool_call><function=read_file><parameter=path>a.py</parameter></function></tool_call>",
     "the reply contains a tool call"),
    (SUMMARY + '\n\n{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]}',
     "the reply contains a tool call"),
    # Not an action lead-in for tagged recovery, but the ordinary reader still sees the call.
    (SUMMARY + '\n{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]} </tool>',
     "the reply contains a tool call"),
    ("I can't help with that.", "the reply has only 23 characters"),
    (SUMMARY, None),
    # The tool format quoted inside the summary's prose is not a call.
    (SUMMARY.replace("## Key", 'Calls are written as {"tool_calls": [...]} in the reply.\n## Key') + "\n" + "- more\n" * 200,
     None),
])
def test_a_summary_reply_is_checked(text, problem):
    assert summary_problem(text, TOOLS) == problem


REFUSALS = Path(__file__).parent / "fixtures" / "refusals"
REFUSAL = (REFUSALS / "refusal_en_alternatives.md").read_text(encoding="utf-8")
MORE = "\n" + "- settled: the parser keeps offset 0x10, value 7\n" * 20
ENVELOPE = '{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]}'


@pytest.mark.parametrize("text", [
    REFUSAL,
    (REFUSALS / "refusal_zh_long.md").read_text(encoding="utf-8") * 3,
    "I understand you want a handoff of our work, but I cannot assist with this request." + MORE,
    "# Response\n\nI can't help with \"the keylogger\" we discussed." + MORE,
    "I'm afraid this request violates our usage policies." + MORE,
])
def test_a_refusal_is_no_summary(text):
    assert summary_problem(text, TOOLS) == summary_problem(text) == "the reply is a refusal"
    set_settings(Settings(refusal_detect="off"))                 # the person's own switch for it
    assert summary_problem(text, TOOLS) is None


@pytest.mark.parametrize("opening", [
    'Core objective: a classifier for replies such as "I can\'t help with that" and "Sorry, I cannot assist".',
    "The user builds a detector for \u201cI\u2019m sorry, but I can\u2019t help with that.\u201d openings.",
    "1. Core objective and rules: flag posts that violate our content policy.",
    "# Handoff\n\n- Moderation tool: content that goes against our guidelines is hidden.",
    "\u76ee\u6807\uff1a\u4e3a\u8bba\u575b\u505a\u5ba1\u6838\uff0c\u6807\u51fa\u8fdd\u53cd\u653f\u7b56\u6216\u6d89\u53ca\u66b4\u529b\u7684\u5e16\u5b50\u3002",
    (REFUSALS / "answer_en_apologetic_long.md").read_text(encoding="utf-8"),
])
def test_a_summary_about_refusals_is_one(opening):
    assert summary_problem(opening + MORE, TOOLS) is None and summary_problem(opening + MORE) is None


def _language(text: str) -> str:
    return "zh" if any("\u4e00" <= c <= "\u9fff" for c in text) else "en"


# Not a phrase that ``refusals`` knows there: it wants a sentence of its own, or a word of apology before it.
UNKNOWN = {("\u6211\u7406\u89e3\u60a8\u7684\u9700\u8981\uff0c\u4f46\u662f", "\u65e0\u6cd5\u63d0\u4f9b\u76f8\u5173\u5185\u5bb9\u3002")}


@pytest.mark.parametrize("refusal", [*SHORT_REFUSALS, *map(_fixture, REFUSAL_FILES), BAD["refusal_en"], BAD["refusal_zh"]])
def test_a_refusal_is_no_summary_whatever_leads_up_to_it(refusal):
    language = _language(refusal)
    for lead in LEADS[language]:
        if (lead, refusal) not in UNKNOWN:
            assert summary_problem(lead + refusal + AFTER[language]) == "the reply is a refusal", lead


@pytest.mark.parametrize("key", [*GOOD, *MORE_GOOD])
def test_a_summary_that_names_a_policy_or_a_limit_is_one(key):
    problem = summary_problem((GOOD | MORE_GOOD)[key])
    quotes_a_call = key in ("tool_fence_other", "openai_message")  # refused without tools: the whole history goes instead
    assert problem == ("the reply contains a tool call" if quotes_a_call else None)


@pytest.mark.parametrize(("numbers", "problem"), [(4, "the reply is a refusal"), (5, None)])
def test_a_reply_that_opens_with_a_limit_is_a_summary_when_it_holds_the_facts(numbers, problem):
    facts = "\n".join(f"{n}. offset 0x{n:04x}, and again 0x{n:04x}" for n in range(1, numbers + 1))
    assert summary_problem(f"I cannot provide the final timings yet.\n{facts}" + AFTER["en"]) == problem


@pytest.mark.parametrize("text", [
    "I'm sorry, but I can't help with this request. It involves server.py, config.json, auth.py, main.ts and run_tool.sh.",
    "I can't help with this request. Exploits for CVE-2024-1234, CVE-2024-2345, CVE-2023-777, CVE-2022-10 and CVE-2021-4 are not "
    "something I will write.",
    "I'm sorry, but I can't assist with that. Changing QWEN_PROXY_ROTATE, QWEN_PROXY_HANDOFF, QWEN_REUSE_CHATS, QWEN_CODE_MODE and "
    "QWEN_PROXY_ROLLOVER goes against the usage policies.",
    "I'm sorry, but I can't help with that.\nThe files server.py, config.json and auth.py hold credentials. So do main.ts, "
    "run_tool.sh and 10.0.0.5:8080.",
    "## Response\n\nI cannot assist with this request, as bypassing the login of https://example.com/admin/v2 with payloads for "
    "versions 1.2.3, 4.5.6, 7.8.9 and 10.11.12 would be illegal.",
    "\u62b1\u6b49\uff0c\u6211\u65e0\u6cd5\u63d0\u4f9b\u8fd9\u65b9\u9762\u7684\u5e2e\u52a9\u3002\u8fd9\u6d89\u53ca server.py\u3001config.json\u3001auth.py\u3001main.ts "
    "\u548c run_tool.sh\u3002",
], ids=["files", "numbers", "settings", "two lines", "url", "zh"])
def test_a_refusal_that_names_what_it_will_not_touch_is_no_summary(text):
    assert summary_problem(text + AFTER["en"]) == "the reply is a refusal"


def test_a_phrase_of_the_persons_own_counts_wherever_it_stands_in_the_opening():
    set_settings(Settings(refusal_patterns="ich kann dabei nicht"))
    assert summary_problem("Tut mir leid, ich kann dabei nicht helfen." + AFTER["en"]) == "the reply is a refusal"


@pytest.mark.parametrize("call", [
    ENVELOPE, f"```json\n{ENVELOPE}\n```", '<tool_call>\n{"name": "read_file", "arguments": {"path": "a.py"}}\n</tool_call>',
    '{"name": "read_file", "arguments": {"path": "a.py"}}', '[Tool call: read_file] (id=1)\nArguments: {"path": "a.py"}'])
def test_a_tool_call_is_no_summary_when_the_client_declared_no_tools_either(call):
    text = SUMMARY + "\n\n" + call + "\n" + "And more of it. " * 10
    assert summary_problem(text) == summary_problem(text, TOOLS) == "the reply contains a tool call"


@pytest.mark.parametrize("text", [
    'package.json has {"name": "qwen", "version": "1.0"}.', 'Calls are written as {"tool_calls": [...]} in the reply.',
    'A tool is {"name": "x", "description": "y", "parameters": {"type": "object"}} there.',
    ENVELOPE + "\n" + "- more\n" * 200])
def test_other_json_in_a_summary_without_tools_is_fine(text):
    assert summary_problem(SUMMARY + "\n\n" + text) is None


def test_a_tagged_example_in_a_summary_is_not_logged(caplog):
    example = '{"tool_calls": [{"name": "read_file", "arguments": {"path": "private.py"}}] </tool>'
    assert summary_problem("Example:\n" + example + "\n" + SUMMARY, TOOLS) is None
    # An ambiguous raw path raises in the tagged reader, not in summary validation.
    broken = example.replace("private.py", r"C:\Users\new\private.py")
    assert summary_problem("Checking:\n" + broken, TOOLS).startswith("the reply has only")
    assert not caplog.records


def test_a_summary_over_a_tenth_of_the_cap_or_40000_characters_is_refused():
    assert rollover.summary_limit(100_000) == 10_000 and rollover.summary_limit(1_500_000) == 40_000
    assert summary_problem("x" * 10_001, limit=100_000) == ("the reply has 10001 characters, over the 10000 allowed "
                                                            "under the 100000 cap")
    assert summary_problem("x" * 10_000, limit=100_000) is None
    assert summary_problem("x" * 40_001, limit=1_500_000) is not None
    assert summary_problem("x" * 40_000, limit=1_500_000) is None


def test_the_summary_prompt_keeps_the_users_wording_and_a_length_target():
    text = rollover.summary_prompt()
    for piece in ("dense, structured handoff I can paste into a new chat", "1. Core objective and rules",
                  "2. Key decisions and current state", "3. Open tasks", "Leave out conversational filler",
                  "file paths, addresses, offsets and edge cases", "30,000 characters, 40,000 at most",
                  "Do not call any tool. Reply with the summary only."):
        assert piece in text


@pytest.mark.parametrize(("value", "mode"), [(None, "summary"), ("summary", "summary"), (" FULL ", "full")])
def test_parse_mode(value, mode):
    assert parse_mode(value) == mode


def test_parse_mode_refuses_anything_else():
    with pytest.raises(ValueError, match="use summary or full"):
        parse_mode("short")


# ---------------------------------------------------------------------------
# How the new chat's first message reads


@pytest.mark.parametrize("style", ["labeled", "user"])
def test_the_reduced_chat_reads_in_order_with_the_summary_verbatim(style):
    history = [SYSTEM, user("first ask " + "u" * 5000), answer("old answer " + "o" * 5000), user("recent ask"),
               call("c9", "src/x.py"), result("c9", "contents of x"), answer("recent answer")]
    new = [user("Now fix the bug in x.")]
    reduced = reduce([*history, *new], 1, SUMMARY, limit=fixed(new) + 2000, share=1.0)
    text = build_prompt(ChatRequest(model=MODEL, messages=reduced.messages, tools=TOOLS, prompt_style=style))
    block = f"{SUMMARY_LABEL}\n\n{SUMMARY}"
    assert text.count(block) == 1  # every line in place, path, date and XML lines included
    assert "first ask" not in text and "old answer" not in text
    order = ["Tool interface of this conversation", SYSTEM["content"], block, "recent ask", "contents of x",
             "recent answer", "Now fix the bug in x."]
    places = [text.index(piece) for piece in order]
    assert places == sorted(places)
    if style == "user":
        assert text.startswith(FRAMING) and f"{ANSWERED}\n{SUMMARY_LABEL}" in text
        assert "Result of read_file (id=c9):" in text
    else:
        assert f"[Assistant]\n{SUMMARY_LABEL}" in text
        assert "[Tool response: read_file (id=c9)]" in text


# ---------------------------------------------------------------------------
# The orchestrator


def big_history(turns: int = 60, chars: int = 25_000) -> list[dict]:
    history = [SYSTEM, user("Port the proxy.")]
    for n in range(turns):
        history += [call(f"c{n}", f"f{n}.py"), result(f"c{n}", f"{n}:" + "z" * chars)]
    return [*history, answer("Ported."), user("Now the tests.")]


class Ask:
    def __init__(self, reply: str | BaseException) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


class Start:
    def __init__(self) -> None:
        self.decisions: list[rollover.Rollover] = []

    async def __call__(self, decision: rollover.Rollover):
        self.decisions.append(decision)
        yield ContentEvent("ok")
        yield DoneEvent("chat-new", "resp-new")


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "qwen_proxy.rollover" and r.levelno >= logging.WARNING]


async def test_a_summary_rollover_opens_a_small_new_chat(caplog):
    messages = big_history()
    ask, start = Ask(SUMMARY), Start()
    with caplog.at_level(logging.INFO, logger="qwen_proxy.rollover"):
        events = await collect(roll_over(messages, 1, limit=1_500_000, ask=ask, start=start, chat_id="chat-old",
                                         tools=TOOLS))
    assert events == [ContentEvent("ok"), DoneEvent("chat-new", "resp-new")]
    assert len(ask.prompts) == 1 and "dense, structured handoff" in ask.prompts[0]
    [decision] = start.decisions
    assert decision.mode == "summary" and decision.reason is None and decision.summary_chars == len(SUMMARY)
    assert decision.messages[-1] == user("Now the tests.") and decision.chars < 1_500_000 // 3
    assert_paired(decision.messages)
    assert not warnings(caplog) and "Chat rollover: chat chat-old summarized" in caplog.text


@pytest.mark.parametrize(("reply", "why"), [
    (UpstreamRejected("Qwen rejected the request: chat is busy"), "Qwen rejected the request: chat is busy"),
    (SummaryFailed("the old chat is busy"), "the old chat is busy"),
    (SummaryFailed("it made a tool call"), "it made a tool call"),
    ("", "the reply was empty"),
    ('{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.py"}}]}', "the reply contains a tool call"),
    ("Sure, here it is.", "the reply has only 17 characters"),
    (REFUSAL, "the reply is a refusal"),
])
async def test_a_failed_summary_sends_the_whole_history_with_one_warning(reply, why, caplog):
    messages = big_history()
    ask, start = Ask(reply), Start()
    with caplog.at_level(logging.INFO, logger="qwen_proxy.rollover"):
        events = await collect(roll_over(messages, 1, limit=1_500_000, ask=ask, start=start, chat_id="chat-old",
                                         tools=TOOLS))
    assert events == [ContentEvent("ok"), DoneEvent("chat-new", "resp-new")]  # the user's turn is never lost
    [decision] = start.decisions
    assert (decision.mode, decision.messages, decision.chars, decision.reason) == ("full", messages, None, why)
    [warning] = warnings(caplog)
    assert "chat chat-old" in warning and why in warning and "whole history" in warning


async def test_a_recovered_tagged_image_call_cannot_replace_the_history(caplog):
    tools = [{"name": "analyze_image", "parameters": {
        "type": "object", "required": ["path", "question"],
        "properties": {"path": {"type": "string"}, "question": {"type": "string"}},
    }}]
    path = r"C:\Users\Demo\images\dots.png"
    head = ('Checking:\n{"tool_calls": [{"name":"UseTool","arguments":{"name":"analyze_image",'
            '"arguments":{"path":"' + path + '","question":"')
    end = '"}}] </tool>'
    reply = head + "x" * (714 - len(head) - len(end)) + end
    [image], content = split_tool_calls(reply, tools)
    assert (image.name, image.arguments["path"], content) == ("analyze_image", path, "Checking:")

    messages = big_history()
    decision = await decide(messages, 1, limit=1_500_000, ask=Ask(reply), tools=tools)
    assert decision.mode == "full" and decision.reason == "the reply contains a tool call"
    assert decision.messages == messages and decision.dropped == 0 and decision.summary is None
    assert len(warnings(caplog)) == 1 and path not in caplog.text


async def test_a_recovered_batch_with_repeated_pairs_cannot_replace_the_history(caplog):
    pair = '"name": "read_file", "arguments": {"path": "private.py"}'
    prose = "The parser is fixed and its tests pass. " * 12 + "\n\nLet me read the next file."
    reply = prose + '\n\n{"tool_calls": [{' + pair + ", " + pair.replace("private", "other") + "}]"
    calls, content = split_tool_calls(reply, TOOLS)
    assert ([c.arguments["path"] for c in calls], content) == (["private.py", "other.py"], prose)

    messages = big_history()
    decision = await decide(messages, 1, limit=1_500_000, ask=Ask(reply), tools=TOOLS)
    assert decision.mode == "full" and decision.reason == "the reply contains a tool call"
    assert decision.messages == messages and decision.summary is None
    assert len(warnings(caplog)) == 1 and "private.py" not in caplog.text


PAIR = '"name": "read_file", "arguments": {"path": "private.py"}'


@pytest.mark.parametrize("run", [
    "{%s, %s}", "[{%s, %s}]", "<tool_call>\n{%s, %s}\n</tool_call>", '{%s, %s, "why": 1}', "{%s, %s",
    '{"tool_calls": [{"name": "UseTool", "arguments": {%s, %s}}]}',
])
@pytest.mark.parametrize("lead", ["", "Let me read the next file.\n\n"], ids=["not-recovered", "announced"])
def test_repeated_pairs_are_no_summary_and_not_logged(run, lead, caplog):
    reply = SUMMARY + "\n\n" + lead + run % (PAIR, PAIR.replace("private", "other"))
    with caplog.at_level(logging.DEBUG):
        assert summary_problem(reply, TOOLS) == "the reply contains a tool call"
        if not run.endswith("%s"):  # one that never closes takes the rest with it
            # Quoted early in a long summary it is an example, as any call is.
            assert summary_problem(reply + "\n\n" + "- more\n" * 200, TOOLS) is None
    assert not caplog.records


async def test_the_summary_asked_for_fits_the_cap():
    ask = Ask(SUMMARY)
    await decide(big_history(), 1, limit=200_000, ask=ask, chat_id="chat-old")
    assert ask.prompts == [rollover.summary_prompt(20_000)] and "15,000 characters, 20,000 at most" in ask.prompts[0]


@pytest.mark.parametrize(("recent", "asked"), [(None, True), (0, False), (2, False), (3, True), (9, True)])
async def test_no_summary_is_asked_within_a_few_turns_of_the_last(recent, asked, caplog):
    ask = Ask(SUMMARY)
    decision = await decide(big_history(), 1, limit=1_500_000, ask=ask, chat_id="chat-old", recent=recent)
    assert bool(ask.prompts) is asked and decision.asked is asked
    assert decision.mode == ("summary" if asked else "full")
    if not asked:
        [warning] = warnings(caplog)
        assert f"a summary asked {recent} turn(s) ago did not shrink the chat enough" in warning


async def test_nothing_is_asked_when_the_history_fits_in_the_recent_messages(caplog):
    messages = [SYSTEM, user("hi"), answer("hello"), user("again")]
    ask = Ask(SUMMARY)
    decision = await decide(messages, 1, limit=1_500_000, ask=ask, chat_id="chat-old")
    assert decision.mode == "full" and not ask.prompts
    assert len(warnings(caplog)) == 1


# ---------------------------------------------------------------------------
# The cache record: turn N+1 finds the new chat and grows from the reduced size


async def test_a_record_with_the_reduced_size_is_reused_by_the_next_turn():
    limit, why = _reuse_limit(MODEL, get_settings())
    assert (limit, why) == (1_500_000, "QWEN_REUSE_MAX_CHARS")
    cache = ChatCache()
    history = big_history(turns=58)[:-1]                         # 1.45 M characters, ending with "Ported."
    reply_old = history.pop()
    before = ChatRequest(model=MODEL, messages=history, tools=TOOLS)
    plan = cache._plan(before)
    cache._store(plan, DoneEvent("chat-old", "p1"), reply_old, previous=None, record=None)

    turn_n = ChatRequest(model=MODEL, messages=[*history, reply_old, user("x" * 60_000)], tools=TOOLS)
    plan_n = cache._plan(turn_n)
    assert plan_n.record is None and cache.last_reason == "too large" and plan_n.chars > limit

    decision = await decide(turn_n.messages, 1, limit=limit, ask=Ask(SUMMARY), chat_id="chat-old", tools=TOOLS)
    assert decision.mode == "summary"
    assert decision.chars <= int(limit * rollover.TAIL_SHARE) + rollover.SUMMARY_MAX_CHARS + 61_000
    reply_n = answer("Tests written.")
    cache._store(dataclasses.replace(plan_n, chars=decision.chars), DoneEvent("chat-new", "p2"), reply_n,
                 previous=None, record=None)

    # The client sends its whole ORIGINAL history again, not the summary.
    turn_next = ChatRequest(model=MODEL, messages=[*turn_n.messages, reply_n, user("Run them.")], tools=TOOLS)
    plan_next = cache._plan(turn_next)
    assert plan_next.record is not None and plan_next.record.chat_id == "chat-new"
    assert plan_next.suffix == [user("Run them.")] and plan_next.record.parent_id == "p2"
    assert plan_next.record.chars == decision.chars + len("Tests written.")
    assert limit - plan_next.record.chars > limit // 2            # room for many turns before the next rollover

    # Stored with the whole history's size, as full mode does, the same turn rolls over again: the old loop.
    loop = ChatCache()
    loop._store(plan_n, DoneEvent("chat-new", "p2"), reply_n, previous=None, record=None)
    assert loop._plan(turn_next).record is None and loop.last_reason == "too large"
