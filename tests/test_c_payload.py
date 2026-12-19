"""Lane C: feature_config shapes, the completion/new-chat/TTS bodies and prompt construction."""

from __future__ import annotations

import pytest

from qwen_proxy import tools as tools_mod
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import InvalidRequest
from qwen_proxy.models import FALLBACK_MODELS
from qwen_proxy.payload import build_prompt, completion_payload, feature_config, new_chat_body, tts_payload

TOOL = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}


@pytest.fixture
def fake_tools(monkeypatch):
    """Stand-in for lane D, so these tests check only how payload.py composes it."""
    seen = {}

    def inject_tools(messages, tools):
        seen["injected"] = True
        return [{"role": "system", "content": "TOOLS"}, *messages]

    def preprocess(messages):
        return list(messages)

    def render_history(messages):
        return " | ".join(f"{m['role']}:{m['content']}" for m in messages)

    monkeypatch.setattr(tools_mod, "inject_tools", inject_tools, raising=False)
    monkeypatch.setattr(tools_mod, "preprocess", preprocess, raising=False)
    monkeypatch.setattr(tools_mod, "render_history", render_history, raising=False)
    monkeypatch.setattr(tools_mod, "tool_reminder", lambda tools: "REMIND", raising=False)
    return seen


# -- feature_config ---------------------------------------------------------


def test_effort_none_disables_thinking():
    assert feature_config("none", None) == {"thinking_enabled": False, "output_schema": "phase"}


@pytest.mark.parametrize("effort, mode", [("medium", "Auto"), ("high", "Thinking"), (None, "Auto")])
def test_thinking_shapes(effort, mode):
    assert feature_config(effort, None) == {
        "thinking_enabled": True,
        "output_schema": "phase",
        "research_mode": "normal",
        "auto_thinking": mode == "Auto",
        "thinking_mode": mode,
        "thinking_format": "summary",
        "auto_search": True,
    }


def test_low_is_fast_with_thinking_off_as_the_site_sends_it():
    assert feature_config("low", None) == {
        "thinking_enabled": False,
        "output_schema": "phase",
        "research_mode": "normal",
        "auto_thinking": False,
        "thinking_mode": "Fast",
        "auto_search": True,
    }


def test_explicit_thinking_mode_wins():
    config = feature_config("low", "Thinking")
    assert config["thinking_mode"] == "Thinking" and config["auto_thinking"] is False


def test_effort_is_case_insensitive_and_never_sends_budget():
    assert feature_config("HIGH", None)["thinking_enabled"] is True
    assert all("thinking_budget" not in feature_config(e, None) for e in ("none", "low", "medium", "high"))


def test_unknown_effort_is_rejected():
    with pytest.raises(InvalidRequest):
        feature_config("max", None)


# -- bodies -----------------------------------------------------------------


def test_completion_payload_shape():
    request = ChatRequest(model="qwen4-max", messages=[], chat_type="search", parent_id="p-1",
                          files=[{"id": "f1"}], reasoning_effort="none")
    body = completion_payload(request, chat_id="c-1", prompt="hello", chat_mode="normal")
    assert body["stream"] is True and body["incremental_output"] is True and body["version"] == "2.1"
    assert body["chatId"] == body["chat_id"] == "c-1"
    assert body["parentId"] == "p-1" and body["parent_id"] == "p-1"
    assert body["chat_mode"] == "normal" and body["model"] == "qwen4-max"
    assert "size" not in body
    [message] = body["messages"]
    assert message["role"] == "user" and message["content"] == "hello"
    assert message["id"] is None and message["parentId"] == "p-1" and message["parent_id"] == "p-1"
    assert message["files"] == [{"id": "f1"}]
    assert message["models"] == ["qwen4-max"] and message["model"] == ""
    assert message["chat_type"] == message["sub_chat_type"] == "search"
    assert message["extra"] == {"meta": {"subChatType": "search"}}
    assert message["feature_config"] == {**feature_config("none", None), "auto_search": True}  # a search turn
    assert message["user_action"] == "chat" and len(message["childrenIds"]) == 1
    assert isinstance(message["timestamp"], int) and message["timestamp"] < 10**11  # seconds


