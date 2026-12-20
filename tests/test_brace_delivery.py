"""Missing arguments opener: only repair a finished, text-only Qwen answer."""

import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from qwen_proxy import mlx_support, tools
from qwen_proxy.client import QwenClient
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_c_client import content, sse
from test_direct_object_response import unpack
from test_integration_chat import LOOKUP, FakeQwen
from test_mlx_repair import answer

MISSING = '{"tool_calls":[{"name":"lookup","arguments":"q":"blue"}}, , ]'
NORMAL = '{"name":"lookup","arguments":{"q":"green"}}'
BATCH = MISSING.replace(', , ]', ',' + NORMAL + ']}')
NATIVE = {"function_call": {"name": "lookup", "arguments": '{"q":"orange"}'}}


def delta(**fields):
    return {"choices": [{"delta": fields}]}


@pytest.fixture(params=[False, True], ids=["json", "stream"])
def stream(request):
    return request.param


@pytest.fixture(params=["off", "external"])
def check(request, stream, monkeypatch):
    set_settings(Settings(port=8112, ui=False, mlx_mode=request.param))
    monkeypatch.setattr(eventlog, "REQUESTS", eventlog.RequestLog())
    suggest = AsyncMock(return_value=None)
    monkeypatch.setattr(mlx_support.MLX, "suggest", suggest)
    split = Mock(wraps=tools.split_tool_calls)
    monkeypatch.setattr(tools, "split_tool_calls", split)

    async def send(raw, *, text=MISSING, queries=(), error=False):
        qwen = FakeQwen(raw)
        app = create_app(backend_factory=lambda: QwenClient(qwen))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8112") as http:
            response = await http.post("/v1/chat/completions", json={
                "model": "qwen3.8-max", "stream": stream, "conversation_id": "chat-0001", "tools": [LOOKUP],
                "messages": [{"role": "user", "content": "Look up a color."}],
            })
        assert len(qwen.called("stream")) == 1
        suggest.assert_not_awaited()
        if error:
            assert response.status_code == 502 and "interrupted" in response.json()["error"]["message"]
            split.assert_not_called()
        else:
            split.assert_called_once()
            result, calls, finish = unpack(response, stream)
            assert [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls] == [
                ("lookup", {"q": q}) for q in queries
            ]
            assert (result or "") == text
            assert finish == ("tool_calls" if queries else "stop")
        [summary] = eventlog.REQUESTS.recent()
        assert summary.timing.tool_calls == eventlog.REQUESTS.tool_calls == len(queries)

    return send


@pytest.mark.parametrize("raw", [
    sse(answer(MISSING, "typing"), answer()).removesuffix("data: [DONE]\n\n"),
    sse(content(MISSING), {"choices": [{"finish_reason": "stop"}]}),
], ids=["finished", "stop"])
async def test_explicit_completion_repairs_once(check, raw):
    await check(raw, text="", queries=("blue",))


@pytest.mark.parametrize("raw", [
    pytest.param(sse(content(MISSING)), id="done-only"),
    pytest.param(sse(answer(MISSING, "typing")), id="typing"),
    pytest.param(sse(answer(MISSING, "typing")).removesuffix("data: [DONE]\n\n"), id="eof"),
    pytest.param(sse(answer(MISSING, "aborted"), answer()), id="aborted"),
    pytest.param(sse(answer(MISSING, "error")), id="error-status"),
    pytest.param(sse(answer(MISSING), {"choices": [{"finish_reason": "length"}]}), id="length"),
    pytest.param(sse(answer(MISSING), answer(status="typing")), id="resumed"),
    pytest.param(sse(content(MISSING), answer(rid="other")), id="foreign-finish"),
    pytest.param(sse(content(MISSING), delta(phase="thinking_summary", status="finished")), id="other-phase"),
    pytest.param("data: {broken\n\n" + sse(answer(MISSING)), id="skipped"),
    pytest.param(sse(delta(function_call={"arguments": "{"}), answer(MISSING)), id="partial-function"),
    pytest.param(sse(answer(MISSING), delta(tool_calls=[{}])), id="partial-tools"),
    pytest.param(sse(answer(MISSING), delta(role="function", name="lookup")), id="function-result"),
    pytest.param(sse(answer(MISSING), delta(role="tool")), id="tool-result"),
    pytest.param(sse(delta(phase="image_gen", status="typing"), answer(MISSING)), id="media"),
])
async def test_no_repair_on_incomplete_or_mixed_answer(check, raw):
    await check(raw)


async def test_upstream_error_after_finish_never_delivers_calls(check):
    await check(sse(answer(MISSING), {"error": {"message": "interrupted"}}), error=True)


@pytest.mark.parametrize("text", [MISSING, BATCH], ids=["single", "batch"])
async def test_distinct_native_call_survives_without_repairing_text(check, text):
    await check(sse(delta(**NATIVE, phase="answer", content=text, status="finished")), text=text, queries=("orange",))


async def test_finished_batch_repairs_and_delivers_both_calls_in_order(check):
    await check(sse(answer(BATCH)), text="", queries=("blue", "green"))


async def test_unfinished_batch_does_not_deliver_even_a_valid_sibling(check):
    await check(sse(answer(BATCH, "typing")), text=BATCH)


async def test_invalid_sibling_blocks_the_entire_finished_batch(check):
    bad = BATCH.removesuffix(']}') + ',{"name":"unknown","arguments":{"q":"red"}}]}'
    await check(sse(answer(bad)), text=bad)


async def test_ordinary_calls_do_not_require_a_finished_answer(check):
    await check(sse(delta(**NATIVE), content('{"tool_calls":[' + NORMAL + ']}')), text="", queries=("orange", "green"))
