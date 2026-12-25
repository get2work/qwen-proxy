"""Moves that start the next account's Chrome, and many at once (server/shared.py): test_moving's world, one fake Qwen per
account. ``Qwen.start`` stands for BrowserTransport.start; the last tests run the real one over fake Chromes."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from account_fakes import ID_A, ID_B, browser_account, configure, fast_browsers
from qwen_proxy import accounts, cdp, waits
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.breaker import BREAKER
from qwen_proxy.errors import LoginUnchecked, TransportError, iso_time
from qwen_proxy.server import moving, shared
from qwen_proxy.server import app as app_module
from qwen_proxy.settings import Settings, set_settings
from code_fakes import json_of
from test_b_browser import FakeChrome
from test_code_wiring import QUOTA, code, fake  # noqa: F401 (fixtures)
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_integration_chat import qwen_sse
from test_model_limit import captured, created, soon_ms
from test_moving import BOTH, HI, ID_C, WORK, ask, chat_limit, error, group, row, said, small, talk, use, web, world  # noqa: F401


async def until(condition, seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.002)


def health(world) -> dict:  # noqa: F811
    return moving.MOVES.health()


def asking(world, *messages, **more) -> asyncio.Future:  # noqa: F811
    return asyncio.ensure_future(ask(world, *messages, **more))


def quiet(account_id: str = ID_B) -> bool:
    """Nothing is left of a turn on the account."""
    return web(account_id).turns.health()["active"] == 0 and shared.SCOUTS.health() == [] and not +shared._waiting


# -- the start ------------------------------------------------------------------------------------------


async def test_turns_that_move_together_start_one_chrome(world, caplog):  # noqa: F811
    world.b.up, world.b.start_gate = False, asyncio.Event()
    world.a.replies = [chat_limit(), chat_limit()]
    world.b.replies = [qwen_sse("b"), qwen_sse("b")]
    turns = [asking(world, *talk("1")), asking(world, *talk("2"), stream=True)]
    await until(lambda: health(world)["starting"] and health(world)["starting"][0]["waiting"] == 2)
    [start] = (await world.http.get("/health")).json()["rotation"]["starting"]
    assert start["account"] == ID_B and world.b.sent == []
    assert web(ID_A).turns.health()["active"] == 0                                    # nobody holds the first one's slot
    world.b.start_gate.set()
    assert [said(reply) for reply in await asyncio.gather(*turns)] == ["b", "b"]
    assert world.b.starts == 1 and health(world)["starting"] == [] and quiet()


@BOTH
async def test_a_slow_start_is_not_waited_for_and_serves_the_next_turn(world, stream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(shared, "START_SECONDS", 0.1)
    world.b.up, world.b.start_gate = False, asyncio.Event()
    world.a.replies = [chat_limit()]
    for turn in range(2):                                                             # it takes no turn, nor a second start
        began = time.monotonic()
        reply = await ask(world, *talk(f"{turn}"), stream=stream)
        assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
        assert time.monotonic() - began < 5 and world.b.sent == []
    assert world.b.starts == 1 and len(health(world)["starting"]) == 1
    world.b.start_gate.set()
    await until(lambda: not health(world)["starting"])
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b" and world.b.starts == 1


@BOTH
async def test_a_failed_start_is_told_once_and_not_repeated_for_a_minute(world, stream, monkeypatch, caplog):  # noqa: F811
    world.b.up, world.b.start_error = False, TransportError("no browser found")
    world.a.replies = [chat_limit()]
    for turn in range(3):
        assert (await ask(world, *talk(f"{turn}"), stream=stream)).status_code == 429
    assert world.b.starts == 1 and len(world.a.sent) == 1
    assert len([r for r in caplog.records if r.levelno == logging.WARNING and "could not be started" in r.message]) == 1
    monkeypatch.setattr(shared, "AGAIN_SECONDS", 0.0)
    shared.STARTS.clear()
    world.b.start_error, world.b.replies = None, [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b"


@BOTH
@pytest.mark.parametrize("why", ["limited", "too long", "too long with its project", "project of one login", "files unknown",
                                 "disabled", "no model", "signed out", "pinned", "rotation off"])
async def test_no_chrome_opens_for_a_turn_that_could_not_go_there(world, why, stream, monkeypatch):  # noqa: F811
    world.b.up = False
    world.a.replies = [chat_limit(), chat_limit()]
    headers = {}
    if why == "limited":
        world.b.up, world.b.replies = True, [chat_limit()]
        await ask(world, *talk("before"), stream=stream)
        world.b.up = False
    elif why == "too long":
        small(world, monkeypatch, 3)
    elif why == "too long with its project":
        use(projects_allowed=("work",))
        world.a.project("work", instruction="Speak Latin. " * 300)
        small(world, monkeypatch, 2000)
        headers = WORK
    elif why == "project of one login":
        use(project="work", project_id="a-work")
        world.a.project("work")
    elif why == "files unknown":
        use(projects_allowed=("work",))
        world.a.project("work", files=None)
        headers = WORK
    elif why == "disabled":
        group(world, off=(ID_B,))
    elif why == "no model":
        web(ID_B).live.remember([{"id": "qwen3.8-max", "name": "x", "info": {}}])
    elif why == "signed out":
        web(ID_B).switches.logged_in = False
    elif why == "pinned":
        headers = {"X-Qwen-Account": "one"}
    else:
        use(rotate=False)
    reply = await ask(world, stream=stream, headers=headers)
    assert reply.status_code == 429 and world.b.starts == 0, reply.text


@BOTH
async def test_a_chrome_that_was_started_and_is_signed_out_gets_nothing_and_is_not_opened_again(world, stream, caplog):  # noqa: F811
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    world.b.up, world.b._logged_in = False, False
    world.a.replies, world.c.replies = [chat_limit()], [qwen_sse("c"), qwen_sse("c")]
    assert said(await ask(world, stream=stream)) == "c" and world.b.starts == 1
    world.b.up = False                                                                # the person closed the window
    shared.STARTS.clear()                                                             # and the minute is over
    assert said(await ask(world, *talk("2"), stream=stream)) == "c"
    assert world.b.starts == 1 and [c.name for c in world.b.calls if c.name in ("stream", "create_chat")] == []
    assert "accounts login" in caplog.text and "@" not in caplog.text


@BOTH
async def test_an_account_whose_login_qwen_does_not_say_is_passed_over_and_its_chrome_not_blamed(world, stream, caplog):  # noqa: F811
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    world.b.up, world.b.start_error = False, LoginUnchecked("account two: Qwen did not say who is signed in (HTTP 502)")
    world.a.replies, world.c.replies = [chat_limit()], [qwen_sse("c")]
    assert said(await ask(world, stream=stream)) == "c" and world.b.sent == []
    assert "cannot take turns over: account two: Qwen did not say" in caplog.text and "could not be started" not in caplog.text


@BOTH
async def test_a_default_account_that_nobody_is_signed_in_to_is_no_guest(world, stream):  # noqa: F811
    group(world, Group("office", (ID_A, DEFAULT), other_projects=True))
    world.default.up, world.default._logged_in = False, False
    world.a.replies = [chat_limit()]
    assert (await ask(world, stream=stream)).status_code == 429
    assert world.default.starts == 1 and world.default.sent == [] and world.default.called("create_chat") == []


@BOTH
async def test_a_client_that_leaves_during_the_start_leaves_a_chrome_the_next_turn_can_use(world, stream):  # noqa: F811
    world.b.up, world.b.start_gate = False, asyncio.Event()
    world.a.replies = [chat_limit()]
    turn = asking(world, stream=stream)
    await until(lambda: world.b.starts)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await until(lambda: health(world)["starting"][0]["waiting"] == 0)
    assert len(moving.HOMES) == 0 and quiet() and quiet(ID_A) and moving.MOVES.moves == 0
    world.b.start_gate.set()
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b" and world.b.starts == 1


async def test_a_stream_that_waits_for_a_start_says_so_and_gets_its_role_from_the_answer(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 0.02)
    monkeypatch.setattr(app_module, "HEARTBEAT_SECONDS", 0.02)
    world.a.replies, world.b.up, world.b.start_error = [chat_limit()], False, TransportError("not now")
    await ask(world, *talk("before"))                                                 # the limit is known: no first send
    shared.STARTS.clear()
    world.b.starts, world.b.start_error, world.b.start_gate, world.b.replies = 0, None, asyncio.Event(), [qwen_sse("b")]
    turn = asking(world, stream=True)
    await until(lambda: world.b.starts)
    await asyncio.sleep(0.1)
    world.b.start_gate.set()
    reply = await turn
    assert reply.text.count(": keep-alive") >= 2 and said(reply) == "b"


# -- the scout -----------------------------------------------------------------------------------------


async def test_ten_turns_at_once_send_a_limited_account_one_message(world):  # noqa: F811
    refused = asyncio.Event()

    async def limited():
        await refused.wait()
        yield chat_limit()

    world.a.replies = [chat_limit()] * 10
    world.b.replies = [limited]
    turns = [asking(world, *talk(f"{n}"), stream=bool(n % 2)) for n in range(10)]
    await until(lambda: health(world)["scouts"] and health(world)["scouts"][0]["waiting"] == 9)
    assert len(world.b.sent) == 1 and len(world.b.called("create_chat")) == 1
    refused.set()
    replies = await asyncio.gather(*turns)
    assert {r.status_code for r in replies} == {429} and {error(r)["code"] for r in replies} == {"quota_exhausted"}
    assert len(world.b.sent) == 1 and quiet()


async def test_when_the_scout_is_answered_all_the_others_follow_and_later_turns_need_none(world):  # noqa: F811
    go_on = asyncio.Event()

    async def good():
        await go_on.wait()
        for chunk in (qwen_sse("b"),):
            yield chunk

    world.a.replies = [chat_limit()] * 5
    world.b.replies = [good, *(qwen_sse("b") for _ in range(6))]
    turns = [asking(world, *talk(f"{n}")) for n in range(5)]
    await until(lambda: health(world)["scouts"] and health(world)["scouts"][0]["waiting"] == 4)
    assert len(world.b.sent) == 1
    go_on.set()
    assert [said(r) for r in await asyncio.gather(*turns)] == ["b"] * 5 and len(world.b.sent) == 5
    held = asyncio.Event()

    async def slow():
        await held.wait()
        yield qwen_sse("slow")

    world.b.replies = [slow, qwen_sse("b")]
    first = asking(world, *talk("slow"))
    await until(lambda: len(world.b.sent) == 6)
    assert said(await ask(world, *talk("quick"))) == "b"                             # it answered a moment ago
    held.set()
    assert said(await first) == "slow" and quiet()


@BOTH
async def test_a_scout_that_leaves_is_replaced(world, stream):  # noqa: F811
    async def never():
        await asyncio.Event().wait()
        yield ""

    world.a.replies = [chat_limit()] * 3
    world.b.replies = [never, qwen_sse("b"), qwen_sse("b")]
    scout = asking(world, *talk("scout"), stream=stream)
    await until(lambda: len(world.b.sent) == 1)
    others = [asking(world, *talk(f"{n}"), stream=stream) for n in range(2)]
    await until(lambda: health(world)["scouts"][0]["waiting"] == 2)
    scout.cancel()
    with pytest.raises(asyncio.CancelledError):
        await scout
    assert [said(r) for r in await asyncio.gather(*others)] == ["b", "b"]
    assert len(world.b.sent) == 3 and quiet()
    homes = [moving.HOMES.get("office", "browser", [*talk(text), {"role": "assistant", "content": "b"}]) for text in ("scout", "0", "1")]
    assert homes == [None, ID_B, ID_B]


@BOTH
async def test_a_client_that_leaves_while_it_waits_for_the_scout_leaves_nothing(world, stream):  # noqa: F811
    held = asyncio.Event()

    async def slow():
        await held.wait()
        yield qwen_sse("b")

    world.a.replies = [chat_limit()] * 2
    world.b.replies = [slow]
    scout = asking(world, *talk("scout"), stream=stream)
    await until(lambda: len(world.b.sent) == 1)
    other = asking(world, *talk("other"), stream=stream)
    await until(lambda: health(world)["scouts"][0]["waiting"] == 1)
    other.cancel()
    with pytest.raises(asyncio.CancelledError):
        await other
    assert health(world)["scouts"][0]["waiting"] == 0
    held.set()
    assert said(await scout) == "b" and len(world.b.sent) == 1 and len(moving.HOMES) == 1 and quiet()


async def test_a_scout_that_takes_long_does_not_hold_the_others_for_ever(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(shared, "SCOUT_SECONDS", 0.1)
    held = asyncio.Event()

    async def slow():
        await held.wait()
        yield qwen_sse("slow")

    world.a.replies = [chat_limit()] * 2
    world.b.replies = [slow, qwen_sse("b")]
    scout = asking(world, *talk("scout"))
    await until(lambda: len(world.b.sent) == 1)
    assert said(await ask(world, *talk("other"))) == "b"
    held.set()
    assert said(await scout) == "slow"


async def test_a_scout_that_fails_for_a_reason_of_its_own_hands_over(world, monkeypatch):  # noqa: F811
    """A project whose files the account lacks says nothing about the next turn."""
    use(projects_allowed=("work",))
    looked, go_on = asyncio.Event(), asyncio.Event()
    world.a.project("work", files=2)
    world.b.project("work", files=1)
    real = world.b.logged_in

    async def logged_in(**kwargs):
        if not looked.is_set():
            looked.set()
            await go_on.wait()
        return await real(**kwargs)

    world.b.logged_in = logged_in
    world.a.replies = [chat_limit()] * 2
    world.b.replies = [qwen_sse("b")]
    first = asking(world, *talk("1"), headers=WORK)
    await asyncio.wait_for(looked.wait(), 10)
    second = asking(world, *talk("2"))
    await until(lambda: health(world)["scouts"][0]["waiting"] == 1)
    go_on.set()
    assert (await first).status_code == 429 and said(await second) == "b" and len(world.b.sent) == 1


# -- an account that is only first in the order ------------------------------------------------------------


@pytest.fixture
def goes_back(monkeypatch):
    """QWEN_PROXY_ROTATE_RETURN as the data lane passes it on: the group's first account comes before the conversation's."""
    real = moving.web_rules
    monkeypatch.setattr(moving, "web_rules", lambda chosen: (rules := real(chosen)) and replace(rules, go_back=True))


async def on_b(world, *texts: str) -> None:  # noqa: F811
    """These conversations moved to B, and A works again. It has not answered since its limit."""
    world.a.replies, world.b.replies = [chat_limit()] * len(texts), [qwen_sse("b") for _ in texts]
    for text in texts:
        assert said(await ask(world, *talk(text))) == "b"
    web(ID_A).usage.clear()
    world.a.calls.clear()


@BOTH
@pytest.mark.parametrize("why", ["closed", "signed out"])
async def test_a_turn_that_needs_no_other_account_starts_none_and_can_still_have_it_later(world, goes_back, why, stream):  # noqa: F811
    use(auto_login="google" if why == "signed out" else "off")
    await on_b(world, "1", "2")
    if why == "closed":
        world.a.up = False
    else:
        world.a._logged_in = False
    world.b.replies = [qwen_sse("b again")]
    assert said(await ask(world, *talk("1", "b", "more"), stream=stream)) == "b again"
    assert world.a.starts == 0 and world.a.sent == [] and not moving.not_running(ID_A) and shared.STARTS.tasks() == []
    world.a._logged_in, world.b.replies, world.a.replies = True, [chat_limit()], [qwen_sse("a")]
    assert said(await ask(world, *talk("2", "b", "more"), stream=stream)) == "a"      # now it is needed
    assert world.a.starts == int(why == "closed")


async def test_turns_that_need_no_other_account_do_not_wait_for_each_other(world, goes_back):  # noqa: F811
    go_on = asyncio.Event()

    async def slow():
        await go_on.wait()
        yield qwen_sse("a")

    await on_b(world, "1", "2", "3")
    world.a.replies = [slow, slow, slow]
    turns = [asking(world, *talk(text, "b", "more")) for text in ("1", "2", "3")]
    await until(lambda: len(world.a.sent) == 3)
    assert health(world)["scouts"] == []
    go_on.set()
    assert [said(r) for r in await asyncio.gather(*turns)] == ["a"] * 3


@BOTH
async def test_whether_a_chrome_could_not_be_started_is_told(world, stream):  # noqa: F811
    assert not moving.not_running(ID_B)
    world.b.up, world.b.start_error, world.a.replies = False, TransportError("no browser found"), [chat_limit()]
    await ask(world, stream=stream)
    assert moving.not_running(ID_B) and not moving.not_running(ID_A)


# -- the group changes while the turn waits ------------------------------------------------------------------


def edit(world, how: str) -> None:  # noqa: F811
    if how == "disabled":
        group(world, off=(ID_B,))
    elif how == "taken out":
        group(world, Group("office", (ID_A, ID_C), other_projects=True))
    elif how == "its own account taken out":
        group(world, Group("office", (ID_B, ID_C), other_projects=True))
    else:
        group(world, Group("another", (ID_C,), other_projects=True))


@BOTH
@pytest.mark.parametrize("how", ["disabled", "taken out", "its own account taken out", "deleted"])
@pytest.mark.parametrize("where", ["start", "sign-in", "slot"])
async def test_an_account_that_left_the_group_meanwhile_gets_nothing(world, how, where, stream):  # noqa: F811
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    there, go_on = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        there.set()
        await go_on.wait()

    if where == "start":
        world.b.up, world.b.start_gate = False, go_on
    elif where == "sign-in":
        async def logged_in(**kwargs):
            await hold()
            return True

        world.b.logged_in = logged_in
    else:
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
    world.a.replies = [chat_limit()]
    turn = asking(world, stream=stream, headers=WORK)
    await until(lambda: there.is_set() or world.b.starts)
    before = len(world.b.projects)
    edit(world, how)
    go_on.set()
    reply = await turn
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
    assert world.b.sent == [] and world.b.called("create_chat") == [] and len(moving.HOMES) == 0 and quiet()
    assert len(world.b.projects) == before == int(where == "slot")                   # its project was made before the change
    assert world.c.sent == []                                                         # it was not in the group then


def held_limit():
    """A's reply: the chat limit, once ``go`` is set."""
    go = asyncio.Event()

    async def late():
        await go.wait()
        yield chat_limit()

    return go, late


