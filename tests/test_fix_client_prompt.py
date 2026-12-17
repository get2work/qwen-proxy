"""Live-test fixes: tool prompt placement and wording, search off for tool turns, plain media prompts."""

from __future__ import annotations

import pytest

from qwen_proxy.contracts import ChatRequest
from qwen_proxy.payload import build_prompt, completion_payload
from qwen_proxy.tools import tool_prompt

WEATHER = [{"type": "function", "function": {
    "name": "get_weather", "description": "Get the current weather for a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
READ_LOG = [{"type": "function", "function": {"name": "read_log", "description": "Read the server log.",
                                              "parameters": {"type": "object", "properties": {}}}}]


def ask(text: str = "What's the weather in Paris right now? Use the tool.", **kw) -> ChatRequest:
    return ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": text}], **kw)


def search_flag(request: ChatRequest) -> object:
    body = completion_payload(request, chat_id="c", prompt="p", chat_mode="normal")
    return body["messages"][0]["feature_config"].get("auto_search")


def test_tool_prompt_is_its_own_system_section_not_text_inside_the_user_turn():
    prompt = build_prompt(ask(tools=WEATHER))
    assert prompt.startswith("[System]\nTool interface of this conversation:")
    assert "[User]\n[System]" not in prompt
    system, user = prompt.split("\n\n[User]\n", 1)
    assert "get_weather" in system and user.startswith("What's the weather in Paris")


def test_client_system_prompt_follows_the_tool_prompt_in_the_same_section():
    request = ChatRequest(model="qwen4-max", tools=WEATHER, messages=[
        {"role": "system", "content": "You are a helper."}, {"role": "user", "content": "Reply with exactly: OK"}])
    prompt = build_prompt(request)
    assert prompt.startswith("[System]\nTool interface of this conversation:") and prompt.count("[System]") == 1
    assert "You are a helper.\n\n[User]\nReply with exactly: OK" in prompt


def test_tool_prompt_says_who_runs_the_tools_and_how_to_call_one_without_parameters():
    prompt = tool_prompt(READ_LOG)
    assert "the calling application provides the functions listed below and runs them on its side" in prompt
    assert "separate from the assistant's built-in tools, so a call is written in the reply text" in prompt
    assert 'Calls without parameters: {"tool_calls": [{"name": "read_log", "arguments": {}}]}' in prompt


@pytest.mark.parametrize("effort", ["medium", "high", "low", "none"])
def test_tool_turns_never_enable_web_search(effort):
    assert search_flag(ask(tools=WEATHER, reasoning_effort=effort)) is False


def test_search_model_keeps_search_with_tools_and_plain_chat_is_unchanged():
    assert search_flag(ask(tools=WEATHER, chat_type="search")) is True
    assert search_flag(ask()) is True


@pytest.mark.parametrize("chat_type", ["t2i", "image_edit", "t2v"])
def test_single_media_prompt_is_sent_plain(chat_type):
    assert build_prompt(ask("a small red apple on a white table", chat_type=chat_type)) == \
        "a small red apple on a white table"


def test_media_prompt_from_content_parts_and_chat_prompt_stay_rendered():
    parts = ask(chat_type="t2i")
    parts.messages = [{"role": "user", "content": [{"type": "text", "text": "a red apple"}]}]
    assert build_prompt(parts) == "a red apple"
    assert build_prompt(ask("hi")) == "[User]\nhi"
