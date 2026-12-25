"""Qwen Code turns between the Qwen Code accounts of a group (server/code_moving.py, CodeRoute.attempt): create_app over the
real routes, with one FakeQwenCode (auth and gateway) per Qwen Code account and one fake Qwen per web account (test_moving's
world). Not here: api.qwen.ai with two real logins."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiohttp import web as aioweb

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, browser_account, code_account, configure
from code_fakes import FakeQwenCode, answer_events, json_of, sse_bytes, stream_of
from qwen_proxy import accounts, send_log, waits
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.captcha import block_error
from qwen_proxy.code import router
from qwen_proxy.code.auth import CodeAuth
from qwen_proxy.code.backend import CodeBackend
from qwen_proxy.errors import QuotaExhausted, RateLimited, UpstreamStalled
from qwen_proxy.server import code_moving, moving
from qwen_proxy.settings import Settings, set_settings
from test_accounts_server import weekly
from test_code_empty import empty_raw
from test_file_parts import file_part, fresh  # noqa: F401 (autouse)
from test_integration_chat import frames, qwen_sse
from test_model_limit import soon_ms
from test_moving import BOTH, HI, ID_C, WORK, ask, chat_limit, row, sends, small, talk, use, world  # noqa: F401 (fixture)

CODE_C = "code-cccccccccccc"
IDS = {"one": CODE_A, "two": CODE_B, "three": CODE_C}
MODES = pytest.mark.parametrize("model", ["code/qwen4-max", "qwen4-max"], ids=["code", "prefer"])
BUSY = {"error": {"code": "server_error", "message": "busy"}}


def quota(seconds: float = 3600) -> dict:
    return {"error": {"code": "insufficient_quota", "message": "You've used up your weekly credits.",
                      "quota": {"member_type": "pro", "reset_at": time.time() + seconds}}}


def out(seconds: float = 3600):
    return json_of(quota(seconds), 402)


def slow(seconds: int = 60):
    return json_of({"error": {"code": "rate_limit_exceeded", "message": "slow down"}}, 429, {"Retry-After": str(seconds)})


def says(text: str):
    return stream_of(sse_bytes(answer_events(text)))


def then_out(text: str = "part"):
    """A reply that breaks off with the weekly limit after its first events."""
    return stream_of(sse_bytes([*answer_events(text)[:3], quota()]), pieces=1)


def group(*groups: Group, off: tuple[str, ...] = (), third: str | None = None) -> None:
    configure(*(browser_account(i, label, port) for i, label, port in ((ID_A, "one", 9301), (ID_B, "two", 9302), (ID_C, "three", 9303))),
              code_account(CODE_A, "code one", ID_A, enabled=CODE_A not in off),
              code_account(CODE_B, "code two", ID_B, enabled=CODE_B not in off),
              code_account(CODE_C, "code three", third, enabled=CODE_C not in off),
              groups=groups or (Group("office", (ID_A, ID_B), (CODE_A, CODE_B), other_projects=True),))


def runtime(name: str):
    return RUNTIMES._code[IDS[name]]


def left(account_id: str, percent: float) -> None:
    weekly(RUNTIMES._web[account_id].usage, percent)


@pytest.fixture
async def codes(world, monkeypatch):  # noqa: F811
    """"code one" and "code two" (linked to the web accounts) and "code three" (not linked), each on a server of its own."""
    use(code_mode="prefer")
    group()
    it = SimpleNamespace(who={})
    for config in accounts.load().code:
        name = config.label.removeprefix("code ")
        fake = FakeQwenCode()
        await fake.start()
        mine = RUNTIMES.choose(config.id).code
        auth = CodeAuth(base=fake.url(), path=config.path, hint=mine.route.auth.hint, seen=mine._seen)
        fake.log_in(auth)
        mine.route.auth, mine.route.backend = auth, CodeBackend(auth, base=fake.url() + "/compatible-mode/v1")
        it.who[name] = f"{name}@example.com"

        async def userinfo(request, record, name=name):
            if it.who[name] is None:
                return aioweb.json_response({"error": "server_error"}, status=503)
            return aioweb.json_response({"sub": "u", "member_type": "pro", "email": it.who[name]})

        fake._userinfo = userinfo
        setattr(it, name, fake)
    for account_id in (ID_A, ID_B):
        left(account_id, 80.0)
    yield it
    await RUNTIMES.close()
    for name in IDS:
        await getattr(it, name).close()


def asked(codes) -> tuple[int, int, int]:
    return tuple(len(getattr(codes, name).chat_bodies) for name in IDS)


def chunks(reply) -> list:
    """The events of a stream; the gateway's have no space after ``data:``."""
    return frames(reply.text.replace("data:{", "data: {"))


def said(reply) -> str:
    """The text of a good reply, stream or not: one role, one end."""
    assert reply.status_code == 200, reply.text
    if not reply.headers["content-type"].startswith("text/event-stream"):
        return reply.json()["choices"][0]["message"]["content"] or ""
    found = chunks(reply)
    assert found.count("[DONE]") == 1 and found[-1] == "[DONE]" and not any("error" in c for c in found[:-1]), reply.text
    deltas = [c["choices"][0]["delta"] for c in found[:-1] if c.get("choices")]
    assert sum("role" in d for d in deltas) == 1
    return "".join(d.get("content") or "" for d in deltas)


def error(reply) -> dict:
    return next(c["error"] for c in chunks(reply)[:-1] if "error" in c) if reply.status_code == 200 else reply.json()["error"]


def by_code(reply, account_id: str) -> str:
    text = said(reply)
    assert (reply.headers["X-Qwen-Backend"], reply.headers["X-Qwen-Account"]) == ("code", account_id)
    return text


# -- a limit moves the turn ----------------------------------------------------------------------------