@BOTH
@pytest.mark.parametrize("how", ["disabled", "taken out", "its own account taken out", "deleted"])
async def test_no_chrome_opens_for_an_account_that_left_the_group_while_the_turn_was_out(world, how, stream):  # noqa: F811
    go, late = held_limit()
    world.a.replies, world.b.up = [late], False                                       # its start would work at once
    turn = asking(world, stream=stream)
    await until(lambda: world.a.sent)
    edit(world, how)
    go.set()
    reply = await turn
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
    assert world.b.starts == 0 and world.b.sent == world.c.sent == [] and not moving.not_running(ID_B)
    why = {"disabled": "two is disabled", "taken out": "two left the group", "deleted": "two was not asked, as the group was removed",
           "its own account taken out": "two was not asked, as one left the group"}
    assert why[how] in error(reply)["message"]


@BOTH
async def test_the_turns_own_account_is_looked_at_again_right_before_the_send(world, stream):  # noqa: F811
    there, go_on, real = asyncio.Event(), asyncio.Event(), web(ID_A).turns.slot

    def slot():
        made = real()
        acquire = made.acquire

        async def acquired():
            there.set()
            await go_on.wait()
            await acquire()

        made.acquire = acquired
        return made

    web(ID_A).turns.slot = slot
    turn = asking(world, stream=stream)
    await asyncio.wait_for(there.wait(), 10)
    group(world, off=(ID_A,))
    go_on.set()
    found = error(await turn)
    assert (found["code"], found["message"]) == ("account_disabled", "account one was disabled while the turn waited")
    assert world.a.sent == world.b.sent == [] and world.a.called("create_chat") == [] and quiet(ID_A)


