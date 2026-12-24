"""What meets in one server or in one request when turns move (QWEN_PROXY_ROTATE): two groups at the same time, the order with a
closed Chrome, a client that leaves at each kind of wait, and one request that meets all of it. test_handoff.py's world, one fake
Qwen per account, with test_code_moving.py's Qwen Code accounts."""

from __future__ import annotations

import asyncio
import time

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B
from fakes import Call
from qwen_proxy import fallback, waits
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.breaker import BREAKER
from qwen_proxy.errors import RateLimited, TransportError
from qwen_proxy.rollover import SUMMARY_LABEL
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import moving, shared
from test_code_moving import IDS, asked, codes, out, runtime  # noqa: F401 (fixture: codes)
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_handoff import ASK, NEWEST, limited, past, text_of, world  # noqa: F401 (fixture: world)
from test_integration_chat import qwen_sse
from test_moving import BOTH, ID_C, ask, error, group, row, said, talk, use, web
from test_moving_start import until
from test_send_log import send

LONG = [*past(7), NEWEST]
ACME = {"X-Qwen-Project": "acme"}
WEB = (ID_A, ID_B, ID_C)


def asking(world, *messages, **more) -> asyncio.Future:  # noqa: F811
    return asyncio.ensure_future(ask(world, *messages, **more))


def held(qwen):
    """The next messages to ``qwen`` are answered once the returned event is set."""
    go, real = asyncio.Event(), qwen.stream

    async def stream(path, payload, *, token=None):
        async for chunk in real(path, payload, token=token):
            await go.wait()
            yield chunk

    qwen.stream = stream
    return go


# -- two groups ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def two(world):  # noqa: F811
    """"office" (one, two) with the project acme, and "lab" (three, the default account) with everything else."""
    use(projects_allowed=("acme",), rotate_captcha="wait")
    group(world, Group("office", (ID_A, ID_B), projects=("acme",)), Group("lab", (ID_C, DEFAULT), other_projects=True))
    world.a.project("acme"), world.b.project("acme")
    return world


@BOTH
@pytest.mark.parametrize("what", ["captcha", "scout", "start", "limit"])
async def test_what_holds_the_turns_of_one_group_changes_nothing_in_the_other(two, what, stream):
    go = None
    if what == "captcha":
        web(ID_A).captcha.begin(60)
    else:
        two.a.chat_out = True
    if what == "scout":
        go = held(two.b)
    elif what == "start":
        two.b.up, two.b.start_gate = False, (go := asyncio.Event())
    elif what == "limit":
        two.b.chat_out = True
    office = [asking(two, *talk(f"office {n}"), headers=ACME, stream=stream) for n in range(3)]
    if what == "limit":
        assert {r.status_code for r in await asyncio.gather(*office)} == {429}
    else:
        state = {"captcha": "captchas", "scout": "scouts", "start": "starting"}[what]
        await until(lambda: shared.health()[state] and shared.health()[state][0]["waiting"] == 3 - (what == "scout"))

    # the lab's turns: answered, and moved at its own limit, by a scout and a start of their own
    began = time.monotonic()
    assert said(await ask(two, *talk("lab"), stream=stream)) == "c-1" and "moves" not in row()
    two.c.chat_out, two.default.up = True, False
    labs = await asyncio.gather(*(ask(two, *talk(f"lab {n}"), stream=stream) for n in range(3)))
    assert sorted(said(r) for r in labs) == ["default-1", "default-2", "default-3"] and two.default.starts == 1
    assert [(m["from"], m["to"]) for m in row()["moves"]] == [(ID_C, DEFAULT)] and time.monotonic() - began < 30
    assert not BREAKER.open and not web(ID_C).captcha.pending

    if what != "limit":
        assert not any(t.done() for t in office)
        web(ID_A).captcha.end("solved") if go is None else go.set()
        replies = [said(r) for r in await asyncio.gather(*office)]
        assert sorted(replies) == [f"{'a' if go is None else 'b'}-{n}" for n in (1, 2, 3)]
    assert all("office" in text_of(p) for p in (*two.a.sent, *two.b.sent))            # and nobody got the other group's turns
    assert all("lab" in text_of(p) for p in (*two.c.sent, *two.default.sent))


# -- the order, with a closed Chrome ---------------------------------------------------------------------------------------


def before(**sends: int) -> None:
    for name, count in sends.items():
        for _ in range(count):
            send(SENDS, account={"a": ID_A, "b": ID_B, "c": ID_C}[name], model="qwen4-max")
    assert SENDS.flush(60)


