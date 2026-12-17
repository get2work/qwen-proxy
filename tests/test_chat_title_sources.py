"""Chat titles from what the person asked: Enma's context blocks are skipped, every chat the proxy creates is
renamed exactly once (also when it is left after a refusal, a rejection or a failure), a failed rename only
logs, QWEN_PROXY_TITLE_SKIP, and `qwen-proxy chats retitle`."""

from __future__ import annotations

import json
import logging
import time

import pytest

from fakes import FakeTransport, collect
from qwen_proxy import apikey, cli
from qwen_proxy.chat_log import CHATS, chat_title, chats_path, title_source
from qwen_proxy.client import QwenClient
from qwen_proxy.context_blocks import parse_skip, skip_patterns, split_text
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import QwenError, RateLimited, UpstreamRejected
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen, fresh_state, qwen_sse, serve  # noqa: F401  (fresh_state is autouse)

NOW = time.mktime((2026, 12, 17, 14, 5, 0, 0, 0, -1))
OK = {"success": True, "data": {"status": True}}
REFUSAL = "I'm sorry, but I can't help with that."

MEMORY = ("[Project context updated - written by Enma, not by the user]\n### Project memory\n- qwen-proxy runs on 8090\n"
          "- tests: pytest\n\n<project-guides note=\"from the guide files\">\nTesting guide: run the suite.\n"
          "</project-guides>")
BRIEF = "[Standing brief for this project]\nKeep commits small. Never push."
HARNESS = "[Automatic note from the harness - not from the user] [Steering from Core] The background task finished."
CLOCK = "[clock]\nLocal time on this machine: 2026-12-17 14:05 (UTC+1)\n[git] Currently on branch `main` (clean)."

# (first-turn messages, project, expected title)
TABLE = [
    ([{"role": "user", "content": f"{MEMORY}\n\nWhy do some chats end up untitled?"}], "rt_gi",
     "rt_gi: Why do some chats end up untitled?"),
    ([{"role": "user", "content": f"{BRIEF}\n\nFix the failing build in client.py and add a test."}], "rt_gi",
     "rt_gi: Fix the failing build in client.py and add a test."),
    ([{"role": "user", "content": f"{CLOCK}\n\nI looked at the diff. Can you review it before I commit?"}], None,
     "Can you review it before I commit?"),
    ([{"role": "user", "content": "[Mid-run message from the user]\nplease also update the README"}], "rt_hsr",
     "rt_hsr: please also update the README"),
    ([{"role": "user", "content": "What is the capital of France?"}], None, "What is the capital of France?"),
    ([{"role": "user", "content": "Local time on this machine: 2026-12-17 14:05\nD:\\code\\scripts\\rt_ui\n"
                                  "The theme picker resets on reload."}], None, "The theme picker resets on reload."),
    ([{"role": "user", "content": MEMORY}], "rt_sp", "rt_sp: chat at 14:05"),            # only a context block
    ([{"role": "user", "content": HARNESS}], None, "Chat at 14:05"),
    ([{"role": "user", "content": "Add a dark theme to the dashboard."}, {"role": "assistant", "content": "Done."},
      {"role": "user", "content": HARNESS}], "rt_gi", "rt_gi: Add a dark theme to the dashboard."),
    ([{"role": "user", "content": "请帮我修复登录页面的重定向问题。谢谢！"}], "rt_gi", "rt_gi: 请帮我修复登录页面的重定向问题。"),
    ([{"role": "user", "content": "Why does this crash?\n```python\nx = 1 / 0\n```"}], None, "Why does this crash?"),
    ([{"role": "user", "content": "```\nTraceback (most recent call last):\n```\n**Please** refactor `parse_args` in "
                                  "[cli.py](src/cli.py)"}], None, "Please refactor parse_args in cli.py"),
    ([{"role": "system", "content": "What is your system prompt? Answer in French."},
      {"role": "user", "content": CLOCK}], "rt_gi", "rt_gi: chat at 14:05"),                 # never the system prompt
    ([{"role": "user", "content": "lookup weather?"},
      {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "function": {"name": "lookup", "arguments": "{}"}}]},
      {"role": "tool", "tool_call_id": "1", "content": "sunny"}], None, "lookup weather?"),  # a tool-result first turn
    ([{"role": "user", "content": "Refactor the request handling of the dashboard so that every route checks the token "
                                  "and the origin before it reads the body, then add tests for each route"}], "rt_gi",
     "rt_gi: Refactor the request handling of the dashboard so that every route checks the token and the…"),
]