@BOTH
async def test_an_accounts_file_that_is_just_being_replaced_is_read_again(world, stream, monkeypatch):  # noqa: F811
    """Every other look at the group finds the file busy, wherever the turn looks."""
    go, late = held_limit()
    world.a.replies, world.b.replies = [late], [qwen_sse("b")]
    turn = asking(world, stream=stream)
    await until(lambda: world.a.sent)
    real, looked = accounts.load_groups, []

    def load_groups():
        looked.append(1)
        if len(looked) % 2:
            raise accounts.unreadable("the account groups cannot be used", accounts._Busy("accounts.json: cannot be read"))
        return real()

    monkeypatch.setattr(accounts, "load_groups", load_groups)
    go.set()
    assert said(await turn) == "b" and len(looked) == 8                              # before the own project, its Chrome, its project, the send


# -- one clock for all waits -------------------------------------------------------------------------------


def limit_waits(monkeypatch, seconds: float) -> None:
    monkeypatch.setattr(waits, "WHOLE", seconds)
    monkeypatch.setattr(waits, "STREAM", seconds)


@BOTH
async def test_the_waits_of_a_request_do_not_add_up(world, stream, monkeypatch):  # noqa: F811
    limit_waits(monkeypatch, 0.5)
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    for chrome in (world.b, world.c):
        chrome.up, chrome.start_gate = False, asyncio.Event()
    world.a.replies = [chat_limit()]
    began = time.monotonic()
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
    assert 0.4 < time.monotonic() - began < 5
    assert error(reply)["message"].count("could not be started: no time left") == 2, reply.text
    assert (world.b.starts, world.c.starts) == (1, 0)                                 # no start that it cannot wait for
    assert not moving.not_running(ID_B)                                               # B is not at fault


