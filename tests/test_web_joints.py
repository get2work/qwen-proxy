"""What the parts that start, wait and move need of each other: whose captcha the person hears of and whose window is in
front (front_window), summaries inside the request's one clock (handoff), and the web turn that follows Qwen Code (code)."""

from __future__ import annotations

import asyncio
import time

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B
from qwen_proxy import captcha, fallback, front_window, handoff, phone_alert, waits
from qwen_proxy.accounts import Group
from qwen_proxy.errors import CaptchaRequired, UpstreamStalled
from qwen_proxy.front_window import FRONT
from qwen_proxy.server import shared
from code_fakes import json_of
from test_code_moving import BUSY, CODE_C, asked, codes, left, out, says  # noqa: F401 (fixture: codes)
from test_code_moving import group as code_group
from test_code_moving import said as said_by_code
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_front_window import windows  # noqa: F401 (fixture)
from test_handoff import past
from test_handoff import world as smart_world  # noqa: F401 (fixture)
from test_integration_chat import qwen_sse
from test_moving import BOTH, ID_C, ask, chat_limit, said, use, web, world  # noqa: F401 (fixture)
from test_moving_start import asking, until

LONG = [*past(7), {"role": "user", "content": "NEWEST QUESTION"}]


# -- whose captcha, whose window -------------------------------------------------------------------------


def leaving(window, how: str = "now", timeout: float = 30.0) -> asyncio.Task:
    """A turn at the window's captcha that another account can take."""
    async def wait() -> None:
        captcha.LEAVES.set(lambda posting: how)
        await captcha.wait_for_human(window, timeout=timeout)

    return asyncio.create_task(wait())


async def test_the_alert_and_the_error_name_the_account(windows, monkeypatch):  # noqa: F811
    use(rotate_captcha="now")
    told = []
    monkeypatch.setattr(phone_alert, "schedule", lambda settings, account=None, **more: told.append(account))
    with pytest.raises(CaptchaRequired, match="a slider captcha waits for you in the Chrome of account a$"):
        await leaving(windows.a)
    assert told == [windows.a.account]
    with pytest.raises(CaptchaRequired, match="waits for you in Chrome$"):
        await leaving(windows.default)
    assert told == [windows.a.account, None]


async def test_a_kept_captcha_gives_way_once_its_time_is_over_and_nobody_waits(windows, monkeypatch):  # noqa: F811
    use(rotate_captcha="now")
    state, gone = windows.a.account.captcha, 0.0
    monkeypatch.setattr(state, "_clock", lambda: time.time() + gone)
    await asyncio.gather(leaving(windows.a), return_exceptions=True)
    await until(lambda: windows.raised == ["a"])
    second = windows.b.wait()
    await until(lambda: windows.b.account.captcha.pending)
    await asyncio.sleep(0.05)
    assert windows.raised == ["a"] and front_window._need(windows.a) == 2              # the person may still be at it
    gone = 31.0
    await until(lambda: windows.raised == ["a", "b"])
    assert state.pending and front_window._need(windows.a) == 1
    assert FRONT.claim(windows.a, asked=True)                                        # a click still shows it
    windows.a.kind = windows.b.kind = None
    await asyncio.wait_for(second, 10)
    await until(lambda: not state.pending)
    assert front_window._need(windows.a) == 0


async def test_a_captcha_somebody_waits_for_holds_the_front(windows):  # noqa: F811
    """Only a kept one gives way: a request that waits as without a group ends it itself."""
    first = windows.a.wait()
    await until(lambda: windows.raised == ["a"])
    windows.a.account.captcha._timeout = 0.0
    second = windows.b.wait()
    await asyncio.sleep(0.05)
    assert windows.raised == ["a"]
    windows.a.kind = windows.b.kind = None
    await asyncio.wait_for(asyncio.gather(first, second), 10)


# -- handoff: summaries -------------------------------------------------------------------------------------------


@BOTH
async def test_a_chrome_is_started_for_a_conversation_that_goes_there_with_a_summary(smart_world, stream):  # noqa: F811
    smart_world.a.chat_out, smart_world.b.up = True, False
    assert said(await ask(smart_world, *LONG, stream=stream)).startswith("b-")
    assert smart_world.b.starts == 1 and smart_world.b.asks and len(smart_world.b.turns) == 1


@BOTH
@pytest.mark.parametrize("seconds", [200.0, 29.0])
async def test_a_summary_takes_its_time_from_the_request(smart_world, seconds, stream, monkeypatch):  # noqa: F811
    """With less than 30 s left none is begun."""
    monkeypatch.setattr(waits, "WHOLE", seconds)
    monkeypatch.setattr(waits, "STREAM", seconds)
    clocks, real = [], waits.begin

    def begin(*args, **how) -> None:
        real(*args, **how)
        clocks.append(waits._CLOCK.get())

    async def slow(qwen) -> None:
        await asyncio.sleep(1.0)

    monkeypatch.setattr(waits, "begin", begin)
    smart_world.a.chat_out, smart_world.b.summary = True, slow
    reply = await ask(smart_world, *LONG, stream=stream)
    if seconds > 30:
        assert said(reply).startswith("b-") and clocks[0].left() < seconds - 0.9
    else:
        assert reply.status_code == 429 and smart_world.b.sent == []


