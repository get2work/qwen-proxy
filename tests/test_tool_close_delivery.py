"""Completed Qwen answers ending in ] </tool> instead of ]}: inspect delivery, never execute calls."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from qwen_proxy import mlx_support
from qwen_proxy.client import QwenClient
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_c_client import sse
from test_direct_object_response import unpack
from test_integration_chat import LOOKUP, FakeQwen, fresh_state, project_routes  # noqa: F401 (fresh_state is autouse)
from test_mlx_repair import answer
from test_tool_envelopes import USE_TOOL

ANALYZE_IMAGE = {"type": "function", "function": {"name": "analyze_image", "parameters": {
    "type": "object", "required": ["path", "question"],
    "properties": {"path": {"type": "string"}, "question": {"type": "string"}},
}}}
PATH = r"C:\Users\example\AppData\Roaming\Enma\attachments\abc\file.png"
IMAGE = {"name": "analyze_image", "arguments": {"path": PATH, "question": "Describe the dots."}}
WRAPPED = {"name": "UseTool", "arguments": IMAGE}
# The screenshot has only two closing braces before the commas, not three.
SHORT = json.dumps(WRAPPED).removesuffix("}")
COLORS = [{"name": "lookup", "arguments": {"q": color}} for color in ("blue", "green", "orange")]
HEAD = '{"tool_calls": ['
PROSE = "I’ll check the dots against the reference colors:"

# Unlike PATH's \f, none of these single backslashes starts a valid JSON escape.
RAW_PATH = (r"C:\Users\Demo\AppData\Roaming\Enma\attachments\3ed637d5-ea4a-471a-b984-af1df4ff7f0e"
            r"\9ac45e4f-7cfb-432a-86f4-dba3b571ab80.png")
RAW_IMAGE = {**IMAGE, "arguments": {**IMAGE["arguments"], "path": RAW_PATH}}
RAW_WRAPPED = {"name": "UseTool", "arguments": RAW_IMAGE}


def raw_batch(path, siblings=2):
    short = SHORT.replace(json.dumps(PATH), '"' + path + '"')
    return HEAD + ", ".join([short, *map(json.dumps, COLORS[:siblings])]) + "] </tool>"


@pytest.fixture(params=[False, True], ids=["json", "stream"])
def check(request, monkeypatch):
    stream = request.param
    set_settings(Settings(port=8112, ui=False, mlx_mode="off", project_header=True, projects_allowed=("rt_hsr",)))
    monkeypatch.setattr(eventlog, "REQUESTS", eventlog.RequestLog())
    suggest = AsyncMock(return_value=None)
    monkeypatch.setattr(mlx_support.MLX, "suggest", suggest)

    async def send(batch, tools, expected, *, status="finished", native=None, prose=PROSE, separator="\n", text=None):
        if text is None:
            text = prose if expected else prose + separator + batch
        last = answer(batch[-4:], status)
        if native is not None:
            last["choices"][0]["delta"]["function_call"] = {
                "name": native["name"], "arguments": json.dumps(native["arguments"]),
            }
            expected = [native, *expected]
        raw = sse(answer(prose + separator, "typing"), answer(batch[:-4], "typing"), last)
        qwen = FakeQwen(raw, json_routes=project_routes([]))
        app = create_app(backend_factory=lambda: QwenClient(qwen))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8112") as http:
            response = await http.post("/v1/chat/completions", json={
                "model": "qwen4-max@rt_hsr", "stream": stream, "tools": tools,
                "messages": [{"role": "user", "content": "Check the dots and the reference colors."}],
            })
        content, calls, finish = unpack(response, stream)
        [created] = qwen.called("create_chat")
        assert (created["model"], created["project_id"]) == ("qwen4-max", "p-new")
        assert len(qwen.called("stream")) == 1
        suggest.assert_not_awaited()
        assert [{"name": c["function"]["name"], "arguments": json.loads(c["function"]["arguments"])}
                for c in calls] == expected
        assert len({c["id"] for c in calls}) == len(expected)
        [summary] = eventlog.REQUESTS.recent()
        assert summary.timing.tool_calls == eventlog.REQUESTS.tool_calls == len(expected)
        assert finish == ("tool_calls" if expected else "stop")
        assert content == text

    return send


@pytest.mark.parametrize("separator", ["\n", "\n\n"], ids=["next-line", "blank-line"])
async def test_screenshot_image_and_sibling_preserve_lead_in(check, separator):
    prose = ("Looking at the screenshot and the crosshair code location, I'll analyze the image and dispatch "
             "the safe frontend agent to improve the crosshair aesthetics:")
    await check("<tool>" + raw_batch(RAW_PATH, siblings=1), [LOOKUP, USE_TOOL], [RAW_WRAPPED, COLORS[0]],
                prose=prose, separator=separator)


@pytest.mark.parametrize("separator", ["\n", "\n\n"], ids=["next-line", "blank-line"])
@pytest.mark.parametrize("prose", [
    "Looking at the agent report, a529 redesigned the crosshair but you're saying it still looks ugly and icons "
    "aren't drawing. Let me check what was actually implemented and what's still broken:",
    "For the missing icons issue, let me investigate the texture loading pipeline more closely. There should be "
    "automatic retry mechanisms for loading textures, but something's preventing certain textures from loading:",
], ids=["agent-report", "missing-icons"])
async def test_screenshot_three_calls_preserve_lead_in(check, separator, prose):
    batch = "<tool>" + HEAD + ", ".join(map(json.dumps, COLORS)) + "] </tool>"
    await check(batch, [LOOKUP], COLORS, prose=prose, separator=separator)


@pytest.mark.parametrize("opener", ["", "<tool>"], ids=["bare", "tagged"])
async def test_three_lookups_once_without_wrapper_residue(check, opener):
    await check(opener + HEAD + ", ".join(map(json.dumps, COLORS)) + "] </tool>", [LOOKUP], COLORS)


@pytest.mark.parametrize("offered,expected", [(USE_TOOL, WRAPPED), (ANALYZE_IMAGE, IMAGE)], ids=["wrapper", "inner"])
@pytest.mark.parametrize("siblings", [0, 1, 2], ids=["empty-slots", "one-sibling", "two-siblings"])
async def test_short_image_wrapper_and_siblings_in_order(check, offered, expected, siblings):
    items = [SHORT] + [json.dumps(c) for c in COLORS[:siblings]] + [""] * (2 - siblings)
    await check(HEAD + ", ".join(items) + "] </tool>", [LOOKUP, offered], [expected, *COLORS[:siblings]])


@pytest.mark.parametrize("offered,expected", [(USE_TOOL, RAW_WRAPPED), (ANALYZE_IMAGE, RAW_IMAGE)], ids=["wrapper", "inner"])
async def test_raw_path_survives_with_both_siblings_in_order(check, offered, expected):
    await check(raw_batch(RAW_PATH), [LOOKUP, offered], [expected, *COLORS[:2]])


@pytest.mark.parametrize("offered", [USE_TOOL, ANALYZE_IMAGE], ids=["wrapper", "inner"])
async def test_ambiguous_path_blocks_both_siblings(check, offered):
    await check(raw_batch(PATH), [LOOKUP, offered], [])


@pytest.mark.parametrize("prose", [
    "Instead of executing the call, I'll just print its JSON:",
    "Let me paste the failed call from the log for reference only:",
    "I'll analyze this JSON for errors:",
])
async def test_displayed_batch_is_delivered_as_text(check, prose):
    await check("<tool>" + raw_batch(RAW_PATH), [LOOKUP, ANALYZE_IMAGE], [], prose=prose)


async def test_finished_lookup_before_a_markdown_note(check):
    note = "**Note:** The closing tag is `</tool>`."
    await check(json.dumps({"tool_calls": COLORS[:1]}) + "\n" + note, [LOOKUP], COLORS[:1],
                prose="", separator="", text=note)


async def test_unfinished_raw_path_batch_stays_text(check):
    await check(raw_batch(RAW_PATH), [LOOKUP, USE_TOOL], [], status="typing")


async def test_native_call_survives_without_repairing_raw_path_batch(check):
    await check(raw_batch(RAW_PATH), [LOOKUP, USE_TOOL], [], native=COLORS[2])


@pytest.mark.parametrize("status,native", [("typing", None), ("finished", COLORS[2])], ids=["typing", "native"])
async def test_cut_close_tag_does_not_deliver_raw_batch_siblings(check, status, native):
    batch = raw_batch(RAW_PATH).removesuffix(">")
    await check(batch, [LOOKUP, USE_TOOL], [], status=status, native=native)


async def test_declared_wrapper_wins_even_when_inner_is_offered(check):
    batch = HEAD + json.dumps(WRAPPED) + ", " + json.dumps(COLORS[0]) + "] </tool>"
    await check(batch, [LOOKUP, USE_TOOL, ANALYZE_IMAGE], [WRAPPED, COLORS[0]])


@pytest.mark.parametrize("batch", [
    '{"tool_calls": </tool>',
    HEAD + SHORT.replace(json.dumps(PATH), '"' + PATH + '"') + ", , ] </tool>",
], ids=["residue-only", "literal-backslashes"])
async def test_unrecoverable_text_does_not_invent_calls_or_path_values(check, batch):
    await check(batch, [LOOKUP, USE_TOOL, ANALYZE_IMAGE], [])