@BOTH
@MODES
async def test_a_weekly_limit_is_answered_by_the_next_account_with_the_same_model(world, codes, model, stream, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    codes.one.chat, codes.two.chat = [out()], [says("from two"), says("again")]
    history = talk("first", "answer", "second")
    reply = await ask(world, *history, stream=stream, model=model)
    assert by_code(reply, CODE_B) == "from two" and reply.headers["X-Qwen-Model"] == "qwen4-max"
    assert asked(codes) == (1, 1, 0) and world.a.sent == world.b.sent == world.default.calls == []
    [first], [second] = codes.one.chat_bodies, codes.two.chat_bodies
    assert first == second and second["model"] == "qwen4-max" and "first" in json.dumps(second["messages"])
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"], move["route"]) == (CODE_A, CODE_B, "code_quota", "code")
    assert (row()["account"], row()["backend"], row()["tokens"]["prompt"]) == (CODE_B, "code", 5)
    assert row()["timing"]["attempts"] == 2
    assert sends("account, route, kind, outcome") == [(CODE_A, "code", "turn", "insufficient_quota"), (CODE_B, "code", "move", "ok")]
    assert runtime("one").route.state.exhausted() and not runtime("two").route.state.exhausted()
    assert (await world.http.get("/health")).json()["rotation"]["by_event"] == {"code_quota": 1}
    said_in_log = " ".join(r.getMessage() for r in caplog.records)
    assert "goes from account code one" in said_in_log and "@" not in said_in_log and "SECRET" not in said_in_log
    # Known now: no request to it any more.
    assert by_code(await ask(world, *talk("other"), stream=stream, model=model), CODE_B) == "again"
    assert asked(codes) == (1, 2, 0) and row()["moves"][0]["event"] == "code_quota"
    assert sends("account, kind")[2:] == [(CODE_B, "turn")]


@BOTH
@MODES
async def test_a_conversation_stays_on_its_new_account(world, codes, model, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = [out()], [says("a1"), says("a2")]
    await ask(world, *talk("q1"), stream=stream, model=model)
    runtime("one").route.state.clear()                                              # the first account works again
    assert by_code(await ask(world, *talk("q1", "a1", "q2"), stream=stream, model=model), CODE_B) == "a2"
    assert "moves" not in row()
    codes.one.chat = [says("new")]
    assert by_code(await ask(world, *talk("new talk"), stream=stream, model=model), CODE_A) == "new"


@BOTH
@MODES
async def test_a_rate_limit_moves_only_when_it_is_asked_for(world, codes, model, stream):  # noqa: F811
    codes.one.chat, world.a.replies = [slow(), slow()], [qwen_sse("web")]
    reply = await ask(world, stream=stream, model=model)
    assert asked(codes) == (1, 0, 0) and "moves" not in row()
    if model == "qwen4-max":
        assert said(reply) == "web" and "X-Qwen-Backend" not in reply.headers
    else:
        assert reply.status_code == 429 and error(reply)["code"] == "rate_limit_exceeded"
    runtime("one").route.state.clear()
    use(code_mode="prefer", rotate_on="code_rate")
    codes.one.chat = [slow()]
    for _ in range(2):
        by_code(await ask(world, stream=stream, model=model), CODE_B)
        assert row()["moves"][0]["event"] == "code_rate"
    assert asked(codes) == (2, 2, 0)


@BOTH
async def test_the_reserve_is_a_limit_while_the_setting_is_on_and_never_for_a_code_id(world, codes, stream):  # noqa: F811
    left(ID_A, 15.0)
    assert by_code(await ask(world, stream=stream), CODE_B) == "OK"
    assert asked(codes) == (0, 1, 0) and row()["moves"][0]["event"] == "code_reserve"
    by_code(await ask(world, *talk("x"), stream=stream, model="code/qwen4-max"), CODE_A)
    use(code_mode="prefer", rotate_reserve=False)
    world.a.replies = [qwen_sse("web")]
    assert said(await ask(world, *talk("y"), stream=stream)) == "web" and asked(codes) == (1, 1, 0)
    assert "at or below the 20% reserve" in row()["backend_reason"]
    use(code_mode="prefer")
    left(ID_B, 20.0)                                                                # nobody's reserve is used
    world.a.replies = [qwen_sse("web")]
    assert said(await ask(world, *talk("z"), stream=stream)) == "web" and asked(codes) == (1, 1, 0)


@BOTH
async def test_another_account_at_its_reserve_is_passed_over_with_the_setting_off_too(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", rotate_reserve=False)
    group(Group("office", (ID_A, ID_B, ID_C), (CODE_A, CODE_B, CODE_C), other_projects=True), third=ID_C)
    RUNTIMES.choose("three")
    left(ID_B, 10.0), left(ID_C, 80.0)
    codes.one.chat = [out()]
    assert by_code(await ask(world, stream=stream), CODE_C) == "OK" and asked(codes) == (1, 0, 1)


@BOTH
async def test_an_account_whose_weekly_percent_is_unknown_is_not_used_by_itself(world, codes, stream):  # noqa: F811
    group(Group("office", (ID_A, ID_B), (CODE_C, CODE_B), other_projects=True))      # "three" has no web account to say it
    assert by_code(await ask(world, stream=stream), CODE_B) == "OK" and asked(codes) == (0, 1, 0)
    by_code(await ask(world, *talk("x"), stream=stream, model="code/qwen4-max"), CODE_C)


async def test_an_account_at_its_reserve_is_read_again_without_starting_a_browser(world, codes):  # noqa: F811
    left(ID_A, 10.0)
    usage = RUNTIMES._web[ID_A].usage
    usage.read_at = usage.parts_at["agent"] = time.monotonic() - router.USAGE_MAX_AGE - 1
    read = []

    async def reading(transport, token, *, refresh):
        read.append(transport)

    usage.read = reading
    by_code(await ask(world), CODE_B)
    await asyncio.sleep(0.01)
    assert read == [world.a]
    group(Group("office", (ID_C,), (CODE_A, CODE_B), other_projects=True))
    RUNTIMES._web[ID_A]._client = None                                              # its Chrome is not in use
    by_code(await ask(world, *talk("x")), CODE_B)
    await asyncio.sleep(0.01)
    assert read == [world.a]


# -- after the first event -----------------------------------------------------------------------------


@MODES
async def test_a_limit_after_the_first_streamed_event_does_not_move(world, codes, model):  # noqa: F811
    codes.one.chat = [then_out()]
    reply = await ask(world, stream=True, model=model)
    assert "part" in reply.text and error(reply)["code"] == "insufficient_quota"
    assert asked(codes) == (1, 0, 0) and world.a.sent == [] and "moves" not in row()
    by_code(await ask(world, *talk("next"), stream=True, model=model), CODE_B)
    assert asked(codes) == (1, 1, 0)


@MODES
async def test_a_reply_that_is_not_streamed_reached_nobody_and_moves(world, codes, model):  # noqa: F811
    codes.one.chat, codes.two.chat = [then_out()], [says("whole")]
    assert by_code(await ask(world, model=model), CODE_B) == "whole"


async def test_a_limit_met_when_an_empty_reply_is_asked_again_goes_to_the_web_in_the_same_stream(world, codes):  # noqa: F811
    codes.one.chat, world.a.replies = [stream_of(empty_raw()), out()], [qwen_sse("web")]
    assert "web" in (await ask(world, stream=True)).text
    assert asked(codes) == (2, 0, 0) and len(world.a.sent) == 1


# -- every account is out --------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("first_back", ["one", "two"])
async def test_a_code_id_gets_one_429_with_the_earliest_time(world, codes, first_back, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = ([out(400)], [out(7000)]) if first_back == "one" else ([out(7000)], [out(400)])
    for _ in range(2):                                                              # found now, then known
        reply = await ask(world, stream=stream, model="code/qwen4-max")
        assert reply.status_code == 429 and error(reply)["code"] == "insufficient_quota"
        assert 380 <= int(reply.headers["Retry-After"]) <= 401
        assert "code one until" in reply.text and "code two until" in reply.text and "@" not in reply.text
        assert asked(codes) == (1, 1, 0) and world.a.calls == world.b.calls == []
        assert row()["account"] == CODE_A                                           # told on the first one, whoever was last


@BOTH
async def test_prefer_goes_on_to_the_web_accounts_which_still_move(world, codes, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = [out()], [out()]
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("web b")]
    reply = await ask(world, stream=stream)
    assert said(reply) == "web b" and "X-Qwen-Backend" not in reply.headers
    assert asked(codes) == (1, 1, 0) and world.a.models == world.b.models == ["qwen4-max"]
    assert [(m["from"], m["to"]) for m in row()["moves"]] == [(CODE_A, CODE_B), (ID_A, ID_B)]
    assert (row()["account"], row()["backend"]) == (ID_B, "web") and "no Qwen Code account of group office" in row()["backend_reason"]
    assert runtime("one").route.state.fallbacks + runtime("two").route.state.fallbacks == 1
    world.b.replies = [qwen_sse("again")]
    assert said(await ask(world, *talk("x"), stream=stream)) == "again" and asked(codes) == (1, 1, 0)


@BOTH
async def test_the_web_route_has_its_eight_sends_after_qwen_code(world, codes, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = [out()], [out()]
    use(code_mode="prefer", fallback_models="qwen3.8-max,qwen3.7-max,qwen3.6-max,qwen3.5-max")
    for account_id in (ID_A, ID_B):
        RUNTIMES._web[account_id]._client.retry_delay = 0
    limit = RateLimited("slow down", status=429)
    world.a.replies, world.b.replies = [limit] * 20, [limit] * 20
    assert (await ask(world, stream=stream)).status_code == 429
    assert len(world.a.sent) + len(world.b.sent) == 8 and asked(codes) == (1, 1, 0)


@BOTH
@pytest.mark.parametrize("first_back", ["code", "web"])
@pytest.mark.parametrize("webs", [1, 2])
async def test_with_both_lists_out_the_answer_has_the_earliest_time_of_both(world, codes, webs, first_back, stream):  # noqa: F811
    group(Group("office", (ID_A, ID_B)[:webs], (CODE_A, CODE_B), other_projects=True))
    code, late = (300, 5000) if first_back == "code" else (9000, 600)
    codes.one.chat, codes.two.chat = [out(9000)], [out(code)]
    world.a.replies, world.b.replies = [chat_limit(soon_ms(late))] * 2, [chat_limit(soon_ms(late + 500))]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429, reply.text
    assert error(reply)["code"] == ("insufficient_quota" if first_back == "code" else "quota_exhausted")
    assert 0 <= min(code, late) - int(reply.headers["Retry-After"]) <= 70
    assert "code one (Qwen Code) until" in reply.text and "code two (Qwen Code) until" in reply.text
    assert "one until" in reply.text or (webs, first_back) == (1, "web")              # its own error is the answer
    assert ("two until" in reply.text) == (webs == 2)
    assert row()["account"] == ID_A


@BOTH
async def test_a_group_without_a_web_account_says_when_qwen_code_is_back(world, codes, stream):  # noqa: F811
    group(Group("office", (), (CODE_A, CODE_B), other_projects=True))
    codes.one.chat, codes.two.chat = [out(7000)], [out(400)]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401
    assert world.default.calls == []


@BOTH
@MODES
async def test_a_failure_that_is_no_limit_does_not_move(world, codes, model, stream):  # noqa: F811
    codes.one.chat, world.a.replies = [json_of(BUSY, 503)], [qwen_sse("web")]
    reply = await ask(world, stream=stream, model=model)
    assert asked(codes) == (1, 0, 0) and "moves" not in row()
    if model == "qwen4-max":
        assert said(reply) == "web" and runtime("one").route.state.fallbacks == 1
        assert "Qwen Code failed before output" in row()["backend_reason"]
    else:
        assert reply.status_code == 502 and world.a.sent == []


# -- QWEN_CODE_MODE=fallback --------------------------------------------------------------------------------


@pytest.fixture
def blocks_move(monkeypatch):
    use(code_mode="fallback", rotate_on="chat_limit,block,code_quota")


@BOTH
async def test_fallback_needs_every_web_account_of_the_group_to_be_down(world, codes, blocks_move, stream):  # noqa: F811
    world.b.replies = [qwen_sse("web b")]
    RUNTIMES._web[ID_A].captcha.block(300, "300")
    assert said(await ask(world, stream=stream)) == "web b" and asked(codes) == (0, 0, 0)
    RUNTIMES._web[ID_B].captcha.block(300, "300")
    codes.one.chat = [out()]
    assert by_code(await ask(world, *talk("x"), stream=stream), CODE_B) == "OK"
    assert "web route down" in row()["backend_reason"]
    codes.two.chat = [out()]

    async def refuses(*args, **kwargs):                                             # as BrowserTransport does during a block
        raise block_error(RUNTIMES._web[ID_A].captcha)
        yield

    world.a.stream = refuses
    reply = await ask(world, *talk("y"), stream=stream)                             # nobody is left: the block ends first
    assert (reply.status_code, error(reply)["code"]) == (429, "insufficient_quota"), reply.text
    assert 0 < int(reply.headers["Retry-After"]) <= 300
    assert asked(codes) == (1, 2, 0) and world.a.sent == []


@BOTH
async def test_fallback_looks_at_the_web_account_of_the_turn_not_at_the_one_linked_to_qwen_code(world, codes, stream):  # noqa: F811
    use(code_mode="fallback")
    group(Group("office", (ID_B, ID_A), (CODE_A, CODE_B), other_projects=True))
    RUNTIMES._web[ID_A].captcha.block(300, "300")                                   # linked to "code one", the first
    world.b.replies = [qwen_sse("web b")]
    assert said(await ask(world, stream=stream)) == "web b" and asked(codes) == (0, 0, 0)
    assert "web route of the group is up" in row()["backend_reason"]
    RUNTIMES._web[ID_A].captcha.unblock()
    RUNTIMES._web[ID_B].captcha.block(300, "300")
    # The rules keep the turn on the blocked account (a block is not in QWEN_PROXY_ROTATE_ON), so for it the web is down.
    assert by_code(await ask(world, *talk("x"), stream=stream), CODE_A) == "OK"


@BOTH
@pytest.mark.parametrize("why", ["chat limit", "no model"])
async def test_fallback_when_the_other_web_account_cannot_take_the_turn(world, codes, blocks_move, why, stream):  # noqa: F811
    """It would wait at the captcha or block, although Qwen Code is free."""
    RUNTIMES._web[ID_A].captcha.block(300, "300")
    if why == "chat limit":
        RUNTIMES._web[ID_B].usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))
    else:
        RUNTIMES._web[ID_B].live.remember([{"id": "qwen3.8-max", "name": "x", "info": {}}])
    assert by_code(await ask(world, stream=stream), CODE_A) == "OK"
    assert world.a.sent == world.b.sent == []
    RUNTIMES._web[ID_A].captcha.unblock()
    RUNTIMES._web[ID_A].usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))
    RUNTIMES._web[ID_B].captcha.block(300, "300")                                   # the turn's own is only at a limit: as ever
    assert (await ask(world, *talk("x"), stream=stream)).status_code != 200 and asked(codes) == (1, 0, 0)


# -- the order and the way back -----------------------------------------------------------------------------


async def test_the_least_used_account_starts_new_conversations_only(world, codes, monkeypatch):  # noqa: F811
    use(code_mode="prefer", rotate_order="least_used")
    counts, seen = {CODE_A: 5, CODE_B: 2}, []

    async def recent(ids, route, model):
        seen.append((ids, route, model))
        return counts

    monkeypatch.setattr(send_log, "recent_sends", recent, raising=False)
    codes.two.chat = [says("a1")]
    by_code(await ask(world, *talk("q1"), model="code/qwen4-max"), CODE_B)
    assert seen == [([CODE_A, CODE_B], "code", "qwen4-max")] and "moves" not in row()
    counts[CODE_B] = 9
    by_code(await ask(world, *talk("q1", "a1", "q2"), model="code/qwen4-max"), CODE_B)
    by_code(await ask(world, *talk("new"), model="code/qwen4-max"), CODE_A)
    counts.clear()
    monkeypatch.setattr(send_log, "recent_sends", lambda *a: asyncio.sleep(0), raising=False)  # not known: the group's order
    by_code(await ask(world, *talk("newer"), model="code/qwen4-max"), CODE_A)


async def test_with_return_on_a_conversation_goes_back_once_the_first_account_works(world, codes):  # noqa: F811
    use(code_mode="prefer", rotate_return=True)
    codes.one.chat, codes.two.chat = [out(), says("back")], [says("a1"), says("a2")]
    by_code(await ask(world, *talk("q1")), CODE_B)
    by_code(await ask(world, *talk("q1", "a1", "q2")), CODE_B)
    assert asked(codes) == (1, 2, 0)                                                # no try while its limit is known
    runtime("one").route.state.clear()
    assert by_code(await ask(world, *talk("q1", "a1", "q2", "a2", "q3")), CODE_A) == "back"
    assert [(m["from"], m["to"], m["event"]) for m in row()["moves"]] == [(CODE_B, CODE_A, "return")]


async def test_a_conversation_does_not_go_back_between_a_tool_call_and_its_result(world, codes):  # noqa: F811
    use(code_mode="prefer", rotate_return=True)
    codes.one.chat, codes.two.chat = [out()], [says("a1"), says("a2")]
    by_code(await ask(world, *talk("q1")), CODE_B)
    runtime("one").route.state.clear()                                              # the first account works again
    call = {"role": "assistant", "content": "calling", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]}
    result = {"role": "tool", "tool_call_id": "c1", "content": "found"}
    assert by_code(await ask(world, *talk("q1", "a1", "q2"), call, result), CODE_B) == "a2"
    assert asked(codes) == (1, 2, 0)