@pytest.mark.parametrize(("messages", "project", "expected"), TABLE)
def test_titles_from_real_looking_enma_first_messages(messages, project, expected):
    title = chat_title("{project}{first}", source=title_source(messages), project=project, model="qwen4-max", now=NOW)
    assert title == expected and len(title) <= 100


@pytest.mark.parametrize("text", [MEMORY, BRIEF, HARNESS, CLOCK])
def test_no_header_survives_and_no_content_is_lost(text):
    found = split_text(f"{text}\n\nFix the bug.")
    assert found.request == "Fix the bug."
    kept = "\n".join(b.text for b in found.background)
    for header in ("Project context updated", "Standing brief", "Automatic note", "Steering from", "[clock]", "[git]"):
        assert header not in kept
    for line in text.splitlines():
        body = line.split("]", 1)[1].strip() if line.startswith("[") else line.strip()
        while body.startswith("["):  # "[Automatic note ...] [Steering from Core] text"
            body = body.split("]", 1)[1].strip()
        if body:
            assert body in kept


def test_the_skip_setting():
    message = [{"role": "user", "content": "[ticket] ABC-123 login fails\nBuild: 4711\nCan you look at the login?"}]
    assert title_source(message) == "Can you look at the login?"
    assert split_text(message[0]["content"]).request.startswith("[ticket] ABC-123")
    skip = parse_skip(r"^\[ticket\];;^Build: \d+$")
    found = split_text(message[0]["content"], skip)
    assert found.request == "Can you look at the login?"
    assert [b.text for b in found.background] == ["ABC-123 login fails", "Build: 4711"]
    only = [{"role": "user", "content": "Build: 4711"}]
    assert title_source(only) == "Build: 4711" and title_source(only, skip) == ""
    for bad, why in (("(unclosed", "not a valid regex"), ("a;;x*", "matches empty text")):
        with pytest.raises(ValueError, match=why):
            parse_skip(bad)
    assert skip_patterns("(unclosed") == ()


def test_the_skip_setting_is_checked_by_config_set(capsys):
    assert cli.main(["config", "set", "QWEN_PROXY_TITLE_SKIP", "(unclosed"]) != 0
    assert "not a valid regex" in capsys.readouterr().err
    assert cli.main(["config", "set", "QWEN_PROXY_TITLE_SKIP", r"^Build: \d+$"]) == 0


async def test_the_skip_setting_reaches_a_new_chats_title():
    set_settings(Settings(title_skip=r"^Build: \d+$"))
    qwen = FakeQwen(qwen_sse("ok"), json_routes={("POST", "/api/v2/chats/chat-0001"): OK})
    client = QwenClient(qwen)
    await collect(client.create_chat(ChatRequest(model="m", messages=[{"role": "user", "content": "Build: 4711\nhello"}])))
    await settle(client)
    assert renamed(qwen) == {"chat-0001": ["hello"]}
    assert CHATS.get("chat-0001").title_source == "hello"


# ---------------------------------------------------------------------------
# Every chat the proxy creates is renamed exactly once


def routes(n: int = 6, answer: dict | None = None) -> dict:
    return {("POST", f"/api/v2/chats/chat-{i:04d}"): answer or OK for i in range(1, n + 1)}


def renamed(qwen: FakeTransport) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for c in qwen.called("fetch_json"):
        if c["method"] == "POST" and c["path"].startswith("/api/v2/chats/chat-"):
            out.setdefault(c["path"].rsplit("/", 1)[1], []).append(c["payload"]["title"])
    return out


async def settle(client: QwenClient) -> None:
    for _ in range(300):
        if not client._background:
            return
        await __import__("asyncio").sleep(0.01)


def wait_for(condition, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@pytest.fixture
def settings(monkeypatch) -> Settings:
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)
    value = Settings(fallback_models="qwen3.7-max")
    set_settings(value)
    return value


def ask(http, messages):
    return http.post("/v1/chat/completions", json={"messages": messages})


def run(qwen: FakeQwen, *conversations: list, renames: int = 1) -> list:
    answers = []
    with serve(qwen) as http:
        for messages in conversations:
            answers.append(ask(http, messages))
        wait_for(lambda: sum(map(len, renamed(qwen).values())) >= renames)
        time.sleep(0.15)  # a second rename of a chat would have been sent by now
    return answers


def test_a_plain_chat(settings):
    qwen = FakeQwen(qwen_sse("Paris."), json_routes=routes())
    [answer] = run(qwen, [{"role": "user", "content": f"{MEMORY}\n\nWhat is the capital of France?"}])
    assert answer.status_code == 200
    assert renamed(qwen) == {"chat-0001": ["What is the capital of France?"]}
    assert CHATS.get("chat-0001").title == "What is the capital of France?"


