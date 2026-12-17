from __future__ import annotations

import json
import logging

import pytest

from qwen_proxy.mcp import agent as agent_mod
from qwen_proxy.mcp.agent import DENIED, NOT_ALLOWED, Agent, api_base, truncate
from qwen_proxy.mcp.manager import ToolInfo


class FakeManager:
    def __init__(self, tools, results=None):
        self._tools = tools
        self.results = results or {}
        self.calls = []

    def tools(self, *, include_blocked=False):
        return list(self._tools)

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        result = self.results.get(name, f"ran {name}")
        if isinstance(result, Exception):
            raise result
        return result


def tool(name, auto=False):
    server, _, raw = name.partition("__")
    return ToolInfo(name, server, raw, f"{raw} tool", {"type": "object"}, auto)


def call(name, args="{}", cid="call_1"):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}


def reply(content=None, calls=None):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


class FakeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.payloads = []
        self.urls = []

    async def __call__(self, url, payload):
        self.urls.append(url)
        self.payloads.append(json.loads(json.dumps(payload)))
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make(manager, llm, **kw):
    return Agent(manager, base_url=kw.pop("base_url", "http://127.0.0.1:8090"), model="qwen4-max", http=llm, **kw)


def test_api_base_and_truncate():
    assert api_base("http://h:1") == "http://h:1/v1" and api_base("http://h:1/v1/") == "http://h:1/v1"
    assert truncate("abc") == "abc"
    cut = truncate("x" * 25_000)
    assert cut.startswith("x" * 20_000) and cut.endswith("[... truncated: showing 20000 of 25000 characters]")
    assert len(cut) < 20_100


