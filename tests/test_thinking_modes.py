"""Thinking modes end to end: the model suffix (``-thinking``, ``-fast``, ``-nothink``, with and without
``@project``) and the body's ``reasoning_effort`` -> the ``feature_config`` Qwen receives and the mode the request's
timing records. The shapes are those chat.qwen.ai's own page builds (FE 0.3.65: ``thinking_enabled`` only for
Thinking and Auto, ``thinking_format`` only with thinking on, so never with ``-nothink``)."""

from __future__ import annotations

import logging

import pytest

from qwen_proxy.chat_cache import CACHE
from qwen_proxy.payload import feature_config
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server import eventlog
from test_integration_chat import FakeQwen, project_routes, qwen_sse, serve

AUTO = {"thinking_enabled": True, "output_schema": "phase", "research_mode": "normal", "auto_thinking": True,
        "thinking_mode": "Auto", "thinking_format": "summary", "auto_search": True}
THINKING = {**AUTO, "auto_thinking": False, "thinking_mode": "Thinking"}
FAST = {"thinking_enabled": False, "output_schema": "phase", "research_mode": "normal", "auto_thinking": False,
        "thinking_mode": "Fast", "auto_search": True}
OFF = {"thinking_enabled": False, "output_schema": "phase"}
SHAPES = {"Auto": AUTO, "Thinking": THINKING, "Fast": FAST, "off": OFF}

CASES = [
    # (model, body reasoning_effort or None = not sent, chat type, mode sent)
    ("qwen4-max", None, "t2t", "Auto"),
    ("qwen4-max@rt_sp", None, "t2t", "Auto"),
    ("qwen4-max-thinking", None, "t2t", "Thinking"),
    ("qwen4-max-thinking@rt_sp", None, "t2t", "Thinking"),
    ("qwen4-max-fast", None, "t2t", "Fast"),
    ("qwen4-max-fast@rt_sp", None, "t2t", "Fast"),
    ("qwen4-max-nothink", None, "t2t", "off"),
    ("qwen4-max-nothink@rt_sp", None, "t2t", "off"),
    ("qwen4-max-search-fast@rt_sp", None, "search", "Fast"),
    ("qwen4-max-nothink-search", None, "search", "off"),
    ("qwen4-max-thinking-fast", None, "t2t", "Fast"),  # stacked: the outermost wins, as with chat types
    # An explicit reasoning_effort beats the suffix.
    ("qwen4-max-thinking", "none", "t2t", "off"),
    ("qwen4-max-thinking@rt_sp", "low", "t2t", "Fast"),
    ("qwen4-max-nothink@rt_sp", "high", "t2t", "Thinking"),
    ("qwen4-max-fast", "medium", "t2t", "Auto"),
    # The body alone.
    ("qwen4-max", "none", "t2t", "off"),
    ("qwen4-max", "minimal", "t2t", "Fast"),
    ("qwen4-max@rt_sp", "LOW", "t2t", "Fast"),
    ("qwen4-max", "medium", "t2t", "Auto"),
    ("qwen4-max", "high", "t2t", "Thinking"),
]


@pytest.fixture(autouse=True)
def fresh_state(settings):
    settings.project_header = True
    settings.projects_allowed = ("rt_sp",)
    CACHE.clear()
    PROJECTS.clear()
    eventlog.REQUESTS.clear()
    yield
    CACHE.clear()
    PROJECTS.clear()
    eventlog.REQUESTS.clear()


@pytest.fixture
def settings():
    from qwen_proxy.settings import Settings, set_settings

    value = Settings()
    set_settings(value)
    return value


def send(model: str, effort: str | None) -> tuple[FakeQwen, dict]:
    qwen = FakeQwen(qwen_sse("ok", think="hmm"), json_routes=project_routes([]))
    body = {"model": model, "messages": [{"role": "user", "content": "hi"}]}
    if effort is not None:
        body["reasoning_effort"] = effort
    with serve(qwen) as http:
        response = http.post("/v1/chat/completions", json=body)
        assert response.status_code == 200, response.text
        summary = http.get("/ui/api/requests").json()["requests"][0]
    return qwen, summary


@pytest.mark.parametrize(("model", "effort", "chat_type", "mode"), CASES)
def test_model_suffix_and_body_effort_reach_the_payload(model, effort, chat_type, mode):
    qwen, summary = send(model, effort)
    [created] = qwen.called("create_chat")
    assert (created["model"], created["chat_type"]) == ("qwen4-max", chat_type)
    assert created["project_id"] == ("p-new" if "@" in model else None)
    [streamed] = qwen.called("stream")
    message = streamed["payload"]["messages"][0]
    expected = {**SHAPES[mode], **({"auto_search": True} if chat_type == "search" else {})}
    assert message["feature_config"] == expected
    assert message["models"] == ["qwen4-max"] and "thinking_budget" not in message["feature_config"]
    assert summary["timing"]["thinking_mode"] == mode


@pytest.mark.parametrize(("effort", "mode"), [(None, "Auto"), ("none", "off"), ("minimal", "Fast"),
                                               ("low", "Fast"), ("medium", "Auto"), ("high", "Thinking")])
def test_feature_config_per_effort(effort, mode):
    assert feature_config(effort, None) == SHAPES[mode]


@pytest.mark.parametrize(("effort", "mode"), [("low", "Thinking"), ("high", "Fast"), ("medium", "Thinking")])
def test_an_explicit_thinking_mode_gets_the_sites_shape_for_that_mode(effort, mode):
    assert feature_config(effort, mode) == SHAPES[mode]


def test_the_timing_log_line_names_the_mode(caplog):
    caplog.set_level(logging.INFO)
    send("qwen4-max-fast@rt_sp", None)
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("timing ")]
    assert line.endswith(", mode Fast)")


def test_models_list_fast_and_nothink_next_to_thinking():
    qwen = FakeQwen(json_routes=project_routes([]))
    with serve(qwen) as http:
        ids = [m["id"] for m in http.get("/v1/models").json()["data"]]
    for model_id in ("qwen4-max-thinking", "qwen4-max-fast", "qwen4-max-nothink",
                     "qwen4-max-thinking@rt_sp", "qwen4-max-fast@rt_sp", "qwen4-max-nothink@rt_sp"):
        assert model_id in ids
    assert len(ids) == len(set(ids))
