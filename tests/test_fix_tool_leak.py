"""A tool call that leaked into the answer as text (Enma Studio, qwen4-max@rt_sp, 2026-12-17).

Qwen wrote the call after a line of prose on the SAME line. The parser's statement-start
rule took it for a mid-sentence example and left it in the content, with no warning.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, ToolCallsEvent
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import parse_tool_calls, split_tool_calls

COMPLETIONS = "/api/v2/chat/completions"
READ_FILES = [{"type": "function", "function": {"name": "read_files", "description": "Read files.", "parameters": {
    "type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"}}}, "required": ["paths"]}}}]
PATHS = ["rt_sp_src.em", "rt_sp_src/menu/player_menu.em", "rt_sp_src/menu/localization.em",
         "rt_sp_src/features/keys.em", "rt_sp_src/features/visuals.em", "rt_sp_src/features/combat.em"]
EXPECTED = [("read_files", {"paths": PATHS})]
# Copied from the client's screenshot, malformed tail `}}, ]}` included.
LEAKED = ('{"tool_calls": [{"name": "read_files", "arguments": {"paths": ["rt_sp_src.em", "rt_sp_src/menu/player_menu.em", '
          '"rt_sp_src/menu/localization.em", "rt_sp_src/features/keys.em", "rt_sp_src/features/visuals.em", '
          '"rt_sp_src/features/combat.em"]}}, ]}')
PROSE = "I'll first review the relevant source code to grasp the established conventions before making changes."
COLON = PROSE[:-1] + ":"


def build(paths="", args="", call="", items="", wrapper="") -> str:
    """The leaked call with a chosen tail after each closing bracket (``","`` adds a trailing comma there)."""
    listed = ", ".join(json.dumps(p) for p in PATHS)
    return ('{"tool_calls": [{"name": "read_files", "arguments": {"paths": [' + listed + paths + "]" + args + "}"
            + call + "}" + items + "]" + wrapper + "}")


def got(text: str) -> list:
    return [(c.name, c.arguments) for c in parse_tool_calls(text, READ_FILES)]


def test_build_reproduces_the_leaked_text():
    assert build(items=", ") == LEAKED


# Each of these was left in the content before the fix: the call follows prose on the same line.
LEAK_VARIANTS = [
    ("exact, after prose and a space", PROSE + " " + LEAKED),
    ("exact, after a colon", COLON + " " + LEAKED),
    ("exact, glued to the prose", PROSE + LEAKED),
    ("exact, tab before and CRLF after", PROSE + "\t" + LEAKED + "\r\n"),
    ("trailing comma in the paths list", COLON + " " + build(paths=",")),
    ("trailing comma in arguments", COLON + " " + build(args=",")),
    ("trailing comma in the call object", COLON + " " + build(call=",")),
    ("trailing comma in the call list", COLON + " " + build(items=",")),
    ("trailing comma in the wrapper", COLON + " " + build(wrapper=",")),
    ("trailing commas everywhere", COLON + " " + build(",", " ,", ",\n", " , ", ",")),
    ("wrapper spread over lines", COLON + " {\n  \"tool_calls\": [\n    "
     + json.dumps({"name": "read_files", "arguments": {"paths": PATHS}}) + ",\n  ]\n}"),
    ("one-line code fence", COLON + "\n```json " + LEAKED + "```"),
    ("code fence opened after the prose", COLON + " ```json " + LEAKED + " ```"),
    ("followed by a short line", COLON + " " + LEAKED + "\nThen I will edit them."),
]


@pytest.mark.parametrize("text", [v[1] for v in LEAK_VARIANTS], ids=[v[0] for v in LEAK_VARIANTS])
def test_call_after_prose_on_the_same_line_is_a_call(text, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        calls, content = split_tool_calls(text, READ_FILES)
    assert [(c.name, c.arguments) for c in calls] == EXPECTED
    assert "tool_calls" not in content and "read_files" not in content and "```" not in content
    assert content.startswith(PROSE[:40])
    assert not caplog.records


@pytest.mark.parametrize("text", [LEAKED, PROSE + "\n" + LEAKED, PROSE + "\n\n" + LEAKED, "```json\n" + LEAKED + "\n```"],
                         ids=["exact alone", "after a prose line", "after a blank line", "fenced block"])
def test_exact_text_on_its_own_line_still_parses(text):
    # These already parsed before the fix; kept as guards.
    assert got(text) == EXPECTED


def test_list_of_calls_with_trailing_commas():
    item = json.dumps({"name": "read_files", "arguments": {"paths": PATHS}})
    assert got(COLON + " [" + item + ", ]") == EXPECTED
    assert got("[\n  " + item + ",\n]") == EXPECTED


@pytest.mark.parametrize("text", [
    "You could send " + LEAKED + " to read them.",
    "Use `" + LEAKED + "` for that.",
    "Example: " + json.dumps({"name": "read_files", "arguments": {"paths": PATHS}}),
], ids=["wrapper mid-sentence", "wrapper in inline code", "bare object after a colon"])
def test_examples_stay_text_with_a_warning(text, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        calls, content = split_tool_calls(text, READ_FILES)
    assert calls == [] and content == text
    [record] = caplog.records
    assert "mid-sentence" in record.getMessage() and "read_files" in record.getMessage()


# --- the warning for whatever is left


def warnings_for(text: str, caplog) -> list[str]:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        split_tool_calls(text, READ_FILES)
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_unparseable_call_is_logged_with_reason_and_excerpt(caplog):
    broken = '{"tool_calls": [{"name": "read_files", "arguments": {"paths": ["a.em" "b.em"]}}]}'
    [message] = warnings_for(PROSE + "\n" + broken, caplog)
    assert "tool call left in the reply text" in message and "not valid JSON" in message
    assert '"name": "read_files"' in message and len(message) < 400


def test_excerpt_is_redacted(caplog):
    text = 'Send {"tool_calls": [{"name": "read_files", "arguments": {"paths": ["Bearer sekrit123"]}}]} now.'
    [message] = warnings_for(text, caplog)
    assert "sekrit123" not in message and "[redacted]" in message


@pytest.mark.parametrize("text", [
    LEAKED,
    COLON + " " + LEAKED,
    "I will call read_files next, once you confirm.",
    '{"tool_calls": [{"name": "other_tool", "arguments": {}}]} with more words',
], ids=["parsed call", "parsed after prose", "prose naming the tool", "undeclared tool"])
def test_no_warning_when_nothing_of_a_declared_call_is_left(text, caplog):
    assert warnings_for(text, caplog) == []


def test_duplicate_call_is_not_left_in_the_content(caplog):
    bare = json.dumps({"name": "read_files", "arguments": {"paths": PATHS}})
    calls, content = split_tool_calls(PROSE + "\n" + LEAKED + "\n" + bare, READ_FILES)
    assert [(c.name, c.arguments) for c in calls] == EXPECTED and content == PROSE
    assert warnings_for(PROSE + "\n" + LEAKED + "\n" + bare, caplog) == []


def test_prose_guard_reports_its_own_reason_once(caplog):
    [message] = warnings_for(LEAKED + "\n" + "word " * 300, caplog)
    assert "more than 1000 chars of prose" in message


# --- the whole client path: streamed in small pieces, tools held until the end


def qwen_stream(text: str) -> list[str]:
    chunks = [{"response.created": {"response_id": "resp-1", "response_index": 0}}]
    chunks += [{"response_id": "resp-1", "choices": [{"index": 0, "delta": {"phase": "answer", "content": text[i:i + 7]}}]}
               for i in range(0, len(text), 7)]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return [body[i:i + 11] for i in range(0, len(body), 11)]


@pytest.mark.parametrize("text, prose", [(LEAKED, ""), (PROSE + "\n" + LEAKED, PROSE), (COLON + " " + LEAKED, COLON)],
                         ids=["exact alone", "after a prose line", "after prose on the same line"])
async def test_client_streaming_with_tools_returns_the_call(text, prose, caplog):
    transport = FakeTransport(streams={COMPLETIONS: qwen_stream(text)})
    request = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "Add a menu."}], tools=READ_FILES)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.tools"):
        events = await collect(QwenClient(transport).create_chat(request))
    [calls] = [e for e in events if isinstance(e, ToolCallsEvent)]
    assert [(c.name, c.arguments) for c in calls.calls] == EXPECTED
    assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == prose
    assert not caplog.records


def test_server_stream_returns_tool_calls_not_text():
    set_settings(Settings())
    transport = FakeTransport(streams={COMPLETIONS: qwen_stream(COLON + " " + LEAKED)})
    backend = QwenClient(transport)
    with TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090") as http:
        response = http.post("/v1/chat/completions", json={
            "model": "qwen4-max", "stream": True, "tools": READ_FILES,
            "messages": [{"role": "user", "content": "Add a menu."}],
        })
    frames = [json.loads(b[6:]) for b in response.text.split("\n\n") if b.startswith("data: {")]
    deltas = [f["choices"][0]["delta"] for f in frames if f.get("choices")]
    assert "".join(d.get("content") or "" for d in deltas) == COLON
    [call] = [tc for d in deltas for tc in d.get("tool_calls", [])]
    assert call["function"]["name"] == "read_files" and json.loads(call["function"]["arguments"]) == {"paths": PATHS}
    assert frames[-1]["choices"][0]["finish_reason"] == "tool_calls"