@pytest.mark.parametrize("weekly_left", [90.0, 10.0], ids=["free", "at its reserve"])
async def test_the_way_back_reads_a_weekly_percent_that_is_too_old(world, codes, weekly_left):  # noqa: F811
    """Nothing else reads it while the conversation is elsewhere."""
    use(code_mode="prefer", rotate_return=True)
    codes.one.chat = [out()]
    by_code(await ask(world, *talk("q1")), CODE_B)
    runtime("one").route.state.clear()
    usage, reads = RUNTIMES._web[ID_A].usage, []
    usage.read_at = usage.parts_at["agent"] = time.monotonic() - router.PCT_MAX_AGE - 1

    async def reading(transport, token, *, refresh):
        reads.append(1)
        left(ID_A, weekly_left)

    usage.read = reading
    assert (await ask(world, *talk("q1", "OK", "q2"))).status_code == 200            # it can be read in time for this one
    await asyncio.sleep(0.01)
    by_code(await ask(world, *talk("q1", "OK", "q2", "OK", "q3")), CODE_A if weekly_left > 20 else CODE_B)
    assert len(reads) == 1
    if weekly_left <= 20:
        assert asked(codes) == (1, 3, 0) and "moves" not in row()                   # it looked at "code one", and sent nothing


# -- while a turn waits --------------------------------------------------------------------------------------