@BOTH
async def test_the_time_qwen_takes_is_not_counted(world, stream, monkeypatch):  # noqa: F811
    limit_waits(monkeypatch, 0.6)

    async def late():
        await asyncio.sleep(1.0)
        yield chat_limit()

    world.b.up, world.b.start_gate = False, asyncio.Event()
    world.a.replies, world.b.replies = [late], [qwen_sse("b")]
    turn = asking(world, stream=stream)
    await until(lambda: world.b.starts)
    world.b.start_gate.set()
    assert said(await turn) == "b"


@BOTH
async def test_the_time_qwen_code_had_the_request_is_not_counted(world, fake, code, stream, monkeypatch):  # noqa: F811
    limit_waits(monkeypatch, 2.0)
    use(code_mode="prefer")
    group(world, Group("office", (ID_A, ID_B), code=(DEFAULT,), other_projects=True))

    async def late(request, body):
        await asyncio.sleep(2.5)
        return await json_of(QUOTA, 402)(request, body)

    fake.chat = [late]
    world.b.up, world.b.start_gate = False, asyncio.Event()
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    turn = asking(world, stream=stream)
    await until(lambda: world.b.starts or turn.done())
    world.b.start_gate.set()
    assert said(await turn) == "b" and len(fake.chat_bodies) == 1


