"""QWEN_PROXY_PROMPT_STYLE: ``labeled`` is byte-identical to before the setting existed (goldens written by
_scratch/titles_style/golden_cases.py from HEAD 4947217's src); ``user`` writes a turn the way a person types it,
keeps every line of the harness's blocks but none of their headers, and is part of the chat-cache key."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import collect
from qwen_proxy.chat_cache import ChatCache
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.payload import build_prompt, prompt_style
from qwen_proxy.server import dashboard
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.tools import split_tool_calls, tool_reminder
from qwen_proxy.user_style import BACKGROUND, BACKGROUND_UPDATE, FRAMING
from test_dashboard_api import token_of
from test_dashboard_api import serve as serve_ui
from test_integration_chat import LOOKUP, FakeQwen, fresh_state, qwen_sse, serve  # noqa: F401  (fresh_state is autouse)

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "prompt_golden.json").read_text(encoding="utf-8"))
HEADERS = ("[Project context", "[Standing brief", "[Automatic note", "[Steering from", "[Mid-run", "[clock]", "[git]",
           "[System]", "[User]", "[Assistant]", "[Tool response")
SYSTEM = "You are Enma's coding agent. Work inside the project folder."
MEMORY = ("[Project context updated - written by Enma, not by the user]\n### Project memory\n- the proxy runs on 8090\n"
          "- tests: pytest\n\n<project-guides note=\"from the guide files\">\nRun the suite from the root.\n</project-guides>")
BRIEF = "[Standing brief for this project]\nKeep commits small. Never push."
CLOCK = "[clock]\nLocal time on this machine: 2026-12-17 14:05 (UTC+1)\n[git] Currently on branch `main` (clean)."
ENMA_FIRST = [
    {"role": "system", "content": SYSTEM},
    {"role": "user", "content": f"{MEMORY}\n\n{BRIEF}\n\n{CLOCK}\n\nWhy do some chats end up untitled?"},
]


@pytest.fixture(autouse=True)
def settings() -> Settings:
    value = Settings()
    set_settings(value)
    return value


def prompt(style: str | None = None, **case) -> str:
    return build_prompt(ChatRequest(model="qwen4-max", prompt_style=style, **case))


# ---------------------------------------------------------------------------
# labeled: today's text, byte for byte


@pytest.mark.parametrize("name", sorted(GOLDEN))
@pytest.mark.parametrize("style", [None, "labeled", "LABELED "])
def test_labeled_is_byte_identical_to_before(name, style):
    assert prompt(style, **GOLDEN[name]["case"]) == GOLDEN[name]["prompt"]


def test_the_default_comes_from_the_setting_per_request(settings):
    case = GOLDEN["system_and_user"]["case"]
    assert prompt(**case) == GOLDEN["system_and_user"]["prompt"]
    settings.prompt_style = "user"
    assert prompt(**case).startswith(FRAMING)
    assert prompt("labeled", **case) == GOLDEN["system_and_user"]["prompt"]  # a pinned request keeps its style
    settings.prompt_style = "bogus"  # refused at start; never breaks a request
    assert prompt(**case) == GOLDEN["system_and_user"]["prompt"]


# ---------------------------------------------------------------------------
# user


def test_a_typical_enma_first_turn():
    text = prompt("user", messages=ENMA_FIRST, tools=[LOOKUP])
    assert text.startswith(FRAMING + "\n\n" + BACKGROUND + "\n\nTool interface of this conversation:")
    assert 'starting with "Result of NAME (id=...):"' in text  # the tool prompt, worded for this style
    for header in HEADERS:
        assert header not in text
    for content in (SYSTEM, "### Project memory", "- the proxy runs on 8090", "Run the suite from the root.",
                    "Keep commits small. Never push.", "Local time on this machine: 2026-12-17 14:05 (UTC+1)",
                    "Currently on branch `main` (clean)."):
        assert content in text
    # The request is last, followed only by the unchanged tool-format reminder.
    assert text.endswith("\n\nWhy do some chats end up untitled?\n\n" + tool_reminder([LOOKUP]))
    assert text.index(SYSTEM) < text.index("Why do some chats end up untitled?")


def test_earlier_turns_are_a_plain_transcript():
    messages = [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": f"{CLOCK}\n\nWhat is 2+2?"},
        {"role": "assistant", "content": "4"},
        {"role": "user", "content": "And 3+3?"},
    ]
    assert prompt("user", messages=messages) == "\n\n".join([
        FRAMING, BACKGROUND, "Be brief.", "Local time on this machine: 2026-12-17 14:05 (UTC+1)",
        "Currently on branch `main` (clean).", "Earlier, I asked: What is 2+2?", "You answered: 4", "And 3+3?",
    ])


def test_a_tool_result_turn():
    messages = [
        {"role": "user", "content": "weather in Paris?"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {
            "name": "lookup", "arguments": "{\"q\": \"Paris\"}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "sunny, 24 C"},
    ]
    text = prompt("user", messages=messages, tools=[LOOKUP])
    assert ('\n\nEarlier, I asked: weather in Paris?\n\nYou answered: {"tool_calls": [{"name": "lookup", '
            '"arguments": {"q": "Paris"}}]}\n\nResult of lookup (id=call_1): sunny, 24 C\n\n') in text
    assert text.endswith(tool_reminder([LOOKUP]))


def test_a_follow_up_is_plain_text_with_the_same_cleanup():
    messages = [{"role": "user", "content": f"[Mid-run message from the user]\nplease also update the README\n\n{CLOCK}"}]
    text = prompt("user", messages=messages, followup=True, conversation_id="c1", parent_id="p1")
    assert text == "\n\n".join([
        BACKGROUND_UPDATE, "Local time on this machine: 2026-12-17 14:05 (UTC+1)", "Currently on branch `main` (clean).",
        "please also update the README",
    ])
    results = [{"role": "tool", "tool_call_id": "call_1", "name": "lookup", "content": "line 1\nline 2"}]
    text = prompt("user", messages=results, tools=[LOOKUP], followup=True, conversation_id="c1", parent_id="p1")
    assert text == "Result of lookup (id=call_1):\nline 1\nline 2\n\n" + tool_reminder([LOOKUP])


@pytest.mark.parametrize("block", [MEMORY, BRIEF, CLOCK,
                                   "[Automatic note from the harness - not from the user] [Steering from Core] Done."])
def test_no_header_survives_and_every_content_line_does(block):
    text = prompt("user", messages=[{"role": "system", "content": block}, {"role": "user", "content": f"{block}\n\nGo."}])
    for header in HEADERS:
        assert header not in text
    for line in block.splitlines():
        while line.startswith("["):
            line = line.split("]", 1)[1].strip()
        if line:
            assert text.count(line) == 2  # once from the system prompt, once from the user's message
    assert text.endswith("\n\nGo.")


# ---------------------------------------------------------------------------
# The parser and the cache


@pytest.mark.parametrize("style", ["labeled", "user"])
def test_tool_calls_are_parsed_in_both_styles(settings, style):
    settings.prompt_style = style
    reply = 'Let me check.\n{"tool_calls": [{"name": "lookup", "arguments": {"q": "Paris"}}]}'
    qwen = FakeQwen(qwen_sse(reply))
    with serve(qwen) as http:
        body = http.post("/v1/chat/completions", json={"tools": [LOOKUP], "messages": ENMA_FIRST}).json()
    [call] = body["choices"][0]["message"]["tool_calls"]
    assert call["function"]["name"] == "lookup" and json.loads(call["function"]["arguments"]) == {"q": "Paris"}
    sent = qwen.prompts()[0]
    assert ("[System]" in sent) is (style == "labeled") and ("Background for this conversation:" in sent) is (style == "user")
    calls, _ = split_tool_calls(reply, [LOOKUP])
    assert [c.name for c in calls] == ["lookup"]


def test_the_style_is_part_of_the_cache_key():
    cache = ChatCache()
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "hi"}])
    labeled = cache._plan(ChatRequest(**{**request.__dict__, "prompt_style": "labeled"})).end
    user = cache._plan(ChatRequest(**{**request.__dict__, "prompt_style": "user"})).end
    unpinned = cache._plan(request).end
    assert labeled != user and labeled == unpinned  # labeled keys are what they were before the setting


async def test_a_chat_never_mixes_styles(settings):
    qwen = FakeQwen(qwen_sse("4"), qwen_sse("6", rid="resp-2"), qwen_sse("8", rid="resp-3"), qwen_sse("10", rid="resp-4"))
    client, cache = QwenClient(qwen), ChatCache()
    first = [{"role": "user", "content": "2+2?"}]
    second = [*first, {"role": "assistant", "content": "4"}, {"role": "user", "content": "3+3?"}]
    third = [*second, {"role": "assistant", "content": "6"}, {"role": "user", "content": "4+4?"}]
    await collect(cache.chat(ChatRequest(model="m", messages=first), client))
    settings.prompt_style = "user"
    await collect(cache.chat(ChatRequest(model="m", messages=second), client))   # new chat in the user style
    await collect(cache.chat(ChatRequest(model="m", messages=third), client))    # reuses that one
    assert [c for c in qwen.called("create_chat")] and len(qwen.called("create_chat")) == 2
    chats = [s["payload"]["chat_id"] for s in qwen.called("stream")]
    assert chats == ["chat-0001", "chat-0002", "chat-0002"]
    prompts = qwen.prompts()
    assert prompts[0] == "[User]\n2+2?" and prompts[1].startswith(FRAMING) and prompts[2] == "4+4?"
    settings.prompt_style = "labeled"
    await collect(cache.chat(ChatRequest(model="m", messages=[*third, {"role": "assistant", "content": "8"},
                                                              {"role": "user", "content": "5+5?"}]), client))
    assert len(qwen.called("create_chat")) == 3  # back to labeled: not into the user-style chat


def test_the_setting_can_be_changed_from_the_dashboard():
    assert "QWEN_PROXY_PROMPT_STYLE" not in dashboard.LOCKED and "QWEN_PROXY_TITLE_SKIP" not in dashboard.LOCKED
    with serve_ui() as http:
        headers = token_of(http)
        bad = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PROXY_PROMPT_STYLE", "value": "chatty"})
        done = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PROXY_PROMPT_STYLE", "value": "user"})
        assert done.json()["applied"] is True and get_settings().prompt_style == "user"
        assert prompt_style(ChatRequest(model="m", messages=[])) == "user"
    assert bad.status_code == 400 and "labeled or user" in bad.json()["error"]["message"]