@pytest.mark.parametrize("edit", ["taken out", "off", "group gone"])
async def test_nothing_goes_to_an_account_that_left_the_group_meanwhile(world, codes, edit):  # noqa: F811
    async def last(request, body):
        if edit == "taken out":
            group(Group("office", (ID_A, ID_B), (CODE_A,), other_projects=True))
        elif edit == "off":
            group(off=(CODE_B,))
        else:
            group(Group("other", (ID_A, ID_B), (CODE_A, CODE_B), other_projects=True))
        return await out(400)(request, body)

    codes.one.chat = [last]
    reply = await ask(world, model="code/qwen4-max")
    assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401 and asked(codes) == (1, 0, 0)
    assert "code two is disabled" in reply.text


async def test_the_first_account_switched_off_while_its_login_is_checked_gets_nothing(world, codes, monkeypatch):  # noqa: F811
    real = runtime("one").confirm

    async def confirm():
        await real()
        group(off=(CODE_A,))

    monkeypatch.setattr(runtime("one"), "confirm", confirm)
    by_code(await ask(world, model="code/qwen4-max"), CODE_B)
    assert asked(codes) == (0, 1, 0)


@BOTH
@MODES
async def test_after_the_deadline_no_other_account_is_asked(world, codes, model, stream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(waits, "STREAM" if stream else "WHOLE", 0.0)
    codes.one.chat, world.a.replies = [out(400), out(400)], [qwen_sse("web")]
    reply = await ask(world, stream=stream, model=model)
    assert asked(codes) == (1, 0, 0)
    assert said(reply) == "web" if model == "qwen4-max" else reply.status_code == 429


async def test_the_time_qwen_code_takes_to_answer_is_no_wait(world, codes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(waits, "WHOLE", 1.0)
    monkeypatch.setattr(code_moving, "LEAST_SECONDS", 60.0)                          # the login check of "code two", on a busy PC

    async def late(request, body):
        await asyncio.sleep(1.2)
        return await out()(request, body)

    codes.one.chat = [late]
    by_code(await ask(world, model="code/qwen4-max"), CODE_B)


async def test_a_login_check_that_hangs_does_not_hold_the_turn(world, codes, monkeypatch):  # noqa: F811
    monkeypatch.setattr(code_moving, "LEAST_SECONDS", 0.05)
    monkeypatch.setattr(waits, "WHOLE", 0.0)
    monkeypatch.setattr(runtime("one"), "confirm", lambda: asyncio.sleep(30))
    by_code(await asyncio.wait_for(ask(world, model="code/qwen4-max"), 10), CODE_B)
    assert row()["moves"][0]["event"] == "unverified"


# -- how much the web account gets --------------------------------------------------------------------------


@BOTH
async def test_a_conversation_from_qwen_code_must_fit_the_first_web_account_too(world, codes, stream, monkeypatch):  # noqa: F811
    small(world, monkeypatch, 4000)                                                 # account two
    group(Group("office", (ID_B, ID_A), (CODE_A, CODE_B), other_projects=True))
    long = talk("word " * 1000, "a1", "q2")
    codes.one.chat, codes.two.chat = [out(400)], [out(7000)]
    reply = await ask(world, *long, stream=stream)
    assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401, reply.text
    assert "two cannot take a conversation this long" in reply.text and world.b.sent == world.a.sent == []
    for name in IDS:
        runtime(name).route.state.clear()
    codes.one.chat = [json_of(BUSY, 503)]
    assert (await ask(world, *long, stream=stream)).status_code == 400              # no time to name
    codes.one.chat, world.b.replies = [out()], [qwen_sse("short")]
    codes.two.chat = [out()]
    assert said(await ask(world, *talk("short"), stream=stream)) == "short"


@BOTH
async def test_a_conversation_the_web_account_has_in_a_chat_is_not_measured(world, codes, stream, monkeypatch):  # noqa: F811
    """The system prompt is in that chat, and the size of a chat does not count it."""
    use(code_mode="off")
    group(Group("office", (ID_B, ID_A), (CODE_A, CODE_B), other_projects=True))
    world.b.replies = [qwen_sse("a1", rid="b1"), qwen_sse("a2", rid="b2")]
    system = {"role": "system", "content": "word " * 1000}
    await ask(world, system, *talk("q1"), stream=stream)
    small(world, monkeypatch, 4000)
    moving.HOMES.clear()                                                            # as when rotation was turned on just now
    use(code_mode="prefer")
    codes.one.chat, codes.two.chat = [out()], [out()]
    assert said(await ask(world, system, *talk("q1", "a1", "q2"), stream=stream)) == "a2"
    assert world.b.sent[1]["chat_id"] == world.b.sent[0]["chat_id"]
    moving.HOMES.clear()
    RUNTIMES._web[ID_B].cache.clear()                                               # now it would be a new chat with all of it
    assert (await ask(world, system, *talk("q1", "a1", "q2"), stream=stream)).status_code == 429 and len(world.b.sent) == 2


# -- an account that cannot be used ------------------------------------------------------------------------


async def spoil(codes, name: str, why: str) -> None:
    if why == "signed out":
        await runtime(name).route.auth.logout()
    elif why == "unverified":
        codes.who[name] = None
    elif why == "someone else":
        accounts.check_login(runtime(name).config, f"before-{name}@example.com")
    else:                                                                           # the gateway does not take its token
        getattr(codes, name).access.clear()
        getattr(codes, name).refresh_ok.clear()
        accounts.check_login(runtime(name).config, codes.who[name])


UNUSABLE = pytest.mark.parametrize("why", ["signed out", "unverified", "someone else"])


@BOTH
@MODES
@UNUSABLE
async def test_an_account_that_cannot_be_used_is_passed_over_with_one_warning(world, codes, why, model, stream, caplog):  # noqa: F811
    await spoil(codes, "one", why)
    for n in range(2):
        by_code(await ask(world, *talk(f"t{n}"), stream=stream, model=model), CODE_B)
    assert asked(codes) == (0, 2, 0)
    event = {"signed out": "signed_out", "unverified": "unverified", "someone else": "wrong_login"}[why]
    assert row()["moves"][0]["event"] == event
    warned = [r.getMessage() for r in caplog.records if "pass it over" in r.getMessage()]
    assert len(warned) == 1 and f"accounts login {CODE_A}" in warned[0] and "@" not in warned[0]


@BOTH
@MODES
async def test_a_login_the_gateway_refuses_is_passed_over(world, codes, model, stream):  # noqa: F811
    await runtime("one").confirm()
    await spoil(codes, "one", "refused")
    by_code(await ask(world, stream=stream, model=model), CODE_B)
    assert codes.one.chat_bodies == [] and row()["moves"][0]["event"] == "signed_out"


@BOTH
@UNUSABLE
async def test_with_no_usable_account_a_code_id_says_why_and_prefer_uses_the_web(world, codes, why, stream):  # noqa: F811
    await spoil(codes, "one", why), await spoil(codes, "two", why)
    reply = await ask(world, stream=stream, model="code/qwen4-max")
    assert reply.status_code == {"signed out": 401, "unverified": 502, "someone else": 409}[why], reply.text
    assert "@" not in reply.text and "Retry-After" not in reply.headers
    world.a.replies = [qwen_sse("web")]
    assert said(await ask(world, stream=stream)) == "web" and asked(codes) == (0, 0, 0)


async def test_a_limit_is_told_when_the_other_account_cannot_be_used(world, codes):  # noqa: F811
    await spoil(codes, "two", "signed out")
    codes.one.chat = [out(400)]
    reply = await ask(world, model="code/qwen4-max")
    assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401
    assert "code two is not logged in" in reply.text


@BOTH
async def test_one_account_alone_works_as_without_a_group(world, codes, stream):  # noqa: F811
    group(off=(CODE_B,))
    codes.who["one"] = None
    reply = await ask(world, stream=stream, model="code/qwen4-max")                 # not verified, as ever
    assert said(reply) == "OK" and "X-Qwen-Account" not in reply.headers and "moves" not in row()
    codes.who["one"], runtime("one")._retry_at = "one@example.com", 0.0
    codes.one.chat = [out(), out()]
    for n in (2, 3):
        assert (await ask(world, stream=stream, model="code/qwen4-max")).status_code == 429
        assert asked(codes) == (n, 0, 0)
    world.a.replies = [qwen_sse("web")]
    assert said(await ask(world, stream=stream)) == "web" and asked(codes) == (3, 0, 0)


# -- a group with one Qwen Code account -------------------------------------------------------------------------


def one_code(*webs: str, account: str = CODE_A) -> None:
    group(Group("office", webs, (account,), other_projects=True))


@BOTH
async def test_one_account_of_each_kind_answers_as_with_rotation_off(world, codes, stream):  # noqa: F811
    answers, limit = [], chat_limit(soon_ms(5000))
    for rotate in (False, True):
        use(code_mode="prefer", rotate=rotate)
        one_code(ID_A)
        runtime("one").route.state.clear()
        RUNTIMES._web[ID_A].usage.clear()
        left(ID_A, 80.0)
        codes.one.chat, world.a.replies = [out(400)], [limit]
        reply = await ask(world, stream=stream)
        assert reply.status_code == 429 and 4900 <= int(reply.headers["Retry-After"]) <= 5070
        answers.append((error(reply), row()["backend_reason"], row()["account"], "X-Qwen-Account" in reply.headers))
    assert answers[0] == answers[1] and answers[0][0]["code"] == "quota_exhausted"


@BOTH
@pytest.mark.parametrize("webs", [(ID_A,), (ID_A, ID_B)], ids=["one", "two"])
async def test_what_is_wrong_with_the_only_code_account_is_still_a_warning(world, codes, webs, stream, caplog):  # noqa: F811
    one_code(*webs)
    await spoil(codes, "one", "someone else")
    world.a.replies = [qwen_sse("web")]
    assert said(await ask(world, stream=stream)) == "web" and asked(codes) == (0, 0, 0)
    [warned] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and r.name == "qwen_proxy.server"]
    assert "not used" in warned and f"accounts login {CODE_A}" in warned


@BOTH
async def test_one_code_account_next_to_web_accounts_that_move(world, codes, stream):  # noqa: F811
    one_code(ID_A, ID_B)
    codes.one.chat = [out(400)]
    world.a.replies, world.b.replies = [chat_limit(soon_ms(5000))], [qwen_sse("web b"), chat_limit(soon_ms(6000))]
    reply = await ask(world, stream=stream)
    assert said(reply) == "web b" and [m["from"] for m in row()["moves"]] == [ID_A]
    reply = await ask(world, *talk("x"), stream=stream)                             # now all three are out
    assert reply.status_code == 429 and error(reply)["code"] == "insufficient_quota"
    assert 380 <= int(reply.headers["Retry-After"]) <= 401
    assert all(f"{name} until" in reply.text for name in ("code one (Qwen Code)", "one", "two"))
    runtime("one").route.state.exhausted_until = time.time() + 9000
    reply = await ask(world, *talk("y"), stream=stream)
    assert error(reply)["code"] == "quota_exhausted" and 4800 <= int(reply.headers["Retry-After"]) <= 5070
    assert asked(codes) == (1, 0, 0) and len(world.b.sent) == 2


@BOTH
async def test_the_reserve_of_one_code_account_ends_with_its_week(world, codes, stream):  # noqa: F811
    one_code(ID_A, ID_B)
    left(ID_A, 15.0)
    RUNTIMES._web[ID_A].usage.parts["agent"]["resets_at"] = datetime.fromtimestamp(time.time() + 500, timezone.utc).isoformat()
    for account_id in (ID_A, ID_B):
        RUNTIMES._web[account_id].usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 5000))
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429 and 480 <= int(reply.headers["Retry-After"]) <= 501 and asked(codes) == (0, 0, 0)


