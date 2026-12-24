"""The order ``least_used`` and the return on Qwen Code (server/code_moving.py), through create_app; the web chat's:
test_account_order.py."""

from __future__ import annotations

import asyncio
import time

import pytest

from account_fakes import CODE_A, CODE_B, ID_A
from qwen_proxy import rotation, send_log
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import Group
from qwen_proxy.code import router
from qwen_proxy.send_log import SENDS
from qwen_proxy.server.code_moving import CodeMoving
from test_account_order import before
from test_code_moving import (  # noqa: F401  (fixture: codes)
    CODE_C,
    MODES,
    asked,
    by_code,
    codes,
    group,
    left,
    out,
    runtime,
    says,
)
from test_moving import BOTH, ask, fresh, row, talk, use, world  # noqa: F401  (fixtures)
from test_send_log import send


@pytest.fixture(autouse=True)
def patient(monkeypatch):
    monkeypatch.setattr(send_log, "USE_WAIT", 30.0)


@BOTH
@MODES
async def test_a_new_conversation_starts_on_the_least_used_code_account(world, codes, model, stream):  # noqa: F811
    use(code_mode="prefer", rotate_order="least_used")
    for _ in range(3):
        send(SENDS, account=CODE_A, route="code", model="qwen3.8-max")
    before(CODE_B, 9)                                                                 # its web sends say nothing
    codes.two.chat = [says("a1"), says("a2")]
    assert by_code(await ask(world, *talk("q1"), stream=stream, model=model), CODE_B) == "a1" and "moves" not in row()
    for _ in range(9):
        send(SENDS, account=CODE_B, route="code")
    assert by_code(await ask(world, *talk("q1", "a1", "q2"), stream=stream, model=model), CODE_B) == "a2"
    assert asked(codes) == (0, 2, 0) and "moves" not in row()


@BOTH
async def test_a_code_account_that_cannot_be_used_is_not_the_least_used_one(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", rotate_order="least_used")
    group(Group("office", (), (CODE_A, CODE_C), other_projects=True))
    send(SENDS, account=CODE_A, route="code")
    codes.one.chat = [says("one")]
    # "code three" is not linked, so its weekly % is not known: no turn goes there by itself.
    assert by_code(await ask(world, stream=stream), CODE_A) == "one" and asked(codes) == (1, 0, 0) and "moves" not in row()


@BOTH
@MODES
async def test_a_code_conversation_goes_back_when_the_limit_is_over(world, codes, model, stream):  # noqa: F811
    use(code_mode="prefer", rotate_return=True)
    codes.one.chat, codes.two.chat = [out()], [says("a1"), says("a2")]
    await ask(world, *talk("q1"), stream=stream, model=model)
    assert by_code(await ask(world, *talk("q1", "a1", "q2"), stream=stream, model=model), CODE_B) == "a2"
    assert "moves" not in row()                                                       # still at its limit
    runtime("one").route.state.exhausted_until = None
    codes.one.chat = [says("a3"), says("a4")]
    then = talk("q1", "a1", "q2", "a2", "q3")
    assert by_code(await ask(world, *then, stream=stream, model=model), CODE_A) == "a3"
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"], move["route"]) == (CODE_B, CODE_A, "return", "code")
    assert by_code(await ask(world, *then, *talk("x", "a3", "q4")[1:], stream=stream, model=model), CODE_A) == "a4"
    assert "moves" not in row()


@pytest.mark.parametrize("given", [True, False], ids=["its own look", "why_not"])
async def test_the_loop_must_give_returning_its_own_look(world, codes, given, monkeypatch):  # noqa: F811
    """No turn went to the first account for a while, so its weekly % is old. Only the loop's look reads that again."""
    use(code_mode="prefer", rotate_return=True)
    if not given:
        real = rotation.returning
        monkeypatch.setattr(rotation, "returning", lambda rules, everyone, ask, messages, look=None: real(rules, everyone, ask, messages))
    codes.one.chat, codes.two.chat = [out(), says("a2")], [says("a1"), says("a2")]
    await ask(world, *talk("q1"))
    runtime("one").route.state.exhausted_until = None
    usage = RUNTIMES._web[ID_A].usage
    usage.read_at = usage.parts_at["agent"] = time.monotonic() - router.PCT_MAX_AGE - 1

    async def reading(transport, token, *, refresh):
        left(ID_A, 90.0)

    usage.read = reading
    where = CODE_A if given else CODE_B
    assert by_code(await ask(world, *talk("q1", "a1", "q2")), where) == "a2"
    await asyncio.sleep(0.01)
    assert by_code(await ask(world, *talk("q1", "a1", "q2", "a2", "q3")), where) == "OK"


@pytest.mark.parametrize("role", [True, False], ids=["the role is out", "nothing is out"])
@pytest.mark.parametrize("why", ["least_used", "return"])
async def test_in_a_stream_the_web_route_began_the_account_stays(world, codes, why, role, monkeypatch):  # noqa: F811
    """``continues`` as app.code_frames gives it after a stall of the web route."""
    if why == "return":
        use(code_mode="prefer", rotate_return=True)
        codes.one.chat, codes.two.chat = [out()], [says("a1")]
        await ask(world, *talk("q1"))
        runtime("one").route.state.exhausted_until = None
        stays, goes = CODE_B, CODE_A
    else:
        use(code_mode="prefer", rotate_order="least_used")
        for _ in range(3):
            send(SENDS, account=CODE_A, route="code")
        stays, goes = CODE_A, CODE_B
    codes.one.chat, codes.two.chat, take = [says("x")], [says("x")], CodeMoving.take
    monkeypatch.setattr(CodeMoving, "take", lambda self, web=None, *, stalled=False, continues=None: take(
        self, web, stalled=stalled, continues=({"id": "chatcmpl-1"}, role)))
    assert (await ask(world, *(talk("q1", "a1", "q2") if why == "return" else talk("q1")), stream=True)).status_code == 200
    assert row()["account"] == (stays if role else goes)