@BOTH
async def test_a_turn_out_of_time_does_not_go_there_beside_the_scout(world, stream, monkeypatch):  # noqa: F811
    held = asyncio.Event()

    async def slow():
        await held.wait()
        yield qwen_sse("b")

    world.a.replies, world.b.replies = [chat_limit()] * 2, [slow]
    scout = asking(world, *talk("scout"))
    await until(lambda: len(world.b.sent) == 1)
    limit_waits(monkeypatch, 0.2)
    assert (await ask(world, *talk("other"), stream=stream)).status_code == 429 and len(world.b.sent) == 1
    held.set()
    assert said(await scout) == "b"


def test_the_clock_stands_still_while_qwen_answers_and_runs_in_a_wait_inside(monkeypatch):
    now = 100.0
    monkeypatch.setattr(waits.time, "monotonic", lambda: now)

    def run() -> None:
        nonlocal now
        assert waits.left() == waits.person_left() == float("inf")                    # outside a request
        waits.begin(True)
        assert (waits.left(), waits.person_left()) == (420.0, 180.0)
        now += 20
        with waits.answering():
            now += 1000
            assert waits.left() == 400.0
            with waits.person():
                now += 100
            now += 1000
            assert (waits.left(), waits.person_left()) == (300.0, 80.0)
        with waits.waiting(), waits.answering(), waits.answering():
            now += 7
        assert waits.left() == 300.0
        now += 250
        assert (waits.left(), waits.person_left(), waits.person_left(moves=False)) == (50.0, 0.0, 50.0)
        now += 60
        assert waits.left() == 0.0 and "420 s" in waits.out_of_time("start B", "x").message
        waits.begin(False)
        assert (waits.left(), waits.person_left()) == (240.0, 180.0)                   # all of it, and a start still fits
        assert waits.MOVE >= shared.START_SECONDS
        now += 100
        assert (waits.left(), waits.person_left()) == (140.0, 80.0)
        waits.begin(False, running=False)                                             # Qwen Code has the request first
        now += 500
        with waits.waiting():
            now += 10
        assert waits.left() == 230.0
        waits.go_on(), waits.go_on()
        now += 30
        assert waits.left() == 200.0

    contextvars.Context().run(run)