@BOTH
@pytest.mark.parametrize("changes", [{}, {"rotate": False}, {"rotate": True}], ids=["not set", "off", "on"])
async def test_one_code_account_without_a_web_account_says_when_it_is_back(world, codes, changes, stream):  # noqa: F811
    """Whatever the setting: nothing moves here, and a 400 that asks for the web chat would tell clients not to try again."""
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer", **changes))
    one_code()
    codes.one.chat = [out(400)]
    for _ in range(2):
        reply = await ask(world, stream=stream)
        assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401
        assert error(reply)["code"] == "insufficient_quota"
    assert asked(codes) == (1, 0, 0) and world.default.calls == []
    runtime("one").route.state.clear()
    codes.one.chat = [slow(60)]
    reply = await ask(world, stream=stream)
    assert error(reply)["code"] == "rate_limit_exceeded" and 50 <= int(reply.headers["Retry-After"]) <= 61


@BOTH
async def test_with_rotation_off_two_code_accounts_without_a_web_account_are_as_before(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", rotate=False)
    group(Group("office", (), (CODE_A, CODE_B), other_projects=True))
    codes.one.chat = [out(400)]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 400 and "has no browser account" in reply.text and asked(codes) == (1, 0, 0)


@BOTH
@pytest.mark.parametrize("changes", [{}, {"rotate": False}], ids=["not set", "off"])
async def test_a_group_whose_browser_account_is_off_still_says_so(world, codes, changes, stream):  # noqa: F811
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer", **changes))
    configure(browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302, enabled=False), code_account(CODE_A, "code one", ID_A),
              groups=(Group("office", (ID_B,), (CODE_A,), other_projects=True),))
    codes.one.chat = [out(400)]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 403 and "is disabled" in reply.text and asked(codes) == (1, 0, 0)