def test_completion_payload_without_parent():
    body = completion_payload(ChatRequest(model="m", messages=[]), chat_id="c", prompt="x", chat_mode="guest")
    assert body["parentId"] == "" and body["parent_id"] is None
    assert body["messages"][0]["parentId"] is None


def test_size_only_with_aspect_ratio():
    request = ChatRequest(model="m", messages=[], chat_type="t2i", aspect_ratio="16:9")
    assert completion_payload(request, chat_id="c", prompt="x", chat_mode="normal")["size"] == "16:9"


def test_new_chat_body_carries_project_id():
    body = new_chat_body(model="m", chat_type="t2t", chat_mode="normal", project_id="proj-1")
    assert body["project_id"] == "proj-1" and body["models"] == ["m"] and body["chatId"] == ""
    assert body["chat_type"] == "t2t" and body["chat_mode"] == "normal" and body["timestamp"] > 10**12
    assert new_chat_body(model="m", chat_type="t2t", chat_mode="guest", project_id=None)["project_id"] == ""


def test_tts_payload():
    body = tts_payload("chat-0001", "resp-1")
    assert body["chat_id"] == "chat-0001" and body["timestamp"] > 10**12
    assert body["messages"] == [{"id": "resp-1", "role": "assistant", "sub_chat_type": "tts"}]
    assert "voice" not in body
    assert tts_payload("c", "r", voice="Cherry")["voice"] == "Cherry"


# -- prompt -----------------------------------------------------------------


def test_prompt_without_tools(fake_tools):
    request = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}])
    assert build_prompt(request) == "user:hi"
    assert "injected" not in fake_tools


def test_prompt_with_tools_injects_and_reminds(fake_tools):
    request = ChatRequest(model="m", messages=[{"role": "user", "content": "hi"}], tools=[TOOL])
    assert build_prompt(request) == "system:TOOLS | user:hi\n\nREMIND"


def test_followup_skips_tool_prompt_but_keeps_reminder(fake_tools):
    request = ChatRequest(model="m", messages=[{"role": "user", "content": "more"}], tools=[TOOL],
                          followup=True, conversation_id="c")
    assert build_prompt(request) == "user:more\n\nREMIND"
    assert "injected" not in fake_tools


@pytest.mark.parametrize("style", ["labeled", "user"])
@pytest.mark.parametrize("followup", [False, True])
def test_tool_format_clarification_across_the_web_catalog(style, followup):
    def prompt(model, tools):
        messages = [{"role": "user", "content": "Summarize the garden guide."}]
        return build_prompt(ChatRequest(model=model, messages=messages, tools=tools,
                                        prompt_style=style, followup=followup, conversation_id="c" if followup else None))

    standard = prompt("qwen4-max", [TOOL])
    assert standard.endswith("\n\n" + tools_mod.tool_reminder([TOOL]))
    clarification = (
        ' The JSON starts on a new line and ends the reply. Each call has two fields, "name" and "arguments"; '
        'even a single argument is named inside the "arguments" object.'
    )
    plain = prompt("qwen4-max", None)
    for model in (*FALLBACK_MODELS, " QWEN3.8-FLASH ", "qwen2.5-72b-instruct"):
        for tools in (None, []):
            assert prompt(model, tools) == plain, model
        if model != "qwen4-max":
            assert prompt(model, [TOOL]) == standard + clarification, model


@pytest.mark.parametrize("effort", ["none", "low", "medium", "high"])
@pytest.mark.parametrize("tools", [None, [TOOL]])
def test_search_always_asks_for_auto_search(effort, tools):
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "q"}], chat_type="search",
                          reasoning_effort=effort, tools=tools)
    config = completion_payload(request, chat_id="c", prompt="q", chat_mode="normal")["messages"][0]["feature_config"]
    assert config["auto_search"] is True


def test_plain_chat_without_thinking_still_leaves_auto_search_out():
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "q"}], reasoning_effort="none")
    config = completion_payload(request, chat_id="c", prompt="q", chat_mode="normal")["messages"][0]["feature_config"]
    assert "auto_search" not in config