@BOTH
async def test_a_captcha_that_stopped_a_summary_and_was_solved_stops_nothing_more(smart_world, stream, monkeypatch):  # noqa: F811
    use(rotate_captcha="wait")
    real, state = fallback.SendBudget.__init__, web(ID_A).captcha

    def stopped(self, *args) -> None:
        real(self, *args)
        self.stopped[ID_A] = CaptchaRequired("a summary met it")

    monkeypatch.setattr(fallback.SendBudget, "__init__", stopped)
    state.begin(180)
    turn = asking(smart_world, stream=stream)
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    state.end("solved")
    assert said(await turn) == "a-1"


def test_a_summary_goes_out_only_while_the_account_is_in_the_group():
    """Its turns are made from the moved one, whose ``may_send`` they keep."""
    from qwen_proxy.contracts import ChatRequest

    async def check() -> None: ...

    turn = ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "hi"}], may_send=check)
    assert handoff._own_turn(turn).may_send is check


# -- code: the web turn after Qwen Code -----------------------------------------------------------------------------


@BOTH
async def test_the_web_turn_has_all_its_waits_after_two_slow_qwen_code_accounts(world, codes, stream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(waits, "WHOLE", 3.0)
    monkeypatch.setattr(waits, "STREAM", 3.0)

    async def late(request, body):
        await asyncio.sleep(2.0)
        return await out()(request, body)

    codes.one.chat, codes.two.chat = [late], [late]
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    world.b.up, world.b.start_gate = False, asyncio.Event()
    turn = asking(world, stream=stream)
    await until(lambda: world.b.starts or turn.done(), 20)
    world.b.start_gate.set()
    reply = await turn
    assert said(reply) == "b" and len(codes.one.chat_bodies) == len(codes.two.chat_bodies) == 1, reply.text


@BOTH
async def test_after_a_stall_of_the_web_route_a_slow_qwen_code_account_does_not_use_up_the_time(world, codes, stream, monkeypatch):  # noqa: F811
    """The clock runs since the web turn began, so Qwen Code's own time has to be taken out."""
    monkeypatch.setattr(waits, "WHOLE", 3.0)
    monkeypatch.setattr(waits, "STREAM", 3.0)
    code_group(Group("office", (ID_A, ID_B, ID_C), (CODE_A, CODE_B, CODE_C), other_projects=True), third=ID_C)
    left(ID_C, 80.0)

    async def late(request, body):
        await asyncio.sleep(3.5)
        return await out()(request, body)

    codes.one.chat, codes.two.chat, codes.three.chat = [json_of(BUSY, 503)], [late], [says("rescued")]
    world.a.replies = [UpstreamStalled("no output"), UpstreamStalled("no output")]
    reply = await ask(world, stream=stream)
    assert said_by_code(reply) == "rescued" and asked(codes) == (1, 1, 1), reply.text


async def test_the_login_check_of_qwen_code_does_count(world, codes, monkeypatch):  # noqa: F811
    from test_code_moving import runtime

    clocks, real, confirm = [], waits.begin, runtime("one").confirm

    def begin(*args, **how) -> None:
        real(*args, **how)
        clocks.append(waits._CLOCK.get())

    async def slow() -> None:
        await asyncio.sleep(0.5)
        await confirm()

    monkeypatch.setattr(waits, "begin", begin)
    monkeypatch.setattr(runtime("one"), "confirm", slow)
    assert (await ask(world, model="code/qwen4-max")).status_code == 200
    assert clocks[0].left() <= waits.WHOLE - 0.5


@BOTH
async def test_a_turn_from_qwen_code_whose_web_account_is_captcha_bound_starts_nowhere_in_begin(world, codes, stream):  # noqa: F811
    """``Moving._ready`` is None after ``begin()`` then: whoever looks at it must not need it."""
    use(code_mode="prefer", rotate_captcha="wait")
    code_group(Group("office", (ID_A, ID_B), (CODE_A, CODE_B), other_projects=True))
    codes.one.chat, codes.two.chat = [out()], [out()]
    state = web(ID_A).captcha
    state.begin(180)
    world.a.replies = [qwen_sse("a")]
    turn = asking(world, stream=stream)
    await until(lambda: turn.done() or shared.health()["captchas"][0]["waiting"] == 1)
    assert not turn.done()
    state.end("solved")
    assert said(await turn) == "a"