@BOTH
@pytest.mark.parametrize("accounts_there", [(CODE_A,), (CODE_A, CODE_B)], ids=["one", "two"])
async def test_fallback_without_a_web_account_goes_by_the_login_of_the_code_account(world, codes, accounts_there, stream):  # noqa: F811
    use(code_mode="fallback")
    group(Group("office", (), accounts_there, other_projects=True))
    assert (await ask(world, stream=stream)).status_code == 400 and asked(codes) == (0, 0, 0)
    RUNTIMES._web[ID_A].captcha.block(300, "300")
    assert said(await ask(world, *talk("x"), stream=stream)) == "OK" and asked(codes) == (1, 0, 0)


@BOTH
async def test_fallback_with_one_code_account_looks_at_the_groups_web_accounts(world, codes, stream):  # noqa: F811
    use(code_mode="fallback")
    one_code(ID_B, ID_A)                                                            # "code one" is linked to ID_A
    RUNTIMES._web[ID_A].captcha.block(300, "300")
    world.b.replies = [qwen_sse("web b")]
    assert said(await ask(world, stream=stream)) == "web b" and asked(codes) == (0, 0, 0)
    RUNTIMES._web[ID_A].captcha.unblock()
    RUNTIMES._web[ID_B].captcha.block(300, "300")
    reply = await ask(world, *talk("x"), stream=stream)
    assert said(reply) == "OK" and reply.headers["X-Qwen-Backend"] == "code" and asked(codes) == (1, 0, 0)