# -- what the client and the log hear ------------------------------------------------------------------------


@BOTH
async def test_after_the_captcha_is_solved_a_backup_model_may_answer_there(world, stream):  # noqa: F811
    """The captcha the turn waited for is no longer what keeps its account."""
    use(rotate_captcha="wait", fallback_models="qwen3.8-max")
    state = web(ID_A).captcha
    state.begin(180)
    world.a.replies, world.b.replies = [captured(soon_ms()), qwen_sse("weaker")], [captured(soon_ms())]
    turn = asking(world, stream=stream)
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    state.end("solved")
    assert said(await turn) == "weaker"
    assert world.a.models == ["qwen4-max", "qwen3.8-max"] and world.b.models == ["qwen4-max"]


async def test_a_captcha_solved_before_the_turn_leaves_it_does_not_count(world, monkeypatch):  # noqa: F811
    use(rotate_captcha="now")
    state, real = web(ID_A).captcha, moving.Moving.begin
    state.begin(180)

    async def begin(self) -> None:
        await real(self)
        state.end("solved")

    monkeypatch.setattr(moving.Moving, "begin", begin)
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world)) == "b" and BREAKER._met == {}


@BOTH
@pytest.mark.parametrize("known", [True, False])
async def test_the_chat_limit_says_when_it_is_over_also_in_a_stream_that_has_begun(world, known, stream, monkeypatch):  # noqa: F811
    """A stream that has begun has no Retry-After."""
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 0.02)
    early, late = soon_ms(400), soon_ms(7000)
    unknown = created("r") + 'data: {"error": {"code": "quota_exhausted", "details": "The limit."}, "response_id": "r"}\n\n'

    async def slow():
        await asyncio.sleep(0.2)
        yield chat_limit(early) if known else unknown

    world.a.replies, world.b.replies = [chat_limit(late) if known else unknown], [slow]
    reply = await ask(world, stream=stream)
    assert reply.status_code == (200 if stream else 429)
    found = error(reply)
    assert found["code"] == "quota_exhausted" and found["recovers_at"] == (iso_time(early / 1000) if known else None)