async def test_final_answer_without_tools():
    llm = FakeLLM(reply("hello"))
    events = []
    result = await make(FakeManager([]), llm, on_event=lambda k, d: events.append(k)).run("hi", system="sys")
    assert (result.answer, result.stopped, result.steps, result.calls) == ("hello", "final", 1, [])
    assert llm.urls == ["http://127.0.0.1:8090/v1/chat/completions"]
    payload = llm.payloads[0]
    assert payload["stream"] is False and payload["model"] == "qwen4-max" and "tools" not in payload
    assert payload["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert events == ["llm", "final"]


async def test_empty_answer_is_an_error():
    result = await make(FakeManager([]), FakeLLM(reply("  "))).run("hi")
    assert result.stopped == "error" and "empty" in result.error


async def test_llm_error_stops():
    result = await make(FakeManager([]), FakeLLM(RuntimeError("down"))).run("hi")
    assert (result.stopped, result.error, result.steps) == ("error", "down", 1)
    bad = await make(FakeManager([]), FakeLLM({"nothing": 1})).run("hi")
    assert bad.stopped == "error" and bad.error == "malformed answer"


async def test_auto_tool_runs_and_result_goes_back():
    manager = FakeManager([tool("fs__read", auto=True)], {"fs__read": "y" * 30_000})
    llm = FakeLLM(reply("looking", [call("fs__read", {"p": "a"}, "c1")]), reply("done"))
    events = []
    result = await make(manager, llm, on_event=lambda k, d: events.append((k, d))).run("task")
    assert result.answer == "done" and result.steps == 2 and result.used_servers == {"fs"}
    assert manager.calls == [("fs__read", {"p": "a"})]
    second = llm.payloads[1]["messages"]
    assert second[1]["role"] == "assistant" and second[1]["tool_calls"][0]["id"] == "c1"
    assert second[2]["role"] == "tool" and second[2]["tool_call_id"] == "c1"
    assert "[... truncated: showing 20000 of 30000 characters]" in second[2]["content"]
    assert len(result.calls) == 1 and result.calls[0].startswith('fs__read({"p": "a"}) - auto, ')
    assert [k for k, _ in events] == ["llm", "text", "call", "result", "llm", "final"]
    assert llm.payloads[0]["tools"][0]["function"]["name"] == "fs__read"


async def test_without_approver_only_auto_tools_are_offered_and_others_refused():
    manager = FakeManager([tool("a__safe", auto=True), tool("a__danger"), tool("a__granted")])
    llm = FakeLLM(reply(None, [call("a__danger", cid="c1"), call("a__granted", cid="c2")]), reply("ok"))
    agent = make(manager, llm, allowed=["a__granted"])
    result = await agent.run("t")
    assert [t["function"]["name"] for t in llm.payloads[0]["tools"]] == ["a__safe", "a__granted"]
    tool_msgs = [m for m in llm.payloads[1]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == NOT_ALLOWED
    assert manager.calls == [("a__granted", {})]
    assert "not_allowed" in result.calls[0] and "auto" in result.calls[1]


async def test_allow_all():
    manager = FakeManager([tool("a__x")])
    llm = FakeLLM(reply(None, [call("a__x")]), reply("ok"))
    await make(manager, llm, allow_all=True).run("t")
    assert manager.calls == [("a__x", {})]


async def test_approver_run_deny_always():
    manager = FakeManager([tool("a__x"), tool("a__y")])
    asked = []

    async def approver(info, arguments):
        asked.append(info.name)
        return {"a__x": "always", "a__y": "deny"}[info.name]

    llm = FakeLLM(
        reply(None, [call("a__x", cid="1"), call("a__y", cid="2")]),
        reply(None, [call("a__x", cid="3")]),
        reply("ok"),
    )
    result = await make(manager, llm, approver=approver).run("t")
    assert [t["function"]["name"] for t in llm.payloads[0]["tools"]] == ["a__x", "a__y"]
    assert asked == ["a__x", "a__y"]  # the second a__x is not asked again
    assert manager.calls == [("a__x", {}), ("a__x", {})]
    assert any(m.get("content") == DENIED for m in llm.payloads[1]["messages"])
    assert [c.split(" - ")[1].split(",")[0] for c in result.calls] == ["always", "deny", "always"]
    sync = await make(FakeManager([tool("a__x")]), FakeLLM(reply(None, [call("a__x")]), reply("ok")),
                      approver=lambda i, a: "run").run("t")
    assert "- run," in sync.calls[0]


async def test_bad_arguments_and_unknown_tool():
    manager = FakeManager([tool("a__x", auto=True)])
    llm = FakeLLM(reply(None, [call("a__x", "{not json", "1"), call("a__x", "[1]", "2"), call("zz", "{}", "3")]),
                  reply("ok"))
    result = await make(manager, llm).run("t")
    tool_msgs = [m["content"] for m in llm.payloads[1]["messages"] if m["role"] == "tool"]
    assert "not a valid JSON object" in tool_msgs[0] and "not a valid JSON object" in tool_msgs[1]
    assert "no tool named 'zz'" in tool_msgs[2] and "Available tools: a__x" in tool_msgs[2]
    assert manager.calls == []
    assert [("bad_arguments" in c, "unknown" in c, c.endswith("error")) for c in result.calls] == [
        (True, False, True), (True, False, True), (False, True, True)]


async def test_tool_exception_becomes_error_result():
    manager = FakeManager([tool("a__x", auto=True)], {"a__x": TimeoutError("a__x did not finish within 1 s")})
    llm = FakeLLM(reply(None, [call("a__x")]), reply("ok"))
    result = await make(manager, llm).run("t")
    assert llm.payloads[1]["messages"][-1]["content"] == "Error: a__x did not finish within 1 s"
    assert result.calls[0].endswith(", error")


async def test_max_steps():
    manager = FakeManager([tool("a__x", auto=True)])
    llm = FakeLLM(*[reply(f"step {i}", [call("a__x", cid=str(i))]) for i in range(3)])
    result = await make(manager, llm, max_steps=3).run("t")
    assert (result.stopped, result.steps, len(result.calls), result.answer) == ("max_steps", 3, 3, "step 2")


async def test_long_argument_log_is_cut():
    manager = FakeManager([tool("a__x", auto=True)])
    llm = FakeLLM(reply(None, [call("a__x", {"t": "z" * 500})]), reply("ok"))
    result = await make(manager, llm).run("t")
    inner = result.calls[0].split("(", 1)[1].split(") - ")[0]
    assert len(inner) == 120 and inner.endswith("...")


async def test_warns_once_over_60_tools(caplog):
    manager = FakeManager([tool(f"s__t{i}", auto=True) for i in range(61)])
    with caplog.at_level(logging.WARNING, logger=agent_mod.__name__):
        await make(manager, FakeLLM(reply("ok"))).run("t")
    assert len([r for r in caplog.records if "61 tools" in r.getMessage()]) == 1
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=agent_mod.__name__):
        await make(FakeManager([tool(f"s__t{i}", auto=True) for i in range(60)]), FakeLLM(reply("ok"))).run("t")
    assert not caplog.records


@pytest.mark.parametrize("status,body", [(503, {"error": {"message": "captcha", "code": "captcha_required"}}),
                                         (500, "plain text")])
async def test_request_json_raises_status_errors(status, body, aiohttp_server_factory):
    url = await aiohttp_server_factory(status, body)
    with pytest.raises(agent_mod.HttpStatusError) as info:
        await agent_mod.post_json(url, {"x": 1}, timeout=5)
    assert info.value.status == status
    if isinstance(body, dict):
        assert info.value.message == "captcha" and info.value.code == "captcha_required"


@pytest.fixture
async def aiohttp_server_factory():
    from aiohttp import web

    runners = []

    async def factory(status, body):
        async def handler(request):
            if isinstance(body, dict):
                return web.json_response(body, status=status)
            return web.Response(text=body, status=status)

        app = web.Application()
        app.router.add_post("/x", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        runners.append(runner)
        port = site._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/x"

    yield factory
    for runner in runners:
        await runner.cleanup()