@BOTH
async def test_fallback_does_not_promise_qwen_code_while_the_web_is_up(world, codes, stream):  # noqa: F811
    """At the web's limits ``fallback`` does not use Qwen Code, so its time is none for this turn."""
    use(code_mode="fallback")
    one_code(ID_A, ID_B)
    runtime("one").route.state.exhausted_until = time.time() + 300
    for account_id in (ID_A, ID_B):
        RUNTIMES._web[account_id].usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 5000))
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429 and int(reply.headers["Retry-After"]) >= 4900 and "Qwen Code" not in reply.text


# -- the project ----------------------------------------------------------------------------------------------


@BOTH
@MODES
async def test_every_account_gets_the_same_instruction_and_it_is_read_once(world, codes, model, stream):  # noqa: F811
    group(Group("office", (ID_A, ID_B), (CODE_A, CODE_B, CODE_C), other_projects=True))
    world.a.project("work", instruction="Speak Latin.", files=2)
    world.b.project("work", instruction="Speak Greek.")
    codes.one.chat, codes.two.chat, world.a.replies = [out()], [out()], [qwen_sse("web")]
    reply = await ask(world, stream=stream, model=model, headers=WORK)
    if model == "qwen4-max":                                                        # no weekly % for "three": the web goes on
        assert said(reply) == "web" and asked(codes) == (1, 1, 0)
        return
    assert by_code(reply, CODE_C) == "OK"
    for name in IDS:
        [sent] = getattr(codes, name).chat_bodies
        assert json.dumps(sent["messages"]).count("Speak Latin.") == 1 and "Greek" not in json.dumps(sent)
    assert len([c for c in world.a.calls if c.args.get("path") == "/api/v2/projects/a-work"]) == 1
    assert row()["project"] == "work" and "without" not in row()["backend_reason"]


@BOTH
async def test_the_instruction_read_last_is_used_while_the_web_account_is_blocked(world, codes, stream):  # noqa: F811
    world.a.project("work", instruction="Speak Latin.")
    codes.one.chat = [says("x"), out()]
    await ask(world, headers=WORK, stream=stream)
    use(code_mode="fallback")
    RUNTIMES._web[ID_A].captcha.block(300, "300")
    calls = len(world.a.calls)
    by_code(await ask(world, *talk("x"), headers=WORK, stream=stream), CODE_B)
    assert "Speak Latin." in json.dumps(codes.two.chat_bodies) and len(world.a.calls) == calls


@BOTH
async def test_an_instruction_that_cannot_be_read_is_said_and_asked_for_once(world, codes, stream, caplog):  # noqa: F811
    codes.one.chat = [out()]
    asked_for = []

    async def broken(path, *args, **kwargs):
        asked_for.append(path)
        raise RateLimited("not now", status=429)

    world.a.fetch_json = broken
    by_code(await ask(world, headers=WORK, stream=stream), CODE_B)
    assert "without the project's instruction: the web route failed" in row()["backend_reason"]
    assert asked_for.count("/api/v2/projects/") == 1
    assert len([r for r in caplog.records if "goes without its project's instruction" in r.getMessage()]) == 1


