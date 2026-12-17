"""Lane D: tool prompt, injection, history preprocessing and rendering (spec §5, §2.4 step 2)."""

import copy
import json
import re

from qwen_proxy.tools import (
    inject_tools,
    parse_tool_calls,
    preprocess,
    render_history,
    tool_names,
    tool_prompt,
    tool_reminder,
)

TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "Read a file.",
                                      "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "run_shell", "parameters": {"type": "object"}}},
    {"name": "bare_tool"},
    {"type": "function", "function": {"name": "read_file"}},
    {"type": "function", "function": {}},
    "junk",
]


def test_tool_names_order_and_dedupe():
    assert tool_names(TOOLS) == ["read_file", "run_shell", "bare_tool"]
    assert tool_names([]) == []


def test_prompt_is_neutral_english_without_a_call_limit():
    prompt = tool_prompt(TOOLS)
    assert prompt.startswith("Tool interface of this conversation:")
    assert '{"tool_calls": [{"name": "TOOL_NAME", "arguments": {"param": "value"}}]}' in prompt
    assert "[Tool response: NAME (id=...)]" in prompt
    assert "Available tools: read_file, run_shell, bare_tool" in prompt
    assert "- read_file: Read a file." in prompt
    assert not re.search(r"\b(at most|maximum|only one|one call|max\.?)\b", prompt, re.I)
    assert prompt.isascii()
    schemas = json.loads(prompt.split("Parameter schemas (JSON Schema): ", 1)[1])
    assert schemas == {"read_file": TOOLS[0]["function"]["parameters"], "run_shell": {"type": "object"}, "bare_tool": None}


def test_prompt_example_itself_parses():
    example = '{"tool_calls": [{"name": "read_file", "arguments": {"param": "value"}}]}'
    assert parse_tool_calls(example, TOOLS)[0].arguments == {"param": "value"}


def test_reminder():
    assert tool_reminder(TOOLS) == (
        '[Tool format] To call tools (read_file, run_shell, bare_tool), reply with '
        '{"tool_calls": [{"name": "TOOL_NAME", "arguments": {"param": "value"}}]}, '
        "listing one or more calls. Otherwise answer normally."
    )


def test_inject_prepends_to_first_system_message_without_mutating():
    messages = [{"role": "user", "content": "hi"}, {"role": "developer", "content": "Be brief."},
                {"role": "system", "content": "second"}]
    before = copy.deepcopy(messages)
    out = inject_tools(messages, TOOLS)
    assert messages == before
    assert out[1]["role"] == "developer"
    assert out[1]["content"] == tool_prompt(TOOLS) + "\n\nBe brief."
    assert out[2]["content"] == "second" and len(out) == 3


def test_inject_adds_system_message_when_none():
    out = inject_tools([{"role": "user", "content": "hola"}], TOOLS)
    assert out[0] == {"role": "system", "content": tool_prompt(TOOLS)}
    assert out[1] == {"role": "user", "content": "hola"}


def test_inject_flattens_content_parts():
    out = inject_tools([{"role": "system", "content": [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]}], TOOLS)
    assert out[0]["content"] == tool_prompt(TOOLS) + "\n\nA\nB"


def test_inject_without_tools_is_a_copy():
    messages = [{"role": "user", "content": "x"}]
    out = inject_tools(messages, [])
    assert out == messages and out[0] is not messages[0]


def test_preprocess_full_tool_round_trip():
    messages = [
        {"role": "system", "content": "Eres útil."},
        {"role": "user", "content": "Lee a.py"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.py"}'}},
            {"id": "call_2", "type": "function", "function": {"name": "run_shell", "arguments": "not json"}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "print('hola')"},
        {"role": "tool", "tool_call_id": "call_2", "name": "explicit", "content": [{"type": "text", "text": "ok"}]},
        {"role": "developer", "content": "Answer in Spanish."},
        {"role": "assistant", "content": "Listo."},
        {"role": "user", "content": "Gracias"},
    ]
    out = preprocess(messages)
    assert out == [
        {"role": "system", "content": "Eres útil."},
        {"role": "user", "content": "Lee a.py"},
        {"role": "assistant", "content": json.dumps({"tool_calls": [
            {"name": "read_file", "arguments": {"path": "a.py"}},
            {"name": "run_shell", "arguments": "not json"}]}, ensure_ascii=False)},
        {"role": "user", "content": "[Tool response: read_file (id=call_1)]\nprint('hola')"},
        {"role": "user", "content": "[Tool response: explicit (id=call_2)]\nok"},
        {"role": "assistant", "content": "Listo."},
        {"role": "system", "content": "Answer in Spanish."},
        {"role": "user", "content": "Gracias"},
    ]


def test_preprocess_assistant_text_and_calls():
    out = preprocess([{"role": "assistant", "content": "Reading.", "tool_calls": [
        {"id": "c", "function": {"name": "read_file", "arguments": {"path": "x"}}}]}])
    assert out[0]["content"] == 'Reading.\n{"tool_calls": [{"name": "read_file", "arguments": {"path": "x"}}]}'


def test_rendered_history_call_parses_back():
    out = preprocess([{"role": "assistant", "content": None, "tool_calls": [
        {"id": "c", "function": {"name": "read_file", "arguments": '{"path": "x"}'}}]}])
    assert [(c.name, c.arguments) for c in parse_tool_calls(out[0]["content"], TOOLS)] == [("read_file", {"path": "x"})]


def test_preprocess_legacy_function_role_and_call():
    out = preprocess([
        {"role": "assistant", "content": "", "function_call": {"name": "run_shell", "arguments": '{"c": 1}'}},
        {"role": "function", "name": "run_shell", "content": "done"},
        {"role": "tool", "content": "orphan"},
    ])
    assert out[0]["content"] == '{"tool_calls": [{"name": "run_shell", "arguments": {"c": 1}}]}'
    assert out[1]["content"] == "[Tool response: run_shell]\ndone"
    assert out[2]["content"] == "[Tool response: tool]\norphan"


def test_preprocess_trailing_system_and_joined_systems():
    out = preprocess([{"role": "user", "content": "q"}, {"role": "system", "content": "a"},
                      {"role": "system", "content": "b"}, {"role": "system", "content": "  "}])
    assert out == [{"role": "user", "content": "q"}, {"role": "system", "content": "a\nb"}]


def test_preprocess_user_content_parts_and_input():
    messages = [{"role": "user", "content": [{"type": "input_text", "text": "mira"},
                                            {"type": "image_url", "image_url": {"url": "x"}}]}]
    before = copy.deepcopy(messages)
    assert preprocess(messages) == [{"role": "user", "content": "mira"}]
    assert messages == before


def test_render_history():
    text = render_history([
        {"role": "system", "content": "S"},
        {"role": "user", "content": "hola"},
        {"role": "assistant", "content": "¿Qué?"},
        {"role": "assistant", "content": "   "},
        {"role": "tool", "content": "ignored"},
        {"role": "user", "content": [{"type": "text", "text": "más"}]},
    ])
    assert text == "[System]\nS\n\n[User]\nhola\n\n[Assistant]\n¿Qué?\n\n[User]\nmás"


def test_render_single_message_is_still_tagged_and_empty_is_empty():
    assert render_history([{"role": "user", "content": "hi"}]) == "[User]\nhi"
    assert render_history([]) == ""