@BOTH
@pytest.mark.parametrize("starts", [True, False])
async def test_the_least_used_account_whose_chrome_is_closed_is_started_only_when_it_is_needed(world, starts, stream, monkeypatch):  # noqa: F811
    """Used least, so first in the order; still only a limit is a reason to open its Chrome."""
    monkeypatch.setattr("qwen_proxy.send_log.USE_WAIT", 30.0)
    use(rotate_order="least_used")
    before(a=5, b=1)
    world.b.up, world.b.start_error = False, None if starts else TransportError("no browser found")
    assert said(await ask(world, *talk("1"), stream=stream)) == "a-1"
    assert world.b.starts == 0 and "moves" not in row() and not moving.not_running(ID_B)
    world.a.chat_out = True
    reply = await ask(world, *talk("2"), stream=stream)
    assert world.b.starts == 1
    if starts:
        assert said(reply) == "b-1" and [(m["from"], m["to"], m["event"]) for m in row()["moves"]] == [(ID_A, ID_B, "chat_limit")]
    else:
        assert reply.status_code == 429 and "two could not be started" in error(reply)["message"], reply.text


@BOTH
async def test_the_next_in_the_order_answers_when_the_least_used_ones_chrome_is_closed(world, stream, monkeypatch):  # noqa: F811
    monkeypatch.setattr("qwen_proxy.send_log.USE_WAIT", 30.0)
    use(rotate_order="least_used")
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    before(a=9, b=1, c=4)
    world.b.up = False
    assert said(await ask(world, *talk("1"), stream=stream)) == "c-1" and "moves" not in row()
    world.c.chat_out = True
    assert said(await ask(world, *talk("2"), stream=stream)) == "a-1" and row()["moves"][0]["event"] == "chat_limit"
    assert world.b.starts == 0 and world.b.sent == []


# -- a client that leaves --------------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("where", ["person", "start", "sign-in", "scout", "slot", "summary", "Qwen Code's login", "Qwen Code's answer"])
async def test_a_client_that_leaves_at_any_wait_leaves_nothing_behind(world, codes, where, stream, monkeypatch):  # noqa: F811
    use(code_mode="prefer" if "Code" in where else "off", rotate_captcha="wait")
    there, go, messages, left_there = asyncio.Event(), asyncio.Event(), talk("hi"), None

    async def hold(*_) -> None:
        there.set()
        await go.wait()

    if where != "person" and "Code" not in where:
        world.a.chat_out = True
    if where == "person":
        web(ID_A).captcha.begin(60)
    elif where == "start":
        world.b.up, world.b.start_gate = False, go
    elif where == "sign-in":
        async def logged_in(**_):
            await hold()
            return True

        world.b.logged_in = logged_in
    elif where == "scout":
        left_there = shared.SCOUTS._out[ID_B, "qwen4-max"] = shared.Scout()
    elif where == "slot":
        real = web(ID_B).turns.slot

        def slot():
            made = real()
            acquire = made.acquire

            async def acquired():
                await hold()
                await acquire()

            made.acquire = acquired
            return made

        web(ID_B).turns.slot = slot
    elif where == "summary":
        messages, world.b.summary = LONG, hold
    elif where == "Qwen Code's login":
        confirm = runtime("one").confirm

        async def slowly():
            await hold()
            await confirm()

        monkeypatch.setattr(runtime("one"), "confirm", slowly)
    else:
        async def slow(request, body):
            await hold()
            return await out()(request, body)

        codes.one.chat = [slow]
    turn = asking(world, *messages, stream=stream)
    await until({"person": lambda: +shared._waiting, "start": lambda: world.b.starts, "scout": lambda: left_there.waiting}.get(where, there.is_set))
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    def quiet() -> bool:
        return (not any(web(i).turns.health()["active"] for i in WEB) and not +shared._waiting
                and all(s["waiting"] == 0 for s in shared.STARTS.health()) and [s["waiting"] for s in shared.SCOUTS.health()] in ([], [0]))

    await until(quiet)
    assert (shared.SCOUTS.health() == []) is (left_there is None) and len(moving.HOMES) == 0
    count = [len(q.sent) for q in (world.a, world.b, world.c)]
    go.set()                                                                          # what it waited for comes too late
    await asyncio.sleep(0.1)
    assert [len(q.sent) for q in (world.a, world.b, world.c)] == count and world.b.turns == [] and asked(codes)[1:] == (0, 0)
    assert not any(record.busy for i in WEB for record in web(i).cache._records.values())

    if where == "person":
        web(ID_A).captcha.end("solved")
    elif where == "scout":
        shared.SCOUTS.back(left_there)
    use()                                                                             # Qwen Code is out of it now
    world.b.summary = None
    assert said(await ask(world, *messages, stream=stream)).startswith("a-" if where == "person" or "Code" in where else "b-")


# -- one request that meets everything ---------------------------------------------------------------------------------------