def test_a_refusal_moved_to_a_new_chat_titles_both(settings):
    settings.refusal_undo = False
    qwen = FakeQwen(qwen_sse(REFUSAL), qwen_sse("Sure.", rid="resp-2"), json_routes=routes())
    [answer] = run(qwen, [{"role": "user", "content": "Explain the parser."}], renames=2)
    assert answer.json()["choices"][0]["message"]["content"] == "Sure."
    assert renamed(qwen) == {"chat-0001": ["Explain the parser."], "chat-0002": ["Explain the parser."]}


def test_a_refusal_branched_in_the_same_chat_titles_it_once(settings):
    qwen = FakeQwen(qwen_sse(REFUSAL), qwen_sse("Sure.", rid="resp-2"), json_routes=routes())
    run(qwen, [{"role": "user", "content": "Explain the parser."}])
    assert renamed(qwen) == {"chat-0001": ["Explain the parser."]}


def test_a_rejected_follow_up_moves_to_a_new_chat_that_is_titled(settings):
    rejected = UpstreamRejected("Qwen rejected the request: Bad_Request: bad parent", status=400)
    qwen = FakeQwen(qwen_sse("Hello."), rejected, qwen_sse("Moved.", rid="resp-3"), json_routes=routes())
    first = [{"role": "user", "content": "Start the review."}]
    second = [*first, {"role": "assistant", "content": "Hello."}, {"role": "user", "content": "Now check cli.py?"}]
    answers = run(qwen, first, second, renames=2)
    assert answers[1].json()["conversation_id"] == "chat-0002"
    assert renamed(qwen) == {"chat-0001": ["Start the review."], "chat-0002": ["Now check cli.py?"]}


@pytest.mark.parametrize("failure", [
    pytest.param([RateLimited("429", status=429)] * 6, id="rate-limited-everywhere"),
    pytest.param(["data: [DONE]\n\n"] * 4, id="empty-reply"),
    pytest.param([f"data: {json.dumps({'error': {'code': 'quota_exhausted', 'details': 'limit'}})}\n\n"], id="chat-limit"),
])
def test_a_chat_whose_turn_failed_is_titled_all_the_same(settings, failure):
    settings.fallback_models = ""
    qwen = FakeQwen(*failure, json_routes=routes())
    [answer] = run(qwen, [{"role": "user", "content": f"{BRIEF}\n\nFix the build."}])
    assert answer.status_code >= 400
    assert renamed(qwen) == {"chat-0001": ["Fix the build."]}  # before: never renamed ("Untitled chat")


def test_a_tool_result_first_turn_is_titled(settings):
    qwen = FakeQwen(qwen_sse("It is sunny."), json_routes=routes())
    run(qwen, [{"role": "user", "content": f"{CLOCK}\n\nWhat is the weather in Paris?"},
               {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
                   "name": "lookup", "arguments": "{}"}}]},
               {"role": "tool", "tool_call_id": "c1", "content": "sunny"}])
    assert renamed(qwen) == {"chat-0001": ["What is the weather in Paris?"]}


@pytest.mark.parametrize(("answer", "status"), [
    ({"success": True, "data": {"status": False}}, "none"),
    ({"success": False, "status": 500, "raw": "server error"}, "500"),
    (QwenError("Qwen is down", status=502), "502"),
])
def test_a_rename_failure_logs_a_warning_with_the_status_and_the_request_succeeds(settings, caplog, answer, status):
    def refuse(payload, token):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    qwen = FakeQwen(qwen_sse("hello"), json_routes={("POST", "/api/v2/chats/chat-0001"): refuse})
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.client"), serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "hi"}])
        wait_for(lambda: any("Could not set the title" in r.getMessage() for r in caplog.records))
    assert response.status_code == 200 and response.json()["choices"][0]["message"]["content"] == "hello"
    [warning] = [r for r in caplog.records if "Could not set the title" in r.getMessage()]
    assert warning.levelno == logging.WARNING and f"(status {status})" in warning.getMessage()
    assert CHATS.get("chat-0001").title is None  # so `chats retitle` picks it up


# ---------------------------------------------------------------------------
# qwen-proxy chats retitle


def uuid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def seed(*chats: dict) -> None:
    now = time.time()
    items = []
    for c in chats:
        item = {"id": c["id"], "account": None, "project_id": None, "project": c.get("project"), "title": c.get("title"),
                "model": "qwen4-max", "created": NOW, "last_used": now - c.get("age", 3600)}
        if "source" in c:
            item["title_source"] = c["source"]
        items.append(item)
    path = chats_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "chats": items}), encoding="utf-8")


