"""QWEN_PROXY_REASONING: off drops Qwen's thinking from /v1/chat/completions responses."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from fakes import Call, FakeTransport
from qwen_proxy.client import QwenClient
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import SPECS_BY_KEY, Settings, load_settings, set_settings


def qwen_sse(rid: str = "resp-1") -> str:
    summary = {"phase": "thinking_summary", "extra": {"summary_thought": {"content": ["用户想要一个菜单。"]}}}
    chunks = [
        {"response.created": {"response_id": rid, "response_index": 0}},
        {"response_id": rid, "choices": [{"index": 0, "delta": {"phase": "think", "content": "Planning the menu."}}]},
        {"response_id": rid, "choices": [{"index": 0, "delta": summary}]},
        {"response_id": rid, "choices": [{"index": 0, "delta": {"phase": "answer", "content": "Done."}}]},
    ]
    return "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"


class FakeQwen(FakeTransport):
    def __init__(self, count: int):
        super().__init__()
        self.replies = [qwen_sse(f"resp-{n}") for n in range(count)]

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        reply = self.replies.pop(0)
        for i in range(0, len(reply), 9):
            yield reply[i:i + 9]


def post(http: TestClient, stream: bool, text: str = "Add a menu."):
    return http.post("/v1/chat/completions", json={
        "model": "qwen4-max", "stream": stream, "messages": [{"role": "user", "content": text}]})


def deltas(response) -> list[dict]:
    frames = [json.loads(b[6:]) for b in response.text.split("\n\n") if b.startswith("data: {")]
    return [f["choices"][0]["delta"] for f in frames if f.get("choices")]


def serve(count: int) -> TestClient:
    backend = QwenClient(FakeQwen(count))
    return TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090")


@pytest.mark.parametrize("raw, value", [(None, True), ("on", True), ("1", True), ("off", False), ("0", False)])
def test_setting_parses_on_and_off(raw, value, tmp_path):
    environ = {} if raw is None else {"QWEN_PROXY_REASONING": raw}
    assert load_settings(environ=environ, config_path=tmp_path / "none.env").reasoning is value
    assert SPECS_BY_KEY["QWEN_PROXY_REASONING"].default is True


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "non-stream"])
def test_reasoning_on_by_default(stream):
    set_settings(Settings())
    with serve(1) as http:
        response = post(http, stream)
    if stream:
        thinking = "".join(d.get("reasoning_content") or "" for d in deltas(response))
    else:
        thinking = response.json()["choices"][0]["message"]["reasoning_content"]
    assert "Planning the menu." in thinking and "用户想要一个菜单。" in thinking


@pytest.mark.parametrize("stream", [True, False], ids=["stream", "non-stream"])
def test_reasoning_off_sends_only_the_answer(stream):
    set_settings(Settings(reasoning=False))
    with serve(1) as http:
        response = post(http, stream)
    assert response.status_code == 200
    if stream:
        out = deltas(response)
        assert not any("reasoning_content" in d for d in out)
        assert "".join(d.get("content") or "" for d in out) == "Done."
        assert "Planning" not in response.text and "菜单" not in response.text
    else:
        message = response.json()["choices"][0]["message"]
        assert message == {"role": "assistant", "content": "Done.", "reasoning_content": None}


def test_a_live_change_applies_to_the_next_request():
    settings = Settings()
    set_settings(settings)
    with serve(2) as http:
        first = post(http, True, "one")
        settings.reasoning = False  # what the dashboard does with a live setting
        second = post(http, True, "two")
    assert any("reasoning_content" in d for d in deltas(first))
    assert not any("reasoning_content" in d for d in deltas(second))