@BOTH
async def test_a_refused_project_is_refused_whichever_account(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", project_header=False)
    codes.one.chat = [out()]
    await ask(world, stream=stream)
    reply = await ask(world, stream=stream, model="code/qwen4-max@nosuch")
    assert reply.status_code == 400 and error(reply)["code"] == "project_routing_disabled", reply.text


async def test_a_refused_project_ends_the_turn_and_is_no_move(world, codes):  # noqa: F811
    """"code one" is known to be out, so the project is asked for on the way to "code two": nothing goes there."""
    codes.one.chat = [out()]
    by_code(await ask(world, model="code/qwen4-max"), CODE_B)
    moves = (await world.http.get("/health")).json()["rotation"]["moves"]
    reply = await ask(world, *talk("x"), model="code/qwen4-max", headers={"X-Qwen-Project": "nosuch"})
    assert reply.status_code == 400 and error(reply)["code"] == "project_not_found", reply.text
    assert asked(codes) == (1, 1, 0) and "moves" not in row() and row()["account"] == CODE_A
    assert (await world.http.get("/health")).json()["rotation"]["moves"] == moves == 1


# -- what never moves ------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("how", ["off", "account", "no group", "event off"])
async def test_what_stays_on_its_account(world, codes, how, stream):  # noqa: F811
    headers = {}
    if how == "off":
        use(code_mode="prefer", rotate=False)
    elif how == "account":
        headers = {"X-Qwen-Account": "code one"}
    elif how == "no group":
        group(Group("office", (ID_A, ID_B), (CODE_A, CODE_B), projects=("work",)))
        world.default.up = False
    else:
        use(code_mode="prefer", rotate_on="chat_limit")
    codes.one.chat = [out(), out()]
    reply = await ask(world, stream=stream, model="code/qwen4-max", headers=headers)
    assert reply.status_code == (401 if how == "no group" else 429), reply.text
    assert asked(codes) == (int(how != "no group"), 0, 0) and "moves" not in row()


@BOTH
async def test_what_qwen_code_cannot_take_stays_on_the_web_whatever_the_limits(world, codes, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = [out()], [out()]
    picture = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    for _ in range(2):
        world.a.replies = [qwen_sse("web")]
        assert said(await ask(world, picture, stream=stream)) == "web"
        assert "images" in row()["backend_reason"]
        reply = await ask(world, {"role": "user", "content": [file_part()]}, stream=stream, model="code/qwen4-max")
        assert reply.status_code == 400 and "cannot go to Qwen Code" in reply.text
        before = asked(codes)
        await ask(world, stream=stream, model="code/qwen4-max")                     # the second time both are known to be out
        assert before in ((0, 0, 0), (1, 1, 0))


# -- after a stall of the web route ---------------------------------------------------------------------------


@BOTH
async def test_a_turn_the_web_route_stalled_on_is_taken_by_the_next_account_and_none_is_asked_twice(world, codes, stream):  # noqa: F811
    codes.one.chat, codes.two.chat = [json_of(BUSY, 503), says("never")], [says("rescued")]
    world.a.replies = [UpstreamStalled("no output"), UpstreamStalled("no output")]
    reply = await ask(world, stream=stream)
    assert said(reply) == "rescued" and asked(codes) == (1, 1, 0) and world.b.sent == []
    codes.one.chat, codes.two.chat = [json_of(BUSY, 503)], [out()]
    world.a.replies = [UpstreamStalled("no output"), UpstreamStalled("no output")]
    reply = await ask(world, *talk("x"), stream=stream)
    assert error(reply)["code"] == "upstream_timeout" and asked(codes) == (2, 2, 0), reply.text


@BOTH
async def test_an_account_that_cannot_be_used_is_not_used_when_it_is_the_only_one_left_after_a_stall(world, codes, stream):  # noqa: F811
    await spoil(codes, "two", "someone else")
    codes.one.chat, world.a.replies = [json_of(BUSY, 503)], [UpstreamStalled("no output"), UpstreamStalled("no output")]
    reply = await ask(world, stream=stream)
    assert error(reply)["code"] == "upstream_timeout" and asked(codes) == (1, 0, 0), reply.text


# -- many turns at once, and what is shared -----------------------------------------------------------------------


async def test_a_crowd_asks_each_account_once_per_turn_and_then_nobody(world, codes):  # noqa: F811
    group(Group("office", (ID_A,), (CODE_A, CODE_B, CODE_C), other_projects=True))
    for name in IDS:
        getattr(codes, name).chat = [out()] * 50
    replies = await asyncio.gather(*(ask(world, *talk(f"t{n}"), model="code/qwen4-max") for n in range(12)))
    assert {r.status_code for r in replies} == {429} and all(n <= 12 for n in asked(codes))
    before = asked(codes)
    replies = await asyncio.gather(*(ask(world, *talk(f"u{n}"), model="code/qwen4-max") for n in range(12)))
    assert {r.status_code for r in replies} == {429} and asked(codes) == before


async def test_an_account_whose_limit_another_turn_met_meanwhile_gets_no_request(world, codes, monkeypatch):  # noqa: F811
    real = runtime("one").confirm

    async def confirm():
        await real()
        runtime("one").route.state.exhausted_until = time.time() + 600

    monkeypatch.setattr(runtime("one"), "confirm", confirm)
    for model in ("qwen4-max", "code/qwen4-max"):
        by_code(await ask(world, model=model), CODE_B)
    assert codes.one.chat_bodies == []


async def test_the_prompt_cache_is_switched_off_for_the_account_that_refused_it_alone(world, codes):  # noqa: F811
    refused = {"error": {"code": "bad", "message": "cache_control is not allowed"}}
    codes.one.chat = [json_of(refused, 400), says("x"), out()]
    system = {"role": "system", "content": "Be brief."}
    await ask(world, system, HI, model="code/qwen4-max")
    assert [("cache_control" in json.dumps(b)) for b in codes.one.chat_bodies] == [True, False]
    by_code(await ask(world, system, *talk("next"), model="code/qwen4-max"), CODE_B)
    assert "cache_control" not in json.dumps(codes.one.chat_bodies[-1]) and "cache_control" in json.dumps(codes.two.chat_bodies)


async def test_the_default_account_is_one_of_a_group_too(world, codes, monkeypatch):  # noqa: F811
    fake = FakeQwenCode()
    await fake.start()
    default = fake.route()
    fake.log_in(default.auth)
    monkeypatch.setattr(router, "CODE", default)
    try:
        group(Group("office", (ID_A, ID_B), (DEFAULT, CODE_B), other_projects=True))
        fake.chat = [says("default"), out()]
        assert by_code(await ask(world, model="code/qwen4-max"), DEFAULT) == "default"
        by_code(await ask(world, *talk("x"), model="code/qwen4-max"), CODE_B)
        assert row()["moves"][0]["from"] == DEFAULT and len(fake.chat_bodies) == 2
    finally:
        await default.close()
        await fake.close()


async def test_why_a_turn_was_not_served_is_said(world, codes):  # noqa: F811
    route, body = runtime("one").route, {"model": "qwen4-max", "messages": [HI]}
    await runtime("one").confirm()
    codes.one.chat = [out()]
    found = await route.attempt(body)
    assert isinstance(found, router.Unserved) and found.event == "code_quota" and found.error is not None
    known = await route.attempt(body)
    assert (known.event, known.error) == ("code_quota", None) and len(codes.one.chat_bodies) == 1
    route.state.clear()
    route.state.cooldown_until = time.time() + 60
    assert route.decide(body).event == "code_rate"
    route.state.clear()
    left(ID_A, 5.0)
    assert route.decide(body).event == "code_reserve"
    assert route.decide({**body, "chat_type": "search"}).event is None
    assert await route.serve(body) is None                                          # as before, for one account