@pytest.fixture
def seen(monkeypatch):
    """The clocks (waits.py) and the budgets of sends that requests got."""
    clocks, budgets, begin, made = [], [], waits.begin, fallback.SendBudget.__init__

    def begins(*args, **how) -> None:
        begin(*args, **how)
        clocks.append(waits._CLOCK.get())

    def makes(self, *args) -> None:
        made(self, *args)
        if type(self) is fallback.SendBudget:
            budgets.append(self)

    monkeypatch.setattr(waits, "begin", begins)
    monkeypatch.setattr(fallback.SendBudget, "__init__", makes)
    return clocks, budgets


@BOTH
async def test_one_request_through_everything_has_one_clock_and_one_budget(world, codes, seen, stream):  # noqa: F811
    """Two Qwen Code accounts that are out, the captcha of the first web account, the start of the second one's Chrome, another
    turn that asks that account first, a summary in pieces, the answer. Only what is no answer takes time from the clock."""
    use(code_mode="prefer", rotate_captcha="wait")
    scout = shared.SCOUTS._out[ID_B, "qwen4-max"] = shared.Scout()

    def late(seconds: float, last: bool):
        async def answer(request, body):
            await asyncio.sleep(seconds)
            if last:
                web(ID_A).captcha.begin(1.0)
            return await out()(request, body)

        return answer

    codes.one.chat, codes.two.chat = [late(0.7, False)], [late(0.7, True)]
    world.b.up, real = False, world.b.stream

    async def start() -> None:
        world.b.starts += 1
        await asyncio.sleep(0.5)
        world.b.up = True

    async def piece(qwen) -> None:
        await asyncio.sleep(1.0)

    async def answers(path, payload, *, token=None):
        if ASK not in text_of(payload):
            await asyncio.sleep(1.0)
        async for chunk in real(path, payload, token=token):
            yield chunk

    async def other_turn() -> None:
        await until(lambda: scout.waiting == 1, 60)
        await asyncio.sleep(0.5)
        shared.SCOUTS.back(scout)

    world.b.start, world.b.summary, world.b.stream = start, piece, answers
    other = asyncio.ensure_future(other_turn())
    began = time.monotonic()
    reply = await ask(world, *LONG, stream=stream)
    (clocks, budgets), whole = seen, time.monotonic() - began
    used = clocks[0].seconds - clocks[0].left()
    await other
    assert said(reply).startswith("b-") and SUMMARY_LABEL in text_of(world.b.turns[0]) and len(clocks) == 1
    pieces = len(world.b.asks)
    waited, answered = 1.0 + 0.5 + 0.5 + 1.0 * pieces, 0.7 * 2 + 1.0
    assert 0.95 * waited <= used <= whole - 0.95 * answered, (used, whole, pieces)
    assert asked(codes) == (1, 1, 0) and world.a.sent == [] and world.b.starts == 1
    [budget] = budgets
    assert budget.used == pieces + 1 == len(world.b.sent) <= fallback.MAX_SENDS
    assert [(m["from"], m["to"], m["event"]) for m in row()["moves"]] == [(CODE_A, CODE_B, "code_quota"), (ID_A, ID_B, "captcha")]


@BOTH
async def test_the_eight_messages_are_all_a_request_gets_after_qwen_code_with_summaries_and_retries(world, codes, seen, stream):  # noqa: F811
    use(code_mode="prefer", fallback_models="qwen3.8-max,qwen3.7-max")
    group_of_three(world)
    codes.one.chat, codes.two.chat = [out()], [out()]
    for name, account_id in (("a", ID_A), ("b", ID_B), ("c", ID_C)):
        web(account_id)._client.retry_delay = 0
        grumpy(getattr(world, name))
    reply = await ask(world, *LONG, stream=stream)
    sent = [len(q.sent) for q in (world.a, world.b, world.c)]
    assert reply.status_code == 429 and sum(sent) == fallback.MAX_SENDS == 8 and world.b.asks, (sent, reply.text)
    [budget] = seen[1]
    assert asked(codes) == (1, 1, 0) and budget.used == 8 and budget.left == 0


def group_of_three(world) -> None:  # noqa: F811
    from account_fakes import browser_account, code_account, configure

    configure(*(browser_account(i, label, port) for i, label, port in ((ID_A, "one", 9301), (ID_B, "two", 9302), (ID_C, "three", 9303))),
              code_account(CODE_A, "code one", ID_A), code_account(CODE_B, "code two", ID_B),
              groups=(Group("office", WEB, (CODE_A, CODE_B), other_projects=True),))


def grumpy(qwen) -> None:
    """It writes summaries; every turn is told to slow down twice, and then that the model is at its limit."""
    real, told = qwen.stream, []

    async def stream(path, payload, *, token=None):
        if ASK in text_of(payload):
            async for chunk in real(path, payload, token=token):
                yield chunk
            return
        qwen.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        told.append(1)
        if len(told) % 3:
            raise RateLimited("slow down", status=429)
        yield limited(payload["model"])

    qwen.stream = stream