# -- for the summary of the handoff --------------------------------------------------------------------------


@BOTH
async def test_a_moved_turn_brings_the_account_it_left(world, stream, monkeypatch):  # noqa: F811
    seen, real = [], moving.Moving._address

    async def address(self, member, ready):
        seen.append((member.id, ready.left))
        await real(self, member, ready)

    monkeypatch.setattr(moving.Moving, "_address", address)
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b"
    (first, none), (second, (backend, login)) = seen
    assert (first, none, second) == (ID_A, None, ID_B)
    assert backend is web(ID_A).client() and login.account == ID_A


# -- the real transport ----------------------------------------------------------------------------------


@pytest.fixture
async def closed_b(monkeypatch):
    """Account two's real transport, whose Chrome is launched for real by a fake: ``launching`` waits, ``ended`` are the
    processes that were terminated."""
    fast_browsers(monkeypatch)
    it = SimpleNamespace(launching=asyncio.Event(), go_on=asyncio.Event(), ended=[], stopped=0)

    class Process:
        def poll(self):
            return None

        def terminate(self):
            it.ended.append(self)

        def wait(self, timeout=None):
            return 0

    async def probe(port, *args):
        return {"Browser": "Fake"} if it.go_on.is_set() else None

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "find_browser", lambda choice: cdp.Path("chrome"))
    monkeypatch.setattr(cdp.subprocess, "Popen", lambda *a, **k: (it.launching.set(), Process())[1])
    async with FakeChrome() as chrome:
        it.chrome = chrome
        [config] = configure(browser_account(ID_B, "two", chrome.port)).browser
        it.member = moving.Member(ID_B, "two", runtime=RUNTIMES.web(config))
        yield it


async def test_the_shutdown_ends_a_start_nobody_waits_for_and_its_chrome(closed_b):
    """The turn left, the process is not known to the transport yet, and a request that comes late opens no other."""
    set_settings(Settings(chat_title="", update_check=False))
    backend = SimpleNamespace(close=lambda: asyncio.sleep(0), transport=None)
    app = app_module.create_app(backend_factory=lambda: backend)
    web_account = closed_b.member.runtime
    async with app.router.lifespan_context(app):
        turn = asyncio.ensure_future(shared.STARTS.wait(
            closed_b.member, lambda member: moving.open_account(member, web_account.client())))
        await asyncio.wait_for(closed_b.launching.wait(), 10)
        transport = web_account.client().transport
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        assert closed_b.ended == [] and len(shared.STARTS.tasks()) == 1
    assert len(closed_b.ended) == 1 and shared.STARTS.tasks() == []
    closed_b.launching.clear()
    with pytest.raises(TransportError, match="closed"):
        await transport.start()
    assert not closed_b.launching.is_set()