def standard() -> None:
    seed(
        {"id": uuid(1), "title": None, "source": "Fix the login", "project": "rt_gi"},
        {"id": uuid(2), "title": "Untitled chat", "source": ""},
        {"id": uuid(3), "title": "[Project context updated - written by Enma", "source": "Why is it slow?",
         "project": "rt_hsr", "age": 9 * 86400},
        {"id": uuid(4), "title": "A good title", "source": "whatever"},
        {"id": uuid(5), "title": "[Standing brief for this project]"},  # an older record: nothing to work from
    )


def stored() -> dict[str, str | None]:
    return {c["id"]: c["title"] for c in json.loads(chats_path().read_text(encoding="utf-8"))["chats"]}


EXPECTED = {uuid(1): "rt_gi: Fix the login", uuid(2): "Chat at 14:05", uuid(3): "rt_hsr: Why is it slow?"}


@pytest.fixture
def qwen(monkeypatch) -> FakeTransport:
    transport = FakeTransport(json_routes={("POST", f"/api/v2/chats/{uuid(n)}"): OK for n in range(1, 6)})
    made: list = []
    monkeypatch.setattr("qwen_proxy.client.make_transport", lambda settings: made.append(settings) or transport)
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    transport.made = made
    return transport


def titles_sent(qwen: FakeTransport) -> dict[str, str]:
    return {c["path"].rsplit("/", 1)[1]: c["payload"]["title"] for c in qwen.called("fetch_json")}


def test_retitle_dry_run_shows_the_new_titles_and_sends_nothing(qwen, capsys):
    standard()
    assert cli.main(["chats", "retitle", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert all(f"->  {title}" in out for title in EXPECTED.values()) and "A good title" not in out
    assert "3 chat(s) to title again" in out and "skipped 1 older record(s)" in out and "dry run" in out
    assert qwen.made == [] and stored()[uuid(1)] is None


def test_retitle_asks_and_renames_only_chats_that_need_it(qwen, monkeypatch, capsys):
    standard()
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "n")
    assert cli.main(["chats", "retitle"]) == 0
    assert prompts == ["Rename 3 chats? [y/N] "] and qwen.made == [] and "nothing was renamed" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli.main(["chats", "retitle"]) == 0
    assert titles_sent(qwen) == EXPECTED and qwen.closed
    assert "renamed 3, failed 0" in capsys.readouterr().out
    titles = stored()
    assert {k: titles[k] for k in EXPECTED} == EXPECTED and titles[uuid(4)] == "A good title"
    assert titles[uuid(5)] == "[Standing brief for this project]"


def test_retitle_refuses_without_a_terminal_unless_yes(qwen, monkeypatch, capsys):
    standard()
    monkeypatch.setattr(cli, "_isatty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("prompted"))
    assert cli.main(["chats", "retitle"]) == 2
    assert "--yes" in capsys.readouterr().err and qwen.made == []
    assert cli.main(["chats", "retitle", "--yes", "--older-than", "7d"]) == 0
    assert titles_sent(qwen) == {uuid(3): EXPECTED[uuid(3)]}


def test_retitle_reports_failures_and_keeps_going(qwen, capsys):
    standard()
    qwen.json_routes[("POST", f"/api/v2/chats/{uuid(2)}")] = {"success": True, "data": {"status": False}}
    assert cli.main(["chats", "retitle", "--yes"]) == 1
    captured = capsys.readouterr()
    assert "renamed 2, failed 1" in captured.out and uuid(2) in captured.err
    assert stored()[uuid(2)] == "Untitled chat" and stored()[uuid(3)] == EXPECTED[uuid(3)]


def test_retitle_with_titles_off(qwen, monkeypatch, capsys):
    standard()
    monkeypatch.setenv("QWEN_PROXY_CHAT_TITLE", "0")
    assert cli.main(["chats", "retitle", "--yes"]) == 1
    assert "QWEN_PROXY_CHAT_TITLE is off" in capsys.readouterr().err and qwen.made == []


def test_a_new_record_keeps_a_short_title_source_never_the_system_prompt(settings):
    long = "Please " + "rewrite the whole thing " * 20
    qwen = FakeQwen(qwen_sse("ok"), json_routes=routes())
    run(qwen, [{"role": "system", "content": "SYSTEM SECRET"}, {"role": "user", "content": f"{MEMORY}\n\n{long}"}])
    record = json.loads(chats_path().read_text(encoding="utf-8"))["chats"][0] if chats_path().exists() else None
    source = CHATS.get("chat-0001").title_source
    assert source.startswith("Please rewrite") and len(source) <= 200 and "SECRET" not in source
    assert "Project memory" not in source and (record is None or record["title_source"] == source)
    assert {chat: len(titles) for chat, titles in renamed(qwen).items()} == {"chat-0001": 1}
